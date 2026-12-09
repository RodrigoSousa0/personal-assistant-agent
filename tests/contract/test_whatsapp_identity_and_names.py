"""D3.x: the owner's own identity from the linked device, and chat names kept locally.

Synthetic data only: the fake Neonize client of `test_neonize_bridge` with invented numbers and
invented names ("Family group", "Mark"). Nothing pairs, connects or sends.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.contract.test_neonize_bridge import (
    FRIEND_CHAT,
    FRIEND_NUMBER,
    GROUP_CHAT,
    GROUP_ID,
    ME_LID,
    ME_NUMBER,
    NOW,
    EvHistory,
    EvMessage,
    FakeNeonize,
    history_sync,
    jid,
    make_bridge,
    text_message,
)

from pa.connectors.neonize_bridge import (
    IdHasher,
    log_path,
    pair_account,
    read_own_identity,
    whatsapp_dir,
)
from pa.connectors.whatsapp import (
    CHAT_NAME_MAX_CHARS,
    CHAT_NAMES_FILE_NAME,
    ChatNames,
    clean_chat_name,
)
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.onboarding import _scan_own_sender  # pyright: ignore[reportPrivateUsage]
from pa.ops.sources import NO_NAME_YET, chat_rows, render_chat_rows

KEY = b"k" * 32
HASHER = IdHasher(KEY)
OWN_PHONE = f"{ME_NUMBER}@s.whatsapp.net"
OWN_LID = f"{ME_LID}@lid"
FAMILY = "Family group"
MARK = "Mark"


class NamedFake(FakeNeonize):
    """A client whose session knows a group subject and a contact's saved name."""

    def __init__(self, *, groups: Any = None, contacts: Any = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._groups = (
            [SimpleNamespace(JID=jid(GROUP_ID, "g.us"), GroupName=FAMILY)]
            if groups is None
            else groups
        )
        self._contacts = (
            [
                SimpleNamespace(
                    JID=jid(FRIEND_NUMBER),
                    Info=SimpleNamespace(FullName=MARK, FirstName="", PushName="", BusinessName=""),
                )
            ]
            if contacts is None
            else contacts
        )
        self.contact = SimpleNamespace(get_all_contacts=self._get_all_contacts)

    async def get_joined_groups(self) -> Any:
        return self._groups

    async def _get_all_contacts(self) -> Any:
        return self._contacts


def names_at(folder: Path, **kwargs: Any) -> ChatNames:
    """The names store reading at the tests' fixed time (retention uses the clock)."""
    return ChatNames(folder, clock=VirtualClock(NOW), **kwargs)


async def seen_chats(bridge: Any) -> None:
    """Put the group chat and the friend chat into the bridge log, as history would."""
    client = bridge._client._client
    await client.fire(EvMessage, text_message(GROUP_CHAT, "S1", "hello", sender=FRIEND_CHAT))
    await client.fire(EvMessage, text_message(FRIEND_CHAT, "S2", "hi"))


def read_all(bridge: Any) -> list[Any]:
    return list(bridge.log.read(None, 1000).events)


def own_senders(bridge: Any) -> set[str]:
    return {e.sender_handle for e in read_all(bridge) if e.from_me}


# --- own identity -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_own_messages_as_phone_jid_lid_and_device_suffix_are_one_owner_reference(
    tmp_path: Path,
) -> None:
    bridge, client = make_bridge(tmp_path, NamedFake())
    await bridge.start()
    try:
        # text_message gives the sender a device suffix (device=3); the LID form is a second one.
        await client.fire(
            EvMessage,
            text_message(FRIEND_CHAT, "M1", "hi", sender=OWN_PHONE, from_me=True),
        )
        await client.fire(
            EvMessage, text_message(FRIEND_CHAT, "M2", "hi", sender=OWN_LID, from_me=True)
        )
        await client.fire(EvHistory, history_sync({FRIEND_CHAT: [("H1", "old", 1)]}))
        expected = HASHER.sender(OWN_PHONE)
        assert own_senders(bridge) == {expected}
        assert read_own_identity(tmp_path) == (expected, HASHER.sender(OWN_LID))
        # The connect step reads the same log and succeeds.
        assert _scan_own_sender(bridge.log, read_own_identity(tmp_path)) == expected  # pyright: ignore[reportArgumentType]
    finally:
        await bridge.stop()
        bridge.close()


@pytest.mark.anyio
async def test_a_log_written_with_both_forms_connects_through_the_device_identity(
    tmp_path: Path,
) -> None:
    # The log of Rodrigo's laptop: many rows by one form, one by another. The log cannot be
    # re-derived (hashes only); the device identity picks the one that is the account.
    bridge, _ = make_bridge(tmp_path, NamedFake())
    await bridge.start()
    try:
        phone, lid = HASHER.sender(OWN_PHONE), HASHER.sender(OWN_LID)
        from pa.connectors.neonize_bridge import LogKind, LogRow, Origin

        for n, sender in enumerate([lid] + [phone] * 4):
            bridge.log.append(
                LogRow(
                    LogKind.MESSAGE,
                    Origin.LIVE,
                    NOW,
                    chat_ref=HASHER.chat(FRIEND_CHAT),
                    sender_ref=sender,
                    message_ref=HASHER.message(f"old{n}"),
                    from_me=True,
                    forwarded=False,
                    has_text=True,
                    is_group=False,
                    sent_at=NOW,
                )
            )
        assert len(own_senders(bridge)) == 2
        assert _scan_own_sender(bridge.log, read_own_identity(tmp_path)) == phone  # pyright: ignore[reportArgumentType]
    finally:
        await bridge.stop()
        bridge.close()


@pytest.mark.anyio
async def test_a_truly_foreign_own_form_is_refused_with_a_next_step(tmp_path: Path) -> None:
    bridge, _ = make_bridge(tmp_path, NamedFake())
    await bridge.start()
    try:
        from pa.connectors.neonize_bridge import LogKind, LogRow, Origin

        for n, who in enumerate(("someone-else@s.whatsapp.net", "third@s.whatsapp.net")):
            bridge.log.append(
                LogRow(
                    LogKind.MESSAGE,
                    Origin.LIVE,
                    NOW,
                    chat_ref=HASHER.chat(FRIEND_CHAT),
                    sender_ref=HASHER.sender(who),
                    message_ref=HASHER.message(f"f{n}"),
                    from_me=True,
                    forwarded=False,
                    has_text=True,
                    is_group=False,
                    sent_at=NOW,
                )
            )
        with pytest.raises(PaError) as caught:
            _scan_own_sender(bridge.log, read_own_identity(tmp_path))  # pyright: ignore[reportArgumentType]
        assert caught.value.category is ErrorCategory.AMBIGUOUS
        assert "pair again" not in caught.value.failure.message
    finally:
        await bridge.stop()
        bridge.close()


@pytest.mark.anyio
async def test_the_identity_file_holds_hashes_only(tmp_path: Path) -> None:
    bridge, _ = make_bridge(tmp_path, NamedFake())
    await bridge.start()
    await bridge.stop()
    bridge.close()
    raw = (whatsapp_dir(tmp_path) / "own-identity.json").read_text()
    assert ME_NUMBER not in raw and ME_LID not in raw
    assert json.loads(raw)["senders"][0].startswith("snd_")


# --- chat names ---------------------------------------------------------------------------------


def names_bridge(tmp_path: Path, client: FakeNeonize | None = None, **kwargs: Any) -> Any:
    names = names_at(whatsapp_dir(tmp_path))
    return make_bridge(tmp_path, client or NamedFake(), chat_names=names, **kwargs)


@pytest.mark.anyio
async def test_the_bridge_keeps_group_and_contact_names_in_the_local_file(tmp_path: Path) -> None:
    bridge, _ = names_bridge(tmp_path)
    await bridge.start()
    # Only chats the bridge log already has are named (the address book is not copied).
    await seen_chats(bridge)
    await bridge.refresh_names()
    await bridge.stop()
    bridge.close()
    stored = names_at(whatsapp_dir(tmp_path)).names()
    assert stored == {HASHER.chat(GROUP_CHAT): FAMILY, HASHER.chat(FRIEND_CHAT): MARK}
    if os.name == "posix":
        assert (whatsapp_dir(tmp_path) / CHAT_NAMES_FILE_NAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.anyio
async def test_a_push_name_on_an_incoming_message_names_an_unnamed_chat(tmp_path: Path) -> None:
    bridge, client = names_bridge(tmp_path, NamedFake(groups=[], contacts=[]))
    await bridge.start()
    event = text_message(FRIEND_CHAT, "M1", "hi")
    event.Info.Pushname = "Mark"
    await client.fire(EvMessage, event)
    await bridge.stop()
    bridge.close()
    assert names_at(whatsapp_dir(tmp_path)).names() == {HASHER.chat(FRIEND_CHAT): MARK}


@pytest.mark.anyio
async def test_names_never_reach_the_log_the_logs_or_the_text_of_the_bridge(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bridge, client = names_bridge(tmp_path)
    await bridge.start()
    await client.fire(EvMessage, text_message(GROUP_CHAT, "M1", "hello", sender=FRIEND_CHAT))
    await bridge.stop()
    bridge.close()
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert FAMILY not in logged and MARK not in logged
    for path in whatsapp_dir(tmp_path).glob("bridge-log.db*"):
        assert FAMILY.encode() not in path.read_bytes() and MARK.encode() not in path.read_bytes()
    with sqlite3.connect(log_path(tmp_path)) as db:
        dump = "\n".join(db.iterdump())
    assert FAMILY not in dump and MARK not in dump


@pytest.mark.anyio
async def test_a_name_lookup_that_fails_keeps_the_bridge_reading(tmp_path: Path) -> None:
    class Broken(NamedFake):
        async def get_joined_groups(self) -> Any:
            raise RuntimeError(f"boom {FAMILY}")

    bridge, _ = names_bridge(tmp_path, Broken())
    await bridge.start()  # must not raise, and must not carry the text anywhere
    assert await bridge.is_connected()
    await bridge.stop()
    bridge.close()


@pytest.mark.anyio
async def test_pair_refreshes_the_names_after_the_link_settles(tmp_path: Path) -> None:
    client = NamedFake(groups=[], contacts=[])
    bridge, _ = names_bridge(tmp_path, client)

    async def settle(_seconds: float) -> None:
        client._groups = [SimpleNamespace(JID=jid(GROUP_ID, "g.us"), GroupName=FAMILY)]
        await seen_chats(bridge)  # the history that arrived while the link settled

    lines: list[str] = []
    assert await pair_account(bridge, emit=lines.append, linger_s=1, sleep=settle) == 0
    bridge.close()
    assert names_at(whatsapp_dir(tmp_path)).names() == {HASHER.chat(GROUP_CHAT): FAMILY}
    assert not any(FAMILY in line for line in lines)


# --- the store itself ---------------------------------------------------------------------------


def test_names_are_stripped_and_capped() -> None:
    nasty = "Fam‮ily\x1b[31m\ngroup​ " + "x" * 200
    cleaned = clean_chat_name(nasty)
    assert cleaned is not None
    assert len(cleaned) <= CHAT_NAME_MAX_CHARS
    assert "‮" not in cleaned and "\x1b" not in cleaned and "\n" not in cleaned
    assert "​" not in cleaned
    assert cleaned.startswith("Family")  # controls removed, the text kept
    assert clean_chat_name("‮\x00  ") is None and clean_chat_name(5) is None


def test_the_store_drops_names_of_chats_idle_for_the_retention(tmp_path: Path) -> None:
    folder = whatsapp_dir(tmp_path)
    clock = VirtualClock(NOW)
    store = ChatNames(folder, retention_days=7, clock=clock)
    store.record("chat_old", "Old chat", NOW)
    store.record("chat_new", "New chat", NOW + timedelta(days=6))
    clock.advance(timedelta(days=8))
    # Pruned on read, with no flush in between (a reader sees nothing past retention).
    assert store.names() == {"chat_new": "New chat"}
    store.flush(clock.now(), force=True)
    assert ChatNames(folder, clock=clock).names() == {"chat_new": "New chat"}
    store.touch("chat_new", clock.now())  # message activity renews it
    clock.advance(timedelta(days=6))
    assert store.names() == {"chat_new": "New chat"}
    clock.advance(timedelta(days=2))
    assert store.names() == {}


def test_a_damaged_or_hostile_names_file_is_ignored_not_trusted(tmp_path: Path) -> None:
    folder = whatsapp_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / CHAT_NAMES_FILE_NAME).write_text('{"names": {"chat_a": {"name": 7, "seen": "x"}}')
    assert names_at(folder).names() == {}
    (folder / CHAT_NAMES_FILE_NAME).write_text(
        json.dumps({"names": {"chat_a": {"name": "A‮B", "seen": "2026-10-26T09:00:00Z"}}})
    )
    assert names_at(folder).names() == {"chat_a": "AB"}  # re-cleaned on read


def test_erase_deletes_the_file_and_forget_drops_one_name(tmp_path: Path) -> None:
    folder = whatsapp_dir(tmp_path)
    store = names_at(folder)
    store.record("chat_a", "A", NOW)
    store.record("chat_b", "B", NOW)
    store.flush(NOW, force=True)
    store.forget("chat_a", NOW)
    assert names_at(folder).names() == {"chat_b": "B"}
    store.erase()
    assert not (folder / CHAT_NAMES_FILE_NAME).exists()
    assert names_at(folder).names() == {}


# --- the owner's screens ------------------------------------------------------------------------


def seed_log(tmp_path: Path) -> tuple[str, str]:
    """A bridge log with two chats (the group busier), through the real bridge code."""
    from pa.connectors.neonize_bridge import BridgeLog, LogKind, LogRow, Origin

    clock = VirtualClock(NOW)
    whatsapp_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    log = BridgeLog(log_path(tmp_path), clock)
    group, friend = HASHER.chat(GROUP_CHAT), HASHER.chat(FRIEND_CHAT)
    for n, (chat, is_group) in enumerate([(group, True)] * 3 + [(friend, False)]):
        log.append(
            LogRow(
                LogKind.MESSAGE,
                Origin.LIVE,
                NOW,
                chat_ref=chat,
                sender_ref=HASHER.sender(FRIEND_CHAT),
                message_ref=HASHER.message(f"s{n}"),
                from_me=False,
                forwarded=False,
                has_text=True,
                is_group=is_group,
                sent_at=NOW,
            )
        )
    log.close()
    return group, friend


def test_the_chat_list_shows_names_busiest_first_and_a_placeholder_when_unknown(
    tmp_path: Path,
) -> None:
    group, friend = seed_log(tmp_path)
    store = names_at(whatsapp_dir(tmp_path))
    store.record(group, FAMILY, NOW)
    store.flush(NOW, force=True)

    rows = chat_rows(tmp_path, VirtualClock(NOW))
    lines = render_chat_rows(rows)

    assert [row.ref for row in rows] == [group, friend]
    assert FAMILY in lines[0] and "group" in lines[0]
    assert NO_NAME_YET in lines[1]
    assert HASHER.chat(GROUP_CHAT)[:20] in lines[0] or "chat_" in lines[0]  # the short ref stays


def test_a_name_with_terminal_tricks_is_displayed_as_clean_data(tmp_path: Path) -> None:
    group, _ = seed_log(tmp_path)
    folder = whatsapp_dir(tmp_path)
    (folder / CHAT_NAMES_FILE_NAME).write_text(
        json.dumps({"names": {group: {"name": "Bad\x1b[2J‮name", "seen": "2026-10-26T09:00:00Z"}}})
    )
    line = render_chat_rows(chat_rows(tmp_path, VirtualClock(NOW)))[0]
    assert "\x1b" not in line and "‮" not in line
