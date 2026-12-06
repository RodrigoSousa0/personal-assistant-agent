"""D3.x security-review fixes: erasure against a running bridge, retention, reconnect, modes.

Synthetic data only; the fakes are those of `test_whatsapp_identity_and_names`.
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.contract.test_neonize_bridge import (
    FRIEND_CHAT,
    GROUP_CHAT,
    NOW,
    EvMessage,
    jid,
    make_bridge,
    text_message,
)
from tests.contract.test_whatsapp_identity_and_names import (
    FAMILY,
    HASHER,
    NamedFake,
    names_at,
    names_bridge,
    seen_chats,
)

from pa.connectors.neonize_bridge import (
    BridgeMode,
    pair_account,
    read_own_identity,
    whatsapp_dir,
)
from pa.connectors.whatsapp import CHAT_NAMES_FILE_NAME, ChatNames
from pa.core.clock import VirtualClock


@pytest.mark.anyio
async def test_erasing_the_names_beats_a_bridge_that_is_still_running(tmp_path: Path) -> None:
    bridge, client = names_bridge(tmp_path)
    await bridge.start()
    await seen_chats(bridge)
    await bridge.refresh_names()
    folder = whatsapp_dir(tmp_path)
    assert (folder / CHAT_NAMES_FILE_NAME).exists()

    names_at(folder).erase()  # a disconnect, from another process
    event = text_message(FRIEND_CHAT, "M9", "hi again")
    event.Info.Pushname = "Someone new"  # the running bridge learns a name and flushes
    await client.fire(EvMessage, event)
    await bridge.refresh_names()

    assert not (folder / CHAT_NAMES_FILE_NAME).exists()
    assert names_at(folder).names() == {}
    await bridge.stop()
    bridge.close()


@pytest.mark.anyio
async def test_forgetting_one_chat_name_is_not_undone_by_the_running_bridge(
    tmp_path: Path,
) -> None:
    bridge, client = names_bridge(tmp_path)
    await bridge.start()
    await seen_chats(bridge)
    await bridge.refresh_names()
    folder = whatsapp_dir(tmp_path)
    group = HASHER.chat(GROUP_CHAT)

    names_at(folder).forget(group, NOW)
    await client.fire(EvMessage, text_message(FRIEND_CHAT, "M9", "hi again"))
    bridge._names.flush(NOW + timedelta(minutes=10), force=True)  # pyright: ignore[reportPrivateUsage]

    assert group not in names_at(folder).names()
    assert HASHER.chat(FRIEND_CHAT) in names_at(folder).names()
    await bridge.stop()
    bridge.close()


def test_a_new_connection_lifts_the_erased_marker(tmp_path: Path) -> None:
    folder = whatsapp_dir(tmp_path)
    store = names_at(folder)
    store.erase()
    assert store.is_erased()
    store.clear_erased()
    store.record("chat_a", "A", NOW)
    store.flush(NOW, force=True)
    assert names_at(folder).names() == {"chat_a": "A"}


@pytest.mark.anyio
async def test_a_refresh_names_only_chats_the_log_has_and_never_renews_retention(
    tmp_path: Path,
) -> None:
    clock = VirtualClock(NOW)
    names = ChatNames(whatsapp_dir(tmp_path), clock=clock)
    stranger = SimpleNamespace(
        JID=jid("351000000555"),
        Info=SimpleNamespace(FullName="Stranger", FirstName="", PushName="", BusinessName=""),
    )
    bridge, _ = make_bridge(tmp_path, NamedFake(contacts=[stranger]), chat_names=names, clock=clock)
    await bridge.start()
    await seen_chats(bridge)
    await bridge.refresh_names()
    assert names.names() == {HASHER.chat(GROUP_CHAT): FAMILY}  # not the stranger, not the friend

    clock.advance(timedelta(days=8))
    await bridge.refresh_names()  # a refresh is not activity
    assert names.names() == {}
    await bridge.stop()
    bridge.close()


def test_the_names_and_identity_files_are_created_owner_only(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("mode bits are POSIX; Windows relies on the user-private data folder")
    from pa.connectors.neonize_bridge import _write_own_identity  # pyright: ignore[reportPrivateUsage]

    old = os.umask(0)  # prove the mode is ours, not the umask's
    try:
        store = names_at(whatsapp_dir(tmp_path))
        store.record("chat_a", "A", NOW)
        store.flush(NOW, force=True)
        _write_own_identity(tmp_path, ["snd_x"])
    finally:
        os.umask(old)
    for name in (CHAT_NAMES_FILE_NAME, "own-identity.json"):
        assert (whatsapp_dir(tmp_path) / name).stat().st_mode & 0o777 == 0o600


def test_a_leftover_partial_file_is_removed_when_the_store_opens(tmp_path: Path) -> None:
    folder = whatsapp_dir(tmp_path)
    folder.mkdir(parents=True)
    leftover = folder / (CHAT_NAMES_FILE_NAME + ".partial")
    leftover.write_text("crash leftover")
    names_at(folder).names()
    assert not leftover.exists()


def test_the_writers_temporary_file_is_the_partial_name_the_cleanups_look_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real_fsync = os.fsync

    def spy(fd: int) -> None:
        seen.extend(p.name for p in whatsapp_dir(tmp_path).iterdir())
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    store = names_at(whatsapp_dir(tmp_path))
    store.record("chat_a", "A", NOW)
    store.flush(NOW, force=True)
    assert CHAT_NAMES_FILE_NAME + ".partial" in seen
    assert [p.name for p in whatsapp_dir(tmp_path).iterdir() if "partial" in p.name] == []


@pytest.mark.anyio
async def test_an_identity_only_reconnect_writes_no_row_and_shows_no_qr(tmp_path: Path) -> None:
    # A text-mode log that already holds rows: the reconnect opens it as it is and adds nothing.
    seed, _ = make_bridge(tmp_path, NamedFake(), mode=BridgeMode.TEXT, storage_checked=True)
    await seed.start()
    await seed.stop()
    before = seed.log.last_allocated_seq()
    seed.close()
    assert before > 0

    needs_qr = NamedFake(auto_connect=False)
    needs_qr.qr_payload = b"never-drawn"
    bridge, _ = make_bridge(tmp_path, needs_qr, record_log=False)
    drawn: list[bytes] = []
    lines: list[str] = []
    code = await pair_account(
        bridge, emit=lines.append, render_qr=drawn.append, linger_s=0, allow_qr=False
    )
    bridge.close()
    assert code == 1 and drawn == []  # a lost link is not repaired here

    bridge, _ = make_bridge(tmp_path, NamedFake(), record_log=False)
    assert await pair_account(bridge, emit=lines.append, linger_s=0, allow_qr=False) == 0
    assert read_own_identity(tmp_path)
    assert bridge.log.last_allocated_seq() == before  # no row was added
    bridge.close()
