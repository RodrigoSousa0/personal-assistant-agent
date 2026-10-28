"""Discovery: explore one registered fixture site for one typed request and distil a candidate
(D5.6b; AD-25 items 3 and 4, AD-26 items 3 to 5).

Read-only by construction, on three layers. The browser is the `FixtureBrowser` site session, whose
route map serves only an approved host's main-frame GET and blocks everything else; discovery
adds a request log (it must show only GETs to the registered host), refuses a search form whose
method is not GET, and fails the run closed on any boundary event, any other host or any location
off the registered host. Every URL discovery opens is built by `build_url` from the registered
host and a template: the entry path or an owner-registered route over typed fields, or a route
code inferred from the URL a GET search form led to. The model never supplies one: it is only
asked which of the elements that code offered feeds which field (`distill.LabelSession`).

Route over clicks (WALT). Registered route templates are tried first. Failing that, discovery
fills and submits the site's GET search form, and when the page it lands on has a URL that
encodes the typed values, code infers the template, loads it to check that it shows the same
region, and distils a single `goto` instead of the click path. A site whose results do not show in
the URL (a script renders them in place) keeps the click path.

What discovery records is content-free (see `trace.py`). What it distils is an inactive candidate
workflow in the closed step vocabulary; activation is the owner's, by exact hash.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from anyio import fail_after, sleep
from playwright.async_api import Error, Locator, Page, Request
from pydantic import TypeAdapter, ValidationError

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.ids import new_id
from pa.core.models import FlightSearch, TrustedContext
from pa.core.results import ErrorCategory, Failure, PaError
from pa.memory.evidence import require_owner_channel
from pa.workflows import locators
from pa.workflows.distill import (
    bindings_from_labels,
    build_click_workflow,
    build_route_workflow,
    save_next_version,
)

# Shared with replay on purpose: discovery must read a row exactly as replay will, so a binding
# that validates here validates there.
from pa.workflows.interpreter import (
    NavFailure,
    classify_goto_error,
    goto_timeout_ms,
    leave_failed_navigation,
    may_retry_goto,
    read_row,
)
from pa.workflows.model import (
    FLIGHT_FIELDS,
    MAX_RECORDS,
    ClickStep,
    FieldBinding,
    FillStep,
    PathTemplate,
    Workflow,
    build_flight_option,
    build_url,
    input_values,
    placeholders,
    sanitize_hosts,
)
from pa.workflows.model import (
    Locator as LocatorSpec,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore
from pa.workflows.trace import (
    FORM_FIELDS,
    IDENTITY_FIELDS,
    DiscoveryRecord,
    DiscoveryTarget,
    DiscoveryTrace,
    LabelKind,
    Labeller,
    LabelUsage,
    Node,
    ResultsAnalysis,
    TraceStep,
    analyse_form,
    analyse_results,
    infer_route_template,
    parse_markup,
)

_POLL_SECONDS = 0.1
_PATH_CHECK: TypeAdapter[str] = TypeAdapter(PathTemplate)


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    trace_id: str
    trace: DiscoveryTrace
    candidate: StoredWorkflow | None
    failure: Failure | None
    reused: bool  # the distilled content already existed as a stored version
    usage: LabelUsage
    elapsed_ms: int
    navigations: int
    # Content-free: one kind per failed `goto`, in order, never the URL or the browser's text. A
    # probe the site does not serve shows as "blocked"; a retry shows as a second entry.
    navigation_failures: tuple[str, ...] = ()
    navigation_retries: int = 0


@dataclass(slots=True)
class _State:
    """Mutable record of one discovery; never leaves this module."""

    target: DiscoveryTarget
    steps: list[TraceStep] = field(default_factory=list)
    requests: int = 0
    non_get: int = 0
    expected_blocked: int = 0  # a probe of a route the site does not serve is blocked, by design
    route_kind: Literal["route_template", "click_path"] | None = None
    rows_seen: int = 0
    rows_valid: int = 0
    rows_dropped: int = 0
    flagged_form: int = 0  # locator values refused as links, on the form
    flagged_results: int = 0  # and on the result region
    region_fingerprint: str | None = None
    gotos: int = 0  # navigations begun, so the first one can have the longer bound
    nav_failures: list[NavFailure] = field(default_factory=list)
    nav_retries: int = 0

    def log_request(self, request: Request) -> None:
        self.requests += 1
        if request.method != "GET":
            self.non_get += 1

    def add(self, op: str, mode: str, **values: object) -> None:
        self.steps.append(
            TraceStep.model_validate({"index": len(self.steps), "op": op, "mode": mode, **values})
        )


def _ladder_fields(ladder: tuple[LocatorSpec, ...]) -> dict[str, object]:
    return {
        "locator_kinds": tuple(spec.kind for spec in ladder),
        "ladder_hash": payload_hash(ladder),
    }


class DiscoveryRunner:
    def __init__(self, workflows: WorkflowStore, clock: Clock) -> None:
        self._workflows = workflows
        self._clock = clock

    async def discover(
        self,
        ctx: TrustedContext,
        search: FlightSearch,
        target: DiscoveryTarget,
        *,
        browser: FixtureBrowser,
        site: SiteResponder,
        labeller: Labeller,
    ) -> DiscoveryResult:
        """Explore the registered site and store a candidate. The owner starts this (an owner
        channel is required). Refusals before a browser opens are raised; everything after is
        returned as a typed, recorded result."""
        require_owner_channel(ctx)
        values = _identity_values(search)
        started = self._clock.now()
        began = time.perf_counter()
        state = _State(target)
        workflow: Workflow | None = None
        failure: Failure | None = None
        timed_out = False
        try:
            async with browser.site_session(site, frozenset({target.host})) as page:
                page.on("request", lambda request: state.log_request(request))
                try:
                    workflow = await self._explore(page, browser, values, state, labeller)
                except TimeoutError:
                    timed_out = True
                    failure = Failure(
                        category=ErrorCategory.BUDGET_EXHAUSTED, message="active-time cap reached"
                    )
                except ValidationError:
                    # Something the page offered did not fit the closed vocabulary.
                    failure = Failure(
                        category=ErrorCategory.VERIFIER_FAILED,
                        message="what was observed does not form a valid workflow",
                    )
                except Error:
                    failure = _boundary_failure(browser, state) or Failure(
                        category=ErrorCategory.SOURCE_UNAVAILABLE,
                        message="the page did not respond as discovery expects",
                    )
        except PaError as exc:
            failure = exc.failure
        if timed_out:
            await browser.close()
        candidate: StoredWorkflow | None = None
        reused = False
        if failure is None and workflow is not None:
            try:
                candidate, reused = save_next_version(self._workflows, ctx, workflow)
            except PaError as exc:
                failure = exc.failure
        elapsed = int((time.perf_counter() - began) * 1000)
        usage = labeller.usage
        trace = DiscoveryTrace(
            site_key=target.site_key,
            task_family=target.task_family,
            host=target.host,
            route_kind=state.route_kind if failure is None else None,
            steps=tuple(state.steps),
            hosts_contacted=sanitize_hosts(browser.hosts_seen),
            request_count=state.requests,
            non_get_requests=state.non_get,
            rows_seen=state.rows_seen,
            rows_valid=state.rows_valid,
            rows_dropped=state.rows_dropped,
            locators_flagged=state.flagged_form + state.flagged_results,
            region_fingerprint=state.region_fingerprint,
        )
        trace_id = new_id("wftrace")
        self._workflows.record_discovery(
            ctx,
            DiscoveryRecord(
                trace_id=trace_id,
                trace=trace,
                failure=failure,
                labeller_calls=usage.calls,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                elapsed_ms=elapsed,
                candidate_workflow_id=candidate.workflow.workflow_id if candidate else None,
                candidate_version=candidate.workflow.version if candidate else None,
                candidate_hash=candidate.payload_hash if candidate else None,
                started_at=started,
                finished_at=self._clock.now(),
            ),
        )
        return DiscoveryResult(
            trace_id=trace_id,
            trace=trace,
            candidate=candidate,
            failure=failure,
            reused=reused,
            usage=usage,
            elapsed_ms=elapsed,
            navigations=browser.navigations,
            navigation_failures=tuple(kind.value for kind in state.nav_failures),
            navigation_retries=state.nav_retries,
        )

    # --- exploration --------------------------------------------------------------------------

    async def _explore(
        self,
        page: Page,
        browser: FixtureBrowser,
        values: dict[str, str],
        state: _State,
        labeller: Labeller,
    ) -> Workflow:
        target = state.target
        analysis: ResultsAnalysis | None = None
        route: str | None = None
        for template in target.route_templates:
            fields = placeholders(template)
            if not set(fields) <= values.keys():
                continue
            with fail_after(browser.active_timeout_seconds):
                loaded = await self._goto(
                    page, browser, state, target.host, template, _pick(values, fields)
                )
                found = await self._analysis(page, browser, wait=False) if loaded else None
            if found is not None:
                analysis, route = found, template
                state.add("goto", "probe", host=target.host, path_template=template)
                break
            if not loaded:
                state.expected_blocked += 1
        fills: tuple[FillStep, ...] = ()
        submit: ClickStep | None = None
        controls: frozenset[str] = frozenset()
        if analysis is None:
            analysis, fills, submit, controls = await self._form_path(
                page, browser, values, state, labeller
            )
        state.flagged_results = analysis.flagged
        rows, ladder, fingerprint = await self._region(page, browser, analysis, state)
        labels = await labeller.label(
            LabelKind.RECORDS, tuple(sorted(FLIGHT_FIELDS)), analysis.offers
        )
        bindings = bindings_from_labels(labels, analysis.offers)
        await self._check_bindings(page, rows, bindings, browser, state, values)
        state.add("extract_list", "region", fingerprint=fingerprint, **_ladder_fields(ladder))
        final = urlsplit(page.url)
        location = final.path + (f"?{final.query}" if final.query else "")
        if route is None and submit is not None:
            template = infer_route_template(
                location, values, frozenset(s.input_field for s in fills), controls
            )
            if template is not None and await self._verified_route(
                page, browser, values, state, template, analysis, ladder, fingerprint
            ):
                route = template
        self._check_boundary(browser, state)
        self._check_location(page, state.target)
        if route is not None:
            state.route_kind = "route_template"
            return build_route_workflow(
                target,
                route,
                ladder=ladder,
                bindings=bindings,
                fingerprint=fingerprint,
                version=1,
                parent_version=None,
            )
        if submit is None:  # a probe route was found, so no form path ran; unreachable otherwise
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no way to reach the results")
        state.route_kind = "click_path"
        segments = final.path.split("/")
        if any(value in segments for value in values.values()):
            raise PaError(
                ErrorCategory.AMBIGUOUS, "the results path carries typed values and no template"
            )
        try:
            final_path = _PATH_CHECK.validate_python(final.path)
        except ValidationError as exc:
            raise PaError(ErrorCategory.AMBIGUOUS, "the results path is not a plain path") from exc
        return build_click_workflow(
            target,
            fills=fills,
            submit=submit,
            final_path=final_path,
            ladder=ladder,
            bindings=bindings,
            fingerprint=fingerprint,
            version=1,
            parent_version=None,
        )

    async def _form_path(
        self,
        page: Page,
        browser: FixtureBrowser,
        values: dict[str, str],
        state: _State,
        labeller: Labeller,
    ) -> tuple[ResultsAnalysis, tuple[FillStep, ...], ClickStep, frozenset[str]]:
        target = state.target
        with fail_after(browser.active_timeout_seconds):
            if not await self._goto(page, browser, state, target.host, target.entry_path, {}):
                kind = state.nav_failures[-1].value if state.nav_failures else "other"
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, f"the entry page did not load ({kind})"
                )
            state.add("goto", "entry", host=target.host, path_template=target.entry_path)
            form = analyse_form(await self._root(page, browser))
        if form is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the entry page has no search form")
        state.flagged_form = form.flagged
        if form.method != "get":
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "discovery submits only GET search forms"
            )
        slots = tuple(name for name in FORM_FIELDS if name in values)
        if not slots:
            raise PaError(ErrorCategory.INVALID_INPUT, "the request has nothing to search with")
        labels = await labeller.label(LabelKind.FORM, slots, form.inputs)  # no browser time
        by_id = {offer.element_id: offer for offer in form.inputs}
        fills: list[FillStep] = []
        with fail_after(browser.active_timeout_seconds):
            for slot in slots:
                offer = by_id[labels[slot]]
                ladder, target_locator = await self._live(page, offer.ladder, browser)
                # Before the fill, as replay takes it: a filled textbox's snapshot holds its value.
                digest = await locators.fingerprint(
                    target_locator, structural=False, timeout_ms=browser.step_timeout_ms
                )
                await target_locator.fill(values[slot], timeout=browser.step_timeout_ms)
                fills.append(FillStep(locators=ladder, input_field=slot, fingerprint=digest))
                state.add(
                    "fill",
                    "interaction",
                    input_field=slot,
                    fingerprint=digest,
                    **_ladder_fields(ladder),
                )
            ladder, button = await self._live(page, form.submit_ladder, browser)
            digest = await locators.fingerprint(
                button, structural=False, timeout_ms=browser.step_timeout_ms
            )
            await button.click(timeout=browser.step_timeout_ms)
            await self._settle(page, browser)
            self._check_boundary(browser, state)
            self._check_location(page, target)
            state.add("click", "interaction", fingerprint=digest, **_ladder_fields(ladder))
            submit = ClickStep(locators=ladder, fingerprint=digest)
            found = await self._analysis(page, browser, wait=True)
        if found is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the search showed no results")
        return found, tuple(fills), submit, frozenset(form.control_names)

    async def _region(
        self, page: Page, browser: FixtureBrowser, analysis: ResultsAnalysis, state: _State
    ) -> tuple[Locator, tuple[LocatorSpec, ...], str | None]:
        """The result rows as the live page shows them: each rung must find exactly the rows
        that were analysed, and the first of them must be visible."""
        with fail_after(browser.active_timeout_seconds):
            kept: list[LocatorSpec] = []
            first: Locator | None = None
            for spec in analysis.row_ladder:
                found = locators.build(page, spec)
                if await found.count() == analysis.row_count and await found.first.is_visible():
                    kept.append(spec)
                    first = first or found
            if first is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the result rows are not visible")
            digest = await locators.fingerprint(
                first, structural=True, timeout_ms=browser.step_timeout_ms
            )
        state.region_fingerprint = digest
        return first, tuple(kept), digest

    async def _check_bindings(
        self,
        page: Page,
        rows: Locator,
        bindings: tuple[FieldBinding, ...],
        browser: FixtureBrowser,
        state: _State,
        values: dict[str, str],
    ) -> None:
        """Read every row with the labelled bindings, the way replay will, and require records.

        A labeller that picked the wrong element gives rows that do not validate, and one that
        swapped two fields of the same shape gives rows that do but are about the wrong trip: so
        at least one valid row must run between the typed airports, and rows that are invalid or
        about another trip may be at most a quarter of the page."""
        valid = matching = dropped = 0
        with fail_after(browser.active_timeout_seconds):
            total = await rows.count()
            state.rows_seen = total  # recorded before any refusal, so the trace says how many
            if total > MAX_RECORDS:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many result rows")
            for index in range(total):
                raw, _ = await read_row(rows.nth(index), bindings, browser.step_timeout_ms)
                try:
                    option = build_flight_option(
                        raw, observed_at=self._clock.now(), page_url=page.url
                    )
                except (ValueError, ValidationError, ArithmeticError):
                    dropped += 1
                    continue
                valid += 1
                if option.departure_airport == values.get(
                    "departure_airport", option.departure_airport
                ) and option.arrival_airport == values.get(
                    "arrival_airport", option.arrival_airport
                ):
                    matching += 1
        state.rows_valid, state.rows_dropped = valid, dropped
        if valid == 0:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED, "the labelled elements give no valid flight record"
            )
        if matching == 0:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED,
                "no row runs between the requested airports: the labelling swapped fields",
            )
        if (total - matching) * 4 > total:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED,
                "too many rows are invalid or about another trip to trust the labelling",
            )

    async def _verified_route(
        self,
        page: Page,
        browser: FixtureBrowser,
        values: dict[str, str],
        state: _State,
        template: str,
        analysis: ResultsAnalysis,
        ladder: tuple[LocatorSpec, ...],
        fingerprint: str | None,
    ) -> bool:
        """Load the inferred route and require it to show the same region as the click path."""
        target = state.target
        fields = placeholders(template)
        with fail_after(browser.active_timeout_seconds):
            if not await self._goto(
                page, browser, state, target.host, template, _pick(values, fields)
            ):
                state.expected_blocked += 1
                return False
            again = await self._analysis(page, browser, wait=False)
            if again is None or again.row_ladder != analysis.row_ladder:
                return False
            if again.row_count != analysis.row_count:
                return False
            _, _, digest = await self._region(page, browser, again, state)
        if digest != fingerprint:
            return False
        state.add("goto", "promoted_route", host=target.host, path_template=template)
        return True

    # --- the page -----------------------------------------------------------------------------

    async def _goto(
        self,
        page: Page,
        browser: FixtureBrowser,
        state: _State,
        host: str,
        template: str,
        values: Mapping[str, str],
    ) -> bool:
        """The only navigation: an approved host and a template with URL-encoded typed values.
        False when the page did not load (a route the site does not serve is blocked)."""
        if browser.navigations >= browser.max_navigations:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "navigation limit reached")
        built = build_url(host, template, values)
        first = state.gotos == 0
        state.gotos += 1
        attempts = 0
        while True:
            attempts += 1
            try:
                await page.goto(
                    built,
                    wait_until="domcontentloaded",
                    timeout=goto_timeout_ms(first_attempt=first and attempts == 1),
                )
                break
            except Error as exc:
                kind = classify_goto_error(exc)
            state.nav_failures.append(kind)
            self._check_boundary(browser, state, extra_blocked=1)
            # The tab is moving to the browser's error page; let that finish, or the next
            # navigation is "interrupted by another navigation".
            await leave_failed_navigation(page, browser, kind)
            if not may_retry_goto(kind, attempts, browser):
                await self._settle(page, browser)
                return False
            state.nav_retries += 1
        await self._settle(page, browser)
        self._check_boundary(browser, state)
        self._check_location(page, state.target)
        return True

    async def _root(self, page: Page, browser: FixtureBrowser) -> Node:
        markup = await page.locator("body").inner_html(timeout=browser.step_timeout_ms)
        return parse_markup(markup)

    async def _analysis(
        self, page: Page, browser: FixtureBrowser, *, wait: bool
    ) -> ResultsAnalysis | None:
        deadline = time.monotonic() + browser.step_timeout_ms / 1000
        while True:
            found = analyse_results(await self._root(page, browser))
            if found is not None or not wait or time.monotonic() >= deadline:
                return found
            await sleep(_POLL_SECONDS)

    async def _live(
        self, page: Page, ladder: tuple[LocatorSpec, ...], browser: FixtureBrowser
    ) -> tuple[tuple[LocatorSpec, ...], Locator]:
        """The rungs of a ladder that find exactly one visible element on the page now."""
        kept: list[LocatorSpec] = []
        first: Locator | None = None
        for spec in ladder:
            try:
                found = locators.build(page, spec)
                if await found.count() == 1 and await found.first.is_visible():
                    kept.append(spec)
                    first = first or found
            except Error:
                continue
        if first is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no locator finds the control")
        return tuple(kept), first

    async def _settle(self, page: Page, browser: FixtureBrowser) -> None:
        try:
            await page.wait_for_load_state("networkidle", timeout=browser.settle_timeout_ms)
        except Error:
            return  # a page that never idles is judged by what it did

    # --- boundaries ---------------------------------------------------------------------------

    @staticmethod
    def _check_boundary(browser: FixtureBrowser, state: _State, *, extra_blocked: int = 0) -> None:
        events = browser.boundary_events
        blocked = events.count("http_blocked")
        if any(event != "http_blocked" for event in events) or (
            blocked > state.expected_blocked + extra_blocked
        ):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the page attempted an operation outside the read"
            )
        if not set(browser.hosts_seen) <= {state.target.host}:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the page contacted another host")
        if state.non_get:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "a request other than GET was made")

    @staticmethod
    def _check_location(page: Page, target: DiscoveryTarget) -> None:
        parts = urlsplit(page.url)
        if (
            parts.scheme != "https"
            or parts.hostname != target.host
            or parts.port is not None
            or parts.username is not None
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the tab left the registered host")


def _identity_values(search: FlightSearch) -> dict[str, str]:
    """The typed identity values the request carries, as text. Revalidated, never trusted."""
    typed = search.model_dump()
    return input_values(search, frozenset(n for n in IDENTITY_FIELDS if typed.get(n) is not None))


def _pick(values: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    return {name: values[name] for name in names}


def _boundary_failure(browser: FixtureBrowser, state: _State) -> Failure | None:
    """A boundary hit takes precedence over the browser error it caused."""
    try:
        DiscoveryRunner._check_boundary(browser, state)
    except PaError as exc:
        return exc.failure
    return None
