"""Synthetic workflows for the three fixture sites, and the helpers that publish them.

Workflows are authored here as data (D5.6b will distil them from traces). Fingerprints are the
hashes the interpreter observes on a first, unfingerprinted run: `publish` approves v1 without
them, runs it once, and approves v2 with the observed fingerprints, the way an owner approval
would pin the page regions that were seen.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pa.browser.driver import FixtureBrowser
from pa.browser.fixtures.sites import (
    SITE_A_HOST,
    SITE_B_HOST,
    SITE_C_HOST,
    FixtureSite,
)
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.models import (
    FlightSearch,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.codec import to_text
from pa.db.store import Store, open_store
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.model import (
    ClickStep,
    ExtractListStep,
    FieldBinding,
    FillStep,
    GotoStep,
    Locator,
    LocatorKind,
    Postcondition,
    PostconditionKind,
    SelectStep,
    UseStep,
    WaitForStep,
    Workflow,
    WorkflowRole,
    WorkflowRunResult,
    WorkflowStop,
)
from pa.workflows.store import WorkflowStore

T0 = datetime(2026, 10, 26, 9, tzinfo=UTC)
OWNER = OwnerId("owner_wf_a")
OTHER = OwnerId("owner_wf_b")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
EDGE_AVAILABLE = EDGE.exists()

SEARCH = FlightSearch(
    departure_airport="BRU",
    arrival_airport="LIS",
    outbound_date=date(2026, 12, 20),
    currency="EUR",
    max_stops=1,
    max_minor=20000,
)


def ctx(owner: OwnerId = OWNER, channel: TrustedChannel = TrustedChannel.FIXTURE) -> TrustedContext:
    return issue_trusted_context(owner, channel, RuntimeMode.FIXTURE)


def make_store(tmp_path: Path) -> Store:
    store = open_store(tmp_path / "pa.db")
    with store.writer.transaction() as conn:
        for owner in (OWNER, OTHER):
            conn.execute(
                "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (owner, to_text(T0))
            )
    return store


# --- Locator and binding shorthands -----------------------------------------------------------


def role(role_name: str, name: str) -> Locator:
    return Locator(kind=LocatorKind.ROLE, value=role_name, name=name)


def label(text: str) -> Locator:
    return Locator(kind=LocatorKind.LABEL, value=text)


def by_testid(value: str) -> Locator:
    return Locator(kind=LocatorKind.TEST_ID, value=value)


def css(value: str) -> Locator:
    return Locator(kind=LocatorKind.CSS, value=value)


def bind(
    field: str, *ladder: Locator, attribute: str | None = None, on_container: bool = False
) -> FieldBinding:
    if on_container:
        return FieldBinding(field=field, locators=(), source="attribute", attribute=attribute)
    if attribute is not None:
        return FieldBinding(field=field, locators=ladder, source="attribute", attribute=attribute)
    return FieldBinding(field=field, locators=ladder)


# --- The three workflows ----------------------------------------------------------------------

OUTBOUND = ("arrival_airport", "currency", "departure_airport", "outbound_date")


def workflow_a(version: int = 1, parent: int | None = None) -> Workflow:
    """Route-first: a templated search URL, then the list. Two steps."""
    fields = (
        bind("offer_id", attribute="data-offer-id", on_container=True),
        bind("provider", by_testid("provider"), css(".provider")),
        bind("departure_airport", by_testid("departure-airport"), css(".from")),
        bind("arrival_airport", by_testid("arrival-airport"), css(".to")),
        bind("departure_at", by_testid("departure"), css("time.dep"), attribute="datetime"),
        bind("arrival_at", by_testid("arrival"), css("time.arr"), attribute="datetime"),
        bind("price_minor", by_testid("price"), css(".price"), attribute="data-minor"),
        bind("currency", by_testid("currency"), css(".ccy")),
        bind("stops", by_testid("stops"), css(".stops")),
        bind("duration_minutes", by_testid("duration-minutes"), css(".mins")),
        bind("fare_conditions", by_testid("fare"), css(".fare")),
        bind("baggage", by_testid("baggage"), css(".bag")),
    )
    template = (
        "/search?from={departure_airport}&to={arrival_airport}"
        "&date={outbound_date}&currency={currency}"
    )
    return Workflow(
        workflow_id="flights_a",
        version=version,
        parent_version=parent,
        task_family="flight_search",
        site_key="site_a",
        approved_hosts=(SITE_A_HOST,),
        approved_path_templates=(template,),
        outbound_fields=OUTBOUND,
        steps=(
            GotoStep(host=SITE_A_HOST, path_template=template),
            ExtractListStep(
                container_locators=(by_testid("flight-offer"), css("li.offer")), fields=fields
            ),
        ),
    )


def workflow_b(
    version: int = 1, parent: int | None = None, *, with_select: bool = False
) -> Workflow:
    """No route to template: fill the form and click. Seven steps (eight with a select)."""
    cell = {
        "provider": ".c-provider",
        "departure_airport": ".c-from",
        "arrival_airport": ".c-to",
        "currency": ".c-ccy",
        "stops": ".c-stops",
        "duration_minutes": ".c-mins",
        "fare_conditions": ".c-fare",
        "baggage": ".c-bag",
    }
    fields = (
        bind("offer_id", attribute="data-offer-id", on_container=True),
        *(bind(name, css(selector)) for name, selector in cell.items()),
        bind("departure_at", css(".c-dep time"), attribute="datetime"),
        bind("arrival_at", css(".c-arr time"), attribute="datetime"),
        bind("price_minor", css(".c-price"), attribute="data-minor"),
    )
    steps: list[GotoStep | FillStep | SelectStep | ClickStep | WaitForStep | ExtractListStep] = [
        GotoStep(host=SITE_B_HOST, path_template="/"),
        FillStep(locators=(label("From"), by_testid("origin")), input_field="departure_airport"),
        FillStep(locators=(label("To"), by_testid("destination")), input_field="arrival_airport"),
        FillStep(
            locators=(label("Departure date"), by_testid("depart")), input_field="outbound_date"
        ),
    ]
    if with_select:
        steps.append(
            SelectStep(
                locators=(label("Currency"), by_testid("currency-select")), input_field="currency"
            )
        )
    steps += [
        ClickStep(locators=(role("button", "Search flights"), by_testid("search-submit"))),
        WaitForStep(
            postcondition=Postcondition(
                kind=PostconditionKind.VISIBLE,
                locators=(by_testid("results-table"), css("table.results")),
            )
        ),
        ExtractListStep(
            container_locators=(by_testid("offer-row"), css("table.results tbody tr")),
            fields=fields,
        ),
    ]
    return Workflow(
        workflow_id="flights_b",
        version=version,
        parent_version=parent,
        task_family="flight_search",
        site_key="site_b",
        approved_hosts=(SITE_B_HOST,),
        approved_path_templates=("/", "/results"),
        outbound_fields=OUTBOUND if with_select else tuple(f for f in OUTBOUND if f != "currency"),
        steps=tuple(steps),
    )


COOKIE_DECLINE = (
    role("button", "Decline all"),
    by_testid("cookie-decline"),
    css("#cookie-banner button.decline"),
)


def cookie_fragment(version: int = 1, parent: int | None = None) -> Workflow:
    """The shared sub-workflow: decline the cookie banner, then check it went away."""
    return Workflow(
        workflow_id="cookie_decline",
        version=version,
        parent_version=parent,
        role=WorkflowRole.FRAGMENT,
        task_family="flight_search",
        site_key="site_c",
        approved_hosts=(SITE_C_HOST,),
        approved_path_templates=("/flights",),
        output_record=None,
        steps=(ClickStep(locators=COOKIE_DECLINE),),
    )


def use_step(fragment: Workflow) -> UseStep:
    """A `use` step pinned to exactly this fragment version and payload."""
    return UseStep(
        sub_workflow_id=fragment.workflow_id,
        sub_workflow_version=fragment.version,
        sub_payload_hash=fragment.payload_hash,
    )


def workflow_c(
    version: int = 1, parent: int | None = None, fragment: Workflow | None = None
) -> Workflow:
    fields = (
        bind("offer_id", attribute="data-offer", on_container=True),
        bind("provider", css("td.carrier")),
        bind("departure_airport", css("td.orig")),
        bind("arrival_airport", css("td.dest")),
        bind("departure_at", css("td.out time"), attribute="datetime"),
        bind("arrival_at", css("td.in time"), attribute="datetime"),
        bind("price_minor", css("td.total"), attribute="data-price-minor"),
        bind("currency", css("td.cur")),
        bind("stops", css("td.legs")),
        bind("duration_minutes", css("td.mins")),
        bind("fare_conditions", css("td.rules")),
        bind("baggage", css("td.bags")),
    )
    template = "/flights?o={departure_airport}&d={arrival_airport}&day={outbound_date}"
    return Workflow(
        workflow_id="flights_c",
        version=version,
        parent_version=parent,
        task_family="flight_search",
        site_key="site_c",
        approved_hosts=(SITE_C_HOST,),
        approved_path_templates=(template,),
        outbound_fields=("arrival_airport", "departure_airport", "outbound_date"),
        steps=(
            GotoStep(host=SITE_C_HOST, path_template=template),
            use_step(fragment or cookie_fragment()),
            WaitForStep(
                postcondition=Postcondition(
                    kind=PostconditionKind.VISIBLE,
                    locators=(by_testid("fare-table"), css("table.fares")),
                )
            ),
            ExtractListStep(container_locators=(css("table.fares tbody tr.row"),), fields=fields),
        ),
    )


# --- Environment and publishing ---------------------------------------------------------------


@dataclass(slots=True)
class Env:
    store: Store
    workflows: WorkflowStore
    interpreter: WorkflowInterpreter
    clock: VirtualClock
    browser: FixtureBrowser


def make_env(tmp_path: Path) -> Env:
    store = make_store(tmp_path)
    clock = VirtualClock(T0)
    workflows = WorkflowStore(store, clock)
    return Env(
        store=store,
        workflows=workflows,
        interpreter=WorkflowInterpreter(workflows, clock),
        clock=clock,
        browser=FixtureBrowser(tmp_path / "profile", clock),
    )


def approve(env: Env, workflow: Workflow, owner: OwnerId = OWNER) -> Workflow:
    stored = env.workflows.save_candidate(ctx(owner), workflow)
    env.workflows.approve(
        ctx(owner), workflow.workflow_id, workflow.version, expected_hash=stored.payload_hash
    )
    return workflow


def _pinned(
    workflow: Workflow, observed: list[str | None], fragments: tuple[Workflow, ...] = ()
) -> Workflow:
    """The same workflow at the next version with the observed fingerprints filled in, and each
    `use` step pinned to the fragment version that is approved alongside it."""
    steps = []
    queue = iter(observed)
    by_id = {f.workflow_id: f for f in fragments}
    for step in workflow.steps:
        if isinstance(step, UseStep):
            steps.append(use_step(by_id[step.sub_workflow_id]) if by_id else step)
            continue
        digest = next(queue)
        if digest is not None and hasattr(step, "fingerprint"):
            step = step.model_copy(update={"fingerprint": digest})
        steps.append(step)
    return workflow.model_copy(
        update={
            "version": workflow.version + 1,
            "parent_version": workflow.version,
            "steps": tuple(steps),
        }
    )


async def publish(
    env: Env,
    workflow: Workflow,
    site: FixtureSite,
    fragments: tuple[Workflow, ...] = (),
    search: FlightSearch = SEARCH,
) -> tuple[Workflow, tuple[Workflow, ...]]:
    """Approve v1, run it once to observe fingerprints, approve v2 with them. Returns v2s."""
    for fragment in fragments:
        approve(env, fragment)
    approve(env, workflow)
    first = await env.interpreter.run(
        ctx(), workflow.workflow_id, search, browser=env.browser, site=site
    )
    return pin_from(env, workflow, fragments, first)


def describe_run(result: WorkflowRunResult, browser: FixtureBrowser | None = None) -> str:
    """A content-free account of a run for an assertion message: why it stopped, where, how long.

    The first run of `publish` decides every later assertion in a test, and a hosted runner gave
    only "StopIteration" or "stop was FAILED" for it (28 Oct). Page text and URLs are not
    included; the failure message is already content-free by construction.
    """
    failure = result.failure
    steps = ", ".join(
        f"{o.index}:{o.op}:{'ok' if o.ok else (o.category.value if o.category else 'failed')}"
        f"@{o.elapsed_ms}ms"
        for o in result.steps
    )
    parts = [
        f"stop={result.stop.value}",
        f"failure={None if failure is None else f'{failure.category.value}: {failure.message}'}",
        f"steps=[{steps}]",
        f"navigations={result.navigations}",
        f"elapsed_ms={result.elapsed_ms}",
        f"hosts={result.hosts_contacted}",
    ]
    if browser is not None:
        parts.append(f"boundary_events={browser.boundary_events}")
    return "; ".join(parts)


def describe_discovery(result: Any, browser: FixtureBrowser | None = None) -> str:
    """The same for a `DiscoveryResult`: its failure, the closed kind of each failed `goto`, how
    many navigations were served and how long it took. Content-free."""
    failure = result.failure
    parts = [
        f"failure={None if failure is None else f'{failure.category.value}: {failure.message}'}",
        f"navigation_failures={result.navigation_failures}",
        f"navigation_retries={result.navigation_retries}",
        f"navigations={result.navigations}",
        f"elapsed_ms={result.elapsed_ms}",
    ]
    if browser is not None:
        parts.append(f"boundary_events={browser.boundary_events}")
    return "; ".join(parts)


def describe_read(result: Any, browser: FixtureBrowser | None = None) -> str:
    """The same for a `BrowserReadResult` of the named flights and course reads."""
    parts = [f"stop={result.stop.value}", f"explanation={result.explanation!r}"]
    if browser is not None:
        parts.append(f"boundary_events={browser.boundary_events}")
    return "; ".join(parts)


def pin_from(
    env: Env, workflow: Workflow, fragments: tuple[Workflow, ...], first: WorkflowRunResult
) -> tuple[Workflow, tuple[Workflow, ...]]:
    expected = len(workflow.steps) - sum(isinstance(s, UseStep) for s in workflow.steps)
    expected += sum(len(f.steps) for f in fragments)
    assert first.stop is WorkflowStop.COMPLETED and len(first.steps) == expected, (
        f"the unfingerprinted first run of {workflow.workflow_id} v{workflow.version} did not "
        f"observe every step: observed {len(first.steps)} of {expected} planned. "
        + describe_run(first, env.browser)
    )
    seen: dict[str | None, list[str | None]] = {}
    for outcome in first.steps:
        seen.setdefault(outcome.via, []).append(outcome.observed_fingerprint)
    # `use` expands in place, so the parent's own steps are the outcomes with no `via`.
    pinned_fragments = tuple(_pinned(f, seen.get(f.workflow_id, [])) for f in fragments)
    pinned = _pinned(workflow, seen.get(None, []), pinned_fragments)
    for fragment in pinned_fragments:
        approve(env, fragment)
    approve(env, pinned)
    return pinned, pinned_fragments
