"""`pa run` prepares the next step and proposes effects for approval (D6.7).

The supervisor's `prepare` task calls `prepare_next` and `dispatch_approved` from here. Both are
bounded and crash-safe in the shape of the triage and outbox tasks.

**One preparation per obligation revision.** A candidate is an `active` obligation of the trusted
owner whose current revision has neither a recorded failed attempt nor a delivered `prepared`
notice. The specialist's request key (`prep-<obligation>-r<revision>-a<attempt>`) is the replay
anchor. A completed preparation is read straight from storage and finished (proposals, notice)
without building a new handoff or calling `NextStepService`: the handoff carries the clock, so a
rebuilt one never hashes like the stored one. A key in any other state is never run again
(`budget_exhausted`, no model call). So an unchanged revision is never prompted twice, and this
module adds only the durable record of *what happened*:

- success: the stored preparation, a `completed` run, effect proposals, then the one `prepared`
  notice (its action is the "done" marker, so a crash before it replays from the stored output
  without another model call);
- failure: a typed `RunOutcome` (`budget_exhausted`, `failed` or `unavailable`) whose
  `failure_stage` names the revision. It is terminal for that revision, exactly as a failed
  triage job is. A crash or a shutdown in the middle of a model call leaves the specialist claim
  to start-up recovery, which invalidates it, and the next pass records `budget_exhausted`
  without calling the model (the triage recovery rule).
- stale context: when the owner's context moved under a run (`stale_revision`, for example a
  sync insert during the model call) the attempt is recorded as a `prepare-retry` run and the
  next tick tries attempt n+1 with a fresh handoff, at most three attempts per revision; the
  third stale outcome is terminal. Only a stale outcome consumes an attempt.

Each attempt has an episode of its own (8 calls, 120 s) keyed by its request key, not the triage
job's, so a window with two obligations does not share one budget. The model runs under the
supervisor's `model_lock`; the notice and the proposals run afterwards in a worker thread.

**Model output is data.** The notice is built from code-set fields and counts, never from the
model's prose. An effect comes only from a planner (trusted code) and only with an
owner-approval capability; `ActionService` makes it an `awaiting_approval` action and the one-use
nonce goes to the control chat in the approval request. This module sends nothing to a provider:
approved actions are dispatched by `dispatch_approved` through `Outbox`, which re-checks the
approval, the payload hash and the pinned obligation revision, and the obligation closes only on
the verified receipt.

No model, network or provider call runs inside a database transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Protocol
from urllib.parse import urlsplit

import anyio
from pydantic import ValidationError
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.models import Model

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter
from pa.actions.outbox import Outbox
from pa.actions.policy import spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.agents.handoff import (
    EffectPlanner,
    HandoffBuilder,
    PlannedEffect,
    ProfileSource,
    request_key,
    request_key_prefix,
)
from pa.agents.planner import failure_of, run_planner
from pa.agents.runtime import NextStepService
from pa.channel.confirmations import TelegramConfirmations, confirmation_request
from pa.channel.notifications import MAX_ATTEMPTS, notify_owner_payload
from pa.channel.owner_text import Styled, label
from pa.channel.prepared_notices import (
    APPROVAL_TEMPLATE,
    PREPARED_TEMPLATE,
    render_prepared_notice,
)
from pa.channel.previews import render_approval_request
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId, EntityId, RunId, new_id
from pa.core.models import (
    ActionState,
    ApprovalRule,
    BrowserStop,
    CapabilityId,
    ContextCondition,
    DispatchOutcome,
    FlightSearch,
    Obligation,
    ObligationState,
    ReceiptPhase,
    RunOutcome,
    RunStatus,
    SpecialistPublication,
    TrustedContext,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.obligations import ObligationRepository
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store
from pa.ingest.triage_job import never_reached_model
from pa.memory.chunk_index import ChunkIndex
from pa.obligations.service import ObligationService, is_open, is_owner_authored
from pa.ops.config import RetrievalProfile
from pa.workflows.offload import run_in_worker
from pa.workflows.research import (
    KNOWN_EXPLANATIONS,
    FlightResearch,
    ResearchSetup,
    flight_lines,
    load_research,
    search_phrase,
    stage_research,
    with_research,
)

__all__ = [
    "MAX_PREPARE_ATTEMPTS",
    "PREPARE_PROMPT_VERSION",
    "DispatchReport",
    "PrepareDeps",
    "PrepareReport",
    "close_obligation_on_tap",
    "dispatch_approved",
    "prepare_next",
]

PREPARE_PROMPT_VERSION = "prepare-v1"
PREPARE_WORKER = "pa_run_prepare"
# Candidates are read in pages by (updated_at, obligation_id), so no page size hides a later row.
PAGE_SIZE = 200
# Attempts per revision. Only a `stale_revision` outcome consumes one.
MAX_PREPARE_ATTEMPTS = 3
MAX_NOTICE_CHARS = 2000  # a payload text is at most 2,000 characters
# An obligation the builder cannot serve is looked at again after this long.
UNSERVABLE_RETRY = timedelta(minutes=5)
_RETRY_STAGE = "prepare-retry"
_RESEARCH_STAGE = "research-retry"
# Browser reads per obligation revision whose result did not last or could not be kept. The last
# one is stored whatever it was, so the owner hears of it; nothing reads a fourth time.
MAX_RESEARCH_ATTEMPTS = 3

_FIND = (
    "SELECT o.obligation_id, o.revision, o.updated_at FROM obligations o"
    " WHERE o.owner_id = ? AND o.state = ?"
    " AND (o.updated_at, o.obligation_id) > (?, ?)"
    # An obligation whose source the owner erased is not prepared: its text is gone.
    " AND NOT EXISTS (SELECT 1 FROM obligation_redactions d WHERE d.owner_id = o.owner_id"
    " AND d.obligation_id = o.obligation_id)"
    # A recorded failed attempt for exactly this revision is terminal.
    " AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.owner_id = o.owner_id"
    " AND r.prompt_version = ? AND r.failure_stage = 'prepare:' || o.obligation_id || ':'"
    " || o.revision)"
    # The `prepared` notice for this revision, unless it is still to send or provably unsent.
    " AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.owner_id = o.owner_id"
    " AND a.obligation_id = o.obligation_id AND a.obligation_revision = o.revision"
    " AND a.capability = 'notify_owner'"
    " AND json_extract(a.payload_json, '$.arguments.template') = ?"
    " AND NOT (a.state IN (?, ?) AND a.attempts < ?))"
    " ORDER BY o.updated_at, o.obligation_id LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class PrepareDeps:
    """What the prepare task needs beyond the store: the guarded local model and the trusted
    planners. No planner means no effect is ever proposed; the preparation is still stored."""

    model: Model
    planners: tuple[EffectPlanner, ...] = ()
    condition: ContextCondition = ContextCondition.B1
    # How the specialist's history evidence is selected (D4.13). The supervisor sets `hybrid` and
    # its chunk index together when the application built one; the default changes nothing.
    retrieval_profile: RetrievalProfile = RetrievalProfile.LEXICAL
    chunks: ChunkIndex | None = None
    # Flight research for the owner's own flight tasks (D5.6f). None leaves them as they were:
    # nothing reads a site, so such a task is not prepared. The supervisor builds the reader from
    # this once the store is open (`FlightResearch`) and passes it to `prepare_next`.
    research: ResearchSetup | None = None
    # The owner's profile and notes for a travel preparation (D6.8). None: none are passed.
    profile_source: ProfileSource | None = None


@dataclass(frozen=True, slots=True)
class PrepareReport:
    """Counts only; never an ID or any text."""

    prepared: int = 0  # a fresh specialist run stored a preparation
    replayed: int = 0  # a stored preparation finished its proposals and notice, no model call
    failed: int = 0  # a terminal typed failure was recorded
    retried: int = 0  # the context moved under the run: a later tick tries the next attempt
    unreachable: int = 0  # the model refused the connection: nothing was asked, look again later
    skipped: int = 0  # the store cannot serve a handoff for this obligation yet
    approvals_asked: int = 0
    notices_failed: int = 0
    effects_refused: int = 0

    @property
    def worked(self) -> bool:
        return bool(self.prepared or self.replayed or self.failed or self.retried)


@dataclass(slots=True)
class PrepareState:
    """Process-local memory of obligations the builder could not serve, with when to look again,
    so they do not hide the candidates behind them. Not durable on purpose: a restart looks
    again, and so does the next pass after `UNSERVABLE_RETRY`."""

    unservable: dict[tuple[str, int], datetime] = field(default_factory=dict)


class Blocking(Protocol):
    """The supervisor's `BlockingRunner`: a blocking function without stalling the event loop."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


def _candidates(ctx: TrustedContext, store: Store) -> Iterator[tuple[str, int]]:
    """Active obligation revisions that may need a preparation, oldest first, read page by page
    from a position so that no number of unservable rows can hide a later one."""
    after = ("", "")
    while True:
        with store.db.reader() as conn:
            rows = conn.execute(
                _FIND,
                (
                    ctx.owner_id,
                    ObligationState.ACTIVE.value,
                    after[0],
                    after[1],
                    PREPARE_PROMPT_VERSION,
                    PREPARED_TEMPLATE,
                    ActionState.READY.value,
                    ActionState.KNOWN_NOT_SENT.value,
                    MAX_ATTEMPTS,
                    PAGE_SIZE,
                ),
            ).fetchall()
        for row in rows:
            yield row["obligation_id"], row["revision"]
        if len(rows) < PAGE_SIZE:
            return
        after = (rows[-1]["updated_at"], rows[-1]["obligation_id"])


def _stored_publication(
    store: Store, ctx: TrustedContext, obligation: Obligation
) -> tuple[str, str] | None:
    """`(request_key, output_json)` of a completed preparation of exactly this revision, read
    from storage. No handoff is built and no model is asked: the stored answer is the answer."""
    prefix = request_key_prefix(obligation)
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT request_key, output_json FROM specialist_runs WHERE owner_id = ?"
            " AND substr(request_key, 1, ?) = ? AND state = 'completed'"
            " AND output_json IS NOT NULL ORDER BY rowid DESC LIMIT 1",
            (ctx.owner_id, len(prefix), prefix),
        ).fetchone()
    return None if row is None else (str(row["request_key"]), str(row["output_json"]))


def _attempts_used(store: Store, ctx: TrustedContext, obligation: Obligation) -> int:
    """Attempts of this revision that ended stale: the only way an attempt is consumed."""
    prefix = f"{_RETRY_STAGE}:{obligation.obligation_id}:{obligation.revision}:"
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE owner_id = ? AND prompt_version = ?"
            " AND substr(failure_stage, 1, ?) = ?",
            (ctx.owner_id, PREPARE_PROMPT_VERSION, len(prefix), prefix),
        ).fetchone()
    return int(row[0])


def _claim_status(store: Store, ctx: TrustedContext, key: str) -> tuple[str, bool] | None:
    """`(state, had_a_preparation)` of this attempt's specialist claim, or None without one.

    A claim that is not a completed answer is never run again. An `invalidated` claim that had
    reached its preparation buffer is a finished answer that went stale (the context moved before
    its notice went out); one without a buffer is a crash-time claim that start-up recovery
    retired, which stays terminal (the triage recovery rule)."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT r.state, EXISTS (SELECT 1 FROM preparations p WHERE p.owner_id = r.owner_id"
            " AND p.request_key = 'specialist:' || r.request_key) AS buffered"
            " FROM specialist_runs r WHERE r.owner_id = ? AND r.request_key = ?",
            (ctx.owner_id, key),
        ).fetchone()
    return None if row is None else (str(row["state"]), bool(row["buffered"]))


def _failure_of(exc: BaseException) -> tuple[RunStatus, Failure]:
    return failure_of(exc, "the preparation", "the preparation run failed")


def _record_run(
    store: Store,
    ctx: TrustedContext,
    model: Model,
    obligation: Obligation,
    episode_key: str,
    calls_before: int,
    started_at: datetime,
    clock: Clock,
    failure: tuple[RunStatus, Failure] | None,
    *,
    retry_attempt: int | None = None,
    research_attempt: int | None = None,
) -> None:
    """One `RunOutcome` per attempt, kept apart from obligation state and action receipts. A
    `retry_attempt` marks a stale attempt that the next tick may try again; a
    `research_attempt` marks a flight read that did not last and is counted against the bound."""
    ended_at = max(started_at, clock.now())
    budget = EpisodeRepository(store.db).get_or_create_keyed(ctx, episode_key, ended_at)
    status, detail = (RunStatus.COMPLETED, None) if failure is None else failure
    stage = f"prepare:{obligation.obligation_id}:{obligation.revision}"
    if retry_attempt is not None:
        stage = f"{_RETRY_STAGE}:{obligation.obligation_id}:{obligation.revision}:{retry_attempt}"
    if research_attempt is not None:
        stage = (
            f"{_RESEARCH_STAGE}:{obligation.obligation_id}:{obligation.revision}:{research_attempt}"
        )
    RunRepository(store.db).record(
        ctx,
        RunOutcome(
            run_id=RunId(new_id("run")),
            episode_id=budget.episode_id,
            owner_id=ctx.owner_id,
            status=status,
            model_id=model.model_name,
            prompt_version=PREPARE_PROMPT_VERSION,
            model_calls=max(0, budget.calls_used - calls_before),
            started_at=started_at,
            ended_at=ended_at,
            failure=detail,
            failure_stage=None if detail is None else stage,
        ),
        budget,
        None,
        None,
        worker_id=PREPARE_WORKER,
    )


def _notify(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    obligation: Obligation,
    *,
    text: Styled,
    intent_key: str,
    template: str,
) -> bool:
    """Propose one `notify_owner` to the control chat and dispatch it. True when it was
    delivered or is already a settled record; False when it is deferred or refused. Blocking:
    the dispatch is a network call."""
    now = clock.now()
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=text.text,
        template=template,
        obligation_id=obligation.obligation_id,
        obligation_revision=obligation.revision,
        format=text.format(),
    )
    try:
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            result = Outbox(store).dispatch(ctx, action_id, adapter, now)
            return result.outcome is DispatchOutcome.CONFIRMED
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            result = Outbox(store).retry_known_not_sent(ctx, action_id, adapter, now)
            return result.outcome is DispatchOutcome.CONFIRMED
    except (PaError, ValidationError, ValueError):
        return False
    return True


def _propose_effect(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    obligation: Obligation,
    planned: PlannedEffect,
) -> tuple[bool, bool]:
    """Returns `(asked, refused)`: whether the owner was asked to approve, and whether the
    effect was refused before it became a proposal."""
    payload = planned.payload
    try:
        authorised = (
            payload.owner_id == ctx.owner_id
            and payload.obligation_id == obligation.obligation_id
            and payload.obligation_revision == obligation.revision
            # Only an owner-approval capability can come from a planner. The fixed owner
            # notice is sent by this module alone, never by a planned effect.
            and payload.capability is not CapabilityId.NOTIFY_OWNER
            and spec_for(payload.capability).approval is ApprovalRule.OWNER_APPROVAL
        )
        if not authorised:
            return False, True
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=planned.intent_key,
            now=clock.now(),
            target_connection_id=planned.target_connection_id,
        )
    except (PaError, ValidationError, ValueError):
        return False, True
    if proposed.state is not ActionState.AWAITING_APPROVAL or proposed.nonce is None:
        # Linked to an earlier proposal (the nonce is shown once) or already settled. One still
        # waiting may have lost its notice (a crash between the proposal and the send): its
        # Confirm and Cancel buttons can be shown again, once, as the typed line cannot.
        if proposed.state is ActionState.AWAITING_APPROVAL:
            _show_buttons(ctx, store, adapter, clock, proposed)
        return False, False
    request = render_approval_request(
        action_id=proposed.proposal.action_id,
        payload_hash=proposed.proposal.payload_hash,
        nonce=proposed.nonce,
        preview=proposed.proposal.preview,
        expires_at=proposed.proposal.expires_at,
    )
    sent = _notify(
        ctx,
        store,
        adapter,
        clock,
        obligation,
        text=_capped(request),
        intent_key=f"approval-request:{proposed.proposal.action_id}",
        template=APPROVAL_TEMPLATE,
    )
    # The same proposal as one notice with a Confirm and a Cancel button (AD-30 12.2). The typed
    # line above keeps working; whichever answer comes second changes nothing. Best effort.
    _show_buttons(ctx, store, adapter, clock, proposed)
    return sent, False


def _show_buttons(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    proposed: ProposedAction,
) -> None:
    """Put the one-tap notice of a waiting proposal in front of the owner. Asking twice for one
    action shows one notice (`TelegramConfirmations` is idempotent per action); a refusal is
    typed and leaves the typed line as the way to answer."""
    try:
        TelegramConfirmations(ctx, store, adapter, clock).present(confirmation_request(proposed))
    except PaError:
        return


@dataclass(frozen=True, slots=True)
class _Prepared:
    """A stored preparation waiting for its proposals and its one notice."""

    obligation: Obligation
    publication: SpecialistPublication
    replay: bool
    # The preparation's request key; its episode is the planner's too.
    key: str


async def prepare_next(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    state: PrepareState,
    *,
    blocking: Blocking,
    model_lock: anyio.Lock,
    research: FlightResearch | None = None,
    before_model: Callable[[], Awaitable[None]] | None = None,
) -> PrepareReport:
    """Prepare the next candidate obligation revision, at most one model-bound run per call.

    Only the model run holds `model_lock` (one GPU job at a time). The proposals and the notice
    run afterwards in a worker thread, because delivering them is a network call. A recovery
    fence holds everything back, like the notices and reminders.

    With `research`, the first flight task that has none yet is read first (the ladder: cache,
    replay), outside the lock and with no model call, and its result is stored for the model
    phase to pin. A flight task is never prepared before its read is stored."""
    if store.recovery.is_recovering():
        return PrepareReport()
    gave_up = 0
    if research is not None:
        gave_up = await _research_phase(ctx, store, deps, research, clock, state, blocking)
    if before_model is not None:
        await before_model()  # a question asked during a long read goes before the specialist
    async with model_lock:
        outcome = await _model_phase(
            ctx,
            store,
            deps,
            clock,
            state,
            research,
            blocking,
            owner_connections=(ConnectionId(adapter.connection_id),),
        )
        if not isinstance(outcome, PrepareReport):
            # The planner shares the preparation's episode and the model lock, and runs once for
            # this revision, fresh or replayed (AD-37). It records its own run and never raises,
            # so the proposals and the notice that follow are unaffected by how it ended.
            prepared = outcome[0]
            await run_planner(
                store,
                clock,
                deps.model,
                ctx,
                prepared.obligation,
                prepared.publication,
                prepared.key,
            )
    if isinstance(outcome, PrepareReport):
        return replace(outcome, failed=outcome.failed + gave_up)
    prepared, skipped = outcome
    finished = await blocking(lambda: _finish(ctx, store, deps, adapter, clock, prepared, research))
    return PrepareReport(
        prepared=finished.prepared,
        replayed=finished.replayed,
        failed=gave_up,
        skipped=skipped,
        approvals_asked=finished.approvals_asked,
        notices_failed=finished.notices_failed,
        effects_refused=finished.effects_refused,
    )


def _stored_failure(exc: BaseException) -> tuple[RunStatus, Failure]:
    if isinstance(exc, PaError):
        return _failure_of(exc)
    return RunStatus.FAILED, Failure(
        category=ErrorCategory.INVALID_INPUT, message="the stored preparation is unreadable"
    )


def _research_attempts(store: Store, ctx: TrustedContext, obligation: Obligation) -> int:
    """Flight reads of this revision that did not last or could not be kept: the bound's count.
    Durable (typed runs), so a restart cannot read again without limit."""
    prefix = f"{_RESEARCH_STAGE}:{obligation.obligation_id}:{obligation.revision}:"
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE owner_id = ? AND prompt_version = ?"
            " AND substr(failure_stage, 1, ?) = ?",
            (ctx.owner_id, PREPARE_PROMPT_VERSION, len(prefix), prefix),
        ).fetchone()
    return int(row[0])


def _give_up(
    store: Store, ctx: TrustedContext, deps: PrepareDeps, clock: Clock, obligation: Obligation
) -> None:
    """Record that this revision cannot be prepared, once: a typed terminal failure like any other
    (the candidate query leaves it out for good, the supervisor's health line counts it), with a
    fixed message and no task text. Blocking."""
    key = request_key(obligation, _attempts_used(store, ctx, obligation) + 1)
    _record_run(
        store,
        ctx,
        deps.model,
        obligation,
        key,
        0,
        clock.now(),
        clock,
        (
            RunStatus.FAILED,
            Failure(
                category=ErrorCategory.INVALID_INPUT,
                message="the owner's task cannot be prepared",
            ),
        ),
    )


def _ensure_trigger(
    store: Store, ctx: TrustedContext, deps: PrepareDeps, clock: Clock, obligation: Obligation
) -> bool:
    """Give a flight task the chain a preparation reads. False after recording that the task has
    no usable trigger (a task made before the evidence reference matched its event, or one whose
    message was erased): it is marked once and not retried every few minutes. Blocking."""
    if not is_owner_authored(obligation):
        return True  # a task made from a source has its window and triage job already
    try:
        ObligationService(store).ensure_owner_trigger(ctx, obligation.obligation_id, clock.now())
    except PaError:
        _give_up(store, ctx, deps, clock, obligation)
        return False
    return True


def _pick_research(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    research: FlightResearch,
    clock: Clock,
    state: PrepareState,
) -> tuple[tuple[Obligation, FlightSearch, int] | None, int]:
    """`(pick, given_up)`: the first flight task, oldest first, whose current revision has a
    complete search to read, no stored read, and no preparation or claim yet, with the reads it
    has used; and how many tasks were found to have no usable trigger and marked. Blocking."""
    obligations = ObligationRepository(store.db)
    given_up = 0
    for obligation_id, revision in _candidates(ctx, store):
        retry_at = state.unservable.get((obligation_id, revision))
        if retry_at is not None and clock.now() < retry_at:
            continue
        obligation = obligations.get_obligation(ctx, obligation_id)
        if (
            obligation is None
            or obligation.revision != revision
            or not research.applies(ctx, obligation)
        ):
            continue
        if _stored_publication(store, ctx, obligation) is not None:
            continue
        key = request_key(obligation, _attempts_used(store, ctx, obligation) + 1)
        if _claim_status(store, ctx, key) is not None:
            continue
        search = research.plan(ctx, obligation, clock.now())
        if search is None or load_research(store, ctx, obligation) is not None:
            continue
        if not _ensure_trigger(store, ctx, deps, clock, obligation):
            given_up += 1
            continue
        return (obligation, search, _research_attempts(store, ctx, obligation)), given_up
    return None, given_up


async def _research_phase(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    research: FlightResearch,
    clock: Clock,
    state: PrepareState,
    blocking: Blocking,
) -> int:
    """Read flights for at most one task per pass and store the result; returns how many tasks
    were given up. The read runs on the event loop only for the browser; every store call goes
    through `blocking`, and the research holds no embedder (its workflow memory is keyword-only),
    so it needs no GPU and no model lock.

    Checked before the browser opens: the task's connection is active and none of its staged
    events was erased, so a read that could not be kept is never made. A read whose stop may not
    last (a browser or store fault, no workflow approved yet) is not stored; the task is looked at
    again after `UNSERVABLE_RETRY`, at most `MAX_RESEARCH_ATTEMPTS` reads in all, and the last one
    is stored whatever it was, so the owner hears of it (a blocked notice)."""
    picked, given_up = await blocking(
        lambda: _pick_research(ctx, store, deps, research, clock, state)
    )
    if picked is None:
        return given_up
    obligation, search, used = picked
    key = (obligation.obligation_id, obligation.revision)
    if not await blocking(lambda: research.can_stage(ctx, obligation)):
        state.unservable[key] = clock.now() + UNSERVABLE_RETRY
        return given_up
    done = await research.read(ctx, search_phrase(search), search, obligation)
    last = used + 1 >= MAX_RESEARCH_ATTEMPTS

    def counted() -> None:
        _record_run(
            store, ctx, deps.model, obligation,
            f"research-{obligation.obligation_id}-r{obligation.revision}-a{used + 1}",
            0, clock.now(), clock,
            (
                RunStatus.FAILED,
                Failure(
                    category=ErrorCategory.SOURCE_UNAVAILABLE,
                    message="the flight read did not last",
                ),
            ),
            research_attempt=used + 1,
        )  # fmt: skip

    if done.transient and not last:
        await blocking(counted)
        state.unservable[key] = clock.now() + UNSERVABLE_RETRY
        return given_up
    try:
        await blocking(
            lambda: stage_research(store, ctx, obligation, search, done.result, clock.now())
        )
    except PaError:
        # The connection changed under the read, or an event was erased: the read is spent.
        await blocking(counted)
        if last:
            await blocking(lambda: _give_up(store, ctx, deps, clock, obligation))
            return given_up + 1
        state.unservable[key] = clock.now() + UNSERVABLE_RETRY
    return given_up


async def _model_phase(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    clock: Clock,
    state: PrepareState,
    research: FlightResearch | None = None,
    blocking: Blocking = run_in_worker,
    *,
    owner_connections: tuple[ConnectionId, ...] = (),
) -> PrepareReport | tuple[_Prepared, int]:
    obligations = ObligationRepository(store.db)
    builder = HandoffBuilder(
        store, clock, condition=deps.condition, profile_source=deps.profile_source
    )
    skipped = 0
    for obligation_id, revision in _candidates(ctx, store):
        retry_at = state.unservable.get((obligation_id, revision))
        if retry_at is not None and clock.now() < retry_at:
            continue
        obligation = obligations.get_obligation(ctx, obligation_id)
        if obligation is None or obligation.revision != revision:
            continue
        stored = _stored_publication(store, ctx, obligation)
        if stored is not None:
            # Finish from the stored answer: a rebuilt handoff would carry a new clock and
            # never match the one the answer was made for.
            key, encoded = stored
            try:
                publication = SpecialistPublication.model_validate_json(encoded)
                request = publication.preparation.request
                if (
                    publication.preparation.owner_id != ctx.owner_id
                    or request.obligation_id != obligation.obligation_id
                    or request.expected_obligation_revision != obligation.revision
                ):
                    raise PaError(ErrorCategory.INVALID_INPUT, "stored preparation mismatch")
            except (ValidationError, PaError) as exc:
                _record_run(
                    store, ctx, deps.model, obligation, key, 0, clock.now(), clock,
                    _stored_failure(exc),
                )  # fmt: skip
                return PrepareReport(failed=1, skipped=skipped)
            return _Prepared(obligation, publication, True, key), skipped

        attempt = _attempts_used(store, ctx, obligation) + 1
        key = request_key(obligation, attempt)
        started_at = clock.now()
        claim = _claim_status(store, ctx, key)
        if claim is not None:
            if claim == ("invalidated", True):
                # A stored answer whose context moved before the notice: this attempt is stale
                # like any other, so the next attempt prepares afresh, under the same cap.
                retry = attempt if attempt < MAX_PREPARE_ATTEMPTS else None
                _record_run(
                    store, ctx, deps.model, obligation, key, 0, started_at, clock,
                    (
                        RunStatus.FAILED,
                        Failure(
                            category=ErrorCategory.STALE_REVISION,
                            message="the stored preparation went stale before its notice",
                        ),
                    ),
                    retry_attempt=retry,
                )  # fmt: skip
                return PrepareReport(
                    failed=0 if retry else 1, retried=1 if retry else 0, skipped=skipped
                )
            # The process died in this attempt's model call, or it was refused: never again.
            _record_run(
                store, ctx, deps.model, obligation, key, 0, started_at, clock,
                (
                    RunStatus.BUDGET_EXHAUSTED,
                    Failure(
                        category=ErrorCategory.BUDGET_EXHAUSTED,
                        message="the earlier preparation request has no reusable answer",
                    ),
                ),
            )  # fmt: skip
            return PrepareReport(failed=1, skipped=skipped)
        staged = None
        flight = research is not None and await blocking(partial(research.applies, ctx, obligation))
        if research is not None and flight:
            # An owner's own message is its trigger: give such a task the chain a preparation
            # reads (idempotent; no model, no network), then wait for its read to be stored.
            if not await blocking(partial(_ensure_trigger, store, ctx, deps, clock, obligation)):
                return PrepareReport(failed=1, skipped=skipped)
            staged = await blocking(partial(load_research, store, ctx, obligation))
            if (
                staged is None
                and await blocking(partial(research.plan, ctx, obligation, clock.now())) is not None
            ):
                continue  # its read comes first, in the research phase of this or the next pass
        handoff = await blocking(partial(builder.build, ctx, obligation, attempt, research=flight))
        if handoff is not None and flight:
            handoff = with_research(handoff, staged)
        if handoff is None:
            state.unservable[(obligation_id, revision)] = clock.now() + UNSERVABLE_RETRY
            skipped += 1
            continue
        state.unservable.pop((obligation_id, revision), None)
        calls_before = (
            EpisodeRepository(store.db).get_or_create_keyed(ctx, key, started_at).calls_used
        )
        from pa.ops.onboarding import find_owner_entity  # local: onboarding imports this module

        try:
            publication = await NextStepService(
                store,
                clock,
                deps.model,
                retrieval_profile=deps.retrieval_profile,
                chunks=deps.chunks,
                owner_entity=find_owner_entity(store, ctx) or EntityId("no_owner_entity_yet"),
                read_hosts=() if research is None else research.hosts,
                # The owner's stated preferences live on the control chat, not the trigger's.
                owner_connections=owner_connections,
                profile_source=deps.profile_source,
            ).prepare(ctx, handoff, episode_key=key)
        except (PaError, AgentRunError, TimeoutError) as exc:
            stale = isinstance(exc, PaError) and exc.category is ErrorCategory.STALE_REVISION
            # A refused connection on the attempt's first call proves the prompt never left this
            # machine: the rule triage, the digest and the briefing use to give work back. After
            # an earlier call of the attempt was answered it is a failure like any other, since
            # trying again would ask the model the same thing twice.
            asked = EpisodeRepository(store.db).get_or_create_keyed(ctx, key, started_at)
            unreached = never_reached_model(exc) and asked.calls_used - calls_before <= 1
            # Terminal for this revision unless attempts remain and either the context merely
            # moved under the run or the model was never reached: then a later tick builds a
            # fresh handoff for attempt n+1.
            retry = attempt if (stale or unreached) and attempt < MAX_PREPARE_ATTEMPTS else None
            _record_run(
                store, ctx, deps.model, obligation, key, calls_before, started_at, clock,
                _failure_of(exc), retry_attempt=retry,
            )  # fmt: skip
            if unreached:
                # Not at once: the model server needs a moment, and the next candidates would
                # only meet the same closed door (the supervisor waits before it looks again).
                state.unservable[(obligation_id, revision)] = clock.now() + UNSERVABLE_RETRY
            return PrepareReport(
                failed=0 if retry else 1,
                retried=1 if retry else 0,
                unreachable=1 if unreached else 0,
            )
        _record_run(store, ctx, deps.model, obligation, key, calls_before, started_at, clock, None)
        return _Prepared(obligation, publication, False, key), skipped
    return PrepareReport(skipped=skipped)


def _finish(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    prepared: _Prepared,
    research: FlightResearch | None = None,
) -> PrepareReport:
    """Propose the planners' effects and send the one `prepared` notice. Blocking. A planner
    that raises is a refused effect, never a lost notice."""
    obligation, publication = prepared.obligation, prepared.publication
    asked = refused = 0
    for planner in deps.planners:
        try:
            planned = tuple(planner(ctx, obligation, publication))
        except (PaError, ValidationError, ValueError):
            refused += 1
            continue
        for effect in planned:
            was_asked, was_refused = _propose_effect(ctx, store, adapter, clock, obligation, effect)
            asked += was_asked
            refused += was_refused

    delivered = _notify(
        ctx,
        store,
        adapter,
        clock,
        obligation,
        text=_notice_text(ctx, store, research, obligation, publication, asked),
        intent_key=f"prepared:{obligation.obligation_id}:{obligation.revision}",
        template=PREPARED_TEMPLATE,
    )
    return PrepareReport(
        prepared=0 if prepared.replay else 1,
        replayed=1 if prepared.replay else 0,
        approvals_asked=asked,
        notices_failed=0 if delivered else 1,
        effects_refused=refused,
    )


def _capped(styled: Styled) -> Styled:
    """`styled` within the 2,000 characters of a payload text; spans cut by the cut are dropped."""
    if len(styled.text) <= MAX_NOTICE_CHARS:
        return styled
    spans = tuple(span for span in styled.spans if span.end <= MAX_NOTICE_CHARS)
    return Styled(styled.text[:MAX_NOTICE_CHARS], spans)


def _notice_text(
    ctx: TrustedContext,
    store: Store,
    research: FlightResearch | None,
    obligation: Obligation,
    publication: SpecialistPublication,
    asked: int,
) -> Styled:
    """The channel's content-minimal notice, with what the flight research did (or why it did not
    run) and the typed flight options before its closing pointer to `/why`. Built from typed
    fields and fixed words only."""
    notes = _research_notes(ctx, store, research, obligation, publication)
    return _capped(
        render_prepared_notice(
            obligation,
            publication,
            approvals_asked=asked,
            notes=notes,
            date_known=not obligation.due.uncertain,
            flights=flight_lines(publication),
        )
    )


def _site_label(host: str | None) -> str:
    """A registered host as the owner reads it. The synthetic sites of the repository live under
    `.fixture.invalid`; the owner is told it is a demo site, not a place to book."""
    if host is None:
        return "the travel site"
    return f"{host} (demo site)" if host.endswith(".fixture.invalid") else host


def _research_notes(
    ctx: TrustedContext,
    store: Store,
    research: FlightResearch | None,
    obligation: Obligation,
    publication: SpecialistPublication,
) -> tuple[str, ...]:
    """What the owner needs to act on a travel preparation, in words code wrote: why no search
    was made, why a read gave nothing, or where the options were read and that booking is theirs.
    The site is named by the registered host the application staged, never by a page or a model.
    Dated by the preparation's own time, so a replayed notice reads the same."""
    if research is None or not research.applies(ctx, obligation):
        return ()
    staged = load_research(store, ctx, obligation)
    if staged is None:
        problem = research.problem(ctx, obligation, publication.preparation.created_at)
        return () if problem is None else (f"No flight search was made: {problem.value}.",)
    browser = staged.browser
    host = urlsplit(browser.page_url or "").hostname
    site = _site_label(host) if host in research.hosts else "the travel site"
    if browser.stop is not BrowserStop.COMPLETED:
        why = browser.explanation if browser.explanation in KNOWN_EXPLANATIONS else None
        return (f"No flight options from {site}: {why or 'the read did not finish.'}",)
    notes = [f"{label('book_at')} {site}. {label('nothing_booked')}"]
    if browser.offers and not publication.result.offers:
        notes.append(
            f"{len(browser.offers)} {label('option' if len(browser.offers) == 1 else 'options')}"
            " were read but none fits your calendar or limits."
        )
    return tuple(notes)


# --- dispatch after approval ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DispatchReport:
    """Counts only."""

    confirmed: int = 0
    unresolved: int = 0  # known_not_sent or unknown: never retried from here
    refused: int = 0
    closed: int = 0
    # Actions whose approval ran out before this pass reached them: the owner is told once.
    expired: tuple[str, ...] = ()


def dispatch_approved(
    ctx: TrustedContext,
    store: Store,
    adapters: Mapping[CapabilityId, EffectAdapter],
    clock: Clock,
    settled: set[str],
) -> DispatchReport:
    """Send what the owner has approved, once, then close a meeting on its read-back receipt.

    Only owner-approval capabilities with a configured adapter are looked at; the fixed owner
    notices have their own passes. Every action is settled at its first look: sent, or recorded
    as refused with a typed reason, and never retried silently on a later pass. An approval is
    skipped when its obligation has since been cancelled, closed or revised. Blocking: call it
    from a worker thread."""
    if store.recovery.is_recovering():
        return DispatchReport()
    stranded_closed = _close_stranded(ctx, store, clock, settled)
    if not adapters:
        return DispatchReport(closed=stranded_closed)
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT action_id, capability, obligation_id, obligation_revision FROM actions"
            " WHERE owner_id = ? AND state = ? ORDER BY rowid",
            (ctx.owner_id, ActionState.READY.value),
        ).fetchall()
    counts = {"confirmed": 0, "unresolved": 0, "refused": 0, "closed": stranded_closed}
    expired: list[str] = []
    outbox = Outbox(store)
    service = ObligationService(store)
    for row in rows:
        action_key = str(row["action_id"])
        try:
            capability = CapabilityId(row["capability"])
            needs_owner = spec_for(capability).approval is ApprovalRule.OWNER_APPROVAL
        except (ValueError, PaError):
            continue
        adapter = adapters.get(capability)
        if not needs_owner or adapter is None or action_key in settled:
            continue
        try:
            result = outbox.dispatch(ctx, ActionId(action_key), adapter, clock.now())
        except PaError as exc:
            if exc.category is ErrorCategory.KNOWN_NOT_SENT:
                continue  # held by recovery: nothing was written, look again later
            settled.add(action_key)
            counts["refused"] += 1
            if exc.category is ErrorCategory.APPROVAL_EXPIRED:
                expired.append(action_key)
            continue
        settled.add(action_key)
        if result.outcome is not DispatchOutcome.CONFIRMED:
            counts["unresolved"] += 1
            continue
        counts["confirmed"] += 1
        if row["obligation_id"] and _close_on_receipt(
            ctx, store, service, str(row["obligation_id"]), ActionId(action_key), clock.now()
        ):
            counts["closed"] += 1
    return DispatchReport(**counts, expired=tuple(expired))


_STRANDED_CLOSE_LIMIT = 50


def _close_stranded(ctx: TrustedContext, store: Store, clock: Clock, settled: set[str]) -> int:
    """Close the tasks a confirmed action left open: the process stopped between the Outbox's
    commit of `confirmed` and the close, or the close hit a busy database. Nothing else retries
    it, so the task would stay active and keep reminding. Rows are read outside any write
    transaction; a row that finished its check (closed or refused for a typed reason) is not
    asked again in this process."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT a.action_id FROM actions a JOIN obligations o"
            " ON o.owner_id = a.owner_id AND o.obligation_id = a.obligation_id"
            " WHERE a.owner_id = ? AND a.state = ? AND o.state IN (?, ?, ?, ?)"
            " AND o.revision = a.obligation_revision AND EXISTS (SELECT 1 FROM action_receipts r"
            " WHERE r.owner_id = a.owner_id AND r.action_id = a.action_id AND r.phase = ?)"
            " ORDER BY a.rowid LIMIT ?",
            (
                ctx.owner_id,
                ActionState.CONFIRMED.value,
                ObligationState.ACTIVE.value,
                ObligationState.WAITING_USER.value,
                ObligationState.WAITING_EXTERNAL.value,
                ObligationState.BLOCKED.value,
                ReceiptPhase.DOMAIN_COMPLETED.value,
                _STRANDED_CLOSE_LIMIT,
            ),
        ).fetchall()
    closed = 0
    for row in rows:
        key = f"close:{row['action_id']}"
        if key in settled:
            continue
        try:
            done = close_obligation_on_tap(ctx, store, ActionId(str(row["action_id"])), clock.now())
        except PaError:
            continue  # busy or transient: the next pass looks again
        settled.add(key)
        closed += done
    return closed


def close_obligation_on_tap(
    ctx: TrustedContext, store: Store, action_id: ActionId, now: datetime
) -> bool:
    """The obligation a proposal belongs to closes on the verified receipt of its dispatch, also
    when the owner's tap on the Confirm button dispatched it and not `dispatch_approved` (D4.17d).
    The same checks apply: the obligation is open and still at the revision the owner approved.
    True when it closed. Blocking."""
    stored = ActionService(store).get(ctx, action_id)
    if stored is None or stored.obligation_id is None or stored.state is not ActionState.CONFIRMED:
        return False
    service = ObligationService(store)
    current = service.get_obligation(ctx, stored.obligation_id)
    if (
        current is None
        or not is_open(current.state)
        or current.revision != stored.obligation_revision
    ):
        return False
    return _close_on_receipt(ctx, store, service, stored.obligation_id, action_id, now)


def _close_on_receipt(
    ctx: TrustedContext,
    store: Store,
    service: ObligationService,
    obligation_id: str,
    action_id: ActionId,
    now: datetime,
) -> bool:
    """The obligation's transition, only on the verified domain receipt. A kind whose closure
    needs a receipt that does not exist yet stays open (`verifier_failed`), honestly."""
    with store.db.reader() as conn:
        receipt = conn.execute(
            "SELECT receipt_id FROM action_receipts WHERE owner_id = ? AND action_id = ?"
            " AND phase = ?",
            (ctx.owner_id, action_id, ReceiptPhase.DOMAIN_COMPLETED.value),
        ).fetchone()
    current = service.get_obligation(ctx, obligation_id)
    if receipt is None or current is None or current.state is ObligationState.PROPOSED:
        return False
    try:
        service.close_on_receipt(
            ctx,
            obligation_id,
            expected_revision=current.revision,
            receipt_id=receipt["receipt_id"],
            now=now,
        )
    except PaError as exc:
        if exc.category not in {ErrorCategory.VERIFIER_FAILED, ErrorCategory.STALE_REVISION}:
            raise
        return False
    return True
