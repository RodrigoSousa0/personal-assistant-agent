"""D5.6f review F1: what a page showed is never the owner's word and never a search hit.

A flight preparation stores the search and the read as source events (`pa_research:`) because the
specialist's pin needs an event. Before this fix they were indexed as personal chunks "from owner"
(the author handle was the connection principal), so a personal search returned a site's provider
and fare text as something the owner said. Now: the chunks say `observed web data` and `from
unknown`; no search (lexical projection, chunk lexical lane, hybrid, the ask retriever, chat
neighbours) returns them unless the caller names the event as an exact ID, which is how the
specialist reads its own pin; the specialist's payload labels them; and no fact, alias or
obligation can rest on one. Synthetic data.
"""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import EventId
from pa.core.models import (
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    RetrievalQuery,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.chunk_index import ChunkIndex, ChunkQuery, HybridEvidenceRetriever
from pa.memory.chunks import Corpus
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.memory.evidence import OBSERVED_LABEL, validate_evidence
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService
from pa.memory.retrieval import EvidenceRetriever
from tests.integration.d6_support import CONTROL_CONN
from tests.integration.test_flight_preparation import (
    Flight,
    flight_world,
    running,
    worker_ctx,
)

pytestmark = pytest.mark.anyio

# Words only the page supplied: the provider, a fare rule, the baggage line.
PAGE_WORDS = ("Synthetic", "Refundable", "Cabin")


async def prepared(tmp_path: Path) -> Flight:
    flight = await flight_world(tmp_path)
    flight.replay.provider = "Synthetic Air"
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    return flight


def staged(store: Store) -> dict[str, str]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT event_id, provider_id FROM source_events WHERE provider_id LIKE 'pa_research:%'"
        ).fetchall()
    return {row["provider_id"].split(":")[1]: row["event_id"] for row in rows}


def index_of(store: Store, clock: VirtualClock) -> ChunkIndex:
    chunks = ChunkIndex(store, DenseIndex(store, FakeEmbedder(dimension=64), clock=clock))
    chunks.index_missing_personal(worker_ctx())
    return chunks


async def test_the_staged_chunks_are_labelled_observed_web_data_and_not_from_the_owner(
    tmp_path: Path,
) -> None:
    flight = await prepared(tmp_path)
    with open_store(flight.rig.db) as store:
        ids = staged(store)
        index_of(store, flight.rig.vt.clock)
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT source_kind, header FROM retrieval_chunks WHERE event_id IN (?, ?)",
                (ids["search"], ids["read"]),
            ).fetchall()
    assert rows, "the chunks exist: the exclusion below is by scope, not by absence"
    for row in rows:
        assert row["source_kind"] == OBSERVED_LABEL
        assert OBSERVED_LABEL in row["header"]
        assert "from owner" not in row["header"] and "from contact" not in row["header"]
        assert "from unknown" in row["header"]


async def test_no_search_returns_what_a_page_showed(tmp_path: Path) -> None:
    flight = await prepared(tmp_path)
    clock = flight.rig.vt.clock
    ctx = worker_ctx()
    with open_store(flight.rig.db) as store:
        ids = set(staged(store).values())
        assert len(ids) == 2
        chunks = index_of(store, clock)
        hybrid = HybridEvidenceRetriever(store, chunks)
        lexical = EvidenceRetriever(store)
        for word in PAGE_WORDS:
            query = RetrievalQuery(
                connection_ids=(CONTROL_CONN,), cutoff=clock.now(), query=word, limit=8
            )
            assert not ids & set(lexical.search(ctx, query).candidate_ids), word
            assert not ids & set(hybrid.search(ctx, query).candidate_ids), word
            chunk_query = ChunkQuery(
                corpora=(Corpus.PERSONAL,), query=word, cutoff=clock.now(), now=clock.now()
            )
            assert not ids & {h.event_id for h in chunks.search(ctx, chunk_query).hits}, word
            fused = chunks.hybrid_search(ctx, chunk_query)
            assert not ids & {h.event_id for h in fused.hits}, word
        # The same holds when the search names another event exactly: only the named ID opens up.
        other = next(iter(ids))
        query = RetrievalQuery(
            connection_ids=(CONTROL_CONN,),
            cutoff=clock.now(),
            query="Synthetic",
            exact_event_ids=(),
        )
        assert other not in hybrid.search(ctx, query).candidate_ids


async def test_the_specialists_own_pin_is_still_read_by_exact_id(tmp_path: Path) -> None:
    flight = await prepared(tmp_path)
    clock = flight.rig.vt.clock
    ctx = worker_ctx()
    with open_store(flight.rig.db) as store:
        ids = staged(store)
        chunks = index_of(store, clock)
        wanted = (ids["search"], ids["read"])
        exact = tuple(EventId(i) for i in wanted)
        for retriever in (EvidenceRetriever(store), HybridEvidenceRetriever(store, chunks)):
            result = retriever.search(
                ctx,
                RetrievalQuery(
                    connection_ids=(CONTROL_CONN,),
                    cutoff=clock.now(),
                    query="flights",
                    exact_event_ids=exact,
                ),
            )
            assert set(wanted) <= set(result.candidate_ids), type(retriever).__name__


async def test_the_specialist_is_told_the_pinned_sources_are_observed_web_data(
    tmp_path: Path,
) -> None:
    flight = await prepared(tmp_path)
    seen = flight.model.prompts
    assert seen, "the specialist read its context"
    sources = ast.literal_eval(seen[0])["sources"]  # the test model recorded the dict's repr
    origins = [s.get("origin") for s in sources]
    assert origins.count(OBSERVED_LABEL) == 2  # the search and the read
    owner_ones = [s for s in sources if s.get("origin") is None]
    assert owner_ones, "the owner's own task is a source without that label"
    assert all("Synthetic Air" not in s["text"] for s in owner_ones)


async def test_nothing_the_owner_or_a_model_derives_can_rest_on_observed_web_data(
    tmp_path: Path,
) -> None:
    flight = await prepared(tmp_path)
    clock = flight.rig.vt.clock
    ctx = worker_ctx()
    with open_store(flight.rig.db) as store:
        read_id = staged(store)["read"]
        owner = issue_trusted_context(ctx.owner_id, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        with store.db.reader() as conn:
            event = conn.execute(
                "SELECT * FROM source_events WHERE event_id = ?", (read_id,)
            ).fetchone()
            body = conn.execute(
                "SELECT length(body) AS n FROM source_bodies WHERE content_hash = ?",
                (event["content_hash"],),
            ).fetchone()["n"]
        ref = EvidenceRef(
            source_event_id=EventId(read_id),
            revision=event["revision"],
            provider_id=event["provider_id"],
            span_start=0,
            span_end=body,
            observed_at=datetime.fromisoformat(event["observed_at"].replace("Z", "+00:00")),
        )
        with store.db.reader() as conn:
            with pytest.raises(PaError) as refused:
                validate_evidence(conn, ctx, ref)
            assert refused.value.category is ErrorCategory.PERMISSION_DENIED
            validate_evidence(conn, ctx, ref, observed_ok=True)  # the specialist's own read
        entity = IdentityService(store, clock).create_entity(owner, "Synthetic Owner")
        delta = FactDelta(
            mutation_key="observed-1",
            subject_id=entity.entity_id,
            predicate="preference.travel.max_stops",
            operation=FactOperation.ASSERT,
            value="0",
            effective=TimeWindow(start=clock.now(), uncertain=False),
            observed_at=ref.observed_at,
            evidence=(ref,),
            authority=FactAuthority.OWNER,
            expected_revision=0,
        )
        with pytest.raises(PaError) as fact:
            FactService(store, clock).apply(owner, delta)
        assert fact.value.category is ErrorCategory.PERMISSION_DENIED
        with store.db.reader() as conn:
            # The only fact is the task's own destination slot (D6.8), resting on the owner's
            # words; nothing rests on the observed read.
            assert (
                conn.execute(
                    "SELECT count(*) FROM fact_supports WHERE source_event_id = ?", (read_id,)
                ).fetchone()[0]
                == 0
            )
            assert conn.execute("SELECT predicate FROM fact_changes").fetchall()[0][0] == (
                "obligation.travel.destination"
            )


async def test_under_the_hybrid_profile_the_preparation_still_pins_and_the_search_still_excludes(
    tmp_path: Path,
) -> None:
    from pa.ops.config import RetrievalProfile

    flight = await flight_world(tmp_path, retrieval_profile=RetrievalProfile.HYBRID)
    clock = flight.rig.vt.clock
    flight.rig.parts.index = lambda store: ChunkIndex(
        store, DenseIndex(store, FakeEmbedder(dimension=64), clock=clock), embed_on_index=False
    )
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    (notice,) = flight.notices()
    assert (
        "Options (one-way; observed" in notice
    )  # the pin was read by exact ID in the fused search
    with open_store(flight.rig.db) as store:
        ids = set(staged(store).values())
        chunks = index_of(store, clock)
        query = ChunkQuery(
            corpora=(Corpus.PERSONAL,), query="Synthetic", cutoff=clock.now(), now=clock.now()
        )
        assert not ids & {h.event_id for h in chunks.hybrid_search(worker_ctx(), query).hits}
