"""D5.6e acceptance 3, 4 and 5: the observation cache (AD-26 item 1, `observation` corpus).

A workflow run's typed offers are kept in corpus `observation`, keyed by the hash of the typed
request, with a time to live per kind. An identical typed request inside the time to live is served
from the cache with no browser run and says when it was observed; after it the request runs again.
Expired observations are purged together with their vectors. Observations are observed, untrusted
data: they never appear as personal evidence and never support a fact. Erasure removes them.

The replay is stood in for by a counting interpreter that returns typed offers, so these tests
need no browser; the ladder, the store, the index and the vectors are the real ones. Synthetic
data only. Time is the virtual clock; no assertion depends on wall time.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.browser.fixtures import sites
from pa.browser.fixtures.sites import SITE_A_HOST
from pa.core.clock import VirtualClock
from pa.core.ids import EventId
from pa.core.models import (
    FlightOption,
    FlightSearch,
    IndexStatus,
    Money,
    RetrievalQuery,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.store import open_store
from pa.memory.chunk_index import ChunkIndex, ChunkQuery, HybridEvidenceRetriever
from pa.memory.chunks import Corpus
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.memory.retrieval import EvidenceRetriever
from pa.ops.config import Settings
from pa.workflows.approval import WorkflowApprovals
from pa.workflows.discovery import DiscoveryRunner
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.ladder import (
    LadderOutcome,
    LadderRequest,
    WaitingForDemonstrations,
    WorkflowLadder,
    request_hash,
)
from pa.workflows.memory import (
    ObservationCache,
    ObservationKind,
    ObservationTtls,
    WorkflowMemory,
    observed_at_note,
)
from pa.workflows.model import (
    LadderOutcomeKind,
    Rung,
    WorkflowRunResult,
    WorkflowStop,
)
from pa.workflows.trace import DiscoveryTarget
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.d6_support import count
from tests.integration.memory_support import SRC, build_mem_world
from tests.integration.test_run_supervisor import running, world_rig
from tests.integration.test_workflow_discovery import TARGETS, browser_only, make_world
from tests.integration.test_workflow_ladder import seed
from tests.integration.workflow_support import (
    OTHER,
    SEARCH,
    Env,
    ctx,
    make_env,
    workflow_a,
)

T0 = datetime(2026, 10, 26, 9, tzinfo=UTC)  # 10:00 in Brussels (the clocks went back on the 25th)
FAMILY = "flight_search"
OTHER_DAY = SEARCH.model_copy(update={"outbound_date": date(2026, 12, 21)})


def offers(at: datetime, *, provider: str = "Synthetic Air", count: int = 3) -> list[FlightOption]:
    return [
        FlightOption(
            offer_id=f"FX-{100 + n}",
            provider=provider,
            page_url="https://flights-a.fixture.invalid/search",
            observed_at=at,
            departure_airport="BRU",
            arrival_airport="LIS",
            departure_at=datetime(2026, 12, 20, 8 + n, tzinfo=UTC),
            arrival_at=datetime(2026, 12, 20, 11 + n, tzinfo=UTC),
            price=Money(amount_minor=12000 + 500 * n, currency="EUR"),
            stops=0,
            duration_minutes=180,
            fare_conditions="Non-refundable",
            baggage="Cabin bag",
        )
        for n in range(count)
    ]


class CountingInterpreter:
    """Stands for the browser replay: counts runs and returns typed offers observed 'now'."""

    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        self.runs = 0
        self.stop = WorkflowStop.COMPLETED
        self.count = 3

    async def run(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        search: FlightSearch,
        *,
        browser: FixtureBrowser,
        site: SiteResponder,
    ) -> WorkflowRunResult:
        self.runs += 1
        now = self.clock.now()
        failed = self.stop is WorkflowStop.FAILED
        return WorkflowRunResult(
            run_id=f"run_{self.runs}",
            workflow_id=workflow_id,
            version=1,
            stop=self.stop,
            failure=Failure(category=ErrorCategory.SOURCE_UNAVAILABLE, message="synthetic")
            if failed
            else None,
            records=() if failed else tuple(offers(now, count=self.count)),
            started_at=now,
            finished_at=now,
        )


class Rig:
    def __init__(self, tmp_path: Path, *, dense: bool = False, ttls: ObservationTtls | None = None):
        self.env: Env = make_env(tmp_path)
        self.embedder = FakeEmbedder(dimension=256)
        self.dense = DenseIndex(self.env.store, self.embedder, clock=self.env.clock)
        self.chunks = ChunkIndex(self.env.store, self.dense if dense else None)
        self.memory = WorkflowMemory(
            self.env.store, self.env.workflows, self.env.clock, chunks=self.chunks
        )
        self.cache = ObservationCache(self.env.store, self.env.clock, chunks=self.chunks, ttls=ttls)
        self.interpreter = CountingInterpreter(self.env.clock)
        target = DiscoveryTarget(site_key="site_a", host=SITE_A_HOST)
        self.ladder = WorkflowLadder(
            self.env.workflows,
            self.memory,
            cast(WorkflowInterpreter, self.interpreter),
            DiscoveryRunner(self.env.workflows, self.env.clock),
            self.env.clock,
            targets={"site_a": target},
            demonstrations=WaitingForDemonstrations(),
            observations=self.cache,
        )
        self.approvals = WorkflowApprovals(self.env.workflows, self.memory)
        stored = self.env.workflows.save_candidate(ctx(), workflow_a())
        self.approvals.approve(ctx(), "flights_a", 1, stored.payload_hash)

    @property
    def clock(self) -> VirtualClock:
        return self.env.clock

    async def serve(
        self,
        search: FlightSearch = SEARCH,
        *,
        phrase: str = "cheapest flights to Lisbon",
        who: TrustedContext | None = None,
        ladder: WorkflowLadder | None = None,
    ) -> LadderOutcome:
        return await (ladder or self.ladder).serve(
            who or ctx(),
            LadderRequest(task_family=FAMILY, site_key="site_a", phrase=phrase, search=search),
            browser=cast(FixtureBrowser, object()),  # never touched: the replay is stood in for
            site=cast(SiteResponder, object()),
        )

    def sql(self, query: str, *params: object) -> list[sqlite3.Row]:
        with self.env.store.db.reader() as conn:
            return conn.execute(query, params).fetchall()

    def count(self, query: str) -> int:
        return int(self.sql(query)[0][0])


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def stamp(minutes: float) -> timedelta:
    return timedelta(minutes=minutes)


# --- Acceptance 3: served from observation, no browser run -----------------------------------


@pytest.mark.anyio
async def test_an_identical_typed_request_in_the_time_to_live_is_served_with_no_run(
    rig: Rig,
) -> None:
    first = await rig.serve()
    assert first.kind is LadderOutcomeKind.SERVED and first.rung is Rung.REPLAY
    assert not first.cached and first.observed_at is None and rig.interpreter.runs == 1
    assert [o.offer_id for o in first.records] == ["FX-100", "FX-101", "FX-102"]

    rig.clock.advance(stamp(10))
    # The owner's words are only for retrieval, so other words are the same typed request.
    second = await rig.serve(phrase="what is the best plane ticket to Portugal")
    assert rig.interpreter.runs == 1  # no run: the interpreter, and so the browser, never ran
    assert second.kind is LadderOutcomeKind.SERVED and second.cached
    assert second.records == first.records
    assert second.rungs_tried == () and second.rung is None  # the cache is no rung of the ladder
    assert second.model_calls == second.input_tokens == second.output_tokens == 0
    assert second.run is None and second.candidate is None and second.failure is None
    # The answer says when the offers were seen (Brussels time), not when they were asked for.
    assert second.observed_at == T0
    assert second.observed_note == "observed at 10:00"
    assert observed_at_note(T0 + timedelta(hours=14, minutes=5)) == "observed at 00:05"  # CET


@pytest.mark.anyio
async def test_after_the_time_to_live_the_request_runs_again(rig: Rig) -> None:
    await rig.serve()
    rig.clock.advance(stamp(29.9))
    assert (await rig.serve()).cached and rig.interpreter.runs == 1
    rig.clock.advance(stamp(0.1))  # the 30 minutes are over
    rerun = await rig.serve()
    assert not rerun.cached and rig.interpreter.runs == 2
    # The new observation replaced the old one: one set of three offers, observed at the rerun.
    refs = rig.sql("SELECT source_ref, created_at FROM retrieval_chunks WHERE corpus='observation'")
    assert len(refs) == 3
    again = await rig.serve()
    assert again.cached and again.observed_at == T0 + stamp(30) and rig.interpreter.runs == 2


@pytest.mark.anyio
async def test_only_an_identical_typed_request_of_the_same_owner_is_served(rig: Rig) -> None:
    await rig.serve()
    assert (await rig.serve(OTHER_DAY)).cached is False  # another date is another request
    assert rig.interpreter.runs == 2
    assert (await rig.serve(SEARCH.model_copy(update={"max_minor": 9000}))).cached is False
    assert rig.interpreter.runs == 3
    # Another owner with an identical request and no approved workflow gets nothing from it.
    waiting = await rig.serve(who=ctx(OTHER))
    assert waiting.kind is LadderOutcomeKind.WAITING_FOR_OWNER and not waiting.cached
    assert rig.interpreter.runs == 3
    assert request_hash(
        LadderRequest(task_family=FAMILY, site_key="site_a", phrase="a", search=SEARCH)
    ) == request_hash(
        LadderRequest(task_family=FAMILY, site_key="site_a", phrase="other words", search=SEARCH)
    )
    assert request_hash(
        LadderRequest(task_family=FAMILY, site_key="site_b", phrase="a", search=SEARCH)
    ) != request_hash(
        LadderRequest(task_family=FAMILY, site_key="site_a", phrase="a", search=SEARCH)
    )


@pytest.mark.anyio
async def test_a_ladder_without_a_cache_runs_every_time(rig: Rig) -> None:
    bare = WorkflowLadder(
        rig.env.workflows,
        rig.memory,
        cast(WorkflowInterpreter, rig.interpreter),
        DiscoveryRunner(rig.env.workflows, rig.env.clock),
        rig.env.clock,
        targets={"site_a": DiscoveryTarget(site_key="site_a", host=SITE_A_HOST)},
    )
    await rig.serve(ladder=bare)
    await rig.serve(ladder=bare)
    assert rig.interpreter.runs == 2 and rig.count("SELECT count(*) FROM retrieval_chunks") == 1


@pytest.mark.anyio
async def test_a_failed_or_empty_run_is_never_cached(rig: Rig) -> None:
    rig.interpreter.stop = WorkflowStop.FAILED
    failed = await rig.serve()
    assert failed.kind is LadderOutcomeKind.WAITING_FOR_OWNER and not failed.cached
    rig.interpreter.stop = WorkflowStop.COMPLETED
    rig.interpreter.count = 0
    empty = await rig.serve()
    assert empty.kind is LadderOutcomeKind.SERVED and empty.records == ()
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE corpus='observation'") == 0
    rig.interpreter.count = 3
    assert not (await rig.serve()).cached  # nothing was kept, so this one runs
    assert (await rig.serve()).cached


@pytest.mark.anyio
async def test_a_retired_workflow_no_longer_serves_its_cached_offers(rig: Rig) -> None:
    await rig.serve()
    assert (await rig.serve()).cached
    rig.approvals.retire(ctx(), "flights_a", 1)
    after = await rig.serve()
    assert not after.cached and after.kind is LadderOutcomeKind.WAITING_FOR_OWNER
    assert rig.interpreter.runs == 1  # the retired workflow did not run either


@pytest.mark.anyio
async def test_a_damaged_or_incomplete_cached_set_is_a_miss_not_an_answer(rig: Rig) -> None:
    await rig.serve()
    # A stored chunk is data: changed so that it is no valid typed offer, it is not served.
    with rig.env.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE retrieval_chunks SET text = replace(text, 'EUR', 'XYZ') "
            "WHERE corpus='observation' AND source_ref LIKE '%:000'"
        )
    assert not (await rig.serve()).cached and rig.interpreter.runs == 2
    assert (await rig.serve()).cached  # the rerun wrote a whole new set
    # A set with a missing member is incomplete: one offer less than was seen is not "the offers".
    with rig.env.store.writer.transaction() as conn:
        conn.execute(
            "DELETE FROM retrieval_chunks WHERE corpus='observation' AND source_ref LIKE '%:001'"
        )
    assert not (await rig.serve()).cached and rig.interpreter.runs == 3
    # Injected extra fields never become part of an offer.
    with rig.env.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE retrieval_chunks SET text = '{\"approved\":true,' || substr(text, 2), "
            "span_end = span_end + 16 "  # the schema keeps the span in step with the text
            "WHERE corpus='observation' AND source_ref LIKE '%:002'"
        )
    assert not (await rig.serve()).cached and rig.interpreter.runs == 4


# --- Time to live per kind, configurable -----------------------------------------------------


def test_each_kind_has_its_own_time_to_live_and_each_is_configurable(rig: Rig) -> None:
    defaults = ObservationTtls()
    assert defaults.for_kind(ObservationKind.FLIGHT_OFFERS) == stamp(30)
    assert defaults.for_kind(ObservationKind.PRICES_AVAILABILITY) == stamp(30)
    assert defaults.for_kind(ObservationKind.DEADLINES) == timedelta(hours=24)
    assert defaults.for_kind(ObservationKind.OPENING_HOURS) == timedelta(hours=24)
    kept = {
        ObservationKind.FLIGHT_OFFERS: stamp(30),
        ObservationKind.PRICES_AVAILABILITY: stamp(30),
        ObservationKind.DEADLINES: timedelta(hours=24),
        ObservationKind.OPENING_HOURS: timedelta(hours=24),
    }
    for number, (kind, ttl) in enumerate(kept.items()):
        key = "sha256:" + f"{number:02x}" * 32
        assert rig.cache.store(ctx(), kind, key, offers(T0), observed_at=T0) == 3
        rig.clock.set_wall(T0 + ttl - timedelta(seconds=1))
        assert rig.cache.lookup(ctx(), kind, key, FlightOption) is not None, kind
        rig.clock.set_wall(T0 + ttl)
        assert rig.cache.lookup(ctx(), kind, key, FlightOption) is None, kind
        rig.clock.set_wall(T0)
    custom = ObservationTtls(
        flight_offers=stamp(5),
        prices_availability=stamp(6),
        deadlines=timedelta(hours=1),
        opening_hours=timedelta(hours=2),
    )
    assert custom.for_kind(ObservationKind.PRICES_AVAILABILITY) == stamp(6)
    short = ObservationCache(rig.env.store, rig.clock, chunks=rig.chunks, ttls=custom)
    key = "sha256:" + "ab" * 32
    short.store(ctx(), ObservationKind.FLIGHT_OFFERS, key, offers(T0), observed_at=T0)
    rig.clock.set_wall(T0 + stamp(4.9))
    assert short.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, key, FlightOption) is not None
    rig.clock.set_wall(T0 + stamp(5))
    assert short.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, key, FlightOption) is None


def test_a_time_to_live_must_be_positive() -> None:
    with pytest.raises(PaError) as caught:
        ObservationTtls(flight_offers=timedelta(0))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_an_observation_is_counted_from_when_it_was_seen_and_never_from_the_future(
    rig: Rig,
) -> None:
    key = "sha256:" + "cd" * 32
    rig.clock.set_wall(T0 + stamp(20))
    # Seen 20 minutes ago: 10 minutes of the 30 are left.
    assert rig.cache.store(ctx(), ObservationKind.FLIGHT_OFFERS, key, offers(T0), observed_at=T0)
    hit = rig.cache.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, key, FlightOption)
    assert hit is not None and hit.expires_at == T0 + stamp(30) and hit.observed_at == T0
    # Already past its life when handed over: nothing is kept.
    old = "sha256:" + "ef" * 32
    stale = T0 - stamp(15)
    kept = rig.cache.store(
        ctx(), ObservationKind.FLIGHT_OFFERS, old, offers(stale), observed_at=stale
    )
    assert kept == 0
    # A time ahead of the clock is taken as now, so a wrong record cannot extend its own life.
    future = "sha256:" + "01" * 32
    ahead = T0 + stamp(600)
    rig.cache.store(ctx(), ObservationKind.FLIGHT_OFFERS, future, offers(ahead), observed_at=ahead)
    seen = rig.cache.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, future, FlightOption)
    assert seen is not None and seen.observed_at == rig.clock.now()
    assert seen.expires_at == rig.clock.now() + stamp(30)


# --- Acceptance 4: purge with vectors; never personal evidence; never a fact -----------------


def test_expired_observations_are_never_served_and_are_purged_with_their_vectors(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, dense=True)
    key = "sha256:" + "aa" * 32
    rig.cache.store(ctx(), ObservationKind.FLIGHT_OFFERS, key, offers(T0), observed_at=T0)
    other = "sha256:" + "bb" * 32
    rig.cache.store(ctx(OTHER), ObservationKind.FLIGHT_OFFERS, other, offers(T0), observed_at=T0)
    assert rig.count("SELECT count(*) FROM chunk_vectors") == 7  # 3 + 3 offers, 1 workflow
    rig.clock.advance(stamp(31))
    assert rig.cache.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, key, FlightOption) is None
    # The search itself never returns an expired observation either, purged or not.
    found = rig.chunks.search(
        ctx(),
        ChunkQuery(
            corpora=(Corpus.OBSERVATION,),
            query="Synthetic Air",
            cutoff=rig.clock.now(),
            now=rig.clock.now(),
        ),
    )
    assert found.hits == ()
    assert rig.cache.purge(ctx()) == 3  # the owner's three; the other owner's are theirs to purge
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE owner_id='owner_wf_a'") == 1
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id='owner_wf_a'") == 1
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id='owner_wf_b'") == 3
    assert rig.cache.purge(ctx()) == 0
    assert rig.cache.purge(ctx(OTHER)) == 3
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id='owner_wf_b'") == 0
    # What is purged is the observation corpus: the approved workflow's chunk stays.
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE corpus='workflow'") == 1


def test_purging_by_corpus_leaves_other_corpora_alone(rig: Rig) -> None:
    rig.clock.advance(stamp(1))
    # A workflow chunk that has itself expired is not the observation purge's to remove.
    with rig.env.store.writer.transaction() as conn:
        conn.execute("UPDATE retrieval_chunks SET expires_at = created_at WHERE corpus='workflow'")
    rig.cache.store(
        ctx(),
        ObservationKind.FLIGHT_OFFERS,
        "sha256:" + "11" * 32,
        offers(T0),
        observed_at=T0,
    )
    rig.clock.advance(stamp(40))
    assert rig.chunks.purge_expired(ctx(), rig.clock.now(), corpus=Corpus.OBSERVATION) == 3
    assert rig.count("SELECT count(*) FROM retrieval_chunks WHERE corpus='workflow'") == 1
    assert rig.chunks.purge_expired(ctx(), rig.clock.now()) == 1  # no corpus: everything expired


def test_observations_never_appear_as_personal_evidence_and_never_support_a_fact(
    tmp_path: Path,
) -> None:
    w = build_mem_world(tmp_path)
    clock = w.chat.clock
    owner = w.ctx
    message = w.message("Please look at the flight in december", key="note")
    cache = ObservationCache(w.store, clock, chunks=w.chunks)
    now = clock.now()
    recorded = offers(now, provider="Flight December Air")
    key = "sha256:" + "22" * 32
    assert cache.store(owner, ObservationKind.FLIGHT_OFFERS, key, recorded, observed_at=now) == 3
    w.chunks.index_personal(owner, [message])
    asked = ChunkQuery(
        corpora=(Corpus.PERSONAL,), query="flight december", cutoff=now, now=now, limit=8
    )
    # Sanity: the words do match the observation, so the filter below is what keeps it out.
    both = w.chunks.search(owner, asked.model_copy(update={"corpora": (Corpus.OBSERVATION,)}))
    assert len(both.hits) == 3 and {h.corpus for h in both.hits} == {Corpus.OBSERVATION}
    assert {h.corpus for h in w.chunks.search(owner, asked).hits} == {Corpus.PERSONAL}
    assert {h.corpus for h in w.chunks.hybrid_search(owner, asked).hits} == {Corpus.PERSONAL}
    # The evidence retrievers behind the context builder and the answers see messages only.
    query = RetrievalQuery(connection_ids=(SRC,), cutoff=now, query="flight december")
    for result in (
        EvidenceRetriever(w.store).search(owner, query),
        HybridEvidenceRetriever(w.store, w.chunks).search(owner, query),
    ):
        assert result.candidate_ids == (message,)
        assert result.index_status in (IndexStatus.COMPLETE, IndexStatus.INCOMPLETE)
        assert all("Flight December Air" not in e.text for e in result.excerpts)
    # An observation names no source event, so no fact can rest on it; a message still can.
    ref = EventId("observation:flight_offers:" + key.removeprefix("sha256:") + ":003:000")
    w.bodies[str(ref)] = recorded[0].model_dump_json()
    w.providers[str(ref)] = "obs"
    assert w.fact(w.entity("Supported Subject"), "location", "Rua Synthetic 12", message)
    with pytest.raises(PaError) as caught:
        w.fact(w.entity("Unsupported Subject"), "location", "Rua Synthetic 12", ref)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    with w.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 1


# --- Acceptance 5: erasure -------------------------------------------------------------------


def test_forgetting_removes_the_owners_observation_chunks_and_vectors_and_only_theirs(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, dense=True)
    mine = "sha256:" + "33" * 32
    theirs = "sha256:" + "44" * 32
    rig.cache.store(ctx(), ObservationKind.FLIGHT_OFFERS, mine, offers(T0), observed_at=T0)
    rig.cache.store(ctx(), ObservationKind.DEADLINES, theirs, offers(T0), observed_at=T0)
    rig.cache.store(ctx(OTHER), ObservationKind.FLIGHT_OFFERS, mine, offers(T0), observed_at=T0)
    assert rig.cache.forget_all(ctx()) == 6
    assert rig.cache.lookup(ctx(), ObservationKind.FLIGHT_OFFERS, mine, FlightOption) is None
    mine_left = (
        "SELECT count(*) FROM retrieval_chunks WHERE owner_id='owner_wf_a' AND corpus='observation'"
    )
    assert rig.count(mine_left) == 0
    # Her vectors went with the text; the workflow corpus (forgotten separately) kept its own.
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id='owner_wf_a'") == 1
    assert rig.cache.lookup(ctx(OTHER), ObservationKind.FLIGHT_OFFERS, mine, FlightOption)
    assert rig.count("SELECT count(*) FROM chunk_vectors WHERE owner_id='owner_wf_b'") == 3
    assert rig.cache.forget_all(ctx()) == 0
    # The FTS copy of the text is gone too, not only the row.
    with rig.env.store.db.reader() as conn:
        left = conn.execute(
            "SELECT count(*) FROM retrieval_chunks_fts WHERE retrieval_chunks_fts MATCH 'Synthetic'"
        ).fetchone()[0]
    assert left == 3  # the other owner's three offers only


@pytest.mark.anyio
async def test_forgetting_ends_a_cache_hit_at_once(rig: Rig) -> None:
    await rig.serve()
    assert (await rig.serve()).cached
    rig.cache.forget_all(ctx())
    assert not (await rig.serve()).cached and rig.interpreter.runs == 2


# --- The real browser (skipped where the fixture browser is not installed) -------------------


@pytest.mark.anyio
@browser_only
async def test_with_a_real_browser_the_second_identical_request_opens_no_page(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    seed(world, workflow_a())
    cache = ObservationCache(world.env.store, world.clock)
    ladder = WorkflowLadder(
        world.env.workflows,
        world.memory,
        world.env.interpreter,
        world.runner,
        world.clock,
        targets=TARGETS,
        observations=cache,
    )
    site = sites.site_a()
    request = LadderRequest(task_family=FAMILY, site_key="site_a", phrase="flights", search=SEARCH)
    async with world.env.browser:
        first = await ladder.serve(ctx(), request, browser=world.env.browser, site=site)
    assert first.kind is LadderOutcomeKind.SERVED and not first.cached and len(site.served) == 1
    world.clock.advance(stamp(5))
    async with world.env.browser:
        second = await ladder.serve(ctx(), request, browser=world.env.browser, site=site)
    assert second.cached and second.records == first.records and len(site.served) == 1
    assert second.observed_note == "observed at 10:00"
    world.clock.advance(stamp(26))  # past the 30 minutes
    async with world.env.browser:
        third = await ladder.serve(ctx(), request, browser=world.env.browser, site=site)
    assert not third.cached and len(site.served) == 2


# --- The supervisor purges and configures ----------------------------------------------------


def store_world_observation(db: Path, at: datetime) -> None:
    """Three offers of the D6 world's owner, seen at `at`, kept by a cache on its own clock."""
    owner = issue_trusted_context(WORLD_OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        cache = ObservationCache(store, VirtualClock(at))
        key = "sha256:" + "55" * 32
        assert cache.store(owner, ObservationKind.FLIGHT_OFFERS, key, offers(at), observed_at=at)


def world_observation_chunks(db: Path) -> int:
    with open_store(db) as store:
        return count(store, "retrieval_chunks")


@pytest.mark.anyio
async def test_the_supervisors_prune_pass_purges_expired_observations(tmp_path: Path) -> None:
    rig, world, _ = world_rig(tmp_path, run_prune_interval_h=1)
    rig.parts.poll_gap_s = 3600.0  # polling is not under test
    store_world_observation(rig.db, world.clock.now())
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=20))
        assert world_observation_chunks(rig.db) == 3  # still inside its 30 minutes
        await rig.vt.run_for(timedelta(hours=1))  # the pass at one hour finds it expired
    assert world_observation_chunks(rig.db) == 0


@pytest.mark.anyio
async def test_the_observation_lifetimes_come_from_the_settings(tmp_path: Path) -> None:
    rig, _, _ = world_rig(tmp_path, observation_ttl_offers_min=5, observation_ttl_deadlines_h=2)
    key = "sha256:" + "66" * 32
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        cache = sup.observation_cache()
        now = rig.vt.clock.now()
        for kind in (ObservationKind.FLIGHT_OFFERS, ObservationKind.DEADLINES):
            cache.store(sup.ctx, kind, key, offers(now), observed_at=now)
        short = cache.lookup(sup.ctx, ObservationKind.FLIGHT_OFFERS, key, FlightOption)
        long = cache.lookup(sup.ctx, ObservationKind.DEADLINES, key, FlightOption)
    assert short is not None and long is not None
    assert short.expires_at - short.observed_at == stamp(5)
    assert long.expires_at - long.observed_at == timedelta(hours=2)


def test_the_lifetime_settings_have_the_documented_defaults_and_bounds() -> None:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    assert (
        settings.observation_ttl_offers_min,
        settings.observation_ttl_prices_min,
        settings.observation_ttl_deadlines_h,
        settings.observation_ttl_hours_h,
    ) == (30, 30, 24, 24)
    for name in ("observation_ttl_offers_min", "observation_ttl_hours_h"):
        for bad in (0, -1, 100_000):
            with pytest.raises(ValueError):
                Settings(_env_file=None, **{name: bad})  # pyright: ignore[reportCallIssue] - same
