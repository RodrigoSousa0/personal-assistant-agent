"""The flight workflow that ships with the repository, for the synthetic `site_a` (D6.8).

A workflow is data the owner approves exactly (hosts, path templates, outbound fields, steps and
a payload hash). Until now only tests could produce an approved one, so even a fixture run of
`john run` ended with "no approved flight workflow". This module is the one place the bundled
definition lives:

- fixture mode approves it when the process starts (`approve_bundled_flights`), because nothing
  in fixture mode is real: the site is a synthetic page served from the repository;
- personal mode never approves it by itself. The owner runs `john workflow seed`, which stores it
  as a candidate and shows the approval page; approving is the owner's own second step (or
  `--approve`, the owner's own flag on that same command).

Discovery stays off everywhere: the ladder serves an approved workflow or says there is none.
"""

from __future__ import annotations

from pa.browser.fixtures.sites import SITE_A_HOST
from pa.core.canonical import payload_hash
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.workflows.model import (
    ExtractListStep,
    FieldBinding,
    GotoStep,
    Locator,
    LocatorKind,
    Workflow,
    WorkflowState,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

__all__ = [
    "BUNDLED_FLIGHTS_ID",
    "approve_bundled_flights",
    "bundled_flights_workflow",
    "is_bundled",
    "seed_bundled_flights",
]

BUNDLED_FLIGHTS_ID = "flights_a"
_OUTBOUND = ("arrival_airport", "currency", "departure_airport", "outbound_date")
_TEMPLATE = (
    "/search?from={departure_airport}&to={arrival_airport}&date={outbound_date}&currency={currency}"
)


def _testid(value: str) -> Locator:
    return Locator(kind=LocatorKind.TEST_ID, value=value)


def _css(value: str) -> Locator:
    return Locator(kind=LocatorKind.CSS, value=value)


def _bind(
    field: str, *ladder: Locator, attribute: str | None = None, on_container: bool = False
) -> FieldBinding:
    if on_container:
        return FieldBinding(field=field, locators=(), source="attribute", attribute=attribute)
    if attribute is not None:
        return FieldBinding(field=field, locators=ladder, source="attribute", attribute=attribute)
    return FieldBinding(field=field, locators=ladder)


def bundled_flights_workflow() -> Workflow:
    """Route-first on `site_a`: a templated search URL, then the list of offers. Two steps."""
    fields = (
        _bind("offer_id", attribute="data-offer-id", on_container=True),
        _bind("provider", _testid("provider"), _css(".provider")),
        _bind("departure_airport", _testid("departure-airport"), _css(".from")),
        _bind("arrival_airport", _testid("arrival-airport"), _css(".to")),
        _bind("departure_at", _testid("departure"), _css("time.dep"), attribute="datetime"),
        _bind("arrival_at", _testid("arrival"), _css("time.arr"), attribute="datetime"),
        _bind("price_minor", _testid("price"), _css(".price"), attribute="data-minor"),
        _bind("currency", _testid("currency"), _css(".ccy")),
        _bind("stops", _testid("stops"), _css(".stops")),
        _bind("duration_minutes", _testid("duration-minutes"), _css(".mins")),
        _bind("fare_conditions", _testid("fare"), _css(".fare")),
        _bind("baggage", _testid("baggage"), _css(".bag")),
    )
    return Workflow(
        workflow_id=BUNDLED_FLIGHTS_ID,
        version=1,
        parent_version=None,
        task_family="flight_search",
        site_key="site_a",
        approved_hosts=(SITE_A_HOST,),
        approved_path_templates=(_TEMPLATE,),
        outbound_fields=_OUTBOUND,
        steps=(
            GotoStep(host=SITE_A_HOST, path_template=_TEMPLATE),
            ExtractListStep(
                container_locators=(_testid("flight-offer"), _css("li.offer")), fields=fields
            ),
        ),
    )


def is_bundled(stored: StoredWorkflow) -> bool:
    """Whether a stored version is exactly the workflow that ships: same payload hash as the
    definition above. `flights_a` version 1 may already exist in the owner's database as
    something else (an earlier, edited or discovered candidate); approving that under the word
    "bundled" would approve a workflow nobody reviewed as the shipped one."""
    return stored.payload_hash == payload_hash(bundled_flights_workflow())


def seed_bundled_flights(workflows: WorkflowStore, ctx: TrustedContext) -> StoredWorkflow:
    """Store the bundled workflow as a candidate for the owner to approve, or return the version
    already stored (running the verb again changes nothing). A candidate never runs."""
    definition = bundled_flights_workflow()
    stored = workflows.get(ctx, definition.workflow_id, definition.version)
    return stored if stored is not None else workflows.save_candidate(ctx, definition)


def approve_bundled_flights(workflows: WorkflowStore, ctx: TrustedContext) -> bool:
    """Fixture mode only: approve the bundled workflow if no flight workflow is approved yet.
    True when this call approved it.

    The refusal for another mode is here as well as at the call site, so a wiring mistake cannot
    approve a workflow on a real owner's behalf. The approval is made under an owner-channel
    context because it is the fixture-mode stand-in for the owner's `john workflow approve`."""
    if ctx.mode is not RuntimeMode.FIXTURE:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "the bundled workflow is approved in fixture mode only"
        )
    definition = bundled_flights_workflow()
    if workflows.approved_for_family(ctx, definition.task_family, definition.site_key):
        return False
    owner = issue_trusted_context(ctx.owner_id, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    stored = seed_bundled_flights(workflows, owner)
    if stored.state is not WorkflowState.CANDIDATE or not is_bundled(stored):
        return False  # retired by the owner, or not the shipped definition: not approved here
    workflows.approve(
        owner,
        stored.workflow.workflow_id,
        stored.workflow.version,
        expected_hash=stored.payload_hash,
    )
    return True
