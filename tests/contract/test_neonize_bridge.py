"""NeonizeBridge against a fake Neonize client (D1.4; AD-27).

Synthetic data only. Nothing here pairs, connects or sends: `FakeNeonize` stands in for
`neonize.aioze.client.NewAClient`, delivers hand-built events to the handlers the bridge
registered, and raises on any send, receipt or presence method it was not explicitly allowed to
serve. The fake events are plain namespaces with the attribute names of the Neonize protobufs;
`TestRealProtobufs` builds the same shapes with the real protobuf classes when the optional
`whatsapp` extra is installed (CI does not install it, and those tests skip).
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
import json
import logging
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pa import app
from pa.channel.owner_router import (
    InMemorySeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    SourceContent,
)
from pa.connectors.neonize_bridge import (
    HASH_KEY_SECRET,
    BridgeLog,
    BridgeMode,
    ControlChat,
    EventClasses,
    IdHasher,
    LogKind,
    LogRow,
    NeonizeBridge,
    Origin,
    TimeSource,
    jid_text,
    load_or_create_hash_key,
    log_path,
    neonize_version,
    normalize_jid,
    pair_account,
    parse_history_event,
    parse_message_event,
    quiet_neonize_logging,
    run_whatsapp_pair_command,
    short_ref,
)
from pa.connectors.whatsapp import (
    BridgeDisconnected,
    BridgeError,
    BridgeEventKind,
    BridgeHistoryGone,
    WhatsAppAdapter,
)
from pa.core.canonical import payload_hash
from pa.core.clock import VirtualClock
from pa.core.ids import BatchId, ConnectionId, OwnerId, new_id
from pa.core.models import (
    BatchState,
    EventKind,
    OwnerCommand,
    OwnerCommandKind,
    ProviderPage,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.live_probes import run_whatsapp_probe, run_whatsapp_probe_command
from pa.ops.secrets import SecretStore

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TS = int(NOW.timestamp())
CONN = ConnectionId("conn_wa_test")
OWNER = OwnerId("owner_wa_test")

MARKER = "zq9-marker-private-text"
CONTROL_MARKER = "kr4-control-private-text"
OTHER_MARKER = "bn7-other-chat-text"

ME_NUMBER = "351000000099"
ME_LID = "900000000099"
FRIEND_NUMBER = "351000000001"
GROUP_ID = "120363000000000001"
GROUP2_ID = "120363000000000002"
SELF_CHAT = f"{ME_NUMBER}@s.whatsapp.net"
FRIEND_CHAT = f"{FRIEND_NUMBER}@s.whatsapp.net"
GROUP_CHAT = f"{GROUP_ID}@g.us"
GROUP2_CHAT = f"{GROUP2_ID}@g.us"
RAW_NUMBERS = (ME_NUMBER, ME_LID, FRIEND_NUMBER, GROUP_ID, GROUP2_ID)


# --- the fake client and its events ------------------------------------------------------------


class EvMessage: ...


class EvHistory: ...


class EvConnected: ...


class EvDisconnected: ...


class EvLoggedOut: ...


class EvStreamReplaced: ...


class EvConnectFailure: ...


class EvKeepAliveTimeout: ...


class EvKeepAliveRestored: ...


CLASSES = EventClasses(
    message=EvMessage,
    history_sync=EvHistory,
    connected=EvConnected,
    disconnected=EvDisconnected,
    logged_out=EvLoggedOut,
    stream_replaced=EvStreamReplaced,
    connect_failure=EvConnectFailure,
    keepalive_timeout=EvKeepAliveTimeout,
    keepalive_restored=EvKeepAliveRestored,
)

_FORBIDDEN_PREFIXES = (
    "send",
    "mark_read",
    "reply",
    "edit_message",
    "revoke",
    "subscribe",
    "build_",
)


class _Registry:
    """`client.event(EventClass)(handler)`, as in Neonize."""

    def __init__(self, client: FakeNeonize) -> None:
        self._client = client

    def __call__(self, event_class: type) -> Callable[[Any], None]:
        def register(handler: Any) -> None:
            self._client.handlers[event_class] = handler

        return register


class FakeNeonize:
    def __init__(self, *, auto_connect: bool = True, with_identity: bool = True) -> None:
        self.handlers: dict[type, Any] = {}
        self.event = _Registry(self)
        self.auto_connect = auto_connect
        self.with_identity = with_identity
        self.up = False
        self.stops = 0
        self.qr_callback: Any = None
        self.qr_payload: bytes | None = None
        self.forbidden_calls: list[str] = []
        self.sent: list[tuple[Any, str]] = []
        self.link_previews: list[Any] = []
        self.allowed_recipient: Any = None
        self.send_error: Exception | None = None
        self.send_id = "FAKEOUT0001"

    def qr(self, callback: Any) -> None:
        self.qr_callback = callback

    async def connect(self) -> None:
        if self.qr_callback is not None and self.qr_payload is not None:
            await self.qr_callback(self, self.qr_payload)
        if self.auto_connect:
            await self.fire(EvConnected, SimpleNamespace(status=True))
        return None

    async def stop(self) -> None:
        self.stops += 1
        self.up = False

    async def get_me(self) -> Any:
        if not self.with_identity:
            raise RuntimeError("no identity")
        return SimpleNamespace(JID=jid(ME_NUMBER, device=7), LID=jid(ME_LID, "lid"))

    @property
    def is_connected(self) -> bool:
        return self.up

    async def fire(self, event_class: type, event: Any) -> None:
        if event_class is EvConnected:
            self.up = True
        elif event_class in (EvDisconnected, EvLoggedOut, EvStreamReplaced, EvConnectFailure):
            self.up = False
        await self.handlers[event_class](self, event)

    async def send_message(self, to: Any, message: str, link_preview: Any = "unset") -> Any:
        if self.allowed_recipient is None or to != self.allowed_recipient:
            self.forbidden_calls.append("send_message")
            raise AssertionError("send_message to a recipient that is not the control chat")
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((to, message))
        self.link_previews.append(link_preview)
        return SimpleNamespace(ID=self.send_id)

    def __getattr__(self, name: str) -> Any:
        if name.startswith(_FORBIDDEN_PREFIXES):
            self.forbidden_calls.append(name)
            raise AssertionError(f"the bridge called {name}")
        raise AttributeError(name)


def jid(user: str, server: str = "s.whatsapp.net", device: int = 0) -> Any:
    return SimpleNamespace(User=user, Server=server, Device=device, RawAgent=0, IsEmpty=False)


def _info(chat: str, sender: str, message_id: str, ts: int, from_me: bool) -> Any:
    chat_user, _, chat_server = chat.partition("@")
    sender_user, _, sender_server = sender.partition("@")
    return SimpleNamespace(
        MessageSource=SimpleNamespace(
            Chat=jid(chat_user, chat_server),
            Sender=jid(sender_user, sender_server, device=3),
            IsFromMe=from_me,
            IsGroup=chat_server == "g.us",
        ),
        ID=message_id,
        Timestamp=ts,
    )


def text_message(
    chat: str,
    message_id: str,
    text: str,
    *,
    sender: str = FRIEND_CHAT,
    from_me: bool = False,
    ts: int = TS,
    forwarded: bool = False,
    quoted: str | None = None,
) -> Any:
    if forwarded or quoted:
        body = SimpleNamespace(
            extendedTextMessage=SimpleNamespace(
                text=text,
                contextInfo=SimpleNamespace(
                    isForwarded=forwarded, stanzaID=quoted or "", forwardingScore=0
                ),
            )
        )
    else:
        body = SimpleNamespace(conversation=text)
    return SimpleNamespace(
        Info=_info(chat, sender, message_id, ts, from_me), Message=body, IsEdit=False
    )


def edit_message(
    chat: str,
    target_id: str,
    text: str,
    *,
    sender: str = FRIEND_CHAT,
    from_me: bool = False,
    ts: int = TS + 60,
) -> Any:
    """What Neonize delivers for an edit: `IsEdit`, the new content, and the protocol message in
    `Raw`. `Info.ID` is the edited message's own ID."""
    return SimpleNamespace(
        Info=_info(chat, sender, target_id, ts, from_me),
        Message=SimpleNamespace(conversation=text),
        IsEdit=True,
        Raw=SimpleNamespace(
            protocolMessage=SimpleNamespace(
                type=14, key=SimpleNamespace(ID=target_id), timestampMS=ts * 1000
            )
        ),
    )


def revoke_message(
    chat: str, target_id: str, *, sender: str = FRIEND_CHAT, ts: int = TS + 120
) -> Any:
    return SimpleNamespace(
        Info=_info(chat, sender, "REVOKEEVENT1", ts, False),
        Message=SimpleNamespace(
            protocolMessage=SimpleNamespace(type=0, key=SimpleNamespace(ID=target_id))
        ),
        IsEdit=False,
    )


def reaction_message(chat: str) -> Any:
    return SimpleNamespace(
        Info=_info(chat, FRIEND_CHAT, "REACTION0001", TS, False),
        Message=SimpleNamespace(reactionMessage=SimpleNamespace(text="x")),
        IsEdit=False,
    )


def history_sync(
    conversations: dict[str, list[tuple[str, str, int]]], *, sync_type: str = "RECENT"
) -> Any:
    """`{chat: [(message_id, text, ts)]}` as a HistorySync event."""
    return SimpleNamespace(
        Data=SimpleNamespace(
            syncType=sync_type,
            progress=100,
            conversations=[
                SimpleNamespace(
                    ID=chat,
                    messages=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                key=SimpleNamespace(
                                    remoteJID=chat, fromMe=False, ID=mid, participant=""
                                ),
                                message=SimpleNamespace(conversation=text),
                                messageTimestamp=ts,
                            )
                        )
                        for mid, text, ts in items
                    ],
                )
                for chat, items in conversations.items()
            ],
        )
    )


# --- fixtures and helpers ---------------------------------------------------------------------


def make_bridge(
    tmp_path: Path,
    client: FakeNeonize | None = None,
    *,
    key: bytes = b"k" * 32,
    clock: VirtualClock | None = None,
    **kwargs: Any,
) -> tuple[NeonizeBridge, FakeNeonize]:
    client = client or FakeNeonize()
    bridge = NeonizeBridge(
        data_dir=tmp_path,
        client=client,
        events=CLASSES,
        hasher=IdHasher(key),
        connection_id=CONN,
        clock=clock or VirtualClock(NOW),
        **kwargs,
    )
    return bridge, client


@pytest.fixture
def bridge_and_client(tmp_path: Path):
    bridge, client = make_bridge(tmp_path)
    yield bridge, client
    bridge.close()


async def started(
    tmp_path: Path, **kwargs: Any
) -> tuple[NeonizeBridge, FakeNeonize]:  # caller closes the bridge
    bridge, client = make_bridge(tmp_path, **kwargs)
    await bridge.start()
    return bridge, client


def log_bytes(directory: Path) -> bytes:
    """Every byte of the log file and its WAL and shared-memory companions."""
    return b"".join(p.read_bytes() for p in sorted(directory.glob("whatsapp/bridge-log.db*")))


async def take(bridge: NeonizeBridge, count: int):
    out = []
    async with asyncio.timeout(2):
        async with contextlib.aclosing(bridge.control_messages()) as feed:
            async for message in feed:
                out.append(message)
                if len(out) == count:
                    break
    return out


def batch() -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId(new_id("batch")),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        query_fingerprint=payload_hash({"provider": "whatsapp", "chats": []}),
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=NOW,
        updated_at=NOW,
    )


# --- 1: events are appended in order, with no text --------------------------------------------


@pytest.mark.anyio
async def test_message_edit_revoke_and_history_are_logged_in_order_without_text(
    tmp_path: Path,
) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "M1", f"book it {MARKER}"))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "M1", f"book it now {MARKER}"))
    await client.fire(EvMessage, revoke_message(GROUP_CHAT, "M1"))
    await client.fire(
        EvHistory,
        history_sync({FRIEND_CHAT: [("H1", f"old {MARKER}", TS - 86400), ("H2", MARKER, TS)]}),
    )
    rows = bridge.log.read(None, 100)
    kinds = [event.kind for event in rows.events]
    assert kinds == [
        BridgeEventKind.MESSAGE,
        BridgeEventKind.EDIT,
        BridgeEventKind.REVOKE,
        BridgeEventKind.MESSAGE,
        BridgeEventKind.MESSAGE,
    ]
    seqs = [event.seq for event in rows.events]
    assert seqs == sorted(set(seqs)) and seqs[0] >= 1  # strictly increasing
    assert all(event.text == "" for event in rows.events)
    summary = bridge.log.summary()
    assert [record.detail["messages"] for record in summary.history_syncs] == [2]
    bridge.close()
    blob = log_bytes(tmp_path)
    assert blob  # the file exists and was read
    assert MARKER.encode() not in blob
    for number in RAW_NUMBERS:
        assert number.encode() not in blob  # IDs are stored hashed
    assert b"M1" not in blob  # message IDs too


def test_the_log_has_no_column_that_could_hold_text(tmp_path: Path) -> None:
    log = BridgeLog(log_path(tmp_path))
    columns = {row[1] for row in log._conn.execute("PRAGMA table_info(bridge_log)")}
    # A probe log drops the text of a row that carries it: the table has nowhere to put it.
    log.append(
        LogRow(
            LogKind.MESSAGE,
            Origin.LIVE,
            NOW,
            chat_ref="chat_x",
            sender_ref="snd_x",
            message_ref="msg_x",
            sent_at=NOW,
            text=MARKER,
        )
    )
    log.close()
    assert not columns & {"text", "body", "content", "message", "caption"}
    assert MARKER.encode() not in log_path(tmp_path).read_bytes()
    assert MARKER not in repr(LogRow(LogKind.MESSAGE, Origin.LIVE, NOW, text=MARKER))


@pytest.mark.anyio
async def test_every_connection_event_is_logged_and_tracks_state(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    assert bridge.is_connected
    await client.fire(EvKeepAliveTimeout, SimpleNamespace())
    assert bridge.is_connected  # a missed keep-alive is not a disconnect
    await client.fire(EvKeepAliveRestored, SimpleNamespace())
    await client.fire(EvDisconnected, SimpleNamespace(status=False))
    assert not bridge.is_connected
    await client.fire(EvConnected, SimpleNamespace(status=True))
    assert bridge.is_connected
    timeline = [kind for kind, _ in bridge.log.summary().connection_timeline]
    assert timeline == [
        LogKind.CONNECTED,
        LogKind.KEEPALIVE_TIMEOUT,
        LogKind.KEEPALIVE_RESTORED,
        LogKind.DISCONNECTED,
        LogKind.CONNECTED,
    ]
    bridge.close()


# --- 2: paging and the missing range ----------------------------------------------------------


@pytest.mark.anyio
async def test_read_pages_by_sequence_and_a_pruned_range_is_gone(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    for n in range(1, 6):
        await client.fire(EvMessage, text_message(GROUP_CHAT, f"P{n}", "x", ts=TS + n))
    first = await bridge.read(None, 2)
    assert len(first.events) == 2
    head = first.last_seq
    assert head == max(e.seq for e in bridge.log.read(None, 100).events)
    second = await bridge.read(first.events[-1].seq, 10)
    assert [e.seq for e in second.events] == [e.seq for e in bridge.log.read(None, 100).events[2:]]
    assert (await bridge.read(head, 10)).events == ()  # nothing newer

    cut = second.events[0].seq  # keep everything after the third event
    bridge.prune(cut)
    with pytest.raises(BridgeHistoryGone):
        await bridge.read(0, 10)
    with pytest.raises(BridgeHistoryGone):
        await bridge.read(cut - 1, 10)
    resumed = await bridge.read(cut, 10)  # exactly at the floor is still readable
    assert resumed.history_floor == cut + 1
    assert resumed.last_seq == head
    assert (await bridge.read(None, 10)).events[0].seq > cut  # None means the oldest retained

    await client.fire(EvMessage, text_message(GROUP_CHAT, "P6", "x", ts=TS + 6))
    newest = (await bridge.read(head, 10)).events
    assert len(newest) == 1 and newest[0].seq > head  # numbers are never reused after a prune
    bridge.close()


@pytest.mark.anyio
async def test_an_empty_log_reports_a_head_below_its_floor(tmp_path: Path) -> None:
    bridge, _ = await started(tmp_path)  # only a connection row exists
    result = await bridge.read(None, 10)
    assert (result.events, result.last_seq, result.history_floor) == ((), 0, 1)
    bridge.close()


@pytest.mark.anyio
@pytest.mark.parametrize("limit", [0, -1])
async def test_a_non_positive_read_limit_is_invalid_input(tmp_path: Path, limit: int) -> None:
    bridge, _ = await started(tmp_path)
    with pytest.raises(PaError) as caught:
        await bridge.read(None, limit)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    bridge.close()


@pytest.mark.anyio
async def test_the_adapter_reads_the_bridge_through_the_frozen_contract(tmp_path: Path) -> None:
    """The log's output satisfies WhatsAppAdapter's own consistency checks end to end."""
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "A1", "x", ts=TS))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "A1", "y", ts=TS + 60))
    await client.fire(EvMessage, revoke_message(GROUP_CHAT, "A1"))
    hasher = IdHasher(b"k" * 32)

    class NoEchoes:
        def find(self, connection_id: str, chat_id: str, provider_message_id: str):
            return None

    adapter = WhatsAppAdapter(
        bridge,
        owner_id=OWNER,
        connection_id=CONN,
        principal=hasher.sender(SELF_CHAT),
        selected_chats=[hasher.chat(GROUP_CHAT)],
        sent_messages=NoEchoes(),
        clock=VirtualClock(NOW),
    )
    page = await adapter.fetch_page(batch(), None, None)
    assert isinstance(page, ProviderPage)
    assert [item.event.event_kind for item in page.items] == [
        EventKind.MESSAGE,
        EventKind.EDIT,
        EventKind.DELETE,
    ]
    assert page.final_token == str((await bridge.read(None, 10)).last_seq)
    # The edit is anchored to the original message's time, not the edit's.
    assert page.items[1].event.source_created_at == NOW
    bridge.close()


# --- 3: a disconnected client ------------------------------------------------------------------


@pytest.mark.anyio
async def test_read_raises_disconnected_before_start_and_after_every_way_down(
    tmp_path: Path,
) -> None:
    bridge, client = make_bridge(tmp_path)
    with pytest.raises(BridgeDisconnected):
        await bridge.read(None, 10)  # not started
    await bridge.start()
    assert (await bridge.read(None, 10)).events == ()
    for down in (EvDisconnected, EvStreamReplaced, EvConnectFailure, EvLoggedOut):
        await client.fire(EvConnected, SimpleNamespace(status=True))
        assert (await bridge.read(None, 10)) is not None
        await client.fire(down, SimpleNamespace())
        with pytest.raises(BridgeDisconnected):
            await bridge.read(None, 10)
    bridge.close()


@pytest.mark.anyio
async def test_read_raises_when_the_client_itself_says_it_is_down(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    client.up = False  # the Go side dropped before the event reached us
    with pytest.raises(BridgeDisconnected):
        await bridge.read(None, 10)
    bridge.close()


@pytest.mark.anyio
async def test_a_log_write_failure_is_not_silent(tmp_path: Path, monkeypatch) -> None:
    bridge, client = await started(tmp_path)

    def fail(rows: Any) -> list[int]:
        raise sqlite3.OperationalError("disk is full: " + MARKER)

    monkeypatch.setattr(bridge.log, "append_many", fail)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "F1", "x"))  # the callback survives
    with pytest.raises(BridgeError) as caught:
        await bridge.read(None, 10)
    assert MARKER not in str(caught.value)  # the type is reported, never the provider's text
    bridge.close()


# --- 4 and 5: the probe report, and nothing is ever sent --------------------------------------


def _drive(client: FakeNeonize, clock: VirtualClock):
    """A fake `sleep` that plays a listening window: traffic, a dropped connection, a history
    sync and a duplicated delivery."""

    async def window(seconds: float) -> None:
        await client.fire(EvMessage, text_message(GROUP_CHAT, "W1", MARKER, ts=TS))
        await client.fire(EvMessage, text_message(GROUP_CHAT, "W1", MARKER, ts=TS))  # redelivered
        await client.fire(
            EvMessage,
            text_message(SELF_CHAT, "W2", MARKER, sender=SELF_CHAT, from_me=True, ts=TS + 30),
        )
        await client.fire(EvMessage, edit_message(GROUP_CHAT, "W1", MARKER))
        await client.fire(EvMessage, reaction_message(GROUP_CHAT))
        clock.advance(timedelta(seconds=seconds / 2))
        await client.fire(EvDisconnected, SimpleNamespace())
        clock.advance(timedelta(seconds=5))
        await client.fire(EvConnected, SimpleNamespace(status=True))
        await client.fire(
            EvHistory,
            history_sync({FRIEND_CHAT: [("H1", MARKER, TS - 10 * 86400)], GROUP2_CHAT: []}),
        )
        clock.advance(timedelta(seconds=seconds / 2))

    return window


@pytest.mark.anyio
async def test_the_probe_report_holds_only_hashes_counts_and_times(tmp_path: Path) -> None:
    clock = VirtualClock(NOW + timedelta(hours=1))
    bridge, client = make_bridge(tmp_path, clock=clock)
    report = await run_whatsapp_probe(bridge, minutes=10, clock=clock, sleep=_drive(client, clock))
    bridge.close()

    assert "error" not in report
    text = json.dumps(report, sort_keys=True)
    for secret in (MARKER, *RAW_NUMBERS, "M1", "W1", "W2", "H1", "@s.whatsapp.net", "@g.us"):
        assert secret not in text
    assert re.fullmatch(r"acct_[0-9a-f]{12}", str(report["account_ref"]))
    connection: dict[str, Any] = report["connection"]  # type: ignore[assignment]
    assert connection["connected_events"] == 2 and connection["reconnects"] == 1
    assert connection["disconnected_events"] == 1  # our own stop is not a provider event
    assert [e["event"] for e in connection["timeline"]][:3] == [
        "connected",
        "disconnected",
        "connected",
    ]
    assert report["chats_seen"] == 3  # group, self chat, friend (history)
    chats: list[dict[str, Any]] = report["chats"]  # type: ignore[assignment]
    assert all(re.fullmatch(r"chat_[0-9a-f]{12}", c["chat_ref"]) for c in chats)
    group = next(c for c in chats if c["group"])
    assert group["live"] == {"edit": 1, "message": 2}  # the redelivery is counted as received
    assert report["duplicate_deliveries"] == 1
    assert report["ignored_events"] == 1  # the reaction
    assert report["self_chat_seen"] is True
    history: dict[str, Any] = report["history_sync"]  # type: ignore[assignment]
    assert history["received"] and history["events_this_run"] == 1 and history["messages"] == 1
    assert history["conversations"] == 2
    assert history["depth_days"] == pytest.approx(10 + 1 / 24, abs=0.1)  # 10 d before NOW, +1 h
    assert report["newest_live_message_age_minutes"] == pytest.approx(
        (clock.now() - (NOW + timedelta(seconds=30))).total_seconds() / 60, abs=0.2
    )
    assert report["mode"] == "probe"
    assert re.fullmatch(r"[0-9a-f]{16}", str(report["bridge_epoch"]))
    assert report["minutes"] == 10


@pytest.mark.anyio
async def test_the_probe_reports_only_its_own_window(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "OLD1", "x"))
    await bridge.stop()
    bridge.close()
    clock = VirtualClock(NOW)
    bridge2, client2 = make_bridge(tmp_path, clock=clock)

    async def quiet(seconds: float) -> None:
        return None

    report = await run_whatsapp_probe(bridge2, minutes=1, clock=clock, sleep=quiet)
    bridge2.close()
    assert report["events_logged"] == 0 and report["chats_seen"] == 0
    assert client2.stops == 1


@pytest.mark.anyio
async def test_a_probe_that_cannot_connect_reports_a_typed_error(tmp_path: Path) -> None:
    clock = VirtualClock(NOW)
    client = FakeNeonize(auto_connect=False)
    bridge, _ = make_bridge(tmp_path, client)

    async def logged_out(seconds: float) -> None:
        raise AssertionError("must not listen without a session")

    async def fire_logged_out() -> None:
        await asyncio.sleep(0)
        await client.fire(EvLoggedOut, SimpleNamespace())

    task = asyncio.create_task(fire_logged_out())
    report = await run_whatsapp_probe(bridge, minutes=1, clock=clock, sleep=logged_out)
    await task
    bridge.close()
    assert report["error"] == ErrorCategory.SOURCE_UNAVAILABLE.value
    assert "logged_out" in str(report["detail"])
    assert client.stops == 1


@pytest.mark.anyio
async def test_no_send_receipt_or_presence_call_is_ever_made(tmp_path: Path) -> None:
    clock = VirtualClock(NOW)
    bridge, client = make_bridge(tmp_path, clock=clock)
    await run_whatsapp_probe(bridge, minutes=1, clock=clock, sleep=_drive(client, clock))
    bridge.close()
    assert client.forbidden_calls == []
    assert client.sent == []


def test_the_read_path_holds_a_client_without_any_write_method(tmp_path: Path) -> None:
    bridge, client = make_bridge(tmp_path)
    try:
        for name in (
            "send_message",
            "send_presence",
            "send_chat_presence",
            "mark_read",
            "reply_message",
            "subscribe_presence",
        ):
            assert not hasattr(bridge._client, name)  # structurally absent, not just unused
        assert bridge._reply_client is None  # the raw client is not even kept
        assert client.forbidden_calls == []
    finally:
        bridge.close()


@pytest.mark.anyio
async def test_a_session_that_needs_a_qr_is_not_paired_and_fails_at_once(tmp_path: Path) -> None:
    client = FakeNeonize(auto_connect=False)
    client.qr_payload = b"2@would-need-a-scan"
    clock = VirtualClock(NOW)
    bridge, _ = make_bridge(tmp_path, client, clock=clock)

    async def never(seconds: float) -> None:
        raise AssertionError("must not listen on an unpaired session")

    async with asyncio.timeout(5):  # far below the 120 s connect timeout it would otherwise wait
        report = await run_whatsapp_probe(bridge, minutes=1, clock=clock, sleep=never)
    bridge.close()
    assert report["error"] == ErrorCategory.SOURCE_UNAVAILABLE.value
    assert "not_paired" in str(report["detail"])
    assert client.stops == 1


@pytest.mark.anyio
async def test_the_probe_stops_listening_when_the_session_ends_for_good(tmp_path: Path) -> None:
    clock = VirtualClock(NOW)
    bridge, client = make_bridge(tmp_path, clock=clock)

    async def logged_out_mid_window(seconds: float) -> None:
        await client.fire(EvLoggedOut, SimpleNamespace())
        await asyncio.Event().wait()  # would sleep for the whole window

    async with asyncio.timeout(5):
        report = await run_whatsapp_probe(
            bridge, minutes=30, clock=clock, sleep=logged_out_mid_window
        )
    bridge.close()
    connection: dict[str, Any] = report["connection"]  # type: ignore[assignment]
    assert connection["logged_out_events"] == 1 and connection["session_ended"] == "logged_out"


@pytest.mark.anyio
async def test_a_recovered_session_clears_its_failure(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvConnectFailure, SimpleNamespace())
    assert bridge.failure == "connect_failure"
    await client.fire(EvConnected, SimpleNamespace(status=True))
    assert bridge.failure is None
    bridge.close()


# --- 6: text mode needs the storage gate -------------------------------------------------------


def test_text_mode_is_refused_unless_the_storage_gate_passed(tmp_path: Path) -> None:
    with pytest.raises(PaError) as caught:
        make_bridge(tmp_path, mode=BridgeMode.TEXT)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "storage gate" in str(caught.value)
    assert not log_path(tmp_path).exists()  # refused before a log was created


# --- 7: the epoch ------------------------------------------------------------------------------


def test_the_epoch_is_made_once_and_survives_reopening_and_a_recreated_log_differs(
    tmp_path: Path,
) -> None:
    first, _ = make_bridge(tmp_path)
    epoch = first.epoch
    assert re.fullmatch(r"[0-9a-f]{16}", epoch)
    first.close()
    second, _ = make_bridge(tmp_path)
    assert second.epoch == epoch
    second.close()
    for leftover in tmp_path.glob("whatsapp/bridge-log.db*"):
        leftover.unlink()
    third, _ = make_bridge(tmp_path)
    assert third.epoch != epoch
    third.close()


def test_a_file_that_is_not_a_bridge_log_is_refused(tmp_path: Path) -> None:
    path = log_path(tmp_path)
    path.parent.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(path)) as other:
        other.execute("CREATE TABLE something_else (x)")
        other.commit()
    with pytest.raises(PaError) as caught:
        make_bridge(tmp_path)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- 8, 9: the control feed ---------------------------------------------------------------------

CONTROL = ControlChat(SELF_CHAT)


@pytest.mark.anyio
async def test_the_control_feed_yields_only_the_control_chat_with_transport_flags(
    tmp_path: Path,
) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    await client.fire(
        EvMessage, text_message(SELF_CHAT, "C1", "/status", sender=SELF_CHAT, from_me=True)
    )
    await client.fire(EvMessage, text_message(GROUP_CHAT, "G1", OTHER_MARKER))
    await client.fire(
        EvMessage,
        text_message(
            SELF_CHAT, "C2", "/tasks", sender=SELF_CHAT, from_me=True, forwarded=True, ts=TS + 1
        ),
    )
    await client.fire(
        EvMessage,
        text_message(
            SELF_CHAT, "C3", "/why x", sender=SELF_CHAT, from_me=True, quoted="Q9", ts=TS + 2
        ),
    )
    await client.fire(
        EvMessage, edit_message(SELF_CHAT, "C1", "/status", sender=SELF_CHAT, from_me=True)
    )
    await client.fire(EvMessage, revoke_message(SELF_CHAT, "C2", sender=SELF_CHAT))
    await client.fire(EvMessage, text_message(FRIEND_CHAT, "F1", OTHER_MARKER))
    await bridge.stop()  # ends the feed

    messages = [m async for m in bridge.control_messages()]
    assert [m.provider_message_id for m in messages] == ["C1", "C2", "C3", "C1", "C2"]
    plain, forwarded, quoted, edited, deleted = messages
    assert (plain.text, plain.from_me, plain.forwarded, plain.edited, plain.deleted) == (
        "/status",
        True,
        False,
        False,
        False,
    )
    assert forwarded.forwarded and not forwarded.edited
    assert quoted.quoted_message_id == "Q9" and not quoted.forwarded
    assert edited.edited and not edited.deleted and edited.text == "/status"
    assert deleted.deleted and not deleted.edited and deleted.text == ""
    for message in messages:
        assert message.connection_id == CONN
        assert message.chat_id == SELF_CHAT
        assert message.sender_handle == SELF_CHAT  # device suffix dropped
        assert OTHER_MARKER not in message.text
    assert plain.sent_at == NOW
    assert bridge.control_events_seen == 5
    bridge.close()


@pytest.mark.anyio
async def test_nothing_from_the_control_chat_reaches_the_log(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    await client.fire(
        EvMessage,
        text_message(SELF_CHAT, "C1", f"/correct {CONTROL_MARKER}", sender=SELF_CHAT, from_me=True),
    )
    await client.fire(EvMessage, text_message(GROUP_CHAT, "G1", OTHER_MARKER))
    await client.fire(
        EvHistory,
        history_sync(
            {SELF_CHAT: [("OLDCMD1", f"/approve {CONTROL_MARKER}", TS - 99)], GROUP_CHAT: []}
        ),
    )
    assert len(await take(bridge, 1)) == 1  # the live command; the history copy is not offered
    summary = bridge.log.summary()
    hasher = IdHasher(b"k" * 32)
    assert [t.chat_ref for t in summary.chats] == [hasher.chat(GROUP_CHAT)]  # no control chat row
    assert summary.history_syncs[0].detail["messages"] == 1  # counted, not stored
    bridge.close()
    blob = log_bytes(tmp_path)
    for marker in (CONTROL_MARKER, OTHER_MARKER):
        assert marker.encode() not in blob
    for forbidden in (b"C1", b"OLDCMD1", ME_NUMBER.encode(), hasher.chat(SELF_CHAT).encode()):
        assert forbidden not in blob


@pytest.mark.anyio
async def test_a_history_copy_of_a_command_is_never_replayed_as_a_command(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    await client.fire(
        EvHistory, history_sync({SELF_CHAT: [("OLDCMD1", "/approve act_x sha256:0 nonce", TS)]})
    )
    await bridge.stop()
    assert [m async for m in bridge.control_messages()] == []
    bridge.close()


@pytest.mark.anyio
async def test_an_alias_of_the_control_chat_is_the_control_chat(tmp_path: Path) -> None:
    lid_chat = f"{ME_LID}@lid"
    bridge, client = await started(
        tmp_path, control_chat=ControlChat(SELF_CHAT, frozenset({lid_chat}))
    )
    await client.fire(EvMessage, text_message(lid_chat, "L1", "/status", sender=lid_chat))
    await bridge.stop()
    [message] = [m async for m in bridge.control_messages()]
    assert message.chat_id == SELF_CHAT  # always the configured primary ID
    assert bridge.log.summary().chats == ()
    bridge.close()


@pytest.mark.anyio
async def test_the_feed_reaches_the_router_and_flags_decide_what_is_a_command(
    tmp_path: Path,
) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    await client.fire(
        EvMessage, text_message(SELF_CHAT, "R1", "/status", sender=SELF_CHAT, from_me=True)
    )
    await client.fire(
        EvMessage,
        text_message(
            SELF_CHAT, "R2", "/status", sender=SELF_CHAT, from_me=True, forwarded=True, ts=TS + 1
        ),
    )
    await client.fire(
        EvMessage, edit_message(SELF_CHAT, "R1", "/status", sender=SELF_CHAT, from_me=True)
    )
    await client.fire(EvMessage, text_message(SELF_CHAT, "R4", "/status", sender=FRIEND_CHAT))
    await bridge.stop()
    router = OwnerRouter(
        OwnerChannelConfig(OWNER, SELF_CHAT, SELF_CHAT, CONN),
        InMemorySeenMessages(),
        VirtualClock(NOW),
    )
    outcomes: list[object] = []
    async for message in bridge.control_messages():
        try:
            outcomes.append(router.route(message))
        except PaError as exc:
            outcomes.append(exc.category)
    assert isinstance(outcomes[0], OwnerCommand) and outcomes[0].kind is OwnerCommandKind.STATUS
    assert outcomes[1] is ErrorCategory.PERMISSION_DENIED  # forwarded
    assert outcomes[2] is ErrorCategory.PERMISSION_DENIED  # edited
    assert isinstance(outcomes[3], SourceContent)  # someone else in the control chat
    bridge.close()


@pytest.mark.anyio
async def test_a_control_chat_with_a_malformed_event_is_counted_not_raised(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    broken = text_message(SELF_CHAT, "B1", "/status", sender=SELF_CHAT)
    broken.Info.MessageSource.Sender = jid("", "")  # no sender
    await client.fire(EvMessage, broken)
    await client.fire(EvMessage, SimpleNamespace(Info=None, Message=None))
    assert bridge.malformed_events == 2
    bridge.close()


@pytest.mark.parametrize(
    "selected",
    [
        [SELF_CHAT],
        [f"{ME_NUMBER}:12@S.whatsapp.net"],  # same chat, other device and server case
        [GROUP_CHAT, SELF_CHAT],
    ],
)
def test_the_control_chat_cannot_also_be_a_selected_source_chat(
    tmp_path: Path, selected: list[str]
) -> None:
    with pytest.raises(PaError) as caught:
        make_bridge(tmp_path, control_chat=CONTROL, selected_chats=selected)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "selected" in str(caught.value)
    assert not log_path(tmp_path).exists()


def test_an_alias_of_the_control_chat_cannot_be_selected_either(tmp_path: Path) -> None:
    lid_chat = f"{ME_LID}@lid"
    with pytest.raises(PaError):
        make_bridge(
            tmp_path,
            control_chat=ControlChat(SELF_CHAT, frozenset({lid_chat})),
            selected_chats=[lid_chat],
        )


def test_a_distinct_selection_is_accepted_and_bad_chat_ids_are_refused(tmp_path: Path) -> None:
    bridge, _ = make_bridge(tmp_path, control_chat=CONTROL, selected_chats=[GROUP_CHAT])
    bridge.close()
    for bad in ("", "no-at-sign", "@s.whatsapp.net", "123@"):
        with pytest.raises(PaError) as caught:
            make_bridge(tmp_path, control_chat=ControlChat(bad))
        assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- 10: the reply seam ------------------------------------------------------------------------


def _reply_bridge(tmp_path: Path, client: FakeNeonize, **kwargs: Any):
    recipient = ("jid", SELF_CHAT)
    client.allowed_recipient = recipient
    bridge, _ = make_bridge(
        tmp_path,
        client,
        control_chat=CONTROL,
        control_replies_enabled=True,
        jid_factory=lambda chat_id: ("jid", chat_id),
        **kwargs,
    )
    return bridge


@pytest.mark.anyio
async def test_replies_are_disabled_unless_explicitly_enabled(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path, control_chat=CONTROL)
    with pytest.raises(PaError) as caught:
        await bridge.reply_to_control_chat("hello")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert client.sent == [] and client.forbidden_calls == []
    assert bridge._reply_client is None
    bridge.close()


@pytest.mark.anyio
async def test_a_reply_goes_to_the_control_chat_only_and_its_id_is_recorded(
    tmp_path: Path,
) -> None:
    client = FakeNeonize()
    bridge = _reply_bridge(tmp_path, client)
    await bridge.start()
    reply = await bridge.reply_to_control_chat("approval needed: act_1")
    assert client.sent == [(("jid", SELF_CHAT), "approval needed: act_1")]
    assert client.link_previews == [False]  # explicit: no preview fetch means no outbound request
    assert reply.provider_message_id == "FAKEOUT0001"
    assert reply.chat_id == SELF_CHAT and reply.connection_id == CONN
    assert client.forbidden_calls == []
    # The recipient is configuration: the seam has no parameter that could name another one.
    assert list(inspect.signature(bridge.reply_to_control_chat).parameters) == ["text"]

    # The echo of our own message is not a command, and it is the only thing suppressed.
    await client.fire(
        EvMessage,
        text_message(SELF_CHAT, "FAKEOUT0001", "approval needed: act_1", sender=SELF_CHAT),
    )
    await client.fire(
        EvMessage, text_message(SELF_CHAT, "OWNER0002", "/status", sender=SELF_CHAT, from_me=True)
    )
    await bridge.stop()
    fed = [m async for m in bridge.control_messages()]
    assert [m.provider_message_id for m in fed] == ["OWNER0002"]
    assert bridge.control_echoes_suppressed == 1
    bridge.close()


@pytest.mark.anyio
async def test_the_fake_refuses_any_other_recipient(tmp_path: Path) -> None:
    """The fake's own guard, so a bridge bug that misdirected a reply would fail loudly."""
    client = FakeNeonize()
    bridge = _reply_bridge(tmp_path, client)
    await bridge.start()
    with pytest.raises(AssertionError):
        await client.send_message(("jid", FRIEND_CHAT), "hi")
    assert client.forbidden_calls == ["send_message"]
    bridge.close()


@pytest.mark.anyio
async def test_reply_failures_are_typed_and_never_retried(tmp_path: Path) -> None:
    client = FakeNeonize()
    bridge = _reply_bridge(tmp_path, client)
    await bridge.start()
    for bad in ("", "   ", "x" * 4001):
        with pytest.raises(PaError) as invalid:
            await bridge.reply_to_control_chat(bad)
        assert invalid.value.category is ErrorCategory.INVALID_INPUT
    client.send_error = ConnectionError("socket closed " + MARKER)
    calls_before = len(client.sent)
    with pytest.raises(PaError) as unknown:
        await bridge.reply_to_control_chat("ping")
    assert unknown.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert MARKER not in str(unknown.value)
    assert len(client.sent) == calls_before  # one attempt, no hidden retry
    await client.fire(EvDisconnected, SimpleNamespace())
    client.send_error = None
    with pytest.raises(PaError) as down:
        await bridge.reply_to_control_chat("ping")
    assert down.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert client.sent == []
    bridge.close()


def test_replies_need_a_control_chat(tmp_path: Path) -> None:
    with pytest.raises(PaError) as caught:
        make_bridge(tmp_path, control_replies_enabled=True)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- parsing: shapes, time and the proto3 default trap ------------------------------------------


@pytest.mark.anyio
async def test_an_edit_takes_the_original_send_time_or_is_marked_inexact(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "E1", "x", ts=TS))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "E1", "y", ts=TS + 600))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "UNSEEN", "z", ts=TS + 900))
    events = bridge.log.read(None, 10).events
    assert [e.sent_at for e in events] == [NOW, NOW, NOW + timedelta(seconds=900)]
    assert events[1].edit_id != events[2].edit_id
    assert re.fullmatch(r"edit_[0-9a-f]{32}", str(events[1].edit_id))
    assert bridge.log.summary().inexact_times == 1  # the edit of a message the log never saw
    row = bridge.log._conn.execute(
        "SELECT time_source FROM bridge_log WHERE seq = ?", (events[2].seq,)
    ).fetchone()
    assert row[0] == TimeSource.EDIT_EVENT.value
    bridge.close()


@pytest.mark.anyio
async def test_a_second_edit_of_the_same_message_is_a_new_revision_id(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "E1", "x", ts=TS))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "E1", "y", ts=TS + 60))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "E1", "z", ts=TS + 120))
    await client.fire(EvMessage, edit_message(GROUP_CHAT, "E1", "z", ts=TS + 120))  # redelivery
    edits = [e for e in bridge.log.read(None, 10).events if e.kind is BridgeEventKind.EDIT]
    assert len({e.edit_id for e in edits}) == 2  # the redelivery repeats the ID: a duplicate
    assert edits[1].edit_id == edits[2].edit_id
    bridge.close()


@pytest.mark.anyio
async def test_timestamps_in_milliseconds_or_missing_are_handled(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, text_message(GROUP_CHAT, "T1", "x", ts=TS * 1000))
    await client.fire(EvMessage, text_message(GROUP_CHAT, "T2", "x", ts=0))
    first, second = bridge.log.read(None, 10).events
    assert first.sent_at == NOW  # milliseconds read as milliseconds
    assert second.sent_at == NOW  # no usable time: the bridge's own clock, marked as such
    assert bridge.log.summary().inexact_times == 1
    bridge.close()


@pytest.mark.anyio
async def test_unlogged_event_shapes_are_counted_not_logged(tmp_path: Path) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvMessage, reaction_message(GROUP_CHAT))
    other_protocol = text_message(GROUP_CHAT, "X1", "")
    other_protocol.Message = SimpleNamespace(
        protocolMessage=SimpleNamespace(type=5, key=SimpleNamespace(ID="X1"))
    )
    await client.fire(EvMessage, other_protocol)
    assert bridge.ignored_events == 2
    assert bridge.log.read(None, 10).events == ()
    bridge.close()


@pytest.mark.anyio
async def test_wrapped_content_forwarded_and_quoted_flags_are_read_from_the_message(
    tmp_path: Path,
) -> None:
    bridge, client = await started(tmp_path)
    wrapped = text_message(GROUP_CHAT, "W1", "")
    wrapped.Message = SimpleNamespace(
        ephemeralMessage=SimpleNamespace(
            message=SimpleNamespace(
                extendedTextMessage=SimpleNamespace(
                    text="hi",
                    contextInfo=SimpleNamespace(
                        isForwarded=False, forwardingScore=3, stanzaID="Q1"
                    ),
                )
            )
        )
    )
    await client.fire(EvMessage, wrapped)
    [event] = bridge.log.read(None, 10).events
    hasher = IdHasher(b"k" * 32)
    assert event.forwarded is True  # a forwarding score counts
    assert event.quoted_message_id == hasher.message("Q1")  # links to the quoted message's ref
    bridge.close()


def test_jid_text_and_normalize_drop_device_and_agent() -> None:
    assert jid_text(jid("351000000001", "s.whatsapp.net", device=5)) == FRIEND_CHAT
    assert jid_text(SimpleNamespace(User="", Server="")) == ""
    assert jid_text(None) == ""
    assert normalize_jid("351000000001.0:5@S.WhatsApp.net") == FRIEND_CHAT
    with pytest.raises(ValueError):
        normalize_jid("nope")


def test_history_parsing_gives_counts_and_times_and_skips_unusable_entries() -> None:
    event = history_sync(
        {
            FRIEND_CHAT: [("H1", "a", TS - 100), ("", "no id", TS), ("H3", "c", TS)],
            "garbage": [("H4", "d", TS)],
        }
    )
    parsed = parse_history_event(event, SELF_CHAT)
    assert parsed.detail["messages"] == 2 and parsed.detail["conversations"] == 2
    assert parsed.detail["sync_type"] == "RECENT"
    assert [m.message_id for m in parsed.messages] == ["H1", "H3"]
    assert MARKER not in json.dumps(parsed.detail)  # the sync record is counts and times only


@pytest.mark.anyio
async def test_a_history_event_without_data_is_malformed_not_an_empty_success(
    tmp_path: Path,
) -> None:
    bridge, client = await started(tmp_path)
    await client.fire(EvHistory, SimpleNamespace(Data=None))
    assert bridge.malformed_events == 1
    assert bridge.log.summary().history_syncs == ()
    bridge.close()


def test_parsed_text_is_kept_out_of_the_repr() -> None:
    parsed = parse_message_event(text_message(GROUP_CHAT, "R1", MARKER))
    assert parsed is not None and parsed.text == MARKER
    assert MARKER not in repr(parsed)


# --- identity hashing --------------------------------------------------------------------------


def test_refs_are_keyed_stable_and_hide_the_input() -> None:
    first, second = IdHasher(b"a" * 32), IdHasher(b"b" * 32)
    ref = first.chat(GROUP_CHAT)
    assert ref == first.chat(GROUP_CHAT) and ref != second.chat(GROUP_CHAT)
    assert re.fullmatch(r"chat_[0-9a-f]{32}", ref)
    assert first.chat(GROUP_CHAT) != first.sender(GROUP_CHAT) != first.message(GROUP_CHAT)
    assert GROUP_ID not in ref
    assert short_ref(ref) == ref[:17]
    with pytest.raises(PaError):
        IdHasher(b"short")


class _MemoryBackend:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.values.pop((service, username), None)


def test_the_hash_key_is_created_once_in_the_secret_store() -> None:
    backend = _MemoryBackend()
    store = SecretStore(backend)
    key = load_or_create_hash_key(store)
    assert len(key) == 32 and load_or_create_hash_key(store) == key
    assert [name for _, name in backend.values] == [HASH_KEY_SECRET]
    backend.values[next(iter(backend.values))] = "not hex"
    with pytest.raises(PaError):
        load_or_create_hash_key(store)


# --- pairing -----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_pairing_shows_the_qr_and_prints_only_paired_and_a_hashed_identity(
    tmp_path: Path,
) -> None:
    client = FakeNeonize()
    client.qr_payload = b"2@synthetic-qr-payload"
    bridge, _ = make_bridge(tmp_path, client)
    lines: list[str] = []
    qrs: list[bytes] = []
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        # The initial history arrives right after linking: it must be captured.
        await client.fire(EvHistory, history_sync({FRIEND_CHAT: [("H1", MARKER, TS)]}))

    code = await pair_account(
        bridge, emit=lines.append, render_qr=qrs.append, timeout_s=2, linger_s=30, sleep=sleep
    )
    assert code == 0
    assert qrs == [b"2@synthetic-qr-payload"]
    assert lines[0] == "paired"
    assert re.fullmatch(r"account acct_[0-9a-f]{12}", lines[1])
    assert lines[2].startswith("history sync events: 1")
    assert "drops the raw text" in lines[3] and "john sources" in lines[3]  # AD-31, in one sentence
    assert slept == [30]
    output = "\n".join(lines)
    assert MARKER not in output and ME_NUMBER not in output
    assert client.stops == 1
    bridge.close()


@pytest.mark.anyio
async def test_pairing_times_out_with_a_typed_error(tmp_path: Path) -> None:
    client = FakeNeonize(auto_connect=False)
    bridge, _ = make_bridge(tmp_path, client)
    lines: list[str] = []
    code = await pair_account(bridge, emit=lines.append, render_qr=lambda _: None, timeout_s=0.05)
    assert code == 1
    assert lines == ["source_unavailable: the WhatsApp session did not come up in time"]
    assert client.stops >= 1
    bridge.close()


@pytest.mark.anyio
async def test_a_session_without_identity_still_pairs_and_says_so(tmp_path: Path) -> None:
    client = FakeNeonize(with_identity=False)
    bridge, _ = make_bridge(tmp_path, client)
    lines: list[str] = []

    async def no_sleep(seconds: float) -> None:
        return None

    code = await pair_account(
        bridge, emit=lines.append, render_qr=lambda _: None, linger_s=0, sleep=no_sleep
    )
    assert code == 0 and lines[:2] == ["paired", "account identity not available"]
    bridge.close()


# --- command wiring ----------------------------------------------------------------------------


def test_the_cli_has_the_whatsapp_pair_command_and_probe_choice() -> None:
    parser = app.build_parser()
    pair = parser.parse_args(["whatsapp", "pair", "--timeout-seconds", "30"])
    assert (pair.command, pair.whatsapp_command, pair.timeout_seconds) == ("whatsapp", "pair", 30)
    probe = parser.parse_args(["probe", "whatsapp", "--minutes", "5"])
    assert (probe.name, probe.minutes) == ("whatsapp", 5)


def test_main_routes_the_whatsapp_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pa.connectors.neonize_bridge as bridge_module
    import pa.ops.live_probes as probes_module

    monkeypatch.chdir(tmp_path)  # settings must not find a .env
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    seen: dict[str, object] = {}

    def fake_pair(
        data_dir: Path, emit: Any, *, timeout_s: float, linger_s: float, settings: Any = None
    ) -> int:
        seen["pair"] = (data_dir, timeout_s, linger_s)
        return 0

    def fake_probe(minutes: float, out: Path | None, data_dir: Path, emit: Any) -> int:
        seen["probe"] = (minutes, out, data_dir)
        return 0

    monkeypatch.setattr(bridge_module, "run_whatsapp_pair_command", fake_pair)
    monkeypatch.setattr(probes_module, "run_whatsapp_probe_command", fake_probe)
    assert app.main(["whatsapp", "pair", "--linger-seconds", "5"]) == 0
    assert app.main(["probe", "whatsapp", "--minutes", "2"]) == 0
    assert seen["pair"] == (tmp_path, 240.0, 5.0)
    assert seen["probe"] == (2.0, None, tmp_path)


@pytest.mark.parametrize("minutes", [0, -1, 241])
def test_the_probe_command_validates_minutes_before_touching_anything(
    tmp_path: Path, minutes: float
) -> None:
    lines: list[str] = []
    assert run_whatsapp_probe_command(minutes, None, tmp_path, lines.append) == 1
    assert "--minutes" in lines[0]
    assert not (tmp_path / "whatsapp").exists()


def test_the_probe_command_needs_a_paired_session_and_never_starts_pairing(
    tmp_path: Path,
) -> None:
    lines: list[str] = []
    assert run_whatsapp_probe_command(5, None, tmp_path, lines.append) == 1
    assert "john whatsapp pair" in lines[0]
    assert not (tmp_path / "whatsapp").exists()  # no keyring, client or log was opened


# --- the real Neonize package (optional extra; skipped when it is absent) ------------------------


class TestRealNeonizeApi:
    """Guards against drift in the installed Neonize: the names the bridge relies on."""

    def test_client_and_event_classes_have_the_names_the_bridge_uses(self) -> None:
        client_module = pytest.importorskip("neonize.aioze.client")
        events_module = importlib.import_module("neonize.aioze.events")
        for name in (
            "MessageEv",
            "HistorySyncEv",
            "ConnectedEv",
            "DisconnectedEv",
            "LoggedOutEv",
            "StreamReplacedEv",
            "ConnectFailureEv",
            "KeepAliveTimeoutEv",
            "KeepAliveRestoredEv",
        ):
            assert isinstance(getattr(events_module, name), type)
        params = inspect.signature(client_module.NewAClient.__init__).parameters
        assert {"name", "uuid", "jid"} <= set(params)
        for name in ("connect", "stop", "get_me"):
            assert inspect.iscoroutinefunction(getattr(client_module.NewAClient, name))
        assert isinstance(client_module.NewAClient.is_connected, property)
        assert callable(events_module.Event.qr) and callable(events_module.Event.__call__)
        assert inspect.iscoroutinefunction(client_module.NewAClient.send_message)

    def test_the_jid_factory_builds_a_neonize_jid(self) -> None:
        pytest.importorskip("neonize.utils.jid")
        from pa.connectors.neonize_bridge import _neonize_jid

        built = _neonize_jid(GROUP_CHAT)
        assert (built.User, built.Server) == (GROUP_ID, "g.us")


class TestRealProtobufs:
    """The parser against real protobuf objects, where an unset sub-message reads as an empty
    default and an enum defaults to 0, which is REVOKE."""

    @pytest.fixture
    def pb(self) -> SimpleNamespace:
        neonize_pb2 = pytest.importorskip("neonize.proto.Neonize_pb2")
        e2e = importlib.import_module("neonize.proto.waE2E.WAWebProtobufsE2E_pb2")
        common = importlib.import_module("neonize.proto.waCommon.WACommon_pb2")
        web = importlib.import_module("neonize.proto.waWeb.WAWebProtobufsWeb_pb2")
        history = importlib.import_module(
            "neonize.proto.waHistorySync.WAWebProtobufsHistorySync_pb2"
        )
        return SimpleNamespace(n=neonize_pb2, e=e2e, c=common, w=web, h=history)

    def event(self, pb: SimpleNamespace, content: Any, **fields: Any) -> Any:
        source = pb.n.MessageSource(
            Chat=pb.n.JID(User=GROUP_ID, Server="g.us"),
            Sender=pb.n.JID(User=FRIEND_NUMBER, Server="s.whatsapp.net", Device=2),
            IsFromMe=False,
            IsGroup=True,
        )
        info = pb.n.MessageInfo(MessageSource=source, ID="REAL0001", Timestamp=TS)
        return pb.n.Message(Info=info, Message=content, **fields)

    def test_a_plain_message_is_not_mistaken_for_a_revoke(self, pb: SimpleNamespace) -> None:
        event = self.event(pb, pb.e.Message(conversation=MARKER))
        parsed = parse_message_event(event)
        assert parsed is not None and parsed.kind is LogKind.MESSAGE and parsed.text == MARKER
        assert (parsed.chat, parsed.sender) == (GROUP_CHAT, FRIEND_CHAT)
        assert parsed.is_group and parsed.event_at == NOW

    def test_extended_text_carries_forwarded_and_quoted(self, pb: SimpleNamespace) -> None:
        context = pb.e.ContextInfo(isForwarded=True, stanzaID="QUOTED1")
        content = pb.e.Message(
            extendedTextMessage=pb.e.ExtendedTextMessage(text="hi", contextInfo=context)
        )
        parsed = parse_message_event(self.event(pb, content))
        assert parsed is not None and parsed.forwarded and parsed.quoted_id == "QUOTED1"

    def test_a_revoke_and_an_edit(self, pb: SimpleNamespace) -> None:
        revoke = pb.e.Message(
            protocolMessage=pb.e.ProtocolMessage(
                type=pb.e.ProtocolMessage.REVOKE, key=pb.c.MessageKey(ID="TARGET01")
            )
        )
        parsed = parse_message_event(self.event(pb, revoke))
        assert parsed is not None and parsed.kind is LogKind.REVOKE
        assert parsed.message_id == "TARGET01"

        raw = pb.e.Message(
            protocolMessage=pb.e.ProtocolMessage(
                type=pb.e.ProtocolMessage.MESSAGE_EDIT,
                key=pb.c.MessageKey(ID="TARGET01"),
                timestampMS=(TS + 5) * 1000,
            )
        )
        edit = self.event(pb, pb.e.Message(conversation="new"), IsEdit=True, Raw=raw)
        parsed = parse_message_event(edit)
        assert parsed is not None and parsed.kind is LogKind.EDIT
        assert parsed.message_id == "TARGET01" and parsed.text == "new"
        assert parsed.edit_id == f"TARGET01:{(TS + 5) * 1000}"

    def test_a_protocol_message_with_an_unset_type_is_not_a_revoke(
        self, pb: SimpleNamespace
    ) -> None:
        unset = pb.e.Message(protocolMessage=pb.e.ProtocolMessage(key=pb.c.MessageKey(ID="T1")))
        assert parse_message_event(self.event(pb, unset)) is None

    def test_other_protocol_messages_and_reactions_are_ignored(self, pb: SimpleNamespace) -> None:
        other = pb.e.Message(
            protocolMessage=pb.e.ProtocolMessage(
                type=pb.e.ProtocolMessage.EPHEMERAL_SETTING, key=pb.c.MessageKey(ID="X")
            )
        )
        assert parse_message_event(self.event(pb, other)) is None
        reaction = pb.e.Message(reactionMessage=pb.e.ReactionMessage(text="+"))
        assert parse_message_event(self.event(pb, reaction)) is None

    def test_an_event_with_nothing_set_is_malformed_not_a_message(
        self, pb: SimpleNamespace
    ) -> None:
        with pytest.raises(ValueError):
            parse_message_event(pb.n.Message())

    def test_a_history_sync_chunk(self, pb: SimpleNamespace) -> None:
        key = pb.c.MessageKey(remoteJID=FRIEND_CHAT, fromMe=True, ID="HIST0001")
        web = pb.w.WebMessageInfo(
            key=key, message=pb.e.Message(conversation=MARKER), messageTimestamp=TS - 3600
        )
        conversation = pb.h.Conversation(
            ID=FRIEND_CHAT, messages=[pb.h.HistorySyncMsg(message=web)]
        )
        data = pb.h.HistorySync(
            syncType=pb.h.HistorySync.RECENT, conversations=[conversation], progress=50
        )
        parsed = parse_history_event(pb.n.HistorySync(Data=data), SELF_CHAT)
        assert parsed.detail["sync_type"] == "RECENT"
        assert parsed.detail["messages"] == 1 and parsed.detail["progress"] == 50
        [message] = parsed.messages
        assert message.sender == SELF_CHAT and message.from_me  # the owner's own message
        assert message.event_at == NOW - timedelta(hours=1)
        assert MARKER not in json.dumps(parsed.detail)

    @pytest.mark.anyio
    async def test_real_events_through_the_bridge(
        self, pb: SimpleNamespace, tmp_path: Path
    ) -> None:
        bridge, client = await started(tmp_path)
        await client.fire(EvMessage, self.event(pb, pb.e.Message(conversation=MARKER)))
        [event] = bridge.log.read(None, 10).events
        assert event.kind is BridgeEventKind.MESSAGE
        bridge.close()
        assert MARKER.encode() not in log_bytes(tmp_path)


def test_origin_and_kind_enums_match_the_sql_constraints(tmp_path: Path) -> None:
    """Every enum value is accepted by the table's CHECK constraints."""
    log = BridgeLog(log_path(tmp_path))
    for kind in LogKind:
        origin = Origin.CONNECTION if kind not in (LogKind.MESSAGE, LogKind.EDIT) else Origin.LIVE
        log.append(LogRow(kind, origin, NOW))
    for source in TimeSource:
        log.append(LogRow(LogKind.MESSAGE, Origin.HISTORY, NOW, sent_at=NOW, time_source=source))
    log.close()


# --- security review patches ---------------------------------------------------------------------


def test_library_logging_is_held_at_error_so_no_account_or_traffic_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    quiet_neonize_logging()
    names = ("neonize.utils.log", "whatsmeow", "whatsmeow.Client", "Whatsmeow.Database")
    for name in names:
        assert logging.getLogger(name).level == logging.ERROR
    caplog.set_level(logging.INFO)  # the root as Neonize's basicConfig would have left it
    logging.getLogger("whatsmeow.Client").info("Successfully paired %s", ME_NUMBER)
    logging.getLogger("whatsmeow.Socket").info("frame for %s", FRIEND_NUMBER)  # child inherits
    logging.getLogger("neonize.utils.log").info("connected as %s", ME_NUMBER)
    assert caplog.records == []
    logging.getLogger("whatsmeow.Client").error("a real failure")
    assert [r.message for r in caplog.records] == ["a real failure"]  # errors still come through


def test_importing_neonize_leaves_no_info_handler_on_the_root_logger() -> None:
    pytest.importorskip("neonize")
    code = (
        "import logging;"
        "from pa.connectors.neonize_bridge import _import_neonize;"
        "root = logging.getLogger();"
        "before = (root.level, len(root.handlers));"
        "_import_neonize();"
        "after = (root.level, len(root.handlers));"
        "print(before == after, logging.getLogger('whatsmeow.Client').level)"
    )
    done = subprocess.run(  # noqa: S603  # fixed argv: this interpreter and a constant script
        [sys.executable, "-W", "ignore", "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-300:]
    assert done.stdout.split() == ["True", str(logging.ERROR)]


@pytest.mark.parametrize(
    ("timeout_s", "linger_s"),
    [
        (9.9, 60),
        (601, 60),
        (float("nan"), 60),
        (float("inf"), 60),
        (240, -1),
        (240, 601),
        (240, float("nan")),
        (240, float("inf")),
    ],
)
def test_pair_timeouts_must_be_finite_and_bounded(
    tmp_path: Path, timeout_s: float, linger_s: float
) -> None:
    lines: list[str] = []
    code = run_whatsapp_pair_command(tmp_path, lines.append, timeout_s=timeout_s, linger_s=linger_s)
    assert code == 1
    assert "--timeout-seconds" in lines[0] or "--linger-seconds" in lines[0]
    assert not (tmp_path / "whatsapp").exists()  # refused before anything was opened


@pytest.mark.parametrize(("timeout_s", "linger_s"), [(10, 0), (600, 600)])
def test_pair_timeout_bounds_are_inclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeout_s: float, linger_s: float
) -> None:
    import pa.connectors.neonize_bridge as bridge_module

    def stop_here(*args: Any, **kwargs: Any) -> Any:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "stopped after validation")

    monkeypatch.setattr(bridge_module, "open_windows_secret_store", stop_here)
    lines: list[str] = []
    assert (
        run_whatsapp_pair_command(tmp_path, lines.append, timeout_s=timeout_s, linger_s=linger_s)
        == 1
    )
    assert "stopped after validation" in lines[0]  # got past the bounds check


def test_an_unset_protocol_type_is_not_a_revoke_when_the_message_can_say_so() -> None:
    class Proto:
        """A protobuf stand-in with field presence: `type` was never set."""

        type = 0
        key = SimpleNamespace(ID="TARGET01")

        def HasField(self, name: str) -> bool:  # protobuf API name
            return False

    event = text_message(GROUP_CHAT, "U1", "")
    event.Message = SimpleNamespace(protocolMessage=Proto())
    assert parse_message_event(event) is None


def test_the_neonize_version_is_a_string_or_none() -> None:
    version = neonize_version()
    assert version is None or re.fullmatch(r"\d+\.\d+\.\d+", version)


# --- pairing respects the storage gate ---------------------------------------------------------


def _pair_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any, admission: Any
) -> dict[str, Any]:
    """Run the pair command up to the construction of the bridge and report how it was built."""
    import pa.connectors.neonize_bridge as bridge_module
    import pa.ops.storage as storage_module

    seen: dict[str, Any] = {}

    def capture(**kwargs: Any) -> None:
        seen.update(kwargs)
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "stopped at construction")

    monkeypatch.setattr(bridge_module, "open_windows_secret_store", lambda: object())
    monkeypatch.setattr(bridge_module, "load_or_create_hash_key", lambda store: b"k" * 32)
    monkeypatch.setattr(bridge_module, "open_neonize", lambda path: (object(), object()))
    monkeypatch.setattr(bridge_module, "NeonizeBridge", capture)
    monkeypatch.setattr(storage_module, "require_personal_admission", admission)
    lines: list[str] = []
    code = run_whatsapp_pair_command(
        tmp_path, lines.append, timeout_s=240, linger_s=0, settings=settings
    )
    assert code == 1 and "stopped at construction" in lines[0]
    return seen


def _settings(tmp_path: Path, mode: Any) -> Any:
    from pa.ops.config import Settings

    return Settings(_env_file=None, mode=mode, data_dir=tmp_path)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def _admitted(settings: Any) -> None:
    return None


def _refused(settings: Any) -> None:
    raise PaError(ErrorCategory.PERMISSION_DENIED, "personal mode refused")


def test_pairing_never_writes_text_in_fixture_mode_or_without_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.core.models import RuntimeMode

    for settings in (_settings(tmp_path, RuntimeMode.FIXTURE), None):
        seen = _pair_with(tmp_path, monkeypatch, settings, _admitted)
        assert seen["mode"] is BridgeMode.PROBE and seen["storage_checked"] is False


def test_pairing_in_personal_mode_needs_the_admission_to_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.core.models import RuntimeMode

    settings = _settings(tmp_path, RuntimeMode.PERSONAL)
    failed = _pair_with(tmp_path, monkeypatch, settings, _refused)
    assert failed["mode"] is BridgeMode.PROBE and failed["storage_checked"] is False
    passed = _pair_with(tmp_path, monkeypatch, settings, _admitted)
    assert passed["mode"] is BridgeMode.TEXT and passed["storage_checked"] is True


def test_a_data_folder_inside_the_repository_is_refused_before_any_bridge_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.connectors.neonize_bridge as bridge_module

    built: list[object] = []
    monkeypatch.setattr(bridge_module, "NeonizeBridge", lambda **kw: built.append(kw))
    inside = Path(__file__).resolve().parents[2] / "whatsapp-data-inside-the-repository"
    lines: list[str] = []

    code = run_whatsapp_pair_command(inside, lines.append, timeout_s=240, linger_s=0)

    assert code == 1 and built == [] and lines
    assert not inside.exists()


def test_the_pair_command_hands_the_qr_callback_to_the_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.connectors.neonize_bridge as bridge_module

    seen: dict[str, Any] = {}

    async def fake_pair(bridge: Any, **kwargs: Any) -> int:
        seen.update(kwargs)
        return 0

    class Bridge:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(bridge_module, "open_windows_secret_store", lambda: object())
    monkeypatch.setattr(bridge_module, "load_or_create_hash_key", lambda store: b"k" * 32)
    monkeypatch.setattr(bridge_module, "open_neonize", lambda path: (object(), object()))
    monkeypatch.setattr(bridge_module, "NeonizeBridge", Bridge)
    monkeypatch.setattr(bridge_module, "pair_account", fake_pair)
    mine = lambda payload: None  # noqa: E731 - a marker object
    other: list[str] = []

    assert (
        run_whatsapp_pair_command(tmp_path, other.append, timeout_s=240, linger_s=0, render_qr=mine)
        == 0
    )
    assert seen["render_qr"] is mine
    assert run_whatsapp_pair_command(tmp_path, other.append, timeout_s=240, linger_s=0) == 0
    assert seen["render_qr"] is bridge_module.render_qr_to_terminal  # the default is kept
