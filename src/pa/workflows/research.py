"""Flight research for a preparation: the ladder, as code, before the model phase (D5.6f).

A preparation reads flights in four steps, none of which asks a model anything:

1. `FlightResearch.plan` builds the typed `FlightSearch` from things code owns: the destination
   and origin slots of the obligation (`pa.memory.travel_slots`: an airport code that code looked
   up from a quote it verified, or that the owner typed), the day from the task's resolved `due`,
   the departure airport from the owner's stated preference or configuration, and the owner's
   price and stops limits. A travel obligation triggers research when a complete search can be
   built; the title decides nothing. What cannot be completed gives no search, and
   `FlightResearch.problem` says why in a fixed, code-set word for the notice.
2. `FlightResearch.read` runs `WorkflowLadder.serve` for the first registered site that has an
   approved workflow (cache, replay, ...), with discovery off, so it spends no model call and
   never explores a site on its own. Its typed offers become a `BrowserReadResult`: the existing
   record the specialist handoff pins. A request no workflow can serve, and a read that found no
   offer, become a *stopped* read with a code-set explanation, never an empty success.
3. `stage_research` stores the search and the read as two source events on the task's own
   connection, each with a cancelled triage job written first, so the intake never routes them to
   triage and no model reads page text as a message. The specialist re-reads both from storage
   (`NextStepService._inputs` compares the body with the pinned record), so a replay after a crash
   builds the same handoff and no browser runs twice.
4. `with_research` pins them to the handoff in the research domain. Code ranks the offers against
   the owner's calendar and preferences (`evaluate_offers`); the model writes only prose.

Standing consent. Reading a travel site is the owner's choice: personal mode builds no research
at all unless `PA_RESEARCH_ENABLED` is on (or `john onboard travel` turned it on), and what is
read is typed search fields only, from the sites the application registered.

Nothing here proposes an effect, books or pays. Offers are observed, untrusted data: at most five
are staged (the context budget), the notice shows at most three, and it shows only typed fields
with the provider name reduced to letters, digits and spaces.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from playwright.async_api import Error as PlaywrightError
from pydantic import ValidationError

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.browser.flights import rank_offers
from pa.channel.owner_text import Mark, Styled, StyledBuilder, label
from pa.core.canonical import canonical_json, content_hash, stable_key
from pa.core.clock import Clock, to_owner_local
from pa.core.ids import ConnectionId, EventId, JobId
from pa.core.models import (
    AnchorProvenance,
    BrowserReadResult,
    BrowserStop,
    ConnectionState,
    EventKind,
    FlightOption,
    FlightSearch,
    Job,
    JobKind,
    JobState,
    Obligation,
    ObligationKind,
    RetentionState,
    RevisionAuthority,
    SourceEvent,
    SpecialistDomain,
    SpecialistHandoff,
    SpecialistPublication,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.staged_research import research_event_ids
from pa.db.store import Store
from pa.memory.evidence import OBSERVED_PROVIDER_PREFIX
from pa.memory.places import supported_departure
from pa.memory.travel_preferences import read_preferences
from pa.memory.travel_slots import TravelSlots, read_slots
from pa.obligations.service import is_owner_authored
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.ladder import LadderRequest, NoRegisteredSources, WorkflowLadder
from pa.workflows.memory import ObservationCache, WorkflowMemory
from pa.workflows.model import LadderOutcomeKind, WorkflowStop
from pa.workflows.offload import Blocking, run_in_worker
from pa.workflows.store import WorkflowStore
from pa.workflows.trace import DiscoveryTarget

__all__ = [
    "FAMILY",
    "KNOWN_EXPLANATIONS",
    "FlightResearch",
    "NoSearch",
    "ResearchRead",
    "ResearchServices",
    "ResearchSetup",
    "ResearchSite",
    "StagedResearch",
    "flight_lines",
    "load_research",
    "option_lines",
    "outbound_day",
    "search_phrase",
    "stage_research",
    "staging_possible",
    "with_research",
]

FAMILY = "flight_search"
MAX_STAGED_OFFERS = 5  # what the specialist's prompt can carry beside the rest of its context
MAX_SHOWN_OFFERS = 3  # what the one notice lists
_MIN_YEAR, _MAX_YEAR = 1970, 2200  # range-check an untrusted date before any arithmetic on it
_RESEARCH_PROVIDER = OBSERVED_PROVIDER_PREFIX
# Why a read ended without options: fixed text, never page text (it reaches `/why`).
NO_WORKFLOW = "No approved flight workflow could read options; none was searched."
COULD_NOT_READ = "The approved workflow could not read the site."
NOT_VALID = "The observed options could not be validated."
NONE_FOUND = "The site showed no matching options for this route and day."
NEEDS_APPROVAL = "A new flight workflow needs your approval before options can be read."
STOPPED_EARLY = "The workflow stopped before a step that needs your approval."
READ_NOTE = "Typed options read by an approved workflow; availability remains uncertain."
# The explanations a stopped read can carry. The notice prints an explanation only when it is one
# of these (a fixed text of this module), whatever a stored record says.
KNOWN_EXPLANATIONS = frozenset(
    {NO_WORKFLOW, COULD_NOT_READ, NOT_VALID, NEEDS_APPROVAL, STOPPED_EARLY, NONE_FOUND}
)

_SAFE_PROVIDER = re.compile(r"[^A-Za-z0-9 ]+")


class NoSearch(StrEnum):
    """Why a travel obligation has no complete search: fixed words, never task or page text."""

    NO_SITE = "no travel site is set up"
    NO_DESTINATION = "the destination is not known"
    DATE_UNCLEAR = "the travel day is not a single certain date"
    NO_DEPARTURE = "no departure airport is set"
    DEPARTURE_UNSUPPORTED = "the departure airport is not supported yet"
    SAME_AIRPORT = "the departure and destination are the same airport"
    SWITCHED_OFF = "flight search is switched off"


def search_phrase(search: FlightSearch) -> str:
    """The words the ladder uses to nominate a workflow, made from the typed search: the title of
    a task decides nothing."""
    return f"flights {search.departure_airport} {search.arrival_airport}"


def outbound_day(due: TimeWindow, today: date) -> date | None:
    """The single local day a task's due names, or None for a range, an unresolved or uncertain
    due, or a day already past.

    The resolver's day windows end one day after they start (`start_day` Friday, `end_day`
    Saturday is "Friday"), and an instant window ends after its start; both read as one day when
    the last instant falls on the first day. Everything is range-checked before any arithmetic."""
    if due.uncertain:
        return None
    day: date | None = None
    try:
        if due.start_day is not None and due.start is None and due.end is None:
            if not _MIN_YEAR <= due.start_day.year <= _MAX_YEAR:
                return None
            last = due.end_day
            if last is None or last in (due.start_day, due.start_day + timedelta(days=1)):
                day = due.start_day
        elif due.start is not None and due.start_day is None and due.end_day is None:
            if not _MIN_YEAR <= due.start.year <= _MAX_YEAR:
                return None
            start = to_owner_local(due.start)
            if due.end is not None:
                if not _MIN_YEAR <= due.end.year <= _MAX_YEAR:
                    return None
                last_instant = max(start, to_owner_local(due.end) - timedelta(microseconds=1))
                if last_instant.date() != start.date():
                    return None
            day = start.date()
    except (OverflowError, ValueError):
        return None
    if day is None or not _MIN_YEAR <= day.year <= _MAX_YEAR or day < today:
        return None
    return day


# --- the staged events -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StagedResearch:
    search: FlightSearch
    browser: BrowserReadResult
    search_event_id: EventId
    browser_event_id: EventId


def _ids(ctx: TrustedContext, obligation: Obligation) -> tuple[str, EventId, EventId]:
    return research_event_ids(ctx.owner_id, obligation.obligation_id, obligation.revision)


def _event(
    ctx: TrustedContext,
    connection: ConnectionId,
    generation: int,
    principal: str,
    resource: str,
    event_id: EventId,
    provider_id: str,
    body: str,
    now: datetime,
) -> SourceEvent:
    return SourceEvent(
        event_id=event_id,
        owner_id=ctx.owner_id,
        connection_id=connection,
        connection_generation=generation,
        provider_id=provider_id,
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal=principal,
        resource_id=resource,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=now,
            zone="Europe/Brussels",
        ),
        observed_at=now,
        content_hash=content_hash(body),
    )


def stage_research(
    store: Store,
    ctx: TrustedContext,
    obligation: Obligation,
    search: FlightSearch,
    result: BrowserReadResult,
    now: datetime,
) -> StagedResearch:
    """Store the search and the read as two source events of the task's connection. Blocking.

    Each event is stored in one transaction with a cancelled triage job under the dedupe key the
    intake would use, so the intake finds the job and never routes the event to triage (the guard
    `create_owner_authored` uses for the owner's task event); there is no instant at which the
    event exists without it. Staged once per obligation revision: a repeat finds them."""
    key, search_id, read_id = _ids(ctx, obligation)
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT connection_id, resource_id FROM obligations WHERE owner_id = ?"
            " AND obligation_id = ?",
            (ctx.owner_id, obligation.obligation_id),
        ).fetchone()
    if row is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
    connection_id = ConnectionId(row["connection_id"])
    connection = store.connections.get_connection(ctx, connection_id)
    if connection is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the task's connection is unavailable")
    for kind, event_id, record in (
        ("search", search_id, search),
        ("read", read_id, result),
    ):
        staged = store.events.get_event(ctx, event_id)
        if staged is not None:
            if staged.retention is not RetentionState.RETAINED:
                # Erased: it cannot be pinned and cannot be written again under its identity.
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the staged research was erased")
            continue
        body = canonical_json(record).decode()
        event = _event(
            ctx,
            connection_id,
            connection.generation,
            connection.provider_principal,
            row["resource_id"],
            event_id,
            f"{_RESEARCH_PROVIDER}{kind}:{key}",
            body,
            now,
        )
        with store.writer.transaction() as conn:
            store.events.record_source_event_in(conn, ctx, event, body)
            JobRepository.insert_job(
                conn,
                Job(
                    job_id=_guard_job_id(event),
                    owner_id=ctx.owner_id,
                    kind=JobKind.TRIAGE_SOURCE_EVENT,
                    dedupe_key=stable_key(
                        JobKind.TRIAGE_SOURCE_EVENT,
                        ctx.owner_id,
                        event.connection_id,
                        event.provider_id,
                        event.revision,
                    ),
                    source_event_id=event_id,
                    connection_id=connection_id,
                    connection_generation=connection.generation,
                    run_at=now,
                    state=JobState.CANCELLED,
                    created_at=now,
                ),
            )
    return StagedResearch(search, result, search_id, read_id)


def _guard_job_id(event: SourceEvent) -> JobId:
    return JobId("job_" + stable_key("guard", event.event_id).removeprefix("sha256:")[:32])


def load_research(
    store: Store, ctx: TrustedContext, obligation: Obligation
) -> StagedResearch | None:
    """The staged research of this obligation revision, read back from storage, or None when it is
    not (completely) there. Blocking."""
    _, search_id, read_id = _ids(ctx, obligation)
    bodies: list[str] = []
    for event_id in (search_id, read_id):
        event = store.events.get_event(ctx, event_id)
        body = store.events.get_body(ctx, event_id) if event is not None else None
        if event is None or body is None:
            return None
        bodies.append(body)
    try:
        search = FlightSearch.model_validate_json(bodies[0])
        read = BrowserReadResult.model_validate_json(bodies[1])
    except ValidationError:
        return None
    return StagedResearch(search, read, search_id, read_id)


def with_research(handoff: SpecialistHandoff, staged: StagedResearch | None) -> SpecialistHandoff:
    """The handoff in the research domain, with the staged search and read pinned when there are
    some. The tools stay `current_context` and `calendar_busy`; the model gets no new capability."""
    update: dict[str, object] = {"domain": SpecialistDomain.RESEARCH}
    if staged is not None:
        exact = tuple(
            dict.fromkeys(
                (
                    *handoff.context.history_exact_ids,
                    staged.search_event_id,
                    staged.browser_event_id,
                )
            )
        )
        update |= {
            "browser": staged.browser,
            "browser_event_id": staged.browser_event_id,
            "flight_search": staged.search,
            "flight_search_event_id": staged.search_event_id,
            "context": handoff.context.model_copy(update={"history_exact_ids": exact}),
        }
    return SpecialistHandoff.model_validate(handoff.model_copy(update=update).model_dump())


# --- the notice lines ------------------------------------------------------------------------


def _price(option: FlightOption) -> str:
    minor = option.price.amount_minor
    return f"{minor // 100}.{minor % 100:02d} {option.price.currency}"


def option_lines(offers: Sequence[FlightOption], language: str | None = None) -> Styled:
    """Up to three typed options for the one prepared notice, with when they were seen.

        3 flights \u00b7 BRU \u2192 LIS \u00b7 2026-12-20 \u00b7 one-way
        1. 07:00\u201310:00 \u00b7 direct \u00b7 120.00 EUR \u00b7 Synthetic Air
        2. 07:30\u201310:30 \u00b7 direct \u00b7 121.00 EUR \u00b7 Synthetic Air

        Seen 2026-10-26 07:31 \u00b7 availability not confirmed

    The route and the day are written once when every shown option has them (a check on typed
    fields); otherwise each option carries its own. Language-neutral apart from the few words of
    the catalogue: ISO dates, 24-hour times in the owner's zone (the abbreviation only in the
    repeated hour), airport codes, stops and the price in its currency. Only typed fields: the
    provider name is reduced to letters, digits and spaces (it is page text). Fare rules and
    baggage stay out; `/why` shows the evidence. Empty (no text) without options."""
    if not offers:
        return Styled("")
    shown = list(offers[:MAX_SHOWN_OFFERS])
    seen = min(option.observed_at for option in offers)
    routes = {(o.departure_airport, o.arrival_airport) for o in shown}
    days = {to_owner_local(o.departure_at).date() for o in shown}
    shared = len(routes) == 1 and len(days) == 1
    count = len(shown)
    builder = StyledBuilder()
    builder.add(f"{count} {label('flight' if count == 1 else 'flights', language)}", Mark.STRONG)
    if shared:
        origin, destination = next(iter(routes))
        builder.add(f" \u00b7 {origin} \u2192 {destination} \u00b7 ").date(next(iter(days)))
    builder.add(f" \u00b7 {label('one_way', language)}")
    for number, option in enumerate(shown, 1):
        provider = _SAFE_PROVIDER.sub("", option.provider).strip()[:24] or "airline"
        stops = (
            label("direct", language)
            if option.stops == 0
            else f"{option.stops} {label('stop' if option.stops == 1 else 'stops', language)}"
        )
        builder.add(f"\n{number}. ")
        if shared:
            builder.clocks(option.departure_at, option.arrival_at)
        else:
            route = f"{option.departure_airport} \u2192 {option.arrival_airport} \u00b7 "
            builder.add(route).window(option.departure_at, option.arrival_at)
        builder.add(f" \u00b7 {stops} \u00b7 {_price(option)} \u00b7 {provider}")
    builder.add(f"\n\n{label('seen', language)} ").moment(seen)
    builder.add(f" \u00b7 {label('not_confirmed', language)}")
    return builder.build()


def flight_lines(publication: SpecialistPublication, language: str | None = None) -> Styled:
    """`option_lines` for a stored preparation."""
    return option_lines(publication.result.offers, language)


# --- the read --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResearchSite:
    """One registered synthetic site: its target (the only source of a URL) and its routes."""

    target: DiscoveryTarget
    responder: SiteResponder


BrowserFactory = Callable[[], AbstractAsyncContextManager[FixtureBrowser]]
InterpreterFactory = Callable[[WorkflowStore, Clock, Blocking], WorkflowInterpreter]


@dataclass(frozen=True, slots=True)
class ResearchServices:
    """What the supervisor owns and hands to `ResearchSetup.build` once the store is open."""

    store: Store
    clock: Clock
    workflows: WorkflowStore
    memory: WorkflowMemory
    observations: ObservationCache
    blocking: Blocking = run_in_worker


@dataclass(frozen=True, slots=True)
class ResearchSetup:
    """The application's choices for flight research: sites, browser, home airport. No site
    means nothing is read (personal mode admits none today)."""

    sites: tuple[ResearchSite, ...]
    browser: BrowserFactory
    home_airport: str | None = None
    interpreter: InterpreterFactory | None = None  # a test stands in for the browser replay
    # Fixture mode only: approve the bundled synthetic workflow of `site_a` when the process starts,
    # so the demonstration has a workflow to replay. A personal-mode owner approves one by running
    # `john workflow seed` (never done for them), and discovery stays off in both.
    seed_bundled: bool = False
    # The owner's standing consent to read a travel site, asked at every read and every plan
    # (D6.8), not once at wiring: it answers from the live setting.
    consent: Callable[[], bool] = lambda: True

    def build(self, services: ResearchServices) -> FlightResearch:
        from pa.workflows.discovery import DiscoveryRunner

        make = self.interpreter or (
            lambda workflows, clock, blocking: WorkflowInterpreter(
                workflows, clock, blocking=blocking
            )
        )
        ladder = WorkflowLadder(
            services.workflows,
            services.memory,
            make(services.workflows, services.clock, services.blocking),
            DiscoveryRunner(services.workflows, services.clock),
            services.clock,
            targets={site.target.site_key: site.target for site in self.sites},
            sources=NoRegisteredSources(),
            observations=services.observations,
            blocking=services.blocking,
        )
        return FlightResearch(self, services, ladder)


class FlightResearch:
    def __init__(self, setup: ResearchSetup, services: ResearchServices, ladder: WorkflowLadder):
        self._setup = setup
        self._services = services
        self._ladder = ladder

    @property
    def clock(self) -> Clock:
        return self._services.clock

    @property
    def hosts(self) -> frozenset[str]:
        """The registered hosts, for the specialist's origin check (trusted wiring)."""
        return frozenset(site.target.host for site in self._setup.sites)

    def plan(
        self, ctx: TrustedContext, obligation: Obligation, now: datetime
    ) -> FlightSearch | None:
        """The typed search this obligation asks for, or None when code cannot complete one.
        Blocking (it reads the obligation's slots and the owner's preferences)."""
        return self._plan(ctx, obligation, now)[0]

    def problem(
        self, ctx: TrustedContext, obligation: Obligation, now: datetime
    ) -> NoSearch | None:
        """Why no search can be built for this obligation, in a fixed word, or None when one can.
        Blocking."""
        return self._plan(ctx, obligation, now)[1]

    def applies(self, ctx: TrustedContext, obligation: Obligation) -> bool:
        """Whether research is this obligation's business: a travel obligation, or an owner's own
        task that carries a destination slot (the chat's flight request). Decided by type and
        slot, never by the title. Blocking."""
        if obligation.kind is ObligationKind.TRAVEL:
            return True
        return (
            is_owner_authored(obligation)
            and read_slots(self._services.store, ctx, obligation).destination is not None
        )

    def _plan(
        self, ctx: TrustedContext, obligation: Obligation, now: datetime
    ) -> tuple[FlightSearch | None, NoSearch | None]:
        if not self._setup.consent():
            return None, NoSearch.SWITCHED_OFF
        if not self._setup.sites:
            return None, NoSearch.NO_SITE
        store = self._services.store
        slots: TravelSlots = read_slots(store, ctx, obligation)
        if slots.destination is None:
            return None, NoSearch.NO_DESTINATION
        day = outbound_day(obligation.due, to_owner_local(now).date())
        if day is None:
            return None, NoSearch.DATE_UNCLEAR
        prefs = read_preferences(store, ctx)
        # The trip's own origin wins, then the owner's stated preference, then the configuration.
        departure = slots.origin or prefs.departure_airport or self._setup.home_airport
        if departure is None:
            return None, NoSearch.NO_DEPARTURE
        if not supported_departure(departure):
            return None, NoSearch.DEPARTURE_UNSUPPORTED
        if departure == slots.destination:
            return None, NoSearch.SAME_AIRPORT
        limits: dict[str, object] = {}
        if prefs.max_price is not None:
            limits["max_minor"] = prefs.max_price.amount_minor
            limits["currency"] = prefs.max_price.currency
        if prefs.max_stops is not None:
            limits["max_stops"] = prefs.max_stops
        search = FlightSearch.model_validate(
            {
                "departure_airport": departure,
                "arrival_airport": slots.destination,
                "outbound_date": day,
                **limits,
            }
        )
        return search, None

    def sync_workflow_index(self, ctx: TrustedContext) -> None:
        """Seed the bundled workflow where the setup asks for it (fixture mode), then index the
        owner's approved workflows again (after a forget erased the index)."""
        if self._setup.seed_bundled:
            from pa.workflows.bundled import approve_bundled_flights

            approve_bundled_flights(self._services.workflows, ctx)
        self._services.memory.sync(ctx)

    async def read(
        self,
        ctx: TrustedContext,
        phrase: str,
        search: FlightSearch,
        obligation: Obligation | None = None,
    ) -> ResearchRead:
        """Serve the search through the ladder and return it as a pinned read: completed with
        typed offers, or stopped with a code-set reason. Spends no model call (discovery is off).
        `phrase` is the owner's own words and only steers the search for a workflow.

        `transient` says the stop may not last (the browser or the store failed, no workflow is
        approved yet, a candidate awaits approval): the caller tries again a few times before it
        stores the stop for good. A stop that cannot change (an invalid observation, a workflow
        that stopped before an effect) is final at once."""
        # The hard gate of the read path: no browser opens without the owner's consent and, for a
        # task, an active connection to keep the result on. Planning checks them too; this is the
        # one that cannot be skipped by a caller.
        if not self._setup.consent():
            raise PaError(ErrorCategory.PERMISSION_DENIED, "flight search is not switched on")
        if obligation is not None and not await self._services.blocking(
            lambda: staging_possible(self._services.store, ctx, obligation)
        ):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the task's connection is not active")
        now = self.clock.now()
        site = await self._services.blocking(lambda: self._site_for(ctx))
        request = LadderRequest(
            task_family=FAMILY,
            site_key=site.target.site_key,
            phrase=phrase[:200],
            search=search,
        )
        try:
            async with self._setup.browser() as browser:
                outcome = await self._ladder.serve(
                    ctx, request, browser=browser, site=site.responder, discovery_allowed=False
                )
        except (OSError, TimeoutError, PlaywrightError):
            return ResearchRead(_stopped(now, site, COULD_NOT_READ), transient=True)
        except PaError as exc:
            lasting = exc.category not in _TRANSIENT_CATEGORIES
            return ResearchRead(_stopped(now, site, COULD_NOT_READ), transient=not lasting)
        except ValidationError:
            return ResearchRead(_stopped(now, site, COULD_NOT_READ), transient=False)
        if outcome.kind is LadderOutcomeKind.WAITING_FOR_OWNER:
            return ResearchRead(_stopped(now, site, NO_WORKFLOW), transient=True)
        if outcome.kind is not LadderOutcomeKind.SERVED:
            return ResearchRead(_stopped(now, site, NEEDS_APPROVAL), transient=True)
        if outcome.run is not None and outcome.run.stop is not WorkflowStop.COMPLETED:
            return ResearchRead(_stopped(now, site, STOPPED_EARLY), transient=False)
        try:
            ranked = rank_offers(search, outcome.records)[:MAX_STAGED_OFFERS]
        except PaError:
            return ResearchRead(_stopped(now, site, NOT_VALID), transient=False)
        if not ranked:
            # A read that found nothing is not a completed read with an empty list: the owner is
            # told "none found", and the preparation does not claim options it never had.
            return ResearchRead(_stopped(now, site, NONE_FOUND), transient=False)
        seen = min((o.observed_at for o in ranked), default=outcome.observed_at or now)
        return ResearchRead(
            BrowserReadResult(
                workflow="flights",
                stop=BrowserStop.COMPLETED,
                observed_at=min(seen, now),
                page_url=f"https://{site.target.host}/",
                offers=ranked,
                explanation=READ_NOTE,
            ),
            transient=False,
        )

    def can_stage(self, ctx: TrustedContext, obligation: Obligation) -> bool:
        """Whether a read for this task could be stored now: its connection is active and none of
        its staged events was erased. Checked before the browser opens, so a read that could not
        be kept is never made. Blocking."""
        return staging_possible(self._services.store, ctx, obligation)

    def _site_for(self, ctx: TrustedContext) -> ResearchSite:
        """The first registered site that has an approved workflow, else the first site.

        Also heals the workflow index: a forget (another process, or an unrelated connection)
        erases it while the approved workflows stay in the store, so an empty index beside
        approved workflows is indexed again here, before the nominee search."""
        if self._services.workflows.approved_for_family(
            ctx, FAMILY
        ) and not self._services.memory.indexed(ctx):
            self._services.memory.sync(ctx)
        for site in self._setup.sites:
            if self._services.workflows.approved_for_family(ctx, FAMILY, site.target.site_key):
                return site
        return self._setup.sites[0]


@dataclass(frozen=True, slots=True)
class ResearchRead:
    result: BrowserReadResult
    transient: bool = False


_TRANSIENT_CATEGORIES = frozenset(
    {ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.RATE_LIMITED, ErrorCategory.BUDGET_EXHAUSTED}
)


def staging_possible(store: Store, ctx: TrustedContext, obligation: Obligation) -> bool:
    """The task's connection is active and none of its staged events was erased. Blocking."""
    _, search_id, read_id = _ids(ctx, obligation)
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT connection_id FROM obligations WHERE owner_id = ? AND obligation_id = ?",
            (ctx.owner_id, obligation.obligation_id),
        ).fetchone()
    if row is None:
        return False
    connection = store.connections.get_connection(ctx, ConnectionId(row["connection_id"]))
    if connection is None or connection.state is not ConnectionState.ACTIVE:
        return False
    for event_id in (search_id, read_id):
        event = store.events.get_event(ctx, event_id)
        if event is not None and event.retention is not RetentionState.RETAINED:
            return False
    return True


def _stopped(now: datetime, site: ResearchSite, why: str) -> BrowserReadResult:
    return BrowserReadResult(
        workflow="flights",
        stop=BrowserStop.SOURCE_UNAVAILABLE,
        observed_at=now,
        page_url=f"https://{site.target.host}/",
        explanation=why,
    )


def fixture_sites(names: Sequence[str] = ("site_a",)) -> tuple[ResearchSite, ...]:
    """The synthetic fixture sites, as registered sites (fixture mode only)."""
    from pa.browser.fixtures import sites as fixtures

    out: list[ResearchSite] = []
    for name in names:
        if name == "site_a":
            out.append(
                ResearchSite(
                    DiscoveryTarget(
                        site_key="site_a",
                        host=fixtures.SITE_A_HOST,
                        route_templates=(
                            "/search?from={departure_airport}&to={arrival_airport}"
                            "&date={outbound_date}&currency={currency}",
                        ),
                    ),
                    fixtures.site_a(),
                )
            )
        elif name == "site_b":
            out.append(
                ResearchSite(
                    DiscoveryTarget(site_key="site_b", host=fixtures.SITE_B_HOST),
                    fixtures.site_b(),
                )
            )
        else:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown fixture site")
    return tuple(out)
