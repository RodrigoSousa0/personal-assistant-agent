"""The cheapest-first ladder: which rung served a request, and what it cost (D5.6b; AD-25 item 2,
AD-26 item 3).

A request is typed: a task family, a registered site, the owner's own words and a typed
`FlightSearch`. Before the rungs, an identical typed request that a replay answered within the
observation's time to live is served from the observation cache (D5.6e): no browser, no model,
and the answer says when it was observed. The cache is not a rung. It is a copy of what rung 1
returned, served only while an approved workflow of that family and site still exists, and it
writes no ladder record, because the record's rung vocabulary is fixed by migration 021. The rungs,
in order:

1. replay an approved workflow that retrieval nominates for the family and site, with no model;
2. re-parameterise an approved workflow of another site in the same family, as a new candidate
   (never approved here, never run);
3. a registered source (D5.7; a stub that returns nothing for now);
4. an owner demonstration (a stub: no demonstration exists, so the request is recorded as waiting
   for the owner);
5. discovery, only when the owner started it (`discovery_allowed`) and a labeller is supplied.

Every request ends in one `LadderRecord` (rungs tried, the rung that ended it, model calls,
tokens, seconds, outcome, and the workflow or candidate involved). Only discovery can spend model
calls; the record's own check enforces it, and so does the migration. The owner's phrase is
stored as a hash and a length, never as text.

A run that completes is not an obligation that closes (AD-17): this module returns records and
cost, and nothing here touches an obligation.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Protocol

from pydantic import Field

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.core.canonical import content_hash, payload_hash
from pa.core.clock import Clock
from pa.core.ids import new_id
from pa.core.models import FlightOption, FlightSearch, Record, TrustedContext
from pa.core.results import ErrorCategory, Failure, PaError
from pa.workflows.discovery import DiscoveryRunner
from pa.workflows.distill import reparameterise, save_next_version
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.memory import ObservationCache, ObservationKind, WorkflowMemory, observed_at_note
from pa.workflows.model import (
    Identifier,
    LadderOutcomeKind,
    LadderRecord,
    Rung,
    WorkflowRole,
    WorkflowRunResult,
    WorkflowStop,
)
from pa.workflows.offload import Blocking, run_in_worker
from pa.workflows.store import StoredWorkflow, WorkflowStore
from pa.workflows.trace import DiscoveryTarget, Labeller

MAX_PHRASE = 200
# What each family's typed records are, for the observation cache. A family not listed is never
# cached.
OBSERVED_KINDS: Mapping[str, ObservationKind] = {"flight_search": ObservationKind.FLIGHT_OFFERS}


class LadderRequest(Record):
    """Trusted routing names the family and site; the phrase is only for retrieval."""

    task_family: Identifier
    site_key: Identifier
    phrase: Annotated[str, Field(max_length=MAX_PHRASE)]
    search: FlightSearch


def request_hash(request: LadderRequest) -> str:
    """The key of the observation cache: the typed request (family, site and search). The owner's
    own words only steer retrieval and do not change what is asked of the site."""
    return payload_hash(
        {"task_family": request.task_family, "site_key": request.site_key, "search": request.search}
    )


class RegisteredSources(Protocol):
    """Rung 3 (D5.7): typed records from a source the owner registered, or None."""

    async def lookup(
        self, ctx: TrustedContext, request: LadderRequest
    ) -> tuple[FlightOption, ...] | None: ...


class NoRegisteredSources:
    async def lookup(
        self, ctx: TrustedContext, request: LadderRequest
    ) -> tuple[FlightOption, ...] | None:
        return None


class OwnerDemonstrations(Protocol):
    """Rung 4: a place to record that a request waits for the owner to demonstrate it."""

    def wait(self, ctx: TrustedContext, request_id: str, request: LadderRequest) -> None: ...


class WaitingForDemonstrations:
    """The stub: a waiting request is only noted; no demonstration exists yet."""

    def __init__(self) -> None:
        self.waiting: list[str] = []

    def wait(self, ctx: TrustedContext, request_id: str, request: LadderRequest) -> None:
        self.waiting.append(request_id)


@dataclass(frozen=True, slots=True)
class LadderOutcome:
    request_id: str
    kind: LadderOutcomeKind
    rung: Rung | None  # the rung that ended the request; None when the cache answered
    rungs_tried: tuple[Rung, ...]
    records: tuple[FlightOption, ...]
    run: WorkflowRunResult | None  # the replay, when one ran (it may have failed)
    candidate: StoredWorkflow | None
    failure: Failure | None
    model_calls: int
    input_tokens: int
    output_tokens: int
    elapsed_ms: int
    # Served from the observation cache: `observed_at` is when the offers were seen.
    cached: bool = False
    observed_at: datetime | None = None
    # For a cached answer, the words that say when it was seen ("observed at 14:05", with the day
    # when it is not today), in Brussels time. A fresh answer was seen just now and says nothing.
    observed_note: str | None = None


class WorkflowLadder:
    def __init__(
        self,
        workflows: WorkflowStore,
        memory: WorkflowMemory,
        interpreter: WorkflowInterpreter,
        discovery: DiscoveryRunner,
        clock: Clock,
        *,
        targets: Mapping[str, DiscoveryTarget],
        sources: RegisteredSources | None = None,
        demonstrations: OwnerDemonstrations | None = None,
        observations: ObservationCache | None = None,
        blocking: Blocking = run_in_worker,
    ) -> None:
        self._workflows = workflows
        self._memory = memory
        self._interpreter = interpreter
        self._discovery = discovery
        self._clock = clock
        self._targets = dict(targets)
        self._sources: RegisteredSources = sources or NoRegisteredSources()
        self._demonstrations: OwnerDemonstrations = demonstrations or WaitingForDemonstrations()
        self._observations = observations
        # Every store read and write and the nominee search (a loopback embedding call under the
        # hybrid profile) runs through this; only the browser and the sources stay on the loop.
        self._off = blocking

    async def serve(
        self,
        ctx: TrustedContext,
        request: LadderRequest,
        *,
        browser: FixtureBrowser,
        site: SiteResponder,
        labeller: Labeller | None = None,
        discovery_allowed: bool = False,
    ) -> LadderOutcome:
        """Serve one request from the cheapest rung that can, and record the cost.

        An unregistered site is refused before anything is tried (`invalid_input`); every other
        outcome, including a failed discovery, is returned and recorded.
        """
        target = self._targets.get(request.site_key)
        if target is None or target.task_family != request.task_family:
            raise PaError(ErrorCategory.INVALID_INPUT, "that site is not registered for the family")
        began = time.perf_counter()
        request_id = new_id("wfreq")
        cached = await self._off(lambda: self._cached(ctx, request))
        if cached is not None:
            seen, records = cached
            return LadderOutcome(
                request_id=request_id,
                kind=LadderOutcomeKind.SERVED,
                rung=None,
                rungs_tried=(),
                records=records,
                run=None,
                candidate=None,
                failure=None,
                model_calls=0,
                input_tokens=0,
                output_tokens=0,
                elapsed_ms=int((time.perf_counter() - began) * 1000),
                cached=True,
                observed_at=seen,
                observed_note=observed_at_note(seen, self._clock.now()),
            )
        started = self._clock.now()
        tried: list[Rung] = []
        state = _Cost()

        async def finish(
            kind: LadderOutcomeKind,
            *,
            records: tuple[FlightOption, ...] = (),
            candidate: StoredWorkflow | None = None,
            derived_from: StoredWorkflow | None = None,
            failure: Failure | None = None,
        ) -> LadderOutcome:
            elapsed = int((time.perf_counter() - began) * 1000)
            outcome = LadderOutcome(
                request_id=request_id,
                kind=kind,
                rung=tried[-1],
                rungs_tried=tuple(tried),
                records=records,
                run=state.run,
                candidate=candidate,
                failure=failure,
                model_calls=state.calls,
                input_tokens=state.input_tokens,
                output_tokens=state.output_tokens,
                elapsed_ms=elapsed,
            )
            replayed = state.replayed
            record = LadderRecord(
                request_id=request_id,
                task_family=request.task_family,
                site_key=request.site_key,
                phrase_hash=content_hash(request.phrase),
                phrase_length=len(request.phrase),
                search_hash=payload_hash(request.search),
                rungs_tried=tuple(tried),
                final_rung=tried[-1],
                outcome=kind,
                failure=failure,
                workflow_id=replayed.workflow.workflow_id if replayed else None,
                workflow_version=replayed.workflow.version if replayed else None,
                candidate_workflow_id=candidate.workflow.workflow_id if candidate else None,
                candidate_version=candidate.workflow.version if candidate else None,
                candidate_hash=candidate.payload_hash if candidate else None,
                derived_from_id=derived_from.workflow.workflow_id if derived_from else None,
                derived_from_version=derived_from.workflow.version if derived_from else None,
                model_calls=state.calls,
                input_tokens=state.input_tokens,
                output_tokens=state.output_tokens,
                elapsed_ms=elapsed,
                records_returned=len(records),
                started_at=started,
                finished_at=self._clock.now(),
            )
            await self._off(lambda: self._workflows.record_ladder(ctx, record))
            return outcome

        # 1. replay
        tried.append(Rung.REPLAY)
        run = await self._replay(ctx, request, browser, site, state)
        if run is not None and run.stop is not WorkflowStop.FAILED:
            if run.stop is WorkflowStop.COMPLETED:  # a run stopped before an effect is not a read
                await self._off(lambda: self._remember(ctx, request, run.records))
            return await finish(LadderOutcomeKind.SERVED, records=run.records)

        # 2. re-parameterise a related workflow of another site
        tried.append(Rung.REPARAMETERISE)
        derived = await self._off(lambda: self._reparameterise(ctx, request, target))
        if derived is not None:
            candidate, source = derived
            return await finish(
                LadderOutcomeKind.CANDIDATE_CREATED, candidate=candidate, derived_from=source
            )

        # 3. a registered source
        tried.append(Rung.REGISTERED_SOURCE)
        found = await self._sources.lookup(ctx, request)
        if found:
            return await finish(LadderOutcomeKind.SERVED, records=found)

        # 4. an owner demonstration
        tried.append(Rung.OWNER_DEMONSTRATION)
        if not discovery_allowed or labeller is None:
            self._demonstrations.wait(ctx, request_id, request)
            return await finish(LadderOutcomeKind.WAITING_FOR_OWNER)

        # 5. discovery, started by the owner
        tried.append(Rung.DISCOVERY)
        try:
            result = await self._discovery.discover(
                ctx, request.search, target, browser=browser, site=site, labeller=labeller
            )
        except PaError as exc:
            return await finish(LadderOutcomeKind.FAILED, failure=exc.failure)
        state.calls = result.usage.calls
        state.input_tokens = result.usage.input_tokens
        state.output_tokens = result.usage.output_tokens
        if result.failure is not None or result.candidate is None:
            failure = result.failure or Failure(
                category=ErrorCategory.SOURCE_UNAVAILABLE, message="discovery found no workflow"
            )
            return await finish(LadderOutcomeKind.FAILED, failure=failure)
        return await finish(LadderOutcomeKind.CANDIDATE_CREATED, candidate=result.candidate)

    # --- the observation cache ----------------------------------------------------------------

    def _cached(
        self, ctx: TrustedContext, request: LadderRequest
    ) -> tuple[datetime, tuple[FlightOption, ...]] | None:
        """The live observation for exactly this typed request, if an approved workflow of the
        family and site still stands behind it. Any fault is a miss: the cache is only a copy."""
        kind = OBSERVED_KINDS.get(request.task_family)
        if self._observations is None or kind is None:
            return None
        try:
            if not self._workflows.approved_for_family(ctx, request.task_family, request.site_key):
                return None
            hit = self._observations.lookup(ctx, kind, request_hash(request), FlightOption)
        except (PaError, sqlite3.Error):
            return None
        return None if hit is None else (hit.observed_at, hit.records)

    def _remember(
        self, ctx: TrustedContext, request: LadderRequest, records: tuple[FlightOption, ...]
    ) -> None:
        kind = OBSERVED_KINDS.get(request.task_family)
        if self._observations is None or kind is None or not records:
            return
        try:
            self._observations.store(
                ctx,
                kind,
                request_hash(request),
                records,
                observed_at=min(record.observed_at for record in records),
            )
        except (PaError, sqlite3.Error):
            return  # the answer is already in hand; a copy that could not be kept is not an error

    # --- rungs --------------------------------------------------------------------------------

    async def _replay(
        self,
        ctx: TrustedContext,
        request: LadderRequest,
        browser: FixtureBrowser,
        site: SiteResponder,
        state: _Cost,
    ) -> WorkflowRunResult | None:
        """Replay the best approved nominee for this family and site, if retrieval finds one."""
        stored = await self._off(lambda: self._nominee(ctx, request))
        if stored is None:
            return None
        state.replayed = stored
        try:
            state.run = await self._interpreter.run(
                ctx, stored.workflow.workflow_id, request.search, browser=browser, site=site
            )
        except PaError:
            return None
        return state.run

    def _nominee(self, ctx: TrustedContext, request: LadderRequest) -> StoredWorkflow | None:
        """The first retrieved workflow that is approved, the owner's, and of this family and
        site. Blocking: the search embeds the request under the hybrid profile."""
        hits = self._memory.search(
            ctx,
            task_family=request.task_family,
            site_key=request.site_key,
            phrase=request.phrase,
        )
        for hit in hits:
            try:
                stored = self._workflows.load_runnable(
                    ctx, hit.workflow_id, role=WorkflowRole.WORKFLOW
                )
            except PaError:
                continue  # a stale index row: nothing that is not approved ever runs
            workflow = stored.workflow
            if workflow.task_family != request.task_family or workflow.site_key != request.site_key:
                continue
            return stored
        return None

    def _reparameterise(
        self, ctx: TrustedContext, request: LadderRequest, target: DiscoveryTarget
    ) -> tuple[StoredWorkflow, StoredWorkflow] | None:
        """The new candidate and the approved workflow it was copied from."""
        hits = self._memory.search(
            ctx, task_family=request.task_family, site_key=None, phrase=request.phrase
        )
        for hit in hits:
            try:
                related = self._workflows.load_runnable(
                    ctx, hit.workflow_id, role=WorkflowRole.WORKFLOW
                )
            except PaError:
                continue
            draft = reparameterise(related.workflow, target)
            if draft is not None:
                stored, _ = save_next_version(self._workflows, ctx, draft)
                return stored, related
        return None


class _Cost:
    """What a request spent so far; never leaves this module."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.run: WorkflowRunResult | None = None
        self.replayed: StoredWorkflow | None = None
