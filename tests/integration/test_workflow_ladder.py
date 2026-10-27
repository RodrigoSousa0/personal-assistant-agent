"""The cheapest-first ladder, workflow memory and first-run versus nth-run cost (D5.6b).

Requests find workflows by retrieval over the `workflow` corpus and every request ends in a ladder
record. Browser tests use real headless Edge over the synthetic sites and skip without it, like
the D5.6a replay tests; the labeller is a scripted `FunctionModel`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from pa.browser.fixtures import sites
from pa.browser.fixtures.sites import FixtureSite
from pa.core.canonical import content_hash, payload_hash
from pa.core.results import ErrorCategory, PaError
from pa.workflows.ladder import LadderOutcome, LadderRequest, WaitingForDemonstrations
from pa.workflows.memory import WorkflowHit, build_query
from pa.workflows.model import LadderOutcomeKind, Rung, Workflow, WorkflowState
from tests.integration.test_workflow_discovery import (
    SITE_E_HOST,
    World,
    approve,
    browser_only,
    label_session,
    make_world,
    site_d,
    site_e,
    sql,
)
from tests.integration.workflow_support import (
    OTHER,
    SEARCH,
    ctx,
    workflow_a,
    workflow_b,
)

PHRASES = (
    "find me the cheapest plane tickets from Brussels to Lisbon for the twentieth",
    "compare airfare prices for a trip to Lisbon",
    "search flights",
)


def request(site_key: str, phrase: str = PHRASES[0]) -> LadderRequest:
    return LadderRequest(
        task_family="flight_search", site_key=site_key, phrase=phrase, search=SEARCH
    )


async def serve(
    world: World,
    site_key: str,
    site: FixtureSite,
    *,
    phrase: str = PHRASES[0],
    discover: bool = False,
    mode: str = "good",
) -> LadderOutcome:
    session = label_session(world.clock, mode)[0] if discover else None
    # Discovery and replay use browsers with separate profiles; each request needs only one.
    browser = world.discovery_browser if discover else world.env.browser
    async with browser:
        return await world.ladder.serve(
            ctx(),
            request(site_key, phrase),
            browser=browser,
            site=site,
            labeller=session,
            discovery_allowed=discover,
        )


def seed(world: World, *workflows: Workflow) -> None:
    """Approve hand-authored fixture workflows without a browser, through the owner's approval."""
    for workflow in workflows:
        stored = world.env.workflows.save_candidate(ctx(), workflow)
        world.approvals.approve(
            ctx(), stored.workflow.workflow_id, stored.workflow.version, stored.payload_hash
        )


def ladder_rows(world: World) -> list[dict[str, object]]:
    return [
        {
            "rungs": [r.value for r in rec.rungs_tried],
            "final": rec.final_rung.value,
            "outcome": rec.outcome.value,
            "calls": rec.model_calls,
        }
        for rec in world.env.workflows.ladder_requests(ctx())
    ]


# --- Workflow memory (no browser) -------------------------------------------------------------


@pytest.mark.parametrize("phrase", PHRASES)
def test_a_request_phrased_differently_retrieves_the_approved_workflow_of_its_site(
    tmp_path: Path, phrase: str
) -> None:
    """Acceptance 6, first half: the same family and site, other words."""
    world = make_world(tmp_path)
    seed(world, workflow_a(), workflow_b())
    for site_key, workflow_id in (("site_a", "flights_a"), ("site_b", "flights_b")):
        hits = world.memory.search(
            ctx(), task_family="flight_search", site_key=site_key, phrase=phrase
        )
        assert hits and hits[0].workflow_id == workflow_id
    # No site named: both are nominees, so a related workflow can be found for re-parameterising.
    both = world.memory.search(ctx(), task_family="flight_search", site_key=None, phrase=phrase)
    assert {h.workflow_id for h in both} == {"flights_a", "flights_b"}


def test_the_retrieval_query_is_at_most_eight_words_family_first() -> None:
    query = build_query("flight_search", "site_a", " ".join(f"word{n}" for n in range(30)))
    words = query.split()
    assert (
        len(words) == 8 and words[:2] == ["flight", "search"] and "site" in words and "a" in words
    )
    assert build_query("flight_search", None, "THE of me!!") == "flight search"


def test_a_retired_workflow_is_no_longer_retrieved(tmp_path: Path) -> None:
    """Acceptance 6, second half."""
    world = make_world(tmp_path)
    seed(world, workflow_a())

    def find() -> tuple[WorkflowHit, ...]:
        return world.memory.search(
            ctx(), task_family="flight_search", site_key="site_a", phrase=PHRASES[0]
        )

    assert [h.workflow_id for h in find()] == ["flights_a"]
    world.approvals.retire(ctx(), "flights_a", 1)
    assert find() == ()
    assert (
        sql(world.env, "SELECT count(*) FROM retrieval_chunks WHERE corpus = 'workflow'")[0][0] == 0
    )
    # Retiring again, or a workflow that was never indexed, leaves the corpus as it was.
    world.approvals.retire(ctx(), "flights_a", 1)
    assert find() == ()


def test_the_next_approved_version_replaces_the_text_and_never_adds_a_second_entry(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    seed(world, workflow_a())
    seed(world, workflow_a(version=2, parent=1))
    chunks = sql(world.env, "SELECT source_ref FROM retrieval_chunks WHERE corpus = 'workflow'")
    assert [row[0] for row in chunks] == ["workflow:flights_a"]
    assert [
        h.workflow_id
        for h in world.memory.search(
            ctx(), task_family="flight_search", site_key="site_a", phrase="flights"
        )
    ] == ["flights_a"]


def test_workflow_memory_is_owner_scoped_and_sync_heals_an_unindexed_approval(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    stored = world.env.workflows.save_candidate(ctx(), workflow_a())
    # Approved straight in the store, as after a crash between approval and indexing.
    world.env.workflows.approve(ctx(), "flights_a", 1, expected_hash=stored.payload_hash)
    args = {"task_family": "flight_search", "site_key": "site_a", "phrase": "flights"}
    assert world.memory.search(ctx(), **args) == ()
    world.memory.sync(ctx())
    assert [h.workflow_id for h in world.memory.search(ctx(), **args)] == ["flights_a"]
    assert world.memory.search(ctx(OTHER), **args) == ()  # another owner's corpus is empty
    world.env.workflows.retire(ctx(), "flights_a", 1)  # retired behind the index's back
    world.memory.sync(ctx())
    assert world.memory.search(ctx(), **args) == ()


# --- The ladder -------------------------------------------------------------------------------


@pytest.mark.anyio
@browser_only
async def test_discovery_serves_the_first_request_and_approved_replay_the_next_with_no_model(
    tmp_path: Path,
) -> None:
    """Acceptance 2 and the discovery half of 7."""
    world = make_world(tmp_path)
    first = await serve(world, "site_a", sites.site_a(), discover=True)
    assert first.kind is LadderOutcomeKind.CANDIDATE_CREATED and first.records == ()
    assert first.rungs_tried == (
        Rung.REPLAY, Rung.REPARAMETERISE, Rung.REGISTERED_SOURCE, Rung.OWNER_DEMONSTRATION,
        Rung.DISCOVERY,
    )  # fmt: skip
    assert first.rung is Rung.DISCOVERY and first.model_calls == 1 <= 3
    assert first.input_tokens > 0 and first.candidate is not None
    candidate = first.candidate
    assert candidate.state is WorkflowState.CANDIDATE
    # Until the owner approves that exact hash, the same request cannot be served by it.
    waiting = await serve(world, "site_a", sites.site_a())
    assert waiting.kind is LadderOutcomeKind.WAITING_FOR_OWNER and waiting.records == ()
    approve(world, candidate)
    # The next request, in other words, is served by rung 1 with no model call at all.
    site = sites.site_a()
    nth = await serve(world, "site_a", site, phrase=PHRASES[1])
    assert nth.kind is LadderOutcomeKind.SERVED and nth.rung is Rung.REPLAY
    assert nth.rungs_tried == (Rung.REPLAY,)
    assert nth.model_calls == 0 and nth.input_tokens == nth.output_tokens == 0
    assert nth.run is not None and nth.run.model_calls == 0 and nth.run.failure is None
    assert [o.offer_id for o in nth.records] == ["FX-101", "FX-102", "FX-103"]
    assert len(site.served) == 1  # the one URL code built from the template
    # Every request left a ladder record with its rung and cost; discovery is the only spender.
    rows = world.env.workflows.ladder_requests(ctx())
    assert [(r.final_rung, r.outcome, r.model_calls) for r in rows] == [
        (Rung.DISCOVERY, LadderOutcomeKind.CANDIDATE_CREATED, 1),
        (Rung.OWNER_DEMONSTRATION, LadderOutcomeKind.WAITING_FOR_OWNER, 0),
        (Rung.REPLAY, LadderOutcomeKind.SERVED, 0),
    ]
    assert rows[0].candidate_hash == candidate.payload_hash and rows[0].input_tokens > 0
    assert rows[2].workflow_id == "flight_search_site_a" and rows[2].records_returned == 3
    assert rows[2].input_tokens == rows[2].output_tokens == 0 and rows[2].elapsed_ms >= 0


@pytest.mark.anyio
@browser_only
async def test_the_ladder_stores_the_phrase_as_a_hash_and_a_length_never_as_text(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    phrase = "find flights to Lisbon for the Garcia wedding"
    await serve(world, "site_a", sites.site_a(), phrase=phrase)
    (row,) = world.env.workflows.ladder_requests(ctx())
    assert row.phrase_hash == content_hash(phrase) and row.phrase_length == len(phrase)
    assert row.search_hash == payload_hash(SEARCH)
    stored = sql(world.env, "SELECT * FROM workflow_ladder_requests")[0]
    assert "Garcia" not in json.dumps([str(value) for value in tuple(stored)])


@pytest.mark.anyio
@browser_only
async def test_without_an_owner_started_discovery_the_request_waits_for_the_owner(
    tmp_path: Path,
) -> None:
    """Rung 4 is a stub that records the wait; rung 5 needs the owner to start it."""
    demonstrations = WaitingForDemonstrations()
    world = make_world(tmp_path, demonstrations)
    site = sites.site_a()
    outcome = await serve(world, "site_a", site)
    assert outcome.kind is LadderOutcomeKind.WAITING_FOR_OWNER
    assert outcome.rung is Rung.OWNER_DEMONSTRATION and outcome.model_calls == 0
    assert site.served == [] and site.refused == []  # nothing was opened
    assert demonstrations.waiting == [outcome.request_id]
    assert sql(world.env, "SELECT count(*) FROM workflows")[0][0] == 0


@pytest.mark.anyio
@browser_only
async def test_a_related_site_gets_a_candidate_at_rung_two_never_an_approved_workflow(
    tmp_path: Path,
) -> None:
    """Acceptance 7, second half."""
    world = make_world(tmp_path)
    discovered = await serve(world, "site_a", sites.site_a(), discover=True)
    assert discovered.candidate is not None
    approve(world, discovered.candidate)
    served = await serve(world, "site_e", site_e())
    assert served.kind is LadderOutcomeKind.CANDIDATE_CREATED and served.records == ()
    assert served.rung is Rung.REPARAMETERISE
    assert served.rungs_tried == (Rung.REPLAY, Rung.REPARAMETERISE)
    assert served.model_calls == 0 and served.run is None
    clone = served.candidate
    assert clone is not None and clone.state is WorkflowState.CANDIDATE
    assert clone.workflow.site_key == "site_e" and clone.workflow.approved_hosts == (SITE_E_HOST,)
    assert clone.workflow.workflow_id == "flight_search_site_e"
    assert [step.op for step in clone.workflow.steps] == ["goto", "extract_list"]
    shown = world.approvals.show(ctx(), clone.workflow.workflow_id, clone.workflow.version)
    assert (
        "origin: reparameterised from flight_search_site_a version 1, not yet tested on this site"
    ) in shown
    assert "fingerprint: none (unproven)" in shown  # the source's fingerprint was cleared
    (derived,) = [r for r in world.env.workflows.ladder_requests(ctx()) if r.derived_from_id]
    assert (derived.derived_from_id, derived.derived_from_version) == (
        "flight_search_site_a",
        1,
    )
    # Not runnable, not retrievable, and not in the approved index until the owner says so.
    assert (
        world.memory.search(
            ctx(), task_family="flight_search", site_key="site_e", phrase="flights"
        )[0].workflow_id
        == "flight_search_site_a"
    )
    with pytest.raises(PaError) as refused:
        world.env.workflows.load_runnable(ctx(), clone.workflow.workflow_id)
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    again = await serve(world, "site_e", site_e())  # the same candidate, not a second version
    assert again.candidate is not None and again.candidate.payload_hash == clone.payload_hash
    # Approved by its hash, it replays on the other host with no model, on the cloned bindings.
    approve(world, clone)
    third = await serve(world, "site_e", site_e())
    assert third.kind is LadderOutcomeKind.SERVED and third.rung is Rung.REPLAY
    assert third.model_calls == 0 and len(third.records) == 3
    assert {r.page_url.split("/")[2] for r in third.records} == {SITE_E_HOST}
    rows = ladder_rows(world)
    assert [row["final"] for row in rows] == [
        "discovery", "reparameterise", "reparameterise", "replay"
    ]  # fmt: skip
    assert all(row["calls"] == 0 for row in rows[1:])


@pytest.mark.anyio
@browser_only
async def test_a_failed_discovery_is_recorded_with_its_cost_and_its_category(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    outcome = await serve(world, "site_a", sites.site_a(), discover=True, mode="url")
    assert outcome.kind is LadderOutcomeKind.FAILED and outcome.candidate is None
    assert outcome.failure is not None
    assert outcome.failure.category is ErrorCategory.VERIFIER_FAILED
    assert outcome.rung is Rung.DISCOVERY and outcome.model_calls == 1
    (row,) = world.env.workflows.ladder_requests(ctx())
    assert row.failure is not None and row.failure.category is ErrorCategory.VERIFIER_FAILED
    assert row.model_calls == 1 and row.candidate_hash is None


@pytest.mark.anyio
@browser_only
async def test_a_stale_index_row_for_a_retired_workflow_never_replays(tmp_path: Path) -> None:
    """Retrieval only nominates: what runs is what the store says is approved."""
    world = make_world(tmp_path)
    seed(world, workflow_a())
    # Retired behind the index's back, so retrieval still nominates it.
    world.env.workflows.retire(ctx(), "flights_a", 1)
    assert world.memory.search(
        ctx(), task_family="flight_search", site_key="site_a", phrase="flights"
    )
    site = sites.site_a()
    outcome = await serve(world, "site_a", site)
    assert outcome.kind is LadderOutcomeKind.WAITING_FOR_OWNER and outcome.run is None
    assert site.served == []
    assert world.env.workflows.runs(ctx(), "flights_a") == ()


@pytest.mark.anyio
async def test_a_request_for_an_unregistered_site_is_refused_before_anything_is_tried(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    with pytest.raises(PaError) as refused:
        await world.ladder.serve(
            ctx(),
            request("site_unknown"),
            browser=world.env.browser,
            site=sites.site_a(),
        )
    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert world.env.workflows.ladder_requests(ctx()) == ()


@pytest.mark.anyio
@browser_only
async def test_a_failed_replay_is_not_served_and_falls_to_the_next_rung(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    seed(world, workflow_a())
    broken = FixtureSite(sites.SITE_A_HOST, {})
    outcome = await serve(world, "site_a", broken)
    assert outcome.run is not None and outcome.run.failure is not None
    assert outcome.kind is LadderOutcomeKind.WAITING_FOR_OWNER and outcome.records == ()
    (row,) = world.env.workflows.ladder_requests(ctx())
    assert row.workflow_id == "flights_a" and row.rungs_tried[0] is Rung.REPLAY
    assert row.final_rung is Rung.OWNER_DEMONSTRATION


# --- First run versus nth run -----------------------------------------------------------------


@pytest.mark.anyio
@browser_only
@pytest.mark.parametrize(
    ("site_key", "site_factory", "expected_steps"),
    [
        ("site_a", sites.site_a, 2),
        ("site_b", sites.site_b, 2),  # the form's results URL became a route
        ("site_d", site_d, 7),  # no route: fill, fill, fill, click, wait, read
    ],
)
async def test_first_run_costs_model_calls_and_tokens_the_nth_run_costs_none(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    site_key: str,
    site_factory: Callable[[], FixtureSite],
    expected_steps: int,
) -> None:
    world = make_world(tmp_path)
    first = await serve(world, site_key, site_factory(), discover=True)
    assert first.candidate is not None
    approve(world, first.candidate)
    nth = [await serve(world, site_key, site_factory(), phrase=p) for p in PHRASES * 2]
    assert first.model_calls >= 1 and first.input_tokens > 0
    for outcome in nth:
        assert outcome.kind is LadderOutcomeKind.SERVED and outcome.rung is Rung.REPLAY
        assert outcome.model_calls == 0 and outcome.input_tokens == outcome.output_tokens == 0
        assert outcome.run is not None and len(outcome.run.steps) == expected_steps
        assert len(outcome.records) == 3
    mean_ms = sum(o.elapsed_ms for o in nth) / len(nth)
    with capsys.disabled():
        sys.stdout.write(
            f"\nCOST {site_key}: first run (discovery) model_calls={first.model_calls} "
            f"input_tokens={first.input_tokens} output_tokens={first.output_tokens} "
            f"elapsed_ms={first.elapsed_ms} | nth run (replay, {len(nth)} runs) model_calls=0 "
            f"tokens=0 steps={expected_steps} mean_elapsed_ms={mean_ms:.0f} "
            f"max_elapsed_ms={max(o.elapsed_ms for o in nth)}\n"
        )
