"""D4.9 acceptance 5: the context builder with the `hybrid` retrieval profile.

Hybrid selects the history evidence the lexical profile misses on a paraphrase, keeps every check
and budget the builder already had, records the profile it ran, and `lexical` stays exactly what it
was. Fixtures are synthetic; the paraphrase knowledge is a concept table in the fake embedder.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.context_builder import ContextBuilder, RetrievalProvenance
from pa.core.canonical import canonical_json
from pa.core.clock import VirtualClock
from pa.core.ids import EventId
from pa.core.models import (
    ContextCondition,
    ContextRequest,
    ContextTrace,
    EventKind,
    IndexStatus,
    RetrievalQuery,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory import dense
from pa.memory.chunk_index import ChunkIndex, ChunkQuery, HybridEvidenceRetriever
from pa.memory.chunks import Corpus
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.ops.config import RetrievalProfile
from tests.integration.test_dense_lane import (
    CHAT,
    LATER,
    MAIL,
    OTHER,
    OTHER_CHAT,
    OWNER,
    T0,
    SameVectorEmbedder,
    World,
    build,
    ctx,
)

CONCEPTS = {
    "voo": "trip",
    "flight": "trip",
    "viagem": "trip",
    "reservar": "book",
    "book": "book",
    "dezembro": "month",
    "december": "month",
    "natal": "holiday",
    "christmas": "holiday",
}


@pytest.fixture(autouse=True)
def _no_dense_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake embedders here give low cosines to related texts, so the default floor would hide
    what these tests look at. The floor has its own tests, which pass `min_cosine` explicitly."""
    monkeypatch.setattr(dense, "DEFAULT_DENSE_MIN_COSINE", -1.0)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build(tmp_path, FakeEmbedder(concepts=CONCEPTS))
    yield world
    world.store.close()


def request(
    trigger: EventId,
    query: str = "",
    *,
    exact: tuple[EventId, ...] = (),
    condition: ContextCondition = ContextCondition.B0,
) -> ContextRequest:
    return ContextRequest(
        condition=condition,
        connection_ids=(CHAT,),
        trigger_event_ids=(trigger,),
        cutoff=LATER,
        valid_at=LATER,
        history_query=query,
        history_exact_ids=exact,
    )


def builder(w: World, profile: RetrievalProfile) -> ContextBuilder:
    return ContextBuilder(
        w.store, VirtualClock(LATER + timedelta(hours=1)), retrieval_profile=profile, chunks=w.index
    )


def seed_trip(w: World) -> tuple[EventId, EventId, EventId]:
    trigger = w.event("Vamos tratar disso amanhã?", observed=T0 + timedelta(hours=2))
    target = w.event("Tenho de reservar o voo para dezembro", observed=T0)
    other = w.event("A reunião de equipa é na terça", observed=T0 + timedelta(minutes=5))
    w.indexed(trigger, target, other)
    w.embed()
    return trigger, target, other


def test_hybrid_selects_the_evidence_the_lexical_profile_misses_on_a_paraphrase(w: World) -> None:
    trigger, target, other = seed_trip(w)
    asked = request(trigger, "flight december")

    lexical = builder(w, RetrievalProfile.LEXICAL).build(ctx(), asked)
    hybrid, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(ctx(), asked)

    assert (
        lexical.history == ()
    )  # no query word occurs in any message, and lexical needs all of them
    ids = [e.evidence.source_event_id for e in hybrid.selection.history]
    assert ids[0] == target
    assert trigger not in ids
    assert hybrid.selection.history[0].text == "Tenho de reservar o voo para dezembro"
    assert target in hybrid.trace.candidate_event_ids
    assert hybrid.trace.selected_event_ids[0] == trigger
    assert provenance == RetrievalProvenance(
        profile=RetrievalProfile.HYBRID, generation_id=provenance.generation_id
    )
    assert provenance.generation_id is not None and not provenance.degraded
    assert other not in ids[:1]  # the unrelated message never outranks the paraphrase hit


def test_hybrid_stays_inside_the_byte_budget_and_the_excerpt_limits(w: World) -> None:
    trigger = w.event("Vamos tratar disso?", observed=T0 + timedelta(hours=3))
    ids = [
        w.event(
            f"nota {n} sobre a viagem de dezembro: "
            + "palavras de enchimento sem importância " * 14,
            observed=T0 + timedelta(minutes=n),
        )
        for n in range(12)
    ]
    w.indexed(trigger, *ids)
    w.embed()

    built, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, "viagem dezembro")
    )

    selection = built.selection
    assert len(canonical_json(selection)) <= TRIAGE_BUDGET.input_limit
    assert 1 <= len(selection.history) <= 8
    assert all(len(e.text) <= 512 for e in selection.history)
    assert sum(len(e.text.encode()) for e in selection.history) <= 4096
    assert set(e.evidence.source_event_id for e in selection.history) <= set(
        selection.candidate_ids
    )
    assert provenance.profile is RetrievalProfile.HYBRID


def test_the_lexical_profile_is_unchanged_byte_for_byte(w: World) -> None:
    trigger, target, _ = seed_trip(w)
    plain = ContextBuilder(w.store, VirtualClock(LATER + timedelta(hours=1)))
    for text, exact in (
        ("reunião", ()),
        ("flight december", ()),
        ("", (target,)),
        ("voo", (target,)),
    ):
        asked = request(trigger, text, exact=exact)
        reference = plain.build_with_trace(ctx(), asked)
        # Even with a dense index in reach, the lexical profile never touches it.
        configured, provenance = builder(w, RetrievalProfile.LEXICAL).build_with_provenance(
            ctx(), asked
        )
        assert configured.model_dump_json() == reference.model_dump_json()
        assert provenance == RetrievalProvenance(profile=RetrievalProfile.LEXICAL)
    fake = w.dense.embedder
    assert isinstance(fake, FakeEmbedder)
    assert fake.query_texts == []  # no query was ever embedded for the lexical profile


def test_hybrid_with_a_stopped_embedder_still_builds_and_says_it_is_degraded(w: World) -> None:
    trigger, target, _ = seed_trip(w)
    fake = w.dense.embedder
    assert isinstance(fake, FakeEmbedder)
    fake.available = False

    built, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, "voo dezembro")
    )

    assert [e.evidence.source_event_id for e in built.selection.history] == [target]
    assert provenance.degraded_reasons == ("embedder_unavailable",)
    assert built.selection.history_index_status is IndexStatus.INCOMPLETE


def test_hybrid_needs_a_chunk_index_with_a_dense_lane(w: World) -> None:
    store = w.store
    clock = VirtualClock(LATER)
    with pytest.raises(PaError) as caught:
        ContextBuilder(store, clock, retrieval_profile=RetrievalProfile.HYBRID)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        ContextBuilder(
            store, clock, retrieval_profile=RetrievalProfile.HYBRID, chunks=ChunkIndex(store)
        )


def test_hybrid_history_cannot_contain_what_the_scope_excludes_even_for_a_perfect_match(
    tmp_path: Path,
) -> None:
    world = build(tmp_path, SameVectorEmbedder())
    try:
        trigger = world.event("Vamos tratar disso?", observed=T0 + timedelta(hours=3))
        kept = world.event("nota dentro do âmbito", observed=T0)
        world.connection(OTHER_CHAT, owner=OTHER)
        foreign = world.event("nota de outro dono", owner=OTHER, cid=OTHER_CHAT)
        gone = world.event("nota apagada pelo remetente", provider_id="msg_gone")
        late = world.event("nota depois do corte", observed=LATER + timedelta(days=2))
        world.indexed(trigger, kept, gone, late)
        world.indexed(foreign, owner=OTHER)
        world.embed()
        world.embed(OTHER)
        world.retract("msg_gone")

        built = builder(world, RetrievalProfile.HYBRID).build(ctx(), request(trigger, "nota"))

        ids = {e.evidence.source_event_id for e in built.history}
        assert ids == {kept}
        assert not ids & {foreign, gone, late, trigger}
    finally:
        world.store.close()


def test_an_exact_history_id_is_pinned_first_in_hybrid_history(w: World) -> None:
    trigger, _, other = seed_trip(w)

    built = builder(w, RetrievalProfile.HYBRID).build(
        ctx(), request(trigger, "voo dezembro", exact=(other,))
    )

    assert built.history[0].evidence.source_event_id == other


def test_a_request_with_only_exact_ids_is_answered_by_the_lexical_read_and_records_hybrid(
    w: World,
) -> None:
    trigger, target, _ = seed_trip(w)
    asked = request(trigger, "", exact=(target,))

    hybrid, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(ctx(), asked)
    reference = ContextBuilder(w.store, VirtualClock(LATER + timedelta(hours=1))).build_with_trace(
        ctx(), asked
    )

    assert hybrid.selection.model_dump_json() == reference.selection.model_dump_json()
    # Only the recorded profile differs between the two traces.
    assert hybrid.trace.retrieval_profile == "hybrid"
    assert hybrid.trace.model_copy(update={"retrieval_profile": "lexical"}) == reference.trace
    assert provenance == RetrievalProvenance(profile=RetrievalProfile.HYBRID)


def test_a_legacy_whatsapp_header_is_never_part_of_the_hybrid_excerpt(w: World) -> None:
    trigger = w.event("Vamos tratar disso?", observed=T0 + timedelta(hours=3))
    old = w.event("[wa from_me=no forwarded=no quoted=]\nReservar o voo para dezembro", observed=T0)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET legacy_header=1 WHERE event_id=?", (old,))
    w.indexed(trigger, old)
    w.embed()

    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), request(trigger, "flight december"))

    (excerpt,) = built.history
    assert excerpt.text == "Reservar o voo para dezembro"
    assert excerpt.evidence.span_start == len("[wa from_me=no forwarded=no quoted=]\n")


def test_a_hit_deep_in_a_long_email_is_excerpted_from_the_chunk_that_matched(w: World) -> None:
    w.connection(MAIL, provider="gmail")
    paragraphs = [
        f"Parágrafo {n}: " + "conteúdo de enchimento sem relevância " * 12 for n in range(8)
    ]
    paragraphs.append("Fim: o voo para dezembro está reservado, número zebracorn.")
    body = "Assunto: viagem\n\n" + "\n\n".join(paragraphs)
    trigger = w.event("Vamos tratar disso?", observed=T0 + timedelta(hours=3))
    mail = w.event(body, cid=MAIL, kind=EventKind.EMAIL, observed=T0)
    w.indexed(trigger, mail)
    w.embed()
    asked = ContextRequest(
        condition=ContextCondition.B0,
        connection_ids=(CHAT, MAIL),
        trigger_event_ids=(trigger,),
        cutoff=LATER,
        valid_at=LATER,
        history_query="zebracorn",
    )

    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), asked)

    # A document chunk is about 1,024 characters (a message chunk up to 4,096) and an excerpt at
    # most 512: the query word centres the window inside the chunk. (A dense-only hit has no
    # word to centre on and starts at its chunk.)
    (excerpt,) = built.history
    assert excerpt.evidence.source_event_id == mail
    assert excerpt.evidence.span_start > 0
    assert "zebracorn" in excerpt.text
    assert excerpt.text == body[excerpt.evidence.span_start : excerpt.evidence.span_end]


def test_a_context_condition_without_history_never_searches(w: World) -> None:
    trigger, _, _ = seed_trip(w)
    built, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, "flight december", condition=ContextCondition.C0)
    )
    assert built.selection.history == ()
    fake = w.dense.embedder
    assert isinstance(fake, FakeEmbedder)
    assert fake.query_texts == []
    assert provenance.profile is RetrievalProfile.HYBRID


def test_the_owner_is_the_trusted_context_not_the_request(w: World) -> None:
    trigger, _, _ = seed_trip(w)
    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), request(trigger, "flight december"))
    assert built.owner_id == OWNER


def test_the_retrieval_profile_setting_defaults_to_lexical_and_refuses_anything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import ValidationError

    from pa.ops.config import Settings

    def make() -> Settings:
        return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only pydantic-settings argument

    assert make().retrieval_profile is RetrievalProfile.LEXICAL
    monkeypatch.setenv("PA_RETRIEVAL_PROFILE", "hybrid")
    assert make().retrieval_profile is RetrievalProfile.HYBRID
    monkeypatch.setenv("PA_RETRIEVAL_PROFILE", "dense")
    with pytest.raises(ValidationError):
        make()


# --- coverage: eligible against indexed ---------------------------------------------------------


def test_hybrid_evidence_is_incomplete_while_eligible_events_lack_chunks_or_vectors(
    w: World,
) -> None:
    seed_trip(w)
    retriever = HybridEvidenceRetriever(w.store, w.index)
    asked = RetrievalQuery(connection_ids=(CHAT,), cutoff=LATER, query="flight december")

    full = retriever.search(ctx(), asked)
    assert (full.eligible_count, full.indexed_count) == (3, 3)
    assert full.index_status is IndexStatus.COMPLETE

    late = w.event("Outra nota sobre o voo", observed=T0 + timedelta(hours=1))
    unindexed = retriever.search(ctx(), asked)
    assert (unindexed.eligible_count, unindexed.indexed_count) == (4, 3)
    assert unindexed.index_status is IndexStatus.INCOMPLETE

    w.indexed(late)  # chunked, but no vector yet: still not reachable by the dense lane
    unembedded = retriever.search(ctx(), asked)
    assert (unembedded.eligible_count, unembedded.indexed_count) == (4, 3)
    assert unembedded.index_status is IndexStatus.INCOMPLETE

    w.embed()
    done = retriever.search(ctx(), asked)
    assert (done.eligible_count, done.indexed_count) == (4, 4)
    assert done.index_status is IndexStatus.COMPLETE


def test_the_builder_reports_incomplete_history_when_the_index_is_behind(w: World) -> None:
    trigger, _, _ = seed_trip(w)
    w.event("Mais uma nota", observed=T0 + timedelta(hours=1))  # never indexed

    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), request(trigger, "flight december"))

    assert built.history_index_status is IndexStatus.INCOMPLETE


# --- pins from a query ------------------------------------------------------------------------


def test_a_crafted_history_query_pins_at_most_two_chunks_and_the_builder_records_it(
    w: World,
) -> None:
    named = [EventId("evt_" + f"{n:08x}" * 4) for n in range(1, 6)]
    for n, event_id in enumerate(named):
        w.event(f"nota de enchimento {n}", event_id=event_id, observed=T0 + timedelta(minutes=n))
    trigger = w.event("Vamos tratar disso?", observed=T0 + timedelta(hours=3))
    w.indexed(trigger, *named)
    w.embed()
    crafted = "voo " + " ".join(named) + " msg_1 msg_2 offer_3"
    assert len(crafted) <= 256

    built, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, crafted)
    )

    assert provenance.pinned_chunks == 2
    assert [e.evidence.source_event_id for e in built.selection.history[:2]] == named[:2]
    assert len(built.selection.history) <= 8


# --- a long history query ---------------------------------------------------------------------


def test_a_long_history_query_degrades_hybrid_and_is_searched_by_its_first_words_in_lexical(
    w: World,
) -> None:
    trigger, target, _ = seed_trip(w)
    # ten distinct content words: more than the eight the lexical lanes search
    long_query = "tenho reservar voo dezembro natal familia casa hotel viagem aeroporto"

    built, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, long_query)
    )

    assert built.selection.history[0].evidence.source_event_id == target
    assert provenance.degraded_reasons == ("lexical_query_truncated",)
    # D4.13: the lexical profile no longer refuses a long question (that failed a whole
    # preparation); it searches the first eight content words.
    lexical = builder(w, RetrievalProfile.LEXICAL).build(ctx(), request(trigger, long_query))
    assert lexical.history_index_status is not None


def test_function_words_do_not_make_a_query_long(w: World) -> None:
    trigger, _, _ = seed_trip(w)
    question = "tenho de reservar o voo para dezembro natal em familia"  # four function words

    _, provenance = builder(w, RetrievalProfile.HYBRID).build_with_provenance(
        ctx(), request(trigger, question)
    )

    assert provenance.degraded_reasons == ()


# --- the trace field ------------------------------------------------------------------------


def test_the_context_trace_records_the_retrieval_profile_that_selected_the_history(
    w: World,
) -> None:
    trigger, _, _ = seed_trip(w)
    asked = request(trigger, "flight december")

    hybrid = builder(w, RetrievalProfile.HYBRID).build_with_trace(ctx(), asked)
    lexical = builder(w, RetrievalProfile.LEXICAL).build_with_trace(ctx(), asked)
    plain = ContextBuilder(w.store, VirtualClock(LATER + timedelta(hours=1))).build_with_trace(
        ctx(), asked
    )

    assert hybrid.trace.retrieval_profile == "hybrid"
    assert lexical.trace.retrieval_profile == "lexical"
    assert plain.trace.retrieval_profile == "lexical"
    assert ContextTrace().retrieval_profile is None
    with pytest.raises(ValueError):
        ContextTrace(retrieval_profile="x" * 33)


# --- settings -------------------------------------------------------------------------------


def test_the_embedding_model_and_query_timeout_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from pa.memory.dense import DEFAULT_EMBEDDING_MODEL
    from pa.ops.config import Settings

    def make() -> Settings:
        return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only pydantic-settings argument

    defaults = make()
    assert defaults.embedding_model == DEFAULT_EMBEDDING_MODEL == "nomic-embed-text"
    assert defaults.embed_query_timeout_s == 5.0
    assert defaults.dense_min_cosine == 0.2
    monkeypatch.setenv("PA_EMBEDDING_MODEL", "mxbai-embed-large")
    monkeypatch.setenv("PA_EMBED_QUERY_TIMEOUT_S", "2.5")
    changed = make()
    assert (changed.embedding_model, changed.embed_query_timeout_s) == ("mxbai-embed-large", 2.5)
    monkeypatch.setenv("PA_DENSE_MIN_COSINE", "0.35")
    assert make().dense_min_cosine == 0.35
    monkeypatch.setenv("PA_DENSE_MIN_COSINE", "1.5")
    with pytest.raises(ValidationError):
        make()
    monkeypatch.setenv("PA_DENSE_MIN_COSINE", "0.2")
    monkeypatch.setenv("PA_EMBED_QUERY_TIMEOUT_S", "0")
    with pytest.raises(ValidationError):
        make()
    monkeypatch.setenv("PA_EMBED_QUERY_TIMEOUT_S", "5")
    monkeypatch.setenv("PA_EMBEDDING_MODEL", "")
    with pytest.raises(ValidationError):
        make()


GOLDEN = Path(__file__).parent / "golden" / "lexical_context_golden.json"


def test_the_lexical_profile_matches_the_golden_made_by_the_pre_d4_9_code(tmp_path: Path) -> None:
    """`golden/lexical_context_golden.json` was written by running `lexical_golden_scenario` against
    the source tree as it was before D4.9 (the integration branch without this slice). Comparing
    to it, not to another profile of the same build, is what catches a drift of the old path.
    The only difference allowed is the trace field D4.9 added."""
    import json

    from tests.integration import lexical_golden_scenario

    results = lexical_golden_scenario.run(tmp_path / "golden.db")
    for result in results:
        built = result["built"]
        assert isinstance(built, dict)
        assert built["trace"].pop("retrieval_profile") == "lexical"
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(results)) == golden


def test_at_the_default_floor_hybrid_keeps_the_paraphrase_hit_and_drops_unrelated_chunks(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    trigger, target, other = seed_trip(w)  # embedded without a floor
    monkeypatch.undo()  # drop the autouse fixture: the real default applies again
    assert dense.DEFAULT_DENSE_MIN_COSINE == 0.2
    w.dense = DenseIndex(w.store, w.dense.embedder)
    w.index = ChunkIndex(w.store, w.dense, embed_on_index=False)
    assert w.dense.min_cosine == 0.2

    found = w.index.hybrid_search(
        ctx(),
        ChunkQuery.model_validate(
            {
                "corpora": (Corpus.PERSONAL,),
                "query": "flight december",
                "cutoff": LATER,
                "now": LATER,
            }
        ),
    )
    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), request(trigger, "flight december"))

    chunk_of = {
        r["event_id"]: r["chunk_id"]
        for r in w.rows("SELECT event_id, chunk_id FROM retrieval_chunks")
    }
    # The paraphrase is similar enough (cosine about 0.30), the two other messages are not.
    assert found.dense_chunk_ids == (chunk_of[target],)
    assert [e.evidence.source_event_id for e in built.history] == [target]
    assert other not in [e.evidence.source_event_id for e in built.history]


def test_the_trigger_does_not_take_the_only_history_slot_in_the_hybrid_profile(w: World) -> None:
    """A14: the trigger holds every query word and ranks first. With room for one excerpt it used
    to fill the slot and be dropped afterwards, hiding the partial match behind it."""
    trigger = w.event("voo lisboa dezembro", observed=T0 + timedelta(hours=2))
    partial = w.event("voo para lisboa", observed=T0)
    w.indexed(trigger, partial)
    w.embed()
    asked = request(trigger, "voo lisboa dezembro").model_copy(update={"history_limit": 1})

    built = builder(w, RetrievalProfile.HYBRID).build(ctx(), asked)

    assert [e.evidence.source_event_id for e in built.history] == [partial]
