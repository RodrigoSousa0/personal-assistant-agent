"""D4.13 item 2: the production handoff asks history retrieval for the obligation's own words.

The title is model-written English; the source is often Portuguese. The handoff builder therefore
adds keywords from the verbatim quotes the obligation cites, the names of the people its facts are
about, and passes the cited events as exact IDs. Synthetic data only; the store is seeded by the
real triage path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa import app
from pa.agents.handoff import HandoffBuilder, history_query
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from pa.obligations.service import ObligationService
from pa.ops.d5_fixture import stage_d5_source
from tests.integration.test_assistant_workflows import NOW, seed

pytestmark = pytest.mark.anyio

# --- the query text ----------------------------------------------------------------------------


def test_quote_words_lead_then_names_then_the_title() -> None:
    text = history_query(
        quotes=["Vamos reservar o voo para Lisboa no Natal?"],
        names=["Marta Silva"],
        title="Book flights for the family trip",
    )
    words = text.split()
    assert words[:4] == ["Vamos", "reservar", "voo", "Lisboa"]  # stop words and "Natal" cut by cap
    assert words[4:6] == ["Marta", "Silva"]
    assert text.endswith("Book flights for the family trip")


def test_the_first_eight_keywords_are_distinct_content_words() -> None:
    text = history_query(
        quotes=["voo voo voo de a o para 12 2026-10-26 Lisboa"],
        names=[],
        title="Voo to Lisboa on the day before Christmas for everybody",
    )
    # repeated, stop, numeric and short words are not keywords; the title adds its own words
    assert text.split()[:5] == ["voo", "Lisboa", "day", "Christmas", "everybody"]


def test_the_query_fits_the_request_and_never_ends_in_half_a_word() -> None:
    text = history_query(quotes=["voo"], names=[], title="word " * 80)
    assert len(text) <= 256
    assert not text.endswith("wor") and text.split()[-1] == "word"


def test_a_title_alone_is_unchanged_for_a_short_title() -> None:
    assert history_query(quotes=[], names=[], title="Prepare report") == "Prepare report"


# --- the builder -------------------------------------------------------------------------------


async def test_the_handoff_searches_the_cited_quote_words_not_only_the_title(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    await seed(db)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        # The title shares no word with the source the obligation cites.
        renamed = obligation.model_copy(update={"title": "Order the flowers"})

        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, renamed)

        assert built is not None
        query = built.context.history_query
        assert query.startswith("prepare synthetic study report")  # from the cited message
        assert query.endswith("Order the flowers")  # and the title is kept for the dense lane
        assert len(query) <= 256


async def test_the_obligations_cited_events_are_passed_as_exact_ids_except_the_trigger(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    await seed(db)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        plain = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, obligation)
        assert plain is not None
        connection = plain.context.connection_ids[0]
        # The cited evidence is the trigger itself: nothing to pin beyond the window.
        assert plain.context.history_exact_ids == ()

        cited = stage_d5_source(store, ctx, connection, "cited", "The report is due on Monday.")
        later = obligation.model_copy(update={"evidence": (*obligation.evidence, cited)})
        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, later)

        assert built is not None
        assert built.context.history_exact_ids == (cited.source_event_id,)


async def test_an_erased_citation_leaves_no_quote_and_no_exact_id(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    await seed(db)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        connection = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, obligation)
        assert connection is not None
        cited = stage_d5_source(
            store, ctx, connection.context.connection_ids[0], "gone", "Secretword about Monday."
        )
        assert erase_event_body(store, ctx, cited.source_event_id)

        later = obligation.model_copy(update={"evidence": (*obligation.evidence, cited)})
        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, later)

        assert built is not None
        assert built.context.history_exact_ids == ()
        assert "Secretword" not in built.context.history_query


async def test_a_citation_on_another_connection_is_not_pinned(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    await seed(db)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, obligation)
        assert built is not None
        elsewhere = ConnectionId("conn_elsewhere")
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=elsewhere,
                owner_id=ctx.owner_id,
                provider="fixture",
                provider_principal="synthetic_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        outside = stage_d5_source(store, ctx, elsewhere, "outside", "Another chat entirely.")
        later = obligation.model_copy(update={"evidence": (*obligation.evidence, outside)})

        rebuilt = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, later)

        assert rebuilt is not None
        assert rebuilt.context.history_exact_ids == ()
        assert rebuilt.context.connection_ids == built.context.connection_ids
