"""The closed-step interpreter: replays an approved workflow on the fixture browser, no model.

Control flow is the approved workflow and nothing else. Page text is only ever read into the
fields of a typed record that code then validates; it never becomes a step, a host or a field
name (CaMeL). URLs are built here from the approved host and template with typed inputs. The
browser is the `FixtureBrowser` extension, so allow-listed routes, no downloads, no extra tabs and
the step limits hold exactly as for the named read workflows; this module adds the rule that any
boundary event, any host outside approval, or any location outside an approved path fails the run
closed with no records.

Failures are typed: `permission_denied` (host, path or boundary), `source_unavailable` (every
rung failed or the page did not load), `budget_exhausted` (step or time limit). A run that fails
carries no records, so a partial read can never pass as success.
"""

from __future__ import annotations

import re
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from anyio import Event, fail_after, move_on_after, sleep
from playwright.async_api import Error, Frame, Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import ValidationError

from pa.browser.driver import NAVIGATION_BLOCKED, FixtureBrowser, SiteResponder, asks_to_sign_in
from pa.core.clock import Clock
from pa.core.ids import new_id
from pa.core.models import FlightOption, FlightSearch, LehoItem, TrustedContext
from pa.core.results import ErrorCategory, Failure, PaError
from pa.workflows import locators
from pa.workflows.locators import Resolution
from pa.workflows.model import (
    FLIGHT_FIELDS,
    LEHO_FIELDS,
    MAX_RECORDS,
    MAX_STEPS,
    MAX_TEXT,
    RUNG_COUNT,
    AssertStep,
    ClickStep,
    EffectKind,
    ExtractListStep,
    FieldBinding,
    FillStep,
    FingerprintState,
    GotoStep,
    Postcondition,
    SelectStep,
    SiteStop,
    Step,
    StepOutcome,
    StopBeforeEffectStep,
    UseStep,
    WaitForStep,
    Workflow,
    WorkflowRole,
    WorkflowRunResult,
    WorkflowStop,
    build_flight_option,
    build_leho_item,
    build_url,
    input_values,
    path_allowed,
    sanitize_hosts,
    validate_workflow,
)
from pa.workflows.offload import Blocking, run_in_worker
from pa.workflows.store import WorkflowStore

_GOTO_TIMEOUT_MS = 5000
# Until a page has been served, the browser has only just started: its renderer and network
# service warm up on that request. That navigation gets a longer bound, still inside the 15 s
# active timeout (which stays the outer limit; a replay shares that one cap across its whole
# plan, so 10 s leaves 5 s for the steps after it), rather than a warm-up navigation, because a
# warm-up would be a second way to navigate outside `build_url`.
_FIRST_GOTO_TIMEOUT_MS = 10000
_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]*")


class SiteStopped(PaError):
    """A `source_unavailable` failure with its site reason (AD-42), so a watched site can tell
    "sign in again" from "the page changed" without reading a message."""

    def __init__(self, reason: SiteStop, message: str) -> None:
        super().__init__(ErrorCategory.SOURCE_UNAVAILABLE, message)
        self.reason = reason


_SIGNED_OUT = "the site asks for a sign-in"


class NavFailure(StrEnum):
    """Why a `goto` failed. A closed list, so it can be recorded without the URL (which may carry
    typed search values) and without the browser's message text."""

    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"
    ABORTED = "aborted"
    BLOCKED = "blocked"
    OTHER = "other"


def classify_goto_error(error: Error) -> NavFailure:
    """The kind of a failed `goto`. The message is read here and never stored or returned."""
    if isinstance(error, PlaywrightTimeoutError):
        return NavFailure.TIMEOUT
    text = str(error)
    if "interrupted by another navigation" in text:
        return NavFailure.INTERRUPTED
    if "ERR_BLOCKED_BY_CLIENT" in text:
        return NavFailure.BLOCKED
    if "ERR_ABORTED" in text:
        return NavFailure.ABORTED
    return NavFailure.OTHER


def goto_timeout_ms(browser: FixtureBrowser) -> int:
    """The bound for one `goto`: the longer one only while no page has been served yet, so a
    blocked probe before the real first page does not use it up."""
    return _FIRST_GOTO_TIMEOUT_MS if browser.navigations == 0 else _GOTO_TIMEOUT_MS


def may_retry_goto(kind: NavFailure, attempts: int, browser: FixtureBrowser) -> bool:
    """One retry, to the same URL, for a navigation that was interrupted. It is never taken for a
    timeout (the page is slow, not stolen), a blocked route (refused on purpose) or anything
    else, and never past the navigation budget."""
    return (
        kind is NavFailure.INTERRUPTED
        and attempts == 1
        and browser.navigations < browser.max_navigations
    )


class NavigationWatch:
    """Counts the main-frame navigations that commit on one tab.

    A navigation that fails (a blocked route, an abort) returns while the tab is still on its old
    page; the browser's error page commits a moment later and cancels whatever navigation was
    started in between. The tab's address cannot tell "arrived" from "already there" when two
    blocked navigations follow each other, because both end on the same error-page address, so
    arrival is counted by commit instead."""

    def __init__(self, page: Page) -> None:
        self.commits = 0
        self._changed = Event()
        page.on("framenavigated", self._committed)

    def _committed(self, frame: Frame) -> None:
        if frame.parent_frame is None:
            self.commits += 1
            self._changed.set()
            self._changed = Event()

    async def committed_since(self, since: int, *, timeout_ms: float) -> None:
        """Wait until a commit after the count `since`; quietly give up at the bound."""
        with move_on_after(timeout_ms / 1000):
            while self.commits <= since:
                await self._changed.wait()


_WATCHES: WeakKeyDictionary[Page, NavigationWatch] = WeakKeyDictionary()


def watch_for(page: Page) -> NavigationWatch:
    """The watch of a tab, attached before its first navigation."""
    watch = _WATCHES.get(page)
    if watch is None:
        watch = _WATCHES[page] = NavigationWatch(page)
    return watch


async def leave_failed_navigation(
    page: Page, browser: FixtureBrowser, kind: NavFailure, *, since: int
) -> None:
    """Let the tab finish moving to the browser's error page before anything navigates again.
    `since` is the commit count taken just before the failed `goto`."""
    if kind in {NavFailure.BLOCKED, NavFailure.ABORTED, NavFailure.INTERRUPTED}:
        await watch_for(page).committed_since(since, timeout_ms=browser.settle_timeout_ms)


@dataclass(frozen=True, slots=True)
class _Planned:
    step: Step
    via: str | None
    via_version: int | None = None


class _Run:
    """Mutable state of one replay; never leaves this module."""

    def __init__(self) -> None:
        self.outcomes: list[StepOutcome] = []
        self.records: list[FlightOption] = []
        self.items: list[LehoItem] = []
        self.dropped = 0
        self.dropped_fields: set[str] = set()
        self.effect: EffectKind | None = None
        self.rung_hits = [0] * RUNG_COUNT
        self.reason: SiteStop | None = None
        self.drift: list[int] = []
        # Step position -> (accessibility region, fingerprint state), for honing (D5.6c). Kept
        # apart from the outcomes, which hold no page text.
        self.regions: dict[int, tuple[str, FingerprintState]] = {}


class WorkflowInterpreter:
    def __init__(
        self, store: WorkflowStore, clock: Clock, *, blocking: Blocking = run_in_worker
    ) -> None:
        self._store = store
        self._clock = clock
        self._off = blocking  # the store's reads and the run record, off the event loop

    async def run(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        search: FlightSearch,
        *,
        browser: FixtureBrowser,
        site: SiteResponder | None = None,
    ) -> WorkflowRunResult:
        """Replay the owner's approved workflow. Refusals before a browser opens are raised;
        everything after is returned as a typed, recorded result."""
        workflow, plan = await self._off(lambda: self._load(ctx, workflow_id))
        values = input_values(search, frozenset(workflow.outbound_fields))
        started = self._clock.now()
        began = time.perf_counter()
        run = _Run()
        failure: Failure | None = None
        timed_out = False
        try:
            # The session starts the browser before the cap below, so 15 s covers steps only.
            async with browser.site_session(site, frozenset(workflow.approved_hosts)) as page:
                try:
                    with fail_after(browser.active_timeout_seconds):
                        for position, planned in enumerate(plan):
                            if await self._step(
                                run, position, planned, workflow, values, page, browser
                            ):
                                break
                        await self._settle(page, browser)
                        self._check_boundary(browser, workflow)
                except TimeoutError:
                    timed_out = True
                    failure = Failure(
                        category=ErrorCategory.BUDGET_EXHAUSTED, message="active-time cap reached"
                    )
        except PaError as exc:
            failure = exc.failure
            if isinstance(exc, SiteStopped):
                run.reason = exc.reason
        if timed_out:
            await browser.close()
        elapsed = int((time.perf_counter() - began) * 1000)
        try:
            result = self._result(
                workflow, run, failure, browser, started, elapsed, now=self._clock.now()
            )
        except ValidationError:
            # Never let a malformed observation lose the run: record a typed failure instead.
            result = self._result(
                workflow,
                _Run(),
                Failure(category=ErrorCategory.VERIFIER_FAILED, message="run record was invalid"),
                browser,
                started,
                elapsed,
                now=self._clock.now(),
                observed=False,
            )
        await self._off(lambda: self._store.record_run(ctx, result, run.regions))
        return result

    def _load(self, ctx: TrustedContext, workflow_id: str) -> tuple[Workflow, list[_Planned]]:
        stored = self._store.load_runnable(ctx, workflow_id, role=WorkflowRole.WORKFLOW)
        workflow = validate_workflow(stored.workflow)
        return workflow, self._plan(ctx, workflow)

    # --- planning -----------------------------------------------------------------------------

    def _plan(self, ctx: TrustedContext, workflow: Workflow) -> list[_Planned]:
        """Flatten `use` steps. A fragment must be approved, for the same owner and site, and may
        not widen what the parent approved: its hosts and outbound fields are subsets."""
        plan: list[_Planned] = []
        for step in workflow.steps:
            if not isinstance(step, UseStep):
                plan.append(_Planned(step, None))
                continue
            loaded = self._store.load_runnable(
                ctx, step.sub_workflow_id, role=WorkflowRole.FRAGMENT
            )
            if (
                loaded.workflow.version != step.sub_workflow_version
                or loaded.payload_hash != step.sub_payload_hash
            ):
                raise PaError(
                    ErrorCategory.STALE_REVISION,
                    "the approved fragment is not the version this workflow was approved with",
                )
            fragment = validate_workflow(loaded.workflow)
            if (
                fragment.site_key != workflow.site_key
                or fragment.input_schema != workflow.input_schema
                or not set(fragment.approved_hosts) <= set(workflow.approved_hosts)
                or not set(fragment.outbound_fields) <= set(workflow.outbound_fields)
            ):
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED, "a fragment may not widen its parent"
                )
            plan.extend(
                _Planned(inner, fragment.workflow_id, fragment.version) for inner in fragment.steps
            )
        if len(plan) > MAX_STEPS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "workflow exceeds the step limit")
        return plan

    # --- one step -----------------------------------------------------------------------------

    async def _step(
        self,
        run: _Run,
        position: int,
        planned: _Planned,
        workflow: Workflow,
        values: dict[str, str],
        page: Page,
        browser: FixtureBrowser,
    ) -> bool:
        """Execute one step. Returns True when the run should stop (stop_before_effect)."""
        step = planned.step
        began = time.perf_counter()
        outcome = StepOutcome(
            index=position, op=step.op, via=planned.via, via_version=planned.via_version
        )
        timeout = browser.step_timeout_ms
        page_failed = False
        stop = False
        try:
            match step:
                case GotoStep():
                    await self._goto(step, workflow, values, page, browser)
                case FillStep():
                    target, outcome = await self._target(step, run, page, browser, outcome)
                    await target.fill(values[step.input_field], timeout=timeout)
                case SelectStep():
                    target, outcome = await self._target(step, run, page, browser, outcome)
                    chosen = values[step.input_field] if step.input_field else step.constant
                    if chosen is None:  # the model guarantees exactly one source
                        raise PaError(ErrorCategory.INVALID_INPUT, "select has no value")
                    await target.select_option(value=chosen, timeout=timeout)
                case ClickStep():
                    target, outcome = await self._target(step, run, page, browser, outcome)
                    await target.click(timeout=timeout)
                case WaitForStep():
                    outcome = await self._postcondition(
                        step.postcondition, step, run, page, browser, outcome, wait=True
                    )
                case AssertStep():
                    outcome = await self._postcondition(
                        step.postcondition, step, run, page, browser, outcome, wait=False
                    )
                case ExtractListStep():
                    outcome = await self._extract(step, run, page, browser, outcome)
                case StopBeforeEffectStep():
                    run.effect = step.kind
                    stop = True
                case UseStep():  # flattened away by _plan; reaching here is a bug
                    raise PaError(ErrorCategory.INVALID_INPUT, "unresolved use step")
            if isinstance(step, GotoStep | ClickStep | FillStep | SelectStep):
                await self._settle(page, browser)
                # Before the boundary and location checks: a sign-in page is a stop, not a breach.
                if await asks_to_sign_in(page, browser.sign_in_paths):
                    raise SiteStopped(SiteStop.SIGNED_OUT, _SIGNED_OUT)
            self._check_boundary(browser, workflow)
            self._check_location(page, workflow)
        except PaError as exc:
            self._finish(run, outcome, began, ok=False, category=exc.category)
            raise
        except Error:
            self._finish(run, outcome, began, ok=False, category=ErrorCategory.SOURCE_UNAVAILABLE)
            page_failed = True
        if page_failed:
            # Raised outside the `except`, with no `from`: the browser's text can carry the URL
            # and typed values, and neither `__cause__` nor `__context__` may hold it.
            # An aborted request or closed page may be a boundary hit; that takes precedence.
            self._check_boundary(browser, workflow)
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the page did not respond as the step expects"
            )
        self._finish(run, outcome, began, ok=True)
        return stop

    @staticmethod
    def _finish(
        run: _Run,
        outcome: StepOutcome,
        began: float,
        *,
        ok: bool,
        category: ErrorCategory | None = None,
    ) -> None:
        final = outcome.model_copy(
            update={
                "ok": ok,
                "category": category,
                "elapsed_ms": int((time.perf_counter() - began) * 1000),
            }
        )
        run.outcomes.append(final)
        if ok and final.rung is not None:
            run.rung_hits[final.rung] += 1
        if final.fingerprint is FingerprintState.DRIFT:
            run.drift.append(final.index)

    async def _goto(
        self,
        step: GotoStep,
        workflow: Workflow,
        values: dict[str, str],
        page: Page,
        browser: FixtureBrowser,
    ) -> None:
        # Re-checked here, not only at load: a hand-built workflow must not reach the browser.
        if step.host not in workflow.approved_hosts:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "goto host is not approved")
        if step.path_template not in workflow.approved_path_templates:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "goto path is not approved")
        url = build_url(step.host, step.path_template, values)
        if browser.navigations >= browser.max_navigations:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "navigation limit reached")
        watch = watch_for(page)
        attempts = 0
        while True:
            attempts += 1
            since = watch.commits
            caught: Error | None = None
            try:
                await page.goto(
                    url, wait_until="domcontentloaded", timeout=goto_timeout_ms(browser)
                )
            except Error as exc:
                caught = exc
            if caught is None:
                return
            # Everything below runs outside the `except`: a typed error raised inside it keeps
            # the browser's error as `__context__` (`from None` only hides it from the display),
            # and that text can carry the URL with the typed values.
            kind = classify_goto_error(caught)
            self._check_boundary(browser, workflow)  # a refused route takes precedence
            await leave_failed_navigation(page, browser, kind, since=since)
            if not may_retry_goto(kind, attempts, browser):
                # The kind only: the URL may carry typed values and the text is the browser's.
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, f"the page did not load ({kind.value})"
                )

    async def _target(
        self,
        step: FillStep | SelectStep | ClickStep,
        run: _Run,
        page: Page,
        browser: FixtureBrowser,
        outcome: StepOutcome,
    ) -> tuple[Locator, StepOutcome]:
        found = await locators.resolve(
            page, step.locators, exactly_one=True, visible=True, timeout_ms=browser.step_timeout_ms
        )
        return await self._found(found, step.fingerprint, False, browser, outcome, run)

    async def _found(
        self,
        found: Resolution,
        stored: str | None,
        structural: bool,
        browser: FixtureBrowser,
        outcome: StepOutcome,
        keep: _Run | None = None,
    ) -> tuple[Locator, StepOutcome]:
        """Resolve, fingerprint and compare. With `keep`, the region is kept for honing: only
        action targets and postconditions, never a result list (that is data, not a target)."""
        if found.locator is None or found.rung is None:
            hint = "ambiguous match" if found.ambiguous else "no locator matched"
            raise SiteStopped(SiteStop.LAYOUT_CHANGED, f"every rung failed: {hint}")
        seen = await locators.observe(
            found.locator, structural=structural, timeout_ms=browser.step_timeout_ms
        )
        digest = None if seen is None else seen[0]
        state = _compare(stored, digest)
        if keep is not None and seen is not None and outcome.via is None:
            keep.regions[outcome.index] = (seen[1], state)
        return found.locator, outcome.model_copy(
            update={
                "rung": found.rung,
                "rungs_tried": found.tried,
                "fingerprint": state,
                "observed_fingerprint": digest,
            }
        )

    async def _postcondition(
        self,
        condition: Postcondition,
        step: WaitForStep | AssertStep,
        run: _Run,
        page: Page,
        browser: FixtureBrowser,
        outcome: StepOutcome,
        *,
        wait: bool,
    ) -> StepOutcome:
        needed = condition.count or 1
        found = await _with_count(
            page, condition, needed, timeout_ms=browser.step_timeout_ms if wait else 0
        )
        _, outcome = await self._found(found, step.fingerprint, True, browser, outcome, run)
        return outcome

    async def _extract(
        self,
        step: ExtractListStep,
        run: _Run,
        page: Page,
        browser: FixtureBrowser,
        outcome: StepOutcome,
    ) -> StepOutcome:
        found = await locators.resolve(
            page,
            step.container_locators,
            exactly_one=False,
            visible=True,
            timeout_ms=browser.step_timeout_ms,
        )
        rows, outcome = await self._found(found, step.fingerprint, True, browser, outcome)
        total = await rows.count()
        if total > MAX_RECORDS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many result rows")
        worst = outcome.rung or 0
        seen: set[str] = set()
        for index in range(total):
            raw, used = await read_row(rows.nth(index), step.fields, browser.step_timeout_ms)
            worst = max(worst, used)
            built: FlightOption | LehoItem
            try:
                if step.record_type == "LehoItem":
                    built = build_leho_item(raw)
                else:
                    built = build_flight_option(
                        raw, observed_at=self._clock.now(), page_url=page.url
                    )
            except (ValueError, ValidationError, ArithmeticError) as exc:
                run.dropped += 1
                run.dropped_fields.update(_bad_fields(exc))
                continue
            leho = isinstance(built, LehoItem)
            key = built.item_id if isinstance(built, LehoItem) else built.offer_id
            if key in seen:
                run.dropped += 1
                run.dropped_fields.add("item_id" if leho else "offer_id")
                continue
            seen.add(key)
            if isinstance(built, LehoItem):
                run.items.append(built)
            else:
                run.records.append(built)
        return outcome.model_copy(update={"rung": worst})

    # --- boundaries ---------------------------------------------------------------------------

    async def _settle(self, page: Page, browser: FixtureBrowser) -> None:
        # A page that never idles is judged by what it did, not by the wait.
        with suppress(Error):
            await page.wait_for_load_state("networkidle", timeout=browser.settle_timeout_ms)

    @staticmethod
    def _check_boundary(browser: FixtureBrowser, workflow: Workflow) -> None:
        if NAVIGATION_BLOCKED in browser.boundary_events:
            # Only a live session records it: the site sent the reader to another host (its
            # sign-in provider). Nothing was read from there; the owner signs in again.
            raise SiteStopped(SiteStop.SIGNED_OUT, _SIGNED_OUT)
        if browser.boundary_events:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "page attempted an operation outside the approved routes",
            )
        if not set(browser.hosts_seen) <= set(workflow.approved_hosts):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "page contacted an unapproved host")

    @staticmethod
    def _check_location(page: Page, workflow: Workflow) -> None:
        """After every step the tab must still be on an approved host and path."""
        url = urlsplit(page.url)
        if (
            url.scheme != "https"
            or url.hostname not in workflow.approved_hosts
            or url.port is not None
            or url.username is not None
            or not path_allowed(workflow.approved_path_templates, url.path)
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "location is outside the approval")

    # --- result -------------------------------------------------------------------------------

    def _result(
        self,
        workflow: Workflow,
        run: _Run,
        failure: Failure | None,
        browser: FixtureBrowser,
        started: datetime,
        elapsed_ms: int,
        *,
        now: datetime,
        observed: bool = True,
    ) -> WorkflowRunResult:
        failed = failure is not None
        stop = (
            WorkflowStop.FAILED
            if failed
            else WorkflowStop.STOPPED_BEFORE_EFFECT
            if run.effect is not None
            else WorkflowStop.COMPLETED
        )
        return WorkflowRunResult.model_validate(
            {
                "run_id": new_id("wfrun"),
                "workflow_id": workflow.workflow_id,
                "version": workflow.version,
                "stop": stop,
                "effect_kind": None if failed else run.effect,
                "failure": failure,
                "stop_reason": run.reason if failed else None,
                "records": () if failed else tuple(run.records),
                "items": () if failed else tuple(run.items),
                "records_dropped": run.dropped,
                "dropped_fields": tuple(sorted(run.dropped_fields)),
                "steps": tuple(run.outcomes),
                "rung_hits": tuple(run.rung_hits),
                "drift_steps": tuple(run.drift),
                "navigations": browser.navigations,
                "hosts_contacted": sanitize_hosts(browser.hosts_seen) if observed else (),
                "started_at": started,
                "finished_at": now,
                "elapsed_ms": elapsed_ms,
            }
        )


def _compare(stored: str | None, observed: str | None) -> FingerprintState:
    if observed is None:
        return FingerprintState.UNAVAILABLE
    if stored is None:
        return FingerprintState.UNRECORDED
    return FingerprintState.MATCH if stored == observed else FingerprintState.DRIFT


async def _with_count(
    page: Page, condition: Postcondition, needed: int, *, timeout_ms: int
) -> Resolution:
    """A postcondition holds when some rung finds `needed` elements (the first one visible)."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for rung, spec in enumerate(condition.locators):
            try:
                found = locators.build(page, spec)
                if await found.count() >= needed and await found.first.is_visible():
                    return Resolution(found, rung, rung + 1)
            except Error:
                continue
        if time.monotonic() >= deadline:
            return Resolution(None, None, len(condition.locators))
        await sleep(0.05)


async def read_row(
    row: Locator, bindings: tuple[FieldBinding, ...], timeout_ms: int
) -> tuple[dict[str, str | None], int]:
    """Raw text for each bound field of one record, and the highest rung any field needed."""
    raw: dict[str, str | None] = {}
    worst = 0
    for binding in bindings:
        target = row
        if binding.locators:
            found = await locators.resolve(
                row, binding.locators, exactly_one=True, visible=False, timeout_ms=0
            )
            if found.locator is None or found.rung is None:
                raw[binding.field] = None
                continue
            worst = max(worst, found.rung)
            target = found.locator
        try:
            if binding.attribute is not None:
                text = await target.get_attribute(binding.attribute, timeout=timeout_ms)
            else:
                text = await target.inner_text(timeout=timeout_ms)
        except Error:
            text = None
        raw[binding.field] = None if text is None else text[:MAX_TEXT]
    return raw, worst


def _bad_fields(exc: Exception) -> set[str]:
    """Names of the fields that made a row invalid. Names only: the values are not recorded."""
    if isinstance(exc, ValidationError):
        names = {str(err["loc"][-1]) for err in exc.errors() if err["loc"]}
    elif isinstance(exc, ArithmeticError):
        names = set()
    else:
        match = _FIELD_NAME.match(str(exc))
        names = {match.group(0)} if match else set()
    # Money reports its own member names; the page field behind them is the price.
    known = FLIGHT_FIELDS | LEHO_FIELDS
    return {"price_minor" if name == "amount_minor" else name for name in names} & known
