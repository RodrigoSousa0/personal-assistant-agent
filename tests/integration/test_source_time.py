"""Source time in retrieval (D4.14b, audit item 9): a chunk carries the instant its message says it
was sent (the anchor), not when it was ingested, so a day range a question names ("last Tuesday")
selects by the message's own time. After a backfill every old message shares one `observed_at`;
only the anchor still tells them apart. Every fixture is synthetic."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.ids import EventId
from pa.core.models import (
    AnchorProvenance,
    RetrievalQuery,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.memory.calendar_projection import local_day_start
from pa.memory.chunk_index import ChunkQuery, HybridEvidenceRetriever, anchor_source_at
from pa.memory.chunks import Corpus
from tests.integration.test_dense_lane import CHAT, LATER, T0, World, build, ctx

ZONE = "Europe/Brussels"
# "Today" is Wed 28 Oct 2026, so "last Tuesday" is 20 Oct 2026 and "this Tuesday" the 27th.
TUESDAY_LAST = datetime(2026, 10, 20, 17, 45, tzinfo=UTC)
TUESDAY_THIS = datetime(2026, 10, 27, 17, 45, tzinfo=UTC)
FRIDAY = datetime(2026, 10, 23, 9, 0, tzinfo=UTC)
CUTOFF = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
INGESTED = datetime(2026, 10, 28, 8, 0, tzinfo=UTC)  # one backfill, one observed_at for all


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build(tmp_path)
    yield world
    world.store.close()


def anchored(w: World, text: str, anchor: TemporalAnchor | None) -> EventId:
    """A message ingested at INGESTED whose own anchor says something else."""
    event_id = w.event(text, observed=INGESTED)
    if anchor is not None:
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE source_events SET anchor_json=? WHERE event_id=?",
                (anchor.model_dump_json(), str(event_id)),
            )
    return event_id


def sent(at: datetime) -> TemporalAnchor:
    return TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=at,
        zone=ZONE,
    )


def tuesday_range() -> tuple[datetime, datetime]:
    return local_day_start(date(2026, 10, 20)), local_day_start(date(2026, 10, 21))


def test_a_chunk_carries_the_message_time_not_the_ingestion_time(w: World) -> None:
    event = anchored(w, "Dentist moved to the afternoon", sent(TUESDAY_LAST))
    w.indexed(event)

    rows = w.rows("SELECT source_at, created_at FROM retrieval_chunks")

    assert rows[0]["source_at"] == "2026-10-20T17:45:00.000000Z"
    assert rows[0]["created_at"] == "2026-10-28T08:00:00.000000Z"


def test_last_tuesday_returns_the_message_sent_last_tuesday_after_a_backfill(w: World) -> None:
    last = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    friday = anchored(w, "Dinner plans: sushi at seven", sent(FRIDAY))
    this = anchored(w, "Dinner plans: pizza at nine", sent(TUESDAY_THIS))
    w.indexed(last, friday, this)
    w.embed()
    start, end = tuesday_range()

    everything = w.search("dinner plans", cutoff=CUTOFF, now=CUTOFF)
    narrowed = w.index.hybrid_search(
        ctx(),
        _query("dinner plans", source_from=start, source_until=end),
    )

    assert {h.event_id for h in everything.hits} == {last, friday, this}  # observed_at can't tell
    assert [h.event_id for h in narrowed.hits] == [last]


def test_the_evidence_retriever_takes_the_same_range(w: World) -> None:
    last = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    friday = anchored(w, "Dinner plans: sushi at seven", sent(FRIDAY))
    w.indexed(last, friday)
    w.embed()
    start, end = tuesday_range()
    retriever = HybridEvidenceRetriever(w.store, w.index)
    query = RetrievalQuery(connection_ids=(CHAT,), cutoff=CUTOFF, query="dinner plans")

    found = retriever.search_with_provenance(ctx(), query, source_range=(start, end))

    assert [e.evidence.source_event_id for e in found.result.excerpts] == [last]
    unranged = retriever.search_with_provenance(ctx(), query)
    assert len(unranged.result.excerpts) == 2


def test_a_date_only_anchor_sits_at_the_start_of_its_local_day(w: World) -> None:
    dated = TemporalAnchor(
        precision=TemporalPrecision.DATE,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        day=date(2026, 10, 20),
        zone=ZONE,
    )
    event = anchored(w, "Dinner plans: Italian place at eight", dated)
    w.indexed(event)
    start, end = tuesday_range()

    found = w.index.hybrid_search(
        ctx(), _query("dinner plans", source_from=start, source_until=end)
    )

    assert [h.event_id for h in found.hits] == [event]
    assert w.rows("SELECT source_at FROM retrieval_chunks")[0][0] == "2026-10-19T22:00:00.000000Z"


def test_an_anchor_without_an_instant_is_outside_every_range(w: World) -> None:
    unknown = TemporalAnchor(
        precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
    )
    event = anchored(w, "Dinner plans: Italian place at eight", unknown)
    w.indexed(event)
    start, end = tuesday_range()

    assert w.rows("SELECT source_at FROM retrieval_chunks")[0][0] is None
    ranged = w.index.hybrid_search(
        ctx(), _query("dinner plans", source_from=start, source_until=end)
    )
    assert ranged.hits == ()
    assert [h.event_id for h in w.search("dinner plans", cutoff=CUTOFF, now=CUTOFF).hits] == [event]


def test_the_range_is_half_open(w: World) -> None:
    edge = anchored(w, "Dinner plans: edge of the day", sent(tuesday_range()[1]))
    inside = anchored(w, "Dinner plans: first minute", sent(tuesday_range()[0]))
    w.indexed(edge, inside)
    start, end = tuesday_range()

    found = w.index.hybrid_search(
        ctx(), _query("dinner plans", source_from=start, source_until=end)
    )

    assert [h.event_id for h in found.hits] == [inside]


def test_chunks_that_predate_the_column_are_backfilled_without_losing_vectors(w: World) -> None:
    last = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    w.indexed(last)
    w.embed()
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE retrieval_chunks SET source_at=NULL")
    vectors = w.vector_count()
    assert vectors == 1

    updated = w.index.backfill_source_at(ctx())

    assert updated == 1
    assert w.rows("SELECT source_at FROM retrieval_chunks")[0][0] == "2026-10-20T17:45:00.000000Z"
    assert w.vector_count() == vectors  # a time column changed, not the text
    assert w.index.backfill_source_at(ctx()) == 0  # and it does not run again


def test_the_catch_up_step_also_backfills(w: World) -> None:
    last = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    w.indexed(last)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE retrieval_chunks SET source_at=NULL")

    w.index.index_missing_personal(ctx())

    assert w.rows("SELECT source_at FROM retrieval_chunks")[0][0] == "2026-10-20T17:45:00.000000Z"


def test_an_anchor_with_a_bad_zone_has_no_instant() -> None:
    odd = TemporalAnchor.model_construct(
        precision=TemporalPrecision.DATE,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=None,
        day=date(2026, 10, 20),
        zone="Not/AZone",
    )
    assert anchor_source_at(odd) is None


def test_the_range_is_checked_for_order() -> None:
    with pytest.raises(ValueError, match="source range"):
        _query(source_from=LATER, source_until=T0 - timedelta(days=1))


def _query(text: str = "x", **extra: object) -> ChunkQuery:
    return ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": text, "cutoff": CUTOFF, "now": CUTOFF, **extra}
    )


def test_anchors_outside_the_band_cannot_starve_the_backfill_of_a_valid_one(w: World) -> None:
    hostile = [
        anchored(w, f"Dinner plans: far future {n}", sent(datetime(2300, 6, 1, 12, tzinfo=UTC)))
        for n in range(300)
    ]
    valid = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    for start in range(0, len(hostile), 200):
        w.index.index_personal(ctx(), hostile[start : start + 200])
    w.indexed(valid)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE retrieval_chunks SET source_at=NULL")

    done = w.index.backfill_source_at(ctx(), 256)

    by_event = {r["event_id"]: r["source_at"] for r in w.rows(SOURCE_AT_ROWS)}
    assert by_event[valid] == "2026-10-20T17:45:00.000000Z"
    assert done == 1  # the 300 absurd anchors are never selected, so they never use the batch
    assert w.index.backfill_source_at(ctx(), 256) == 0


def test_date_only_anchors_at_the_start_of_the_band_cannot_starve_it_either(w: World) -> None:
    edge = TemporalAnchor(
        precision=TemporalPrecision.DATE,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        day=date(1970, 1, 1),  # local midnight in Brussels is before 1970 in UTC
        zone=ZONE,
    )
    hostile = [anchored(w, f"Dinner plans: edge {n}", edge) for n in range(260)]
    valid = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))
    for start in range(0, len(hostile), 200):
        w.index.index_personal(ctx(), hostile[start : start + 200])
    w.indexed(valid)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE retrieval_chunks SET source_at=NULL")

    assert w.index.backfill_source_at(ctx(), 256) == 1  # only the valid one is ever selected
    by_event = {r["event_id"]: r["source_at"] for r in w.rows(SOURCE_AT_ROWS)}
    assert by_event[valid] == "2026-10-20T17:45:00.000000Z"


SOURCE_AT_ROWS = "SELECT event_id, source_at FROM retrieval_chunks"


@pytest.mark.parametrize("year", [1, 1969, 9998])
def test_an_absurd_anchor_year_does_not_stop_the_indexing_of_later_messages(
    w: World, year: int
) -> None:
    odd = anchored(w, "Dinner plans: far away", sent(datetime(year, 6, 1, 12, 0, tzinfo=UTC)))
    ordinary = anchored(w, "Dinner plans: Italian place at eight", sent(TUESDAY_LAST))

    report = w.index.index_personal(ctx(), [odd, ordinary])

    assert report.indexed == 2 and report.skipped == ()
    rows = w.rows("SELECT event_id, source_at FROM retrieval_chunks")
    by_event = {r["event_id"]: r["source_at"] for r in rows}
    assert by_event[odd] is None  # outside every range, never guessed
    assert by_event[ordinary] == "2026-10-20T17:45:00.000000Z"
