"""D3.21 / AD-31: the bridge's text mode. Every chat on the paired account is read in full, groups
included; the chats the owner excluded keep metadata only; the transit copy of the text is blanked
once the adapter's cursor passed it; a logged-out session says so and is not retried.

The Neonize client is the fake of `test_neonize_bridge`. Every text and ID is synthetic."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.contract.test_neonize_bridge import (
    CONN,
    FRIEND_CHAT,
    GROUP2_CHAT,
    GROUP_CHAT,
    NOW,
    OWNER,
    SELF_CHAT,
    EvHistory,
    EvLoggedOut,
    EvMessage,
    batch,
    history_sync,
    make_bridge,
    text_message,
)

from pa.connectors.neonize_bridge import (
    BridgeLog,
    BridgeMode,
    IdHasher,
    LogKind,
    LogRow,
    Origin,
    log_path,
    whatsapp_dir,
)
from pa.connectors.whatsapp import (
    MAX_EXCLUSIONS_BYTES,
    BridgeLoggedOut,
    ChatExclusions,
    ExcludingBridge,
    WhatsAppAdapter,
)
from pa.core.models import ProviderPage
from pa.core.results import ErrorCategory, PaError

KEY = b"k" * 32
HASHER = IdHasher(KEY)
WORDS_FRIEND = "fr9-friend-private-words"
WORDS_GROUP = "gr3-group-private-words"
WORDS_EXCLUDED = "ex5-excluded-private-words"


class NoEchoes:
    def find(self, connection_id: str, chat_id: str, provider_message_id: str) -> None:
        return None


def text_bridge(tmp_path: Path, **kwargs):  # type: ignore[no-untyped-def] # test helper
    exclusions = ChatExclusions(whatsapp_dir(tmp_path))
    bridge, client = make_bridge(
        tmp_path, mode=BridgeMode.TEXT, storage_checked=True, exclusions=exclusions, **kwargs
    )
    return bridge, client, exclusions


def adapter_over(bridge, exclusions: ChatExclusions) -> WhatsAppAdapter:  # type: ignore[no-untyped-def]
    return WhatsAppAdapter(
        ExcludingBridge(bridge, exclusions),
        owner_id=OWNER,
        connection_id=CONN,
        principal=HASHER.sender(SELF_CHAT),
        sent_messages=NoEchoes(),
    )


def file_bytes(directory: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(directory.glob("whatsapp/bridge-log.db*")))


async def three_chats(tmp_path: Path, exclude: str | None = GROUP2_CHAT):  # type: ignore[no-untyped-def]
    bridge, client, exclusions = text_bridge(tmp_path)
    if exclude is not None:
        exclusions.write(frozenset({HASHER.chat(exclude)}))
    await bridge.start()
    await client.fire(EvMessage, text_message(FRIEND_CHAT, "F1", WORDS_FRIEND))
    await client.fire(EvMessage, text_message(GROUP_CHAT, "G1", WORDS_GROUP))
    await client.fire(EvMessage, text_message(GROUP2_CHAT, "X1", WORDS_EXCLUDED))
    return bridge, client, exclusions


@pytest.mark.anyio
async def test_text_mode_logs_every_chat_group_included_and_an_excluded_chat_only_as_metadata(
    tmp_path: Path,
) -> None:
    bridge, _, _exclusions = await three_chats(tmp_path)

    stored = file_bytes(tmp_path)
    assert WORDS_FRIEND.encode() in stored and WORDS_GROUP.encode() in stored
    assert WORDS_EXCLUDED.encode() not in stored  # never reached the file
    page = await bridge.read(None, 10)
    assert [e.withheld for e in page.events] == [False, False, True]
    assert [e.chat_id for e in page.events][2] == HASHER.chat(GROUP2_CHAT)  # the row is there
    assert bridge.log.summary().events_logged == 3  # tallies keep counting the excluded chat
    bridge.close()


@pytest.mark.anyio
async def test_the_adapter_stages_the_included_chats_and_nothing_of_the_excluded_one(
    tmp_path: Path,
) -> None:
    bridge, _, exclusions = await three_chats(tmp_path)

    page = await adapter_over(bridge, exclusions).fetch_page(batch(), None, None)

    assert isinstance(page, ProviderPage)
    assert sorted(item.body for item in page.items) == [WORDS_FRIEND, WORDS_GROUP]
    assert {item.event.resource_id for item in page.items} == {
        HASHER.chat(FRIEND_CHAT),
        HASHER.chat(GROUP_CHAT),
    }
    assert page.final_token == "4"  # the excluded entry still moved the cursor
    bridge.close()


@pytest.mark.anyio
async def test_a_chat_excluded_after_it_was_logged_is_not_read_and_its_logged_text_is_blanked(
    tmp_path: Path,
) -> None:
    bridge, _, exclusions = await three_chats(tmp_path, exclude=None)
    exclusions.write(frozenset({HASHER.chat(GROUP2_CHAT)}))

    page = await adapter_over(bridge, exclusions).fetch_page(batch(), None, None)
    assert isinstance(page, ProviderPage)
    assert WORDS_EXCLUDED not in {item.body for item in page.items}  # not read, even though logged

    assert bridge.log.scrub_chat(HASHER.chat(GROUP2_CHAT)) == 1
    bridge.log._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # type: ignore[attr-defined] # test peeks
    assert WORDS_EXCLUDED.encode() not in file_bytes(tmp_path)
    bridge.close()


@pytest.mark.anyio
async def test_the_transit_copy_is_blanked_once_the_cursor_passed_it_and_a_rebuild_reads_nothing(
    tmp_path: Path,
) -> None:
    bridge, _, exclusions = await three_chats(tmp_path)
    adapter = adapter_over(bridge, exclusions)
    first = await adapter.fetch_page(batch(), None, None)
    assert isinstance(first, ProviderPage) and first.final_token == "4"

    assert bridge.scrub_through(4) == 2  # the excluded row had no text to blank

    bridge.log._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # type: ignore[attr-defined] # test peeks
    stored = file_bytes(tmp_path)
    assert WORDS_FRIEND.encode() not in stored and WORDS_GROUP.encode() not in stored
    assert bridge.log.summary().events_logged == 3  # the metadata stays for `john sources`
    again = await adapter.fetch_page(batch(), None, None)  # a rebuild from the start
    assert isinstance(again, ProviderPage) and again.items == ()
    bridge.close()


@pytest.mark.anyio
async def test_history_sync_text_is_kept_in_text_mode_and_never_in_probe_mode(
    tmp_path: Path,
) -> None:
    bridge, client, _ = text_bridge(tmp_path)
    await bridge.start()
    await client.fire(EvHistory, history_sync({FRIEND_CHAT: [("H1", WORDS_FRIEND, 1_700_000_000)]}))
    page = await bridge.read(None, 10)
    assert [e.text for e in page.events if not e.withheld] == [WORDS_FRIEND]
    bridge.close()

    probe_dir = tmp_path / "probe"
    probe, probe_client = make_bridge(probe_dir)
    await probe.start()
    await probe_client.fire(
        EvHistory, history_sync({FRIEND_CHAT: [("H1", WORDS_FRIEND, 1_700_000_000)]})
    )
    assert WORDS_FRIEND.encode() not in file_bytes(probe_dir)
    probe.close()


def test_a_probe_log_upgrades_in_place_and_its_old_rows_stay_metadata_only(
    tmp_path: Path,
) -> None:
    probe = BridgeLog(log_path(tmp_path))
    probe.append(
        LogRow(
            LogKind.MESSAGE,
            Origin.LIVE,
            NOW,
            chat_ref="chat_a",
            sender_ref="snd_a",
            message_ref="msg_a",
            sent_at=NOW,
            has_text=True,
        )
    )
    probe.close()

    text = BridgeLog(log_path(tmp_path), mode=BridgeMode.TEXT)

    assert text.mode is BridgeMode.TEXT
    (event,) = text.read(None, 10).events
    assert event.withheld is True  # an old row never had text
    text.close()
    with pytest.raises(PaError) as caught:  # and a probe cannot reopen a log that stores text
        BridgeLog(log_path(tmp_path), mode=BridgeMode.PROBE)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


@pytest.mark.anyio
async def test_a_logged_out_session_raises_the_same_typed_error_every_time_and_is_not_retried(
    tmp_path: Path,
) -> None:
    bridge, client, exclusions = text_bridge(tmp_path)
    await bridge.start()
    await client.fire(EvLoggedOut, SimpleNamespace())

    for _ in range(3):
        with pytest.raises(BridgeLoggedOut):
            await bridge.read(None, 10)
    with pytest.raises(PaError) as caught:
        await adapter_over(bridge, exclusions).fetch_page(batch(), None, None)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "john whatsapp pair" in str(caught.value)
    assert bridge.session_ended.is_set()
    bridge.close()


@pytest.mark.anyio
async def test_the_log_is_read_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge, _, _ = await three_chats(tmp_path)
    threads: list[str] = []
    real = bridge.log.read

    def spy(after_seq: int | None, limit: int):  # type: ignore[no-untyped-def]
        threads.append(threading.current_thread().name)
        return real(after_seq, limit)

    monkeypatch.setattr(bridge.log, "read", spy)

    await bridge.read(None, 10)

    assert threads and threads[0] != threading.main_thread().name
    bridge.close()


@pytest.mark.anyio
async def test_no_message_text_reaches_a_log_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bridge, client, exclusions = await three_chats(tmp_path)
    await adapter_over(bridge, exclusions).fetch_page(batch(), None, None)
    await client.fire(EvLoggedOut, SimpleNamespace())
    with pytest.raises(BridgeLoggedOut):
        await bridge.read(None, 10)
    bridge.close()

    for words in (WORDS_FRIEND, WORDS_GROUP, WORDS_EXCLUDED):
        assert words not in caplog.text


def test_the_exclusions_file_survives_garbage_and_oversize(tmp_path: Path) -> None:
    exclusions = ChatExclusions(tmp_path)
    assert exclusions.chats == frozenset()
    exclusions.write(frozenset({"chat_b", "chat_a"}))
    assert exclusions.chats == {"chat_a", "chat_b"}
    exclusions.path.write_text("{not json", encoding="utf-8")
    assert exclusions.chats == {"chat_a", "chat_b"}  # the last good set stands in memory
    assert exclusions.read().readable is False
    exclusions.path.write_text('{"chats": ["x"]}' + " " * (MAX_EXCLUSIONS_BYTES + 10), "utf-8")
    assert exclusions.read().readable is False
    assert ChatExclusions(tmp_path).chats == frozenset()  # a fresh process has no good set


def test_a_sqlite_log_with_text_is_one_file_and_reads_by_another_connection(
    tmp_path: Path,
) -> None:
    log = BridgeLog(log_path(tmp_path), mode=BridgeMode.TEXT)
    log.append(
        LogRow(
            LogKind.MESSAGE,
            Origin.LIVE,
            NOW,
            chat_ref="chat_a",
            sender_ref="snd_a",
            message_ref="msg_a",
            sent_at=NOW,
            has_text=True,
            text=WORDS_FRIEND,
        )
    )
    with sqlite3.connect(log_path(tmp_path)) as other:
        assert other.execute("SELECT text FROM bridge_log").fetchone()[0] == WORDS_FRIEND
    log.close()


# --- review round: fail closed, caching, and scrubbing that leaves nothing behind -------------


@pytest.mark.anyio
@pytest.mark.parametrize("damage", ["{not json", '{"chats": "x"}', "[]", "\xff\xfe"])
async def test_an_unreadable_exclusions_file_withholds_all_text_for_that_read(
    tmp_path: Path, damage: str
) -> None:
    bridge, _, exclusions = await three_chats(tmp_path)
    first = await ExcludingBridge(bridge, exclusions).read(None, 10)
    assert [e.withheld for e in first.events] == [False, False, True]
    exclusions.path.write_bytes(damage.encode("latin-1"))

    broken = await ExcludingBridge(bridge, exclusions).read(None, 10)

    assert all(e.withheld and e.text == "" for e in broken.events)  # nothing is readable
    assert len(broken.events) == 3  # the cursor still has something to move past
    exclusions.write(frozenset({HASHER.chat(GROUP2_CHAT)}))  # the owner repairs the file
    fixed = await ExcludingBridge(bridge, exclusions).read(None, 10)
    assert [e.withheld for e in fixed.events] == [False, False, True]
    bridge.close()


@pytest.mark.anyio
async def test_a_damaged_exclusions_file_at_start_up_keeps_no_text_in_the_log(
    tmp_path: Path,
) -> None:
    """Audit3-2: the last good set is empty at start-up, so reading only `.chats` let every
    chat's text into the transit log while the file could not be trusted."""
    bridge, client, exclusions = text_bridge(tmp_path)
    exclusions.path.parent.mkdir(parents=True, exist_ok=True)
    exclusions.path.write_bytes(b"{not json")
    await bridge.start()

    await client.fire(EvMessage, text_message(GROUP2_CHAT, "X1", WORDS_EXCLUDED))
    await client.fire(EvMessage, text_message(FRIEND_CHAT, "F1", WORDS_FRIEND))

    assert WORDS_EXCLUDED.encode() not in file_bytes(tmp_path)
    assert WORDS_FRIEND.encode() not in file_bytes(tmp_path)
    bridge.close()


def test_the_exclusions_are_cached_until_the_file_changes(tmp_path: Path) -> None:
    exclusions = ChatExclusions(tmp_path)
    exclusions.write(frozenset({"chat_a"}))
    opened: list[str] = []
    real_open = Path.open

    def counting_open(self: Path, *args, **kwargs):  # type: ignore[no-untyped-def] # test spy
        opened.append(self.name)
        return real_open(self, *args, **kwargs)

    Path.open = counting_open  # type: ignore[method-assign] # count the reads
    try:
        for _ in range(5):
            assert exclusions.chats == {"chat_a"}
        reads = len(opened)
        other = ChatExclusions(tmp_path)  # another process writes later
        other.write(frozenset({"chat_a", "chat_b"}))
        assert exclusions.chats == {"chat_a", "chat_b"}
    finally:
        Path.open = real_open  # type: ignore[method-assign]
    assert reads == 1


def test_a_write_above_the_size_cap_is_refused_and_leaves_the_file_alone(tmp_path: Path) -> None:
    exclusions = ChatExclusions(tmp_path)
    exclusions.write(frozenset({"chat_a"}))
    too_many = frozenset(f"chat_{i:040d}" for i in range(MAX_EXCLUSIONS_BYTES // 40))
    with pytest.raises(PaError) as caught:
        exclusions.write(too_many)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert ChatExclusions(tmp_path).chats == {"chat_a"}
    assert MAX_EXCLUSIONS_BYTES == 1024 * 1024


@pytest.mark.anyio
async def test_scrubbing_leaves_no_text_in_the_database_or_its_wal(tmp_path: Path) -> None:
    bridge, _, _ = await three_chats(tmp_path, exclude=None)
    assert WORDS_FRIEND.encode() in file_bytes(tmp_path)

    assert bridge.log.scrub_chat(HASHER.chat(GROUP_CHAT)) == 1
    assert WORDS_GROUP.encode() not in file_bytes(tmp_path)  # no manual checkpoint

    assert bridge.scrub_through(4) >= 1
    stored = file_bytes(tmp_path)
    assert WORDS_FRIEND.encode() not in stored and WORDS_EXCLUDED.encode() not in stored
    bridge.close()


@pytest.mark.anyio
async def test_pruning_consumed_rows_leaves_no_text_in_the_database_or_its_wal(
    tmp_path: Path,
) -> None:
    bridge, _, _ = await three_chats(tmp_path, exclude=None)
    assert WORDS_GROUP.encode() in file_bytes(tmp_path)

    assert bridge.log.prune_consumed(4, NOW + timedelta(days=1)) == 4

    stored = file_bytes(tmp_path)
    for words in (WORDS_FRIEND, WORDS_GROUP, WORDS_EXCLUDED):
        assert words.encode() not in stored
    bridge.close()
