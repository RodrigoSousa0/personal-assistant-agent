"""D4.13 items 1 and 4: the specialist's history comes from the configured retrieval profile, and
its payload fits instead of failing.

`NextStepService` runs the real specialist and the pinned MCP server; only the language
model is a `FunctionModel` (the D7b `Recorder`), and what the specialist is sent is what these
tests read. The "embedder" is the fake with a concept table, so a paraphrase is findable only by
the dense lane. Synthetic data only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.agents.runtime import NextStepService
from pa.core.canonical import canonical_json
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    ContextCondition,
    ContextSelection,
    EventKind,
    EvidenceExcerpt,
    EvidenceRef,
    FactContext,
    FactQueryStatus,
    IndexStatus,
    SpecialistHandoff,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError
from pa.mcp_servers import context
from pa.mcp_servers.context import PAYLOAD_LIMIT, specialist_payload
from pa.memory import dense
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.ops.config import RetrievalProfile
from pa.ops.d5_fixture import stage_d5_source
from tests.integration.test_procedure_injection import Recorder, Rig, rig

pytestmark = pytest.mark.anyio

CONCEPTS = {
    "voo": "trip",
    "flight": "trip",
    "reservar": "book",
    "book": "book",
    "dezembro": "month",
    "december": "month",
}
PARAPHRASE = "Tenho de reservar o voo para dezembro"
QUESTION = "book flight december"


@pytest.fixture(autouse=True)
def _no_dense_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake embedder gives low cosines to related texts; the floor has its own tests."""
    monkeypatch.setattr(dense, "DEFAULT_DENSE_MIN_COSINE", -1.0)


def connection_of(r: Rig) -> ConnectionId:
    return r.handoff.context.connection_ids[0]


def index_for(r: Rig, embedder: FakeEmbedder) -> ChunkIndex:
    """Index and embed everything staged so far, as the supervisor's index pass would."""
    vectors = DenseIndex(r.store, embedder, min_cosine=-1.0)
    chunks = ChunkIndex(r.store, vectors, embed_on_index=False)
    chunks.index_missing_personal(r.ctx)
    vectors.embed_pending(r.ctx)
    return chunks


def asking(r: Rig, query: str, key: str) -> SpecialistHandoff:
    """The seeded handoff at the owner's current epoch, asking history for `query`."""
    base = r.handoff_under(ContextCondition.B1)
    return base.model_copy(
        update={
            "request_key": key,
            "context": base.context.model_copy(update={"history_query": query}),
        }
    )


def payload_of(recorder: Recorder) -> dict[str, Any]:
    payload = recorder.tool_return("current_context")
    assert isinstance(payload, dict)
    return payload


def history_texts(payload: dict[str, Any]) -> list[str]:
    return [s["text"] for s in payload["sources"][1:]]  # the first source is the trigger


# --- item 1: the switch ------------------------------------------------------------------------


async def test_the_lexical_profile_sends_the_specialist_exactly_what_it_always_did(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, name="plain") as plain:
        stage_d5_source(plain.store, plain.ctx, connection_of(plain), "trip", PARAPHRASE)
        baseline = Recorder()
        await plain.service(baseline).prepare(plain.ctx, asking(plain, QUESTION, "lexical"))
    async with rig(tmp_path, name="wired") as wired:
        stage_d5_source(wired.store, wired.ctx, connection_of(wired), "trip", PARAPHRASE)
        chunks = index_for(wired, FakeEmbedder(concepts=CONCEPTS))
        recorder = Recorder()
        service = NextStepService(
            wired.store,
            wired.clock,
            recorder.model,
            retrieval_profile=RetrievalProfile.LEXICAL,
            chunks=chunks,
        )
        await service.prepare(wired.ctx, asking(wired, QUESTION, "lexical"))
        embedder = chunks.dense.embedder if chunks.dense else None
        assert isinstance(embedder, FakeEmbedder) and embedder.query_texts == []  # never embedded

    assert baseline.projection() == recorder.projection()
    payload = payload_of(recorder)
    assert set(payload) == {"domain", "sources", "facts"}  # no retrieval fields were added
    assert history_texts(payload) == []  # and lexical misses the paraphrase, as it always did


async def test_the_hybrid_profile_gives_the_specialist_the_paraphrase_lexical_misses(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path) as r:
        stage_d5_source(r.store, r.ctx, connection_of(r), "trip", PARAPHRASE)
        stage_d5_source(r.store, r.ctx, connection_of(r), "other", "A reunião é na terça")
        chunks = index_for(r, FakeEmbedder(concepts=CONCEPTS))
        recorder = Recorder()
        service = NextStepService(
            r.store,
            r.clock,
            recorder.model,
            retrieval_profile=RetrievalProfile.HYBRID,
            chunks=chunks,
        )

        publication = await service.prepare(r.ctx, asking(r, QUESTION, "hybrid"))

        payload = payload_of(recorder)
        assert history_texts(payload)[0] == PARAPHRASE
        assert (payload["history_status"], payload["truncated"], payload["degraded"]) == (
            "complete",
            False,
            False,
        )
        assert "retrieval hybrid" in publication.result.constraints
        assert not any(c.startswith("retrieval degraded") for c in publication.result.constraints)


async def test_hybrid_with_the_embedder_down_falls_back_to_lexical_and_says_degraded(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path) as r:
        stage_d5_source(r.store, r.ctx, connection_of(r), "trip", PARAPHRASE)
        embedder = FakeEmbedder(concepts=CONCEPTS)
        chunks = index_for(r, embedder)
        embedder.available = False
        recorder = Recorder()
        service = NextStepService(
            r.store,
            r.clock,
            recorder.model,
            retrieval_profile=RetrievalProfile.HYBRID,
            chunks=chunks,
        )

        # words the message really contains, so the lexical lane alone finds it
        publication = await service.prepare(r.ctx, asking(r, "voo dezembro", "down"))

        payload = payload_of(recorder)
        assert history_texts(payload) == [PARAPHRASE]
        assert payload["degraded"] is True
        assert payload["history_status"] == "incomplete"
        assert "retrieval degraded: embedder_unavailable" in publication.result.constraints


async def test_a_hybrid_profile_without_a_dense_lane_is_refused_when_the_service_is_built(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path) as r:
        with pytest.raises(PaError) as caught:
            NextStepService(
                r.store, r.clock, Recorder().model, retrieval_profile=RetrievalProfile.HYBRID
            )
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        with pytest.raises(PaError):
            NextStepService(
                r.store,
                r.clock,
                Recorder().model,
                retrieval_profile=RetrievalProfile.HYBRID,
                chunks=ChunkIndex(r.store),  # no dense lane
            )


# --- item 4: the payload fits ------------------------------------------------------------------

SOURCE_TIME = datetime(2026, 10, 24, 8, tzinfo=UTC)
CONNECTION = ConnectionId("conn_payload")


def excerpt(number: int, text: str) -> EvidenceExcerpt:
    return EvidenceExcerpt(
        evidence=EvidenceRef(
            source_event_id=EventId(f"evt_{number:04d}"),
            revision="1",
            provider_id=f"provider_{number}",
            span_start=0,
            span_end=len(text),
            observed_at=SOURCE_TIME,
        ),
        text=text,
        connection_id=CONNECTION,
        connection_generation=1,
        content_hash="sha256:" + "a" * 64,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=SOURCE_TIME,
            zone="Europe/Brussels",
        ),
        event_kind=EventKind.MESSAGE,
    )


def selection(
    *, trigger: int, history: int, facts: int = 0, size: int = 400, truncated: bool = False
) -> ContextSelection:
    def text(kind: str, n: int) -> str:
        return (f"{kind} {n} " + "synthetic words " * 40)[:size]

    return ContextSelection(
        owner_id=OwnerId("owner_payload"),
        owner_epoch=1,
        condition=ContextCondition.B1,
        connection_ids=(CONNECTION,),
        cutoff=SOURCE_TIME + timedelta(hours=1),
        valid_at=SOURCE_TIME + timedelta(hours=1),
        trigger=tuple(excerpt(n, text("trigger", n)) for n in range(trigger)),
        history=tuple(excerpt(100 + n, text("history", n)) for n in range(history)),
        facts=tuple(
            FactContext(
                subject_id=EntityId(f"entity_{n}"),
                predicate=f"synthetic.predicate.{n}." + "x" * 60,
                status=FactQueryStatus.MISSING,
            )
            for n in range(facts)
        ),
        history_index_status=IndexStatus.COMPLETE,
        truncated=truncated,
    )


def test_a_payload_that_does_not_fit_loses_history_last_hit_first_and_never_the_trigger() -> None:
    """Six trigger messages and eight history hits are more than the specialist may read at once
    (3,072 bytes). That was a hard `budget_exhausted`; the builder's drop order applies instead."""
    chosen = selection(trigger=6, history=8, facts=4, size=300)
    assert len(canonical_json(specialist_payload("deadline", chosen, report_retrieval=False))) > 0

    payload = specialist_payload("deadline", chosen, report_retrieval=False)

    assert len(canonical_json(payload)) <= PAYLOAD_LIMIT
    ids = [s["id"] for s in payload["sources"]]
    trigger_ids = [f"evt_{n:04d}" for n in range(6)]
    assert ids[:6] == trigger_ids  # every trigger message, in order
    kept = ids[6:]
    assert kept == [f"evt_{100 + n:04d}" for n in range(len(kept))]  # a prefix: the last went first
    assert len(kept) < 8
    assert payload["truncated"] is True
    assert payload["history_status"] == "complete" and payload["degraded"] is False
    assert len(payload["facts"]) == 4  # facts are only touched after the history is gone


def test_facts_go_after_the_history_and_the_last_fact_first() -> None:
    chosen = selection(trigger=5, history=0, facts=8, size=500)

    payload = specialist_payload("deadline", chosen, report_retrieval=False)

    assert len(canonical_json(payload)) <= PAYLOAD_LIMIT
    assert len(payload["sources"]) == 5
    assert 0 < len(payload["facts"]) < 8
    assert [f["predicate"][:22] for f in payload["facts"]] == [
        f"synthetic.predicate.{n}." for n in range(len(payload["facts"]))
    ]
    assert payload["truncated"] is True


def test_a_trigger_that_alone_exceeds_the_bound_is_still_refused() -> None:
    chosen = selection(trigger=7, history=0, size=500)  # about 3,500 bytes of trigger text
    with pytest.raises(PaError) as caught:
        specialist_payload("deadline", chosen, report_retrieval=False)
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_a_payload_that_fits_and_is_complete_has_no_retrieval_fields_under_lexical() -> None:
    chosen = selection(trigger=1, history=2, size=100)
    assert set(specialist_payload("deadline", chosen, report_retrieval=False)) == {
        "domain",
        "sources",
        "facts",
    }
    hybrid = specialist_payload("deadline", chosen, report_retrieval=True)
    assert (hybrid["history_status"], hybrid["truncated"], hybrid["degraded"]) == (
        "complete",
        False,
        False,
    )
    # A cut or an incomplete index upstream is not the fitter's doing: still no extra fields.
    cut_upstream = selection(trigger=1, history=2, truncated=True)
    assert set(specialist_payload("deadline", cut_upstream, report_retrieval=False)) == {
        "domain",
        "sources",
        "facts",
    }
    # Under hybrid the same selection is reported as truncated.
    assert specialist_payload("deadline", cut_upstream, report_retrieval=True)["truncated"] is True


def test_a_source_shows_the_day_it_was_written_not_the_day_it_was_ingested() -> None:
    """Audit2-13: "Christmas" needs the year the message was written in, and `observed_at` is
    only when John saw it. The anchor carries the source-relative time."""
    written = datetime(2025, 12, 20, 9, 30, tzinfo=UTC)
    old = excerpt(1, "Christmas plans")
    old = old.model_copy(update={"anchor": old.anchor.model_copy(update={"at": written})})
    chosen = selection(trigger=1, history=0).model_copy(update={"trigger": (old,)})
    payload = specialist_payload("deadline", chosen, report_retrieval=False)
    assert payload["sources"][0]["at"].startswith("2025-12-20T10:30")


async def test_a_clipped_history_excerpt_does_not_change_the_lexical_request(
    tmp_path: Path,
) -> None:
    """A history message of more than 512 characters is clipped to an excerpt, which marks the
    builder's selection truncated. That must not add fields to a lexical request."""
    async with rig(tmp_path) as r:
        stage_d5_source(
            r.store,
            r.ctx,
            connection_of(r),
            "long",
            "Older outline note on the synthetic outline: " + "background detail words " * 40,
        )
        recorder = Recorder()

        await r.service(recorder).prepare(r.ctx, asking(r, "synthetic outline", "clipped"))

        payload = payload_of(recorder)
        [text] = history_texts(payload)
        assert len(text) == 512  # clipped
        assert set(payload) == {"domain", "sources", "facts"}


async def test_the_runtime_fits_the_payload_instead_of_failing_the_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same through `NextStepService` and the pinned server. The builder's own byte budget is
    stricter than the read bound for any realistic text, so the bound is lowered to make the
    trimming reachable; the code path is the one a production overflow would take."""
    monkeypatch.setattr(context, "PAYLOAD_LIMIT", 900)
    async with rig(tmp_path) as r:
        for n in range(4):
            stage_d5_source(
                r.store,
                r.ctx,
                connection_of(r),
                f"history{n}",
                f"Older note {n} on the synthetic outline: " + "background detail words " * 7,
            )
        recorder = Recorder()

        await r.service(recorder).prepare(r.ctx, asking(r, "synthetic outline", "overflow"))

        payload = payload_of(recorder)
        assert len(canonical_json(payload)) <= 900
        assert len(history_texts(payload)) < 4  # the history was cut to fit
        assert payload["truncated"] is True
        assert payload["sources"][0]["text"].startswith("I will prepare")  # the trigger stays


async def test_the_result_cites_only_the_history_the_specialist_was_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The payload fitter drops the last history hits. They stay in the preparation's evidence but
    the model never read them, so the result must not cite them as its sources."""
    monkeypatch.setattr(context, "PAYLOAD_LIMIT", 900)
    async with rig(tmp_path) as r:
        staged = [
            stage_d5_source(
                r.store,
                r.ctx,
                connection_of(r),
                f"history{n}",
                f"Older note {n} on the synthetic outline: " + "background detail words " * 7,
            ).source_event_id
            for n in range(4)
        ]
        recorder = Recorder()

        published = await r.service(recorder).prepare(
            r.ctx, asking(r, "synthetic outline", "cites")
        )

        shown = {s["id"] for s in payload_of(recorder)["sources"]}
        dropped = set(staged) - shown
        assert dropped and shown & set(staged)  # some history was cut and some was kept
        cited = set(published.result.source_event_ids)
        assert not cited & dropped
        assert cited >= shown  # the trigger and the kept history are still cited
        assert dropped <= {ref.source_event_id for ref in published.preparation.request.evidence}


async def test_a_trigger_that_alone_matches_every_word_does_not_hide_the_partial_history(
    tmp_path: Path,
) -> None:
    """The AND search matched only the trigger, which the builder then removed: the history stayed
    empty and the OR fallback never ran."""
    async with rig(tmp_path) as r:
        stage_d5_source(
            r.store, r.ctx, connection_of(r), "partial", "Older note on the synthetic outline."
        )
        recorder = Recorder()

        await r.service(recorder).prepare(
            r.ctx, asking(r, "synthetic study report", "trigger-only")
        )

        # The trigger ("... the synthetic study report ...") holds all three words; the older note
        # holds one of them.
        assert history_texts(payload_of(recorder)) == ["Older note on the synthetic outline."]
