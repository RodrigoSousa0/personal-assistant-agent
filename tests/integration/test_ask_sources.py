"""D4.16: which sources a question needs, and whether each is ready, read from the store.

Code reads the connection rows; the model never sees them. A source counts as ready when its
connection is active and its first sync has published or stored something, so a freshly connected
calendar is "not synced yet" rather than "empty". Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.agents.ask_sources import (
    CALENDAR_PROVIDERS,
    GMAIL_PROVIDER,
    TELEGRAM_PROVIDER,
    WHATSAPP_PROVIDER,
    SourceKind,
    SourceState,
    SourceStatusReader,
    notice,
    notices,
    sources_needed,
)
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.gmail import GMAIL_PROVIDER as GMAIL_CONNECTOR
from pa.connectors.whatsapp import WHATSAPP_PROVIDER as WHATSAPP_CONNECTOR
from pa.core.ids import ConnectionId
from pa.core.models import Connection, ConnectionState
from tests.integration.ask_support import OTHER, World, build_world, ctx, put_event, start_world

NOW = datetime(2026, 10, 28, 11, 0, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def register(w: World, conn_id: str, provider: str, state: ConnectionState) -> ConnectionId:
    connection = Connection(
        connection_id=ConnectionId(conn_id),
        owner_id=w.ctx.owner_id,
        provider=provider,
        provider_principal="principal_x",
        state=state,
        generation=1,
    )
    w.store.connections.register_connection(w.ctx, connection, NOW)
    return connection.connection_id


def test_the_provider_names_are_the_ones_the_connectors_use() -> None:
    assert CALENDAR_PROVIDER in CALENDAR_PROVIDERS
    assert GMAIL_PROVIDER == GMAIL_CONNECTOR
    assert WHATSAPP_PROVIDER == WHATSAPP_CONNECTOR
    assert TELEGRAM_PROVIDER == "telegram"


@pytest.mark.parametrize(
    ("question", "owner_data", "agenda", "expected"),
    [
        ("Do I have any meetings?", True, True, (SourceKind.CALENDAR,)),
        ("Did Ana email me about the invoice?", True, False, (SourceKind.EMAIL,)),
        ("What did Mum say on WhatsApp?", True, False, (SourceKind.WHATSAPP,)),
        ("Did anyone write to me on Telegram?", True, False, (SourceKind.TELEGRAM,)),
        ("Did anyone mention Christmas?", True, False, (SourceKind.MESSAGES,)),
        (
            "What meetings did Mum mention on WhatsApp?",
            True,
            True,
            (SourceKind.CALENDAR, SourceKind.WHATSAPP),
        ),
        # Tasks and the owner's profile are in the database, not behind a connection.
        ("What tasks are due?", True, False, ()),
        ("Who is my dentist?", True, False, ()),
        # A general question names no source, whatever words it uses.
        ("explain how the Gregorian calendar works", False, False, ()),
        ("how do I write a polite email?", False, False, ()),
    ],
)
def test_the_sources_a_question_needs(
    question: str, owner_data: bool, agenda: bool, expected: tuple[SourceKind, ...]
) -> None:
    assert sources_needed(question, owner_data=owner_data, agenda=agenda) == expected


def test_no_connection_of_a_kind_is_not_connected(w: World) -> None:
    reader = SourceStatusReader(w.store)

    for kind in (SourceKind.CALENDAR, SourceKind.EMAIL, SourceKind.WHATSAPP, SourceKind.TELEGRAM):
        assert reader.report(w.ctx, kind).state is SourceState.NOT_CONNECTED


def test_a_calendar_with_a_stored_event_is_ready(w: World) -> None:
    start_world(w)
    put_event(w, "e1", "Review", "2026-10-28T14:00:00+01:00", "2026-10-28T15:00:00+01:00")

    assert SourceStatusReader(w.store).report(w.ctx, SourceKind.CALENDAR).ready


def test_an_active_calendar_with_nothing_stored_has_not_synced(w: World) -> None:
    start_world(w)

    report = SourceStatusReader(w.store).report(w.ctx, SourceKind.CALENDAR)

    assert report.state is SourceState.NOT_SYNCED


def test_an_active_source_whose_sync_published_nothing_new_is_ready(w: World) -> None:
    """A sync that ran and found zero events leaves a cursor: that is an empty calendar."""
    start_world(w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_cursors (owner_id, connection_id, query_fingerprint,"
            " connection_generation, version, token, coverage, published_at)"
            " VALUES (?, 'conn_calendar', 'sha256:abc', 1, 1, 'tok', 'complete',"
            " '2026-10-28T10:00:00.000000Z')",
            (w.ctx.owner_id,),
        )

    assert SourceStatusReader(w.store).report(w.ctx, SourceKind.CALENDAR).ready


def test_a_paused_connection_reports_paused_with_its_id(w: World) -> None:
    conn_id = register(w, "conn_wa", WHATSAPP_PROVIDER, ConnectionState.PAUSED)

    report = SourceStatusReader(w.store).report(w.ctx, SourceKind.WHATSAPP)

    assert report.state is SourceState.PAUSED and report.connection_id == conn_id


def test_a_revoked_connection_reads_as_not_connected(w: World) -> None:
    register(w, "conn_mail", GMAIL_PROVIDER, ConnectionState.REVOKED)

    report = SourceStatusReader(w.store).report(w.ctx, SourceKind.EMAIL)

    assert report.state is SourceState.NOT_CONNECTED


def test_telegram_needs_no_sync_to_be_ready(w: World) -> None:
    register(w, "conn_tg", TELEGRAM_PROVIDER, ConnectionState.ACTIVE)

    assert SourceStatusReader(w.store).report(w.ctx, SourceKind.TELEGRAM).ready


def test_a_calendar_is_not_a_message_source_but_a_chat_connection_with_messages_is(
    w: World,
) -> None:
    start_world(w)  # adds a calendar next to the base world's chat connection

    assert SourceStatusReader(w.store).report(w.ctx, SourceKind.MESSAGES).ready
    only_calendars = SourceStatusReader(w.store, calendar_providers=("chat_fixture",))
    # With the chat provider counted as a calendar, no message source is left.
    assert only_calendars.report(w.ctx, SourceKind.MESSAGES).state is SourceState.NOT_SYNCED


def test_another_owners_connection_is_not_mine(w: World) -> None:
    other = ctx(OTHER)
    w.store.connections.register_connection(
        other,
        Connection(
            connection_id=ConnectionId("conn_other_wa"),
            owner_id=OTHER,
            provider=WHATSAPP_PROVIDER,
            provider_principal="principal_o",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        NOW,
    )

    assert SourceStatusReader(w.store).report(w.ctx, SourceKind.WHATSAPP).state is (
        SourceState.NOT_CONNECTED
    )


def test_only_the_sources_that_are_not_ready_are_listed(w: World) -> None:
    register(w, "conn_tg", TELEGRAM_PROVIDER, ConnectionState.ACTIVE)

    missing = SourceStatusReader(w.store).missing(
        w.ctx, [SourceKind.TELEGRAM, SourceKind.CALENDAR, SourceKind.CALENDAR]
    )

    assert [r.kind for r in missing] == [SourceKind.CALENDAR]  # once, and not the ready one


def test_the_notice_for_a_ready_source_is_none_and_for_two_missing_ones_has_two_lines(
    w: World,
) -> None:
    reader = SourceStatusReader(w.store)
    reports = reader.missing(w.ctx, [SourceKind.CALENDAR, SourceKind.EMAIL])

    assert notice(reader.report(w.ctx, SourceKind.MESSAGES), "en") is None
    text = notices(reports, "en")
    assert text.splitlines()[0].startswith("Your Google Calendar isn't connected yet.")
    assert text.splitlines()[1].startswith("Your Gmail isn't connected yet.")
