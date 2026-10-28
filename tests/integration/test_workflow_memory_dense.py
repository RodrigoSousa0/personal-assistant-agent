"""D5.6e acceptance 1 and 2: workflow memory found by meaning, lexical unchanged (AD-26 item 3).

Under the hybrid profile `WorkflowMemory` shares the process's `ChunkIndex(dense=...)`, so a request
whose words differ from the indexed description still nominates the approved workflow. The fake
embedder's concept table stands in for what a real model knows: it makes no claim about quality.
Retrieval only nominates; the approval, owner and family checks are code and are tested here too.
Synthetic data only; no browser, no model, no network.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.browser.fixtures.sites import SITE_A_HOST
from pa.core.models import TrustedContext
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.workflows.approval import WorkflowApprovals
from pa.workflows.discovery import DiscoveryRunner
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.ladder import (
    LadderOutcome,
    LadderRequest,
    WaitingForDemonstrations,
    WorkflowLadder,
)
from pa.workflows.memory import WorkflowHit, WorkflowMemory, build_query
from pa.workflows.model import LadderOutcomeKind, Rung, Workflow, WorkflowRunResult
from pa.workflows.store import WorkflowStore
from pa.workflows.trace import DiscoveryTarget
from tests.integration.test_run_supervisor import make_rig, running
from tests.integration.workflow_support import (
    OTHER,
    OWNER,
    SEARCH,
    T0,
    Env,
    ctx,
    make_env,
    workflow_a,
    workflow_b,
)

# What the "model" knows: holiday and trip words mean one thing, flight words another. The
# indexed description says "trip" and "travel" (the family's everyday words) but never "holiday".
CONCEPTS = {
    "holiday": "journey",
    "vacation": "journey",
    "trip": "journey",
    "travel": "journey",
    "portugal": "journey",
    "lisbon": "journey",
    "flight": "air",
    "flights": "air",
    "plane": "air",
    "airfare": "air",
}
FAMILY = "holiday_planning"  # a family the workflow lexicon does not know
PARAPHRASE = "holiday in Portugal"


class Rig:
    """One database with a lexical and a hybrid view of the same workflow corpus."""

    def __init__(self, tmp_path: Path) -> None:
        self.env: Env = make_env(tmp_path)
        self.embedder = FakeEmbedder(dimension=1024, concepts=CONCEPTS)
        # A low floor: a bag-of-words cosine against a long description is small by nature.
        self.dense = DenseIndex(
            self.env.store, self.embedder, clock=self.env.clock, min_cosine=0.05
        )
        self.chunks = ChunkIndex(self.env.store, self.dense)
        self.hybrid = WorkflowMemory(
            self.env.store, self.env.workflows, self.env.clock, chunks=self.chunks
        )
        self.lexical = WorkflowMemory(self.env.store, self.env.workflows, self.env.clock)
        self.approvals = WorkflowApprovals(self.env.workflows, self.hybrid)

    def approve(self, workflow: Workflow, owner: TrustedContext | None = None) -> None:
        who = owner or ctx()
        stored = self.env.workflows.save_candidate(who, workflow)
        self.approvals.approve(who, workflow.workflow_id, workflow.version, stored.payload_hash)

    def find(
        self,
        memory: WorkflowMemory,
        phrase: str = PARAPHRASE,
        who: TrustedContext | None = None,
        family: str = FAMILY,
    ) -> tuple[WorkflowHit, ...]:
        return memory.search(who or ctx(), task_family=family, site_key=None, phrase=phrase)

    def count(self, sql: str) -> int:
        with self.env.store.db.reader() as conn:
            return int(conn.execute(sql).fetchone()[0])


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def ids(hits: tuple[WorkflowHit, ...]) -> list[str]:
    return [hit.workflow_id for hit in hits]


# --- Acceptance 1: found by meaning ---------------------------------------------------------


def test_a_paraphrase_finds_the_approved_workflow_only_through_the_dense_lane(rig: Rig) -> None:
    rig.approve(workflow_a())
    # Same words, nothing in common with the description: the lexical lane has no candidate.
    assert rig.find(rig.lexical) == ()
    assert ids(rig.find(rig.hybrid)) == ["flights_a"]
    # The dense lane is what found it, and it has a floor: an unrelated request nominates nothing.
    assert rig.find(rig.hybrid, "quarterly tax return", family="tax_filing") == ()


def test_the_dense_query_carries_the_whole_phrase_and_the_lexical_lane_the_same_eight_words() -> (
    None
):
    phrase = "find me the cheapest plane tickets from Brussels to Lisbon for the twentieth"
    short = build_query("flight_search", "site_a", phrase)
    long = build_query("flight_search", "site_a", phrase, limit=24)
    assert short.split() == long.split()[:8]  # the lexical lane sees exactly today's words
    assert "lisbon" in long.split() and "lisbon" not in short.split()
    assert len(long) <= 256  # ChunkQuery.query is capped


def test_an_embedder_that_is_down_falls_back_to_the_lexical_reference(rig: Rig) -> None:
    rig.approve(workflow_a())
    rig.embedder.available = False
    lexical = rig.lexical.search(
        ctx(), task_family="flight_search", site_key="site_a", phrase="flights"
    )
    hybrid = rig.hybrid.search(
        ctx(), task_family="flight_search", site_key="site_a", phrase="flights"
    )
    assert ids(lexical) == ["flights_a"]
    assert repr(hybrid) == repr(lexical)  # the very result lexical gives, scores included


def test_an_unapproved_retired_or_other_owner_workflow_is_never_nominated(rig: Rig) -> None:
    candidate = rig.env.workflows.save_candidate(ctx(), workflow_a())
    assert candidate.payload_hash
    assert rig.find(rig.hybrid) == ()  # a candidate is not in the corpus
    rig.approve(workflow_b(), ctx(OTHER))
    assert rig.find(rig.hybrid) == ()  # another owner's approved workflow is invisible
    assert ids(rig.find(rig.hybrid, who=ctx(OTHER))) == ["flights_b"]
    rig.approve(workflow_b().model_copy(update={"workflow_id": "flights_mine"}))
    assert ids(rig.find(rig.hybrid)) == ["flights_mine"]
    rig.approvals.retire(ctx(), "flights_mine", 1)
    assert rig.find(rig.hybrid) == ()
    # The retired workflow's chunk and its vector are gone; the other owner's are untouched.
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE owner_id = 'owner_wf_a'") == 0
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id = 'owner_wf_a'") == 0
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id = 'owner_wf_b'") == 1


class NeverRuns:
    async def run(self, *args: object, **kwargs: object) -> WorkflowRunResult:
        raise AssertionError("no nominee here may run")


async def serve_with(rig: Rig, target: DiscoveryTarget, request: LadderRequest) -> LadderOutcome:
    ladder = WorkflowLadder(
        rig.env.workflows,
        rig.hybrid,
        cast(WorkflowInterpreter, NeverRuns()),
        DiscoveryRunner(rig.env.workflows, rig.env.clock),
        rig.env.clock,
        targets={target.site_key: target},
        demonstrations=WaitingForDemonstrations(),
    )
    return await ladder.serve(
        ctx(),
        request,
        browser=cast(FixtureBrowser, object()),
        site=cast(SiteResponder, object()),
    )


def approve_nominee_of_another_site(rig: Rig) -> tuple[str, ...]:
    """An approved route workflow of site_z, and the route templates a target may copy from it."""
    nominee = workflow_a().model_copy(update={"site_key": "site_z"})
    rig.approve(nominee)
    return nominee.approved_path_templates


@pytest.mark.anyio
async def test_a_nominee_of_another_family_is_never_replayed_or_reparameterised(rig: Rig) -> None:
    """Retrieval nominates; code still checks family and approval before use. The nominee is of
    another site than the request's too, and the target has the route to copy, so the site and
    the route are no reason to refuse: only the family check stands between the nominee and a
    re-parameterised candidate (the control below shows the same setup does produce one)."""
    routes = approve_nominee_of_another_site(rig)
    assert ids(rig.find(rig.hybrid)) == ["flights_a"]  # nominated across families
    target = DiscoveryTarget(
        site_key="site_a", host=SITE_A_HOST, task_family=FAMILY, route_templates=routes
    )
    request = LadderRequest(task_family=FAMILY, site_key="site_a", phrase=PARAPHRASE, search=SEARCH)
    outcome = await serve_with(rig, target, request)
    assert outcome.kind is LadderOutcomeKind.WAITING_FOR_OWNER and outcome.records == ()
    assert Rung.REPLAY in outcome.rungs_tried and Rung.REPARAMETERISE in outcome.rungs_tried
    assert outcome.candidate is None
    assert rig.count("SELECT count(*) FROM workflows WHERE state = 'candidate'") == 0


@pytest.mark.anyio
async def test_the_same_nominee_is_reparameterised_when_the_family_does_match(rig: Rig) -> None:
    routes = approve_nominee_of_another_site(rig)
    target = DiscoveryTarget(site_key="site_a", host=SITE_A_HOST, route_templates=routes)
    request = LadderRequest(
        task_family="flight_search", site_key="site_a", phrase="flights", search=SEARCH
    )
    outcome = await serve_with(rig, target, request)
    assert outcome.kind is LadderOutcomeKind.CANDIDATE_CREATED and outcome.candidate is not None
    assert outcome.candidate.workflow.site_key == "site_a"
    assert rig.count("SELECT count(*) FROM workflows WHERE state = 'candidate'") == 1


# --- Acceptance 2: the lexical profile is unchanged -----------------------------------------

# Captured from the code before D5.6e (two owners, two approved workflows each; the second owner's
# are never returned): the ids and the BM25 scores, exactly.
GOLDEN = [
    (
        "site_a",
        "find me the cheapest plane tickets from Brussels to Lisbon for the twentieth",
        "(WorkflowHit(workflow_id='flights_a', rank=1, score=2.743949306059496), "
        "WorkflowHit(workflow_id='flights_b', rank=2, score=1.6384629704167386))",
    ),
    (
        "site_b",
        "compare airfare prices for a trip to Lisbon",
        "(WorkflowHit(workflow_id='flights_b', rank=1, score=2.6721251947266107), "
        "WorkflowHit(workflow_id='flights_a', rank=2, score=1.611221771673347))",
    ),
    (
        None,
        "search flights",
        "(WorkflowHit(workflow_id='flights_b', rank=1, score=0.8849644979761373), "
        "WorkflowHit(workflow_id='flights_a', rank=2, score=0.8654540619088199))",
    ),
    (
        None,
        "holiday in Portugal",
        "(WorkflowHit(workflow_id='flights_b', rank=1, score=0.6333411855869568), "
        "WorkflowHit(workflow_id='flights_a', rank=2, score=0.6156862266286133))",
    ),
    (
        "site_a",
        "",
        "(WorkflowHit(workflow_id='flights_a', rank=1, score=2.0185676452397643), "
        "WorkflowHit(workflow_id='flights_b', rank=2, score=0.9052299145911418))",
    ),
]


def test_the_lexical_profile_results_are_byte_identical_to_before(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    memory = WorkflowMemory(env.store, env.workflows, env.clock)  # no dense index: today's call
    approvals = WorkflowApprovals(env.workflows, memory)
    for owner in (ctx(), ctx(OTHER)):
        for workflow in (workflow_a(), workflow_b()):
            if owner.owner_id == OTHER:
                workflow = workflow.model_copy(update={"workflow_id": workflow.workflow_id + "_o"})
            stored = env.workflows.save_candidate(owner, workflow)
            approvals.approve(owner, workflow.workflow_id, workflow.version, stored.payload_hash)
    for site, phrase, expected in GOLDEN:
        found = memory.search(ctx(), task_family="flight_search", site_key=site, phrase=phrase)
        assert repr(found) == expected, (site, phrase)


def test_a_chunk_index_without_a_dense_lane_is_the_lexical_profile(tmp_path: Path) -> None:
    """The supervisor hands over its index, which is None under the lexical profile; an index
    that has no dense lane behaves as no index at all."""
    env = make_env(tmp_path)
    plain = WorkflowMemory(env.store, env.workflows, env.clock)
    shared = WorkflowMemory(env.store, env.workflows, env.clock, chunks=ChunkIndex(env.store))
    approvals = WorkflowApprovals(env.workflows, plain)
    stored = env.workflows.save_candidate(ctx(), workflow_a())
    approvals.approve(ctx(), "flights_a", 1, stored.payload_hash)
    args = {"task_family": "flight_search", "site_key": "site_a", "phrase": "flights"}
    assert repr(shared.search(ctx(), **args)) == repr(plain.search(ctx(), **args))


# --- Erasure ---------------------------------------------------------------------------------


def test_forgetting_removes_the_owners_workflow_chunks_and_vectors_and_only_theirs(
    rig: Rig,
) -> None:
    rig.approve(workflow_a())
    rig.approve(workflow_b(), ctx(OTHER))
    assert rig.count("SELECT count(*) FROM chunk_vectors") == 2
    assert rig.hybrid.forget_all(ctx()) == 1
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE owner_id = 'owner_wf_a'") == 0
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id = 'owner_wf_a'") == 0
    assert rig.find(rig.hybrid) == ()
    assert ids(rig.find(rig.hybrid, who=ctx(OTHER))) == ["flights_b"]
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id = 'owner_wf_b'") == 1
    # `sync` is the recovery path: the approved workflow is still the owner's until they retire it.
    rig.hybrid.sync(ctx())
    assert ids(rig.find(rig.hybrid)) == ["flights_a"]


# --- The supervisor wires the dense lane in --------------------------------------------------


def stopped_database(tmp_path: Path) -> None:
    """A database as `pa workflow approve` leaves it: the approved workflow is in the corpus as
    text, indexed with no dense lane, so it has no vector yet."""
    env = make_env(tmp_path)
    plain = WorkflowMemory(env.store, env.workflows, env.clock)
    stored = env.workflows.save_candidate(ctx(), workflow_a())
    WorkflowApprovals(env.workflows, plain).approve(ctx(), "flights_a", 1, stored.payload_hash)
    env.store.close()


@pytest.mark.anyio
async def test_the_supervisors_index_pass_embeds_workflows_and_its_memory_finds_by_meaning(
    tmp_path: Path,
) -> None:
    stopped_database(tmp_path)
    embedder = FakeEmbedder(dimension=1024, concepts=CONCEPTS)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=T0)
    rig.parts.index = lambda store: ChunkIndex(
        store,
        DenseIndex(store, embedder, clock=rig.vt.clock, min_cosine=0.05),
        embed_on_index=False,
    )
    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        with sup.store.db.reader() as conn:
            vectors = conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0]
        memory = sup.workflow_memory(WorkflowStore(sup.store, rig.vt.clock))
        found = memory.search(ctx(), task_family=FAMILY, site_key=None, phrase=PARAPHRASE)
    assert vectors == 1  # the workflow chunk got its vector in the supervisor's pass
    assert ids(found) == ["flights_a"]


@pytest.mark.anyio
async def test_under_the_lexical_profile_the_supervisors_workflow_memory_is_keyword_only(
    tmp_path: Path,
) -> None:
    stopped_database(tmp_path)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=T0)
    # What app.py's factory returns under PA_RETRIEVAL_PROFILE=lexical.
    rig.parts.index = lambda store: None
    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        memory = sup.workflow_memory(WorkflowStore(sup.store, rig.vt.clock))
        assert memory.search(ctx(), task_family=FAMILY, site_key=None, phrase=PARAPHRASE) == ()
        keyword = memory.search(
            ctx(), task_family="flight_search", site_key="site_a", phrase="flights"
        )
    assert ids(keyword) == ["flights_a"]
