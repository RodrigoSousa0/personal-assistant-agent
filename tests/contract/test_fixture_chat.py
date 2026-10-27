"""D3.2 acceptance 9: the synthetic adapter reports transport facts, and a routed source message
becomes a SourceEvent whose anchor keeps the sender's zone (or admits it has none)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.connectors.base import ChatAdapter, InboundMessage
from pa.connectors.fixture_chat import load_fixture, normalise
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError

CHRISTMAS = Path(__file__).resolve().parents[2] / "sim" / "fixtures" / "chat" / "christmas.json"
OWNER = OwnerId("owner_fixture")
CONNECTION = Connection(
    connection_id=ConnectionId("conn_fixture_chat"),
    owner_id=OWNER,
    provider="fixture_chat",
    provider_principal="+00 000 000 002",
    state=ConnectionState.ACTIVE,
    generation=1,
)


def write_fixture(tmp_path: Path, messages: list[dict[str, Any]], selected: bool = True) -> Path:
    path = tmp_path / "chat.json"
    path.write_text(
        json.dumps(
            {
                "connection_id": "conn_fixture_chat",
                "provider": "fixture_chat",
                "owner_channel": {"owner_handle": "+00 000 000 002", "control_chat_id": "ctl"},
                "chats": [{"chat_id": "chat_a", "selected": selected, "messages": messages}],
            }
        ),
        encoding="utf-8",
    )
    return path


def message(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "provider_message_id": "m1",
        "sender_handle": "+00 000 000 001",
        "sent_at": "2026-10-24T19:02:00+02:00",
        "sender_zone": "Europe/Brussels",
        "text": "Vens cá a casa no Natal?",
    }
    base.update(overrides)
    return base


def only(path: Path) -> InboundMessage:
    (item,) = list(load_fixture(path).messages())
    return item


# --- The shipped Christmas fixture -------------------------------------------------------------


def test_the_adapter_satisfies_the_protocol() -> None:
    adapter: ChatAdapter = load_fixture(CHRISTMAS)
    assert list(adapter.messages())


def test_the_christmas_fixture_yields_the_chats_in_arrival_order() -> None:
    fixture = load_fixture(CHRISTMAS)
    items = list(fixture.messages())
    assert [m.provider_message_id for m in items] == ["fx_msg_001", "fx_msg_002", "fx_ctl_001"]
    family_question, owner_reply, control = items
    assert family_question.chat_id == owner_reply.chat_id == "chat_family_demo"
    assert family_question.text == "Vens cá a casa no Natal?"
    assert family_question.sender_handle != fixture.owner_handle
    assert owner_reply.sender_handle == fixture.owner_handle
    assert owner_reply.from_me is True
    assert family_question.from_me is False
    assert owner_reply.text == "Sim, depois dos exames. Vejo voos amanhã."
    assert control.chat_id == fixture.control_chat_id
    assert control.text == "/status"
    assert fixture.selected_chat_ids == frozenset({"chat_family_demo"})
    assert all(m.connection_id == "conn_fixture_chat" for m in items)


def test_the_christmas_messages_are_sent_at_1902_and_1905_brussels_time() -> None:
    first, second, _ = load_fixture(CHRISTMAS).messages()
    assert first.sent_at == datetime(2026, 10, 24, 17, 2, tzinfo=UTC)  # CEST, UTC+2
    assert second.sent_at == datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
    assert first.sender_zone == "Europe/Brussels"


def test_handles_in_the_shipped_fixture_are_obviously_fake() -> None:
    fixture = load_fixture(CHRISTMAS)
    handles = {m.sender_handle for m in fixture.messages()}
    assert all(h.startswith("+00 000 000") for h in handles)


# --- Normalisation to a SourceEvent ------------------------------------------------------------


def test_a_routed_message_becomes_a_source_event_with_the_agreed_fields() -> None:
    first, _, _ = load_fixture(CHRISTMAS).messages()
    observed = datetime(2026, 10, 24, 17, 2, 3, tzinfo=UTC)
    event, body = normalise(first, CONNECTION, observed)
    assert body == first.text
    assert event.owner_id == OWNER
    assert event.connection_id == CONNECTION.connection_id
    assert event.connection_generation == 1
    assert event.provider_id == "fx_msg_001"
    assert event.revision == "1"
    assert event.revision_authority is RevisionAuthority.PROVIDER_ORDERED
    assert event.event_kind is EventKind.MESSAGE
    assert event.provider_principal == CONNECTION.provider_principal
    assert event.resource_id == "chat_family_demo"
    assert event.author_handle == first.sender_handle
    assert event.observed_at == observed  # from the injected clock, not the sent time
    assert event.content_hash == content_hash(first.text)
    assert event.anchor.precision is TemporalPrecision.INSTANT
    assert event.anchor.provenance is AnchorProvenance.PROVIDER_TIMESTAMP
    assert event.anchor.at == first.sent_at
    assert event.anchor.zone == "Europe/Brussels"


def test_the_event_id_is_deterministic_so_a_second_run_finds_the_same_event() -> None:
    first, second, _ = load_fixture(CHRISTMAS).messages()
    a, _ = normalise(first, CONNECTION, datetime(2026, 10, 24, 17, 2, tzinfo=UTC))
    b, _ = normalise(first, CONNECTION, datetime(2026, 10, 25, 9, 0, tzinfo=UTC))
    c, _ = normalise(second, CONNECTION, datetime(2026, 10, 24, 17, 2, tzinfo=UTC))
    assert a.event_id == b.event_id
    assert a.event_id != c.event_id


def test_a_revision_gets_its_own_event_id() -> None:
    first, _, _ = load_fixture(CHRISTMAS).messages()
    original, _ = normalise(first, CONNECTION, datetime(2026, 10, 24, 17, 2, tzinfo=UTC))
    edited_msg = first.model_copy(update={"revision": "2", "edited": True, "text": "Vens cá?"})
    edited, _ = normalise(edited_msg, CONNECTION, datetime(2026, 10, 24, 17, 9, tzinfo=UTC))
    assert edited.event_kind is EventKind.EDIT
    assert edited.event_id != original.event_id
    assert edited.provider_id == original.provider_id


# --- 9. Anchors keep the sender's zone ---------------------------------------------------------


def test_a_message_sent_2358_in_brussels_has_the_local_date_of_the_24th_even_when_observed_later(
    tmp_path: Path,
) -> None:
    path = write_fixture(tmp_path, [message(sent_at="2026-10-24T23:58:00+02:00")])
    item = only(path)
    observed_after_midnight = datetime(2026, 10, 24, 22, 30, tzinfo=UTC)  # 00:30 on the 25th local
    event, _ = normalise(item, CONNECTION, observed_after_midnight)
    assert event.anchor.zone == "Europe/Brussels"
    assert event.anchor.local_date() == date(2026, 10, 24)
    # The processing-time date is a different day, which is the bug this test prevents.
    assert event.observed_at.astimezone(UTC).date() == date(2026, 10, 24)
    assert event.anchor.at == datetime(2026, 10, 24, 21, 58, tzinfo=UTC)


def test_the_zone_is_the_senders_not_the_owners(tmp_path: Path) -> None:
    path = write_fixture(
        tmp_path, [message(sent_at="2026-10-24T20:00:00-04:00", sender_zone="America/New_York")]
    )
    event, _ = normalise(only(path), CONNECTION, datetime(2026, 10, 25, 0, 5, tzinfo=UTC))
    assert event.anchor.zone == "America/New_York"
    assert event.anchor.local_date() == date(2026, 10, 24)
    assert event.anchor.at == datetime(2026, 10, 25, 0, 0, tzinfo=UTC)


def test_a_message_without_a_zone_keeps_none_and_the_date_stays_unknown(tmp_path: Path) -> None:
    raw = message()
    del raw["sender_zone"]
    path = write_fixture(tmp_path, [raw])
    item = only(path)
    assert item.sender_zone is None
    event, _ = normalise(item, CONNECTION, datetime(2026, 10, 24, 17, 3, tzinfo=UTC))
    assert event.anchor.zone is None  # never defaulted to the owner's zone or UTC
    assert event.anchor.local_date() is None
    assert event.anchor.provenance is AnchorProvenance.PROVIDER_TIMESTAMP


def test_an_explicit_null_zone_is_the_same_as_a_missing_one(tmp_path: Path) -> None:
    path = write_fixture(tmp_path, [message(sender_zone=None)])
    assert only(path).sender_zone is None


# --- Transport flags and kinds ----------------------------------------------------------------


def test_transport_flags_are_read_from_the_fixture_not_from_the_text(tmp_path: Path) -> None:
    path = write_fixture(
        tmp_path,
        [
            message(
                provider_message_id="m_fwd",
                forwarded=True,
                quoted_message_id="m_orig",
                text="not forwarded, not quoted",
            )
        ],
    )
    item = only(path)
    assert item.forwarded is True
    assert item.quoted_message_id == "m_orig"
    assert item.edited is False


def test_edit_and_delete_kinds_map_to_event_kinds(tmp_path: Path) -> None:
    path = write_fixture(
        tmp_path,
        [
            message(provider_message_id="m1", revision="1"),
            message(provider_message_id="m1", revision="2", event_kind="edit", text="Vens?"),
            message(provider_message_id="m1", revision="3", event_kind="delete", text=""),
        ],
    )
    items = list(load_fixture(path).messages())
    kinds = [normalise(i, CONNECTION, i.sent_at)[0].event_kind for i in items]
    assert kinds == [EventKind.MESSAGE, EventKind.EDIT, EventKind.DELETE]
    assert [i.edited for i in items] == [False, True, False]
    assert [i.deleted for i in items] == [False, False, True]
    assert [i.revision for i in items] == ["1", "2", "3"]


def test_a_delete_in_a_fixture_carries_no_text_even_when_the_fixture_line_has_some(
    tmp_path: Path,
) -> None:
    path = write_fixture(
        tmp_path,
        [message(provider_message_id="m1", revision="2", event_kind="delete", text="old words")],
    )
    (item,) = load_fixture(path).messages()
    event, body = normalise(item, CONNECTION, item.sent_at)
    assert event.event_kind is EventKind.DELETE
    assert body == "" and event.content_hash == content_hash("")


# --- Bad fixtures are typed errors -------------------------------------------------------------


def test_a_naive_timestamp_is_invalid_input_not_a_guess(tmp_path: Path) -> None:
    path = write_fixture(tmp_path, [message(sent_at="2026-10-24T19:02:00")])
    with pytest.raises(PaError) as caught:
        list(load_fixture(path).messages())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_an_unknown_zone_is_invalid_input(tmp_path: Path) -> None:
    path = write_fixture(tmp_path, [message(sender_zone="Mars/Olympus")])
    with pytest.raises(PaError) as caught:
        list(load_fixture(path).messages())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("content", ["not json", "[]", '{"chats": []}'])
def test_a_malformed_fixture_file_is_invalid_input(tmp_path: Path, content: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(PaError) as caught:
        load_fixture(path)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_missing_fixture_file_is_source_unavailable(tmp_path: Path) -> None:
    with pytest.raises(PaError) as caught:
        load_fixture(tmp_path / "nope.json")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_a_deleted_and_edited_flag_together_is_refused() -> None:
    with pytest.raises(ValueError, match="edited and deleted"):
        InboundMessage(
            connection_id=ConnectionId("c"),
            provider_message_id="m",
            revision="1",
            chat_id="chat",
            sender_handle="h",
            sent_at=datetime(2026, 10, 24, 17, 2, tzinfo=UTC),
            text="",
            edited=True,
            deleted=True,
        )


def test_a_naive_inbound_timestamp_is_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        InboundMessage(
            connection_id=ConnectionId("c"),
            provider_message_id="m",
            revision="1",
            chat_id="chat",
            sender_handle="h",
            sent_at=datetime(2026, 10, 24, 17, 2),  # noqa: DTZ001 - the point of the test
            text="x",
        )
