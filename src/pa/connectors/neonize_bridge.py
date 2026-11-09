"""Live WhatsApp bridge over a Neonize linked-device client (D1.4; AD-3, AD-27, H-5).

`NeonizeBridge` implements the `ChatBridge` read seam of `whatsapp.py` over an append-only
SQLite log, and exposes one more thing: the control-chat feed that `OwnerRouter` consumes.

Two data paths leave the Neonize callbacks, and they never meet:

* **The bridge log** (`<data_dir>/whatsapp/bridge-log.db`). A row holds a sequence, the kind,
  keyed hashes of the chat, sender and message IDs, `from_me` and the other transport flags, and
  times. In *probe mode* the table has no text column, so message text cannot reach the file by
  any code path. In *text mode* (D3.21, AD-31) it has one, and a row holds the message text of
  every chat on the paired account except the chats the owner excluded (`ChatExclusions`), whose
  rows are metadata only. Text mode is a typed refusal unless the caller states that the storage
  gate passed (`storage_checked`, personal mode only). The log copy of the text is a transit
  copy: `scrub_through` blanks it once the adapter's cursor has passed it, and the main
  database's retention then governs the text (`pa.db.retention`).
* **The control feed** (`control_messages()`). Messages from exactly one configured control chat
  are turned into `InboundMessage`s in memory and handed to the router. They are not logged,
  staged or stored here (AD-27); the router's replay keys are the only trace. The control chat
  may not also be a selected source chat.

The session database (`session.db`) belongs to Neonize alone: this module passes its path to the
client and never opens it.

Neonize facts this module relies on, checked against the installed 0.5.2 (see the slice report):

* `neonize.aioze.client.NewAClient(name, jid=None, props=None, uuid=None, new_device=False)`;
  `name` is the session database path and `uuid` the Go-side client key.
* Handlers are registered with `client.event(EventClass)(async_handler)` **before** `connect()`
  and are called as `handler(client, event)` on the loop that called `connect()`. `connect()` is
  a coroutine that returns the task running the blocking Go call.
* `client.qr(async_callback)` receives the QR payload bytes; `client.get_me()` returns a
  `Device` with `JID` and `LID`; `client.stop()` ends the Go client.
* A `Message` event has `Info` (`MessageSource` with `Chat`, `Sender`, `IsFromMe`, `IsGroup`;
  `ID`, `Timestamp`), `Message` (the E2E message), `IsEdit` and `Raw`. Edits and revokes arrive
  as `protocolMessage` (`MESSAGE_EDIT` = 14, `REVOKE` = 0). A `HistorySync` event holds
  `Data.conversations[].messages[].message` (a `WebMessageInfo`).

Not verified without a live session, and reported as open: whether `Info.Timestamp` is seconds
(a value above 1e11 is treated as milliseconds), and what `Info.ID` holds on an edit (both shapes
are handled).

What the bridge code sends: nothing. It never calls a send, read-receipt or presence method; with
replies disabled (the default) it holds only a narrow proxy that does not have them. What the
library itself does is a separate fact: whatsmeow acknowledges delivery to the server and to
senders (the sender sees "delivered" ticks) but sends no read receipts and no presence. That is
the expected behaviour, not yet confirmed, and it is probe evidence to confirm on the live run.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import hmac
import importlib
import importlib.metadata
import json
import logging
import math
import secrets
import sqlite3
import sys
import threading
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from pa.connectors.base import InboundMessage
from pa.connectors.whatsapp import (
    OWN_IDENTITY_FILE_NAME,
    BridgeDisconnected,
    BridgeError,
    BridgeEvent,
    BridgeEventKind,
    BridgeEvents,
    BridgeHistoryGone,
    BridgeLoggedOut,
    ChatExclusions,
    ChatNames,
    write_private,
)
from pa.core.clock import Clock, SystemClock, ensure_utc
from pa.core.ids import ConnectionId
from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops.install import install_command
from pa.ops.secrets import SecretStore, open_windows_secret_store

if TYPE_CHECKING:
    from pa.ops.config import Settings

WHATSAPP_DIR_NAME = "whatsapp"
SESSION_FILE_NAME = "session.db"
LOG_FILE_NAME = "bridge-log.db"
HASH_KEY_SECRET = "whatsapp_id_hash_key"  # noqa: S105  # pragma: allowlist secret  (keyring entry name)
CLIENT_UUID = "pa-whatsapp"
LOG_SCHEMA_VERSIONS = {"probe": "1", "text": "2"}
CONTROL_QUEUE_MAX = 1000
LOG_KEEP = timedelta(days=30)  # how long the bridge log keeps metadata rows the adapter passed
SENT_ID_MEMORY = 1024
REPLY_MAX_CHARS = 4000
REF_HEX_CHARS = 32
SHORT_REF_CHARS = 12
_MS_THRESHOLD = 10**11  # an epoch above this is milliseconds (seconds stay below until year 5138)
MAX_NAME_ROWS = 5000
_PROTO_REVOKE = 0
_PROTO_EDIT = 14


def neonize_version() -> str | None:
    """The installed Neonize version, recorded in the probe report (None when absent)."""
    try:
        return importlib.metadata.version("neonize")
    except importlib.metadata.PackageNotFoundError:
        return None


def whatsapp_dir(data_dir: Path) -> Path:
    return data_dir / WHATSAPP_DIR_NAME


def session_path(data_dir: Path) -> Path:
    return whatsapp_dir(data_dir) / SESSION_FILE_NAME


def log_path(data_dir: Path) -> Path:
    return whatsapp_dir(data_dir) / LOG_FILE_NAME


def read_own_identity(data_dir: Path) -> tuple[str, ...]:
    """The sender references of the linked account's own forms (phone JID first, then LID), as
    the bridge recorded them from the device identity the last time it connected. Hashes only.
    Empty when the bridge never recorded one (or the file is unusable)."""
    try:
        raw = (whatsapp_dir(data_dir) / OWN_IDENTITY_FILE_NAME).read_bytes()[:4096]
        data = json.loads(raw.decode("utf-8"))
        senders = data.get("senders") if isinstance(data, dict) else None
        if not isinstance(senders, list):
            return ()
        return tuple(item for item in senders if isinstance(item, str) and item)[:4]
    except (OSError, ValueError):
        return ()


def _write_own_identity(data_dir: Path, senders: Sequence[str]) -> None:
    write_private(
        whatsapp_dir(data_dir) / OWN_IDENTITY_FILE_NAME, json.dumps({"senders": list(senders)})
    )


class BridgeMode(StrEnum):
    PROBE = "probe"  # log holds hashed IDs, flags and times; no text
    TEXT = "text"  # log also holds message text (not of excluded chats); needs the storage gate


class LogKind(StrEnum):
    MESSAGE = "message"
    EDIT = "edit"
    REVOKE = "revoke"
    HISTORY_SYNC = "history_sync"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    LOGGED_OUT = "logged_out"
    STREAM_REPLACED = "stream_replaced"
    CONNECT_FAILURE = "connect_failure"
    KEEPALIVE_TIMEOUT = "keepalive_timeout"
    KEEPALIVE_RESTORED = "keepalive_restored"


_READABLE = frozenset({LogKind.MESSAGE, LogKind.EDIT, LogKind.REVOKE})
_CONNECTION_DOWN = frozenset(
    {LogKind.DISCONNECTED, LogKind.LOGGED_OUT, LogKind.STREAM_REPLACED, LogKind.CONNECT_FAILURE}
)
_TO_BRIDGE_KIND = {
    LogKind.MESSAGE: BridgeEventKind.MESSAGE,
    LogKind.EDIT: BridgeEventKind.EDIT,
    LogKind.REVOKE: BridgeEventKind.REVOKE,
}


class Origin(StrEnum):
    LIVE = "live"
    HISTORY = "history"
    CONNECTION = "connection"


class TimeSource(StrEnum):
    PROVIDER = "provider"  # the message's own timestamp
    EDIT_EVENT = "edit_event"  # an edit whose original is not in the log: the edit's time
    OBSERVED = "observed"  # the provider gave no usable time: when the bridge saw it


# --- identity hashing ------------------------------------------------------------------------


def normalize_jid(raw: str) -> str:
    """`user[.agent][:device]@server` as `user@server`: the same chat whatever device wrote."""
    user, separator, server = raw.strip().partition("@")
    user = user.split(":", 1)[0].split(".", 1)[0]
    if not separator or not user or not server:
        raise ValueError("not a JID")
    return f"{user}@{server.lower()}"


def _checked_chat(raw: str, what: str) -> str:
    try:
        return normalize_jid(raw)
    except (ValueError, AttributeError):
        raise PaError(ErrorCategory.INVALID_INPUT, f"{what} is not a WhatsApp chat ID") from None


class IdHasher:
    """Keyed hashes of chat, sender, message and account IDs.

    The key lives in the keyring, so a hash in the log or a report cannot be turned back into a
    phone number by trying numbers (a plain hash of a number is guessable).
    """

    def __init__(self, key: bytes) -> None:
        if len(key) < 16:
            raise PaError(ErrorCategory.INVALID_INPUT, "the hash key is too short")
        self._key = key

    def ref(self, label: str, value: str) -> str:
        digest = hmac.new(self._key, f"{label}\x1f{value}".encode(), hashlib.sha256).hexdigest()
        return f"{label}_{digest[:REF_HEX_CHARS]}"

    def chat(self, jid: str) -> str:
        return self.ref("chat", jid)

    def sender(self, jid: str) -> str:
        return self.ref("snd", jid)

    def message(self, message_id: str) -> str:
        return self.ref("msg", message_id)

    def edit(self, edit_id: str) -> str:
        return self.ref("edit", edit_id)

    def account(self, jid: str) -> str:
        return self.ref("acct", jid)


def short_ref(ref: str) -> str:
    """The form used in reports and on the terminal: the label and 12 hex characters."""
    label, _, digest = ref.partition("_")
    return f"{label}_{digest[:SHORT_REF_CHARS]}"


def load_or_create_hash_key(store: SecretStore) -> bytes:
    existing = store.get(HASH_KEY_SECRET)
    if existing:
        try:
            return bytes.fromhex(existing)
        except ValueError:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "the stored WhatsApp hash key is unreadable"
            ) from None
    key = secrets.token_bytes(32)
    store.set(HASH_KEY_SECRET, key.hex())
    return key


# --- the bridge log --------------------------------------------------------------------------


def _stamp(moment: datetime) -> str:
    """Fixed-precision UTC text, so string order is time order."""
    return ensure_utc(moment).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _parse_stamp(text: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(text))


@dataclass(frozen=True, slots=True)
class LogRow:
    """One row to append. `text` reaches the file only in text mode, and never for a chat the
    owner excluded; a probe-mode log has no column for it."""

    kind: LogKind
    origin: Origin
    observed_at: datetime
    chat_ref: str | None = None
    sender_ref: str | None = None
    message_ref: str | None = None
    edit_ref: str | None = None
    quoted_ref: str | None = None
    from_me: bool | None = None
    forwarded: bool | None = None
    has_text: bool | None = None
    is_group: bool | None = None
    sent_at: datetime | None = None
    time_source: TimeSource | None = None
    detail: dict[str, object] | None = None  # counts and times only
    text: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ChatTally:
    chat_ref: str
    is_group: bool
    live: dict[str, int]
    history: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.live.values()) + sum(self.history.values())


@dataclass(frozen=True, slots=True)
class HistorySyncRecord:
    seq: int
    observed_at: datetime
    detail: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LogSummary:
    """What the probe may say about a window of the log: counts, hashed IDs and times."""

    events_logged: int
    chats: tuple[ChatTally, ...]
    connection_timeline: tuple[tuple[str, datetime], ...]
    history_syncs: tuple[HistorySyncRecord, ...]
    duplicate_deliveries: int
    newest_live_sent_at: datetime | None
    inexact_times: int


_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE bridge_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN (
        'message','edit','revoke','history_sync','connected','disconnected','logged_out',
        'stream_replaced','connect_failure','keepalive_timeout','keepalive_restored')),
    origin TEXT NOT NULL CHECK (origin IN ('live','history','connection')),
    observed_at TEXT NOT NULL,
    chat_ref TEXT, sender_ref TEXT, message_ref TEXT, edit_ref TEXT, quoted_ref TEXT,
    from_me INTEGER CHECK (from_me IN (0, 1)),
    forwarded INTEGER CHECK (forwarded IN (0, 1)),
    has_text INTEGER CHECK (has_text IN (0, 1)),
    is_group INTEGER CHECK (is_group IN (0, 1)),
    sent_at TEXT,
    time_source TEXT CHECK (time_source IN ('provider','edit_event','observed')),
    detail TEXT
);
CREATE INDEX bridge_log_message ON bridge_log (chat_ref, message_ref, kind);
"""

_TEXT_COLUMN = "ALTER TABLE bridge_log ADD COLUMN text TEXT"

_INSERT = (
    "INSERT INTO bridge_log (kind, origin, observed_at, chat_ref, sender_ref, message_ref,"
    " edit_ref, quoted_ref, from_me, forwarded, has_text, is_group, sent_at, time_source, detail)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


_INSERT_TEXT = _INSERT.replace("detail)", "detail, text)").replace("?, ?, ?)", "?, ?, ?, ?)")


def _locked[**P, R](method: Callable[P, R]) -> Callable[P, R]:
    """Run a `BridgeLog` method under the log's lock: the event loop appends while a worker thread
    reads (D3.21), and both share one connection."""

    @functools.wraps(method)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        owner: Any = args[0]  # always the BridgeLog the method belongs to
        with owner._lock:
            return method(*args, **kwargs)

    return run


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


class BridgeLog:
    """The append-only event log. One writer (this process); every append is one short
    transaction. The sequence never reuses a number, even after a prune."""

    def __init__(
        self, path: Path, clock: Clock | None = None, mode: BridgeMode | None = None
    ) -> None:
        """Open (or create) the log. `mode` None opens a log as it is (a new one is probe mode);
        TEXT upgrades a probe log in place (its old rows hold no text and stay metadata only); PROBE
        on a log that stores text is refused, so a probe never reads or rewrites owner text.

        One connection, shared by the event loop (appends) and a worker thread (reads), with every
        use under one lock."""
        self._clock = clock or SystemClock()
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA journal_mode=WAL")
        # A blanked or pruned text must not stay readable in freed pages or in the WAL.
        self._conn.execute("PRAGMA secure_delete=ON")
        tables = {
            row[0]
            for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if not tables:
            self._create(BridgeMode.TEXT if mode is BridgeMode.TEXT else BridgeMode.PROBE)
        elif "meta" not in tables or "bridge_log" not in tables:
            self._conn.close()
            raise PaError(ErrorCategory.INVALID_INPUT, "the bridge log file is not a bridge log")
        self._epoch = self._meta("epoch")
        try:
            stored = BridgeMode(self._meta("mode"))
        except ValueError:
            stored = None
        if stored is None or self._meta("schema") != LOG_SCHEMA_VERSIONS[stored.value]:
            self._conn.close()
            raise PaError(ErrorCategory.INVALID_INPUT, "the bridge log has another schema or mode")
        if stored is BridgeMode.TEXT and mode is BridgeMode.PROBE:
            self._conn.close()
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "this bridge log stores message text; no probe"
            )
        if stored is BridgeMode.PROBE and mode is BridgeMode.TEXT:
            self._upgrade_to_text()
            stored = BridgeMode.TEXT
        self._mode = stored

    @property
    def mode(self) -> BridgeMode:
        return self._mode

    def _upgrade_to_text(self) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(_TEXT_COLUMN)
                for key, value in (("schema", LOG_SCHEMA_VERSIONS["text"]), ("mode", "text")):
                    self._conn.execute("UPDATE meta SET value = ? WHERE key = ?", (value, key))
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _create(self, mode: BridgeMode) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _SCHEMA.strip().split(";\n"):
                if statement.strip():
                    self._conn.execute(statement)
            if mode is BridgeMode.TEXT:
                self._conn.execute(_TEXT_COLUMN)
            for key, value in (
                ("schema", LOG_SCHEMA_VERSIONS[mode.value]),
                ("mode", mode.value),
                ("epoch", secrets.token_hex(8)),
                ("floor", "1"),
                ("created_at", _stamp(self._clock.now())),
            ):
                self._conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (key, value))
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def _meta(self, key: str) -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "the bridge log is incomplete")
        return str(row[0])

    @property
    def epoch(self) -> str:
        """A random ID made when the log file was created: a restarted or replaced log shows
        up as a different epoch even when its numbering passes an old cursor token."""
        return self._epoch

    @property
    def history_floor(self) -> int:
        with self._lock:
            return int(self._meta("floor"))

    def close(self) -> None:
        self._conn.close()

    # --- writing -----------------------------------------------------------------------------

    def append(self, row: LogRow) -> int:
        return self.append_many([row])[-1]

    @_locked
    def append_many(self, rows: Sequence[LogRow]) -> list[int]:
        """All rows in one transaction, so a history sync is all in or all out."""
        seqs: list[int] = []
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            text_mode = self._mode is BridgeMode.TEXT
            for row in rows:
                cursor = self._conn.execute(
                    _INSERT_TEXT if text_mode else _INSERT,
                    (
                        row.kind.value,
                        row.origin.value,
                        _stamp(row.observed_at),
                        row.chat_ref,
                        row.sender_ref,
                        row.message_ref,
                        row.edit_ref,
                        row.quoted_ref,
                        _flag(row.from_me),
                        _flag(row.forwarded),
                        _flag(row.has_text),
                        _flag(row.is_group),
                        None if row.sent_at is None else _stamp(row.sent_at),
                        None if row.time_source is None else row.time_source.value,
                        None if row.detail is None else json.dumps(row.detail, sort_keys=True),
                        *((row.text,) if text_mode else ()),
                    ),
                )
                if cursor.lastrowid is None:
                    raise sqlite3.DatabaseError("no row ID")
                seqs.append(cursor.lastrowid)
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
        return seqs

    @_locked
    def prune_through(self, seq: int) -> None:
        """Drop every row up to and including `seq`; a reader behind it gets
        `BridgeHistoryGone`. The floor only moves forward."""
        if seq < 0:
            raise PaError(ErrorCategory.INVALID_INPUT, "prune position is negative")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute("DELETE FROM bridge_log WHERE seq <= ?", (seq,))
            self._conn.execute(
                "UPDATE meta SET value = ? WHERE key = 'floor'",
                (str(max(self.history_floor, seq + 1)),),
            )
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    @_locked
    def scrub_through(self, seq: int) -> int:
        """Blank the text of every row up to `seq`: the transit copy is not needed once the
        adapter's cursor passed it. The rows stay as metadata. Returns how many were blanked."""
        if self._mode is not BridgeMode.TEXT:
            return 0
        cursor = self._conn.execute(
            "UPDATE bridge_log SET text = NULL WHERE seq <= ? AND text IS NOT NULL", (seq,)
        )
        self._truncate_wal()
        return cursor.rowcount

    @_locked
    def scrub_chat(self, chat_ref: str) -> int:
        """Blank the text of every row of one chat: the owner excluded it."""
        if self._mode is not BridgeMode.TEXT:
            return 0
        cursor = self._conn.execute(
            "UPDATE bridge_log SET text = NULL WHERE chat_ref = ? AND text IS NOT NULL",
            (chat_ref,),
        )
        self._truncate_wal()
        return cursor.rowcount

    @_locked
    def prune_consumed(self, through_seq: int, older_than: datetime) -> int:
        """Delete the rows the adapter already passed (`seq <= through_seq`) that were logged
        before `older_than`: the log is a transit buffer, not an archive (r8 N3). The tally of
        recent chats that `john sources` shows is built from the rows that stay. Returns how
        many rows went."""
        row = self._conn.execute(
            "SELECT MAX(seq) FROM bridge_log WHERE seq <= ? AND observed_at < ?",
            (through_seq, _stamp(older_than)),
        ).fetchone()
        if row[0] is None:
            return 0
        before = self._conn.execute("SELECT COUNT(*) FROM bridge_log").fetchone()[0]
        self.prune_through(int(row[0]))
        self._truncate_wal()
        return int(before - self._conn.execute("SELECT COUNT(*) FROM bridge_log").fetchone()[0])

    def _truncate_wal(self) -> None:
        """Fold the WAL into the file and empty it, so a blanked text is gone from both. Best
        effort: a reader holding the WAL leaves it for the next checkpoint (SQLite reports busy
        in the result row, not as an error)."""
        if self._mode is BridgeMode.TEXT:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # --- reading -----------------------------------------------------------------------------

    @_locked
    def last_allocated_seq(self) -> int:
        """The highest sequence ever allocated (any kind): a probe's starting point."""
        row = self._conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'bridge_log'"
        ).fetchone()
        return 0 if row is None else int(row[0])

    @_locked
    def original_sent_at(self, chat_ref: str, message_ref: str) -> datetime | None:
        row = self._conn.execute(
            "SELECT sent_at FROM bridge_log WHERE chat_ref = ? AND message_ref = ?"
            " AND kind = 'message' AND sent_at IS NOT NULL ORDER BY seq LIMIT 1",
            (chat_ref, message_ref),
        ).fetchone()
        return None if row is None else _parse_stamp(row[0])

    @_locked
    def last_activity(self) -> dict[str, datetime]:
        """chat reference -> the newest send time the log holds for the chat."""
        rows = self._conn.execute(
            "SELECT chat_ref, MAX(sent_at) FROM bridge_log WHERE chat_ref IS NOT NULL"
            " AND kind IN ('message','edit') AND sent_at IS NOT NULL GROUP BY chat_ref"
        ).fetchall()
        return {row[0]: _parse_stamp(row[1]) for row in rows}

    @_locked
    def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        floor = self.history_floor
        if after_seq is not None and after_seq + 1 < floor:
            raise BridgeHistoryGone
        head_row = self._conn.execute(
            "SELECT MAX(seq) FROM bridge_log WHERE kind IN ('message','edit','revoke')"
        ).fetchone()
        last_seq = max(0 if head_row[0] is None else int(head_row[0]), floor - 1)
        start = floor - 1 if after_seq is None else after_seq
        rows = self._conn.execute(
            "SELECT * FROM bridge_log WHERE seq > ? AND kind IN ('message','edit','revoke')"
            " ORDER BY seq LIMIT ?",
            (start, limit),
        ).fetchall()
        return BridgeEvents(
            events=tuple(_to_bridge_event(row, self._mode) for row in rows),
            last_seq=last_seq,
            history_floor=floor,
        )

    @_locked
    def summary(self, since_seq: int = 0) -> LogSummary:
        conn = self._conn
        counts = conn.execute(
            "SELECT chat_ref, kind, origin, COUNT(*) AS n, MAX(is_group) AS grp FROM bridge_log"
            " WHERE seq > ? AND kind IN ('message','edit','revoke')"
            " GROUP BY chat_ref, kind, origin",
            (since_seq,),
        ).fetchall()
        tallies: dict[str, ChatTally] = {}
        for row in counts:
            tally = tallies.setdefault(
                row["chat_ref"], ChatTally(row["chat_ref"], bool(row["grp"]), {}, {})
            )
            side = tally.live if row["origin"] == Origin.LIVE else tally.history
            side[row["kind"]] = int(row["n"])
        chats = tuple(sorted(tallies.values(), key=lambda t: (-t.total, t.chat_ref)))
        timeline = tuple(
            (row["kind"], _parse_stamp(row["observed_at"]))
            for row in conn.execute(
                "SELECT kind, observed_at FROM bridge_log WHERE seq > ? AND origin = 'connection'"
                " ORDER BY seq",
                (since_seq,),
            )
        )
        syncs = tuple(
            HistorySyncRecord(
                int(row["seq"]), _parse_stamp(row["observed_at"]), json.loads(row["detail"])
            )
            for row in conn.execute(
                "SELECT seq, observed_at, detail FROM bridge_log WHERE kind = 'history_sync'"
                " ORDER BY seq"
            )
        )
        duplicates = conn.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM bridge_log WHERE seq > ? AND origin = 'live'"
            " AND kind IN ('message','edit','revoke')"
            " GROUP BY kind, chat_ref, message_ref, COALESCE(edit_ref, '') HAVING COUNT(*) > 1)",
            (since_seq,),
        ).fetchone()[0]
        newest = conn.execute(
            "SELECT MAX(sent_at) FROM bridge_log WHERE seq > ? AND origin = 'live'"
            " AND kind = 'message'",
            (since_seq,),
        ).fetchone()[0]
        inexact = conn.execute(
            "SELECT COUNT(*) FROM bridge_log WHERE seq > ? AND kind IN ('message','edit')"
            " AND time_source != 'provider'",
            (since_seq,),
        ).fetchone()[0]
        return LogSummary(
            events_logged=sum(tally.total for tally in chats),
            chats=chats,
            connection_timeline=timeline,
            history_syncs=syncs,
            duplicate_deliveries=int(duplicates),
            newest_live_sent_at=None if newest is None else _parse_stamp(newest),
            inexact_times=int(inexact),
        )


def _row_text(row: sqlite3.Row, mode: BridgeMode, kind: BridgeEventKind) -> str | None:
    """The row's text; "" for a revoke or a probe row, which never had any; None where a text log
    keeps none (excluded, media only, already handed over)."""
    if mode is BridgeMode.PROBE or kind is BridgeEventKind.REVOKE:
        return ""
    value = row["text"]
    return value if isinstance(value, str) else None


def _to_bridge_event(row: sqlite3.Row, mode: BridgeMode = BridgeMode.PROBE) -> BridgeEvent:
    kind = _TO_BRIDGE_KIND[LogKind(row["kind"])]
    text = _row_text(row, mode, kind)
    needed = (row["chat_ref"], row["sender_ref"], row["message_ref"])
    if not all(needed) or (kind is not BridgeEventKind.REVOKE and row["sent_at"] is None):
        raise BridgeError("the bridge log holds an incomplete row")
    return BridgeEvent(
        seq=int(row["seq"]),
        kind=kind,
        message_id=row["message_ref"],
        chat_id=row["chat_ref"],
        sender_handle=row["sender_ref"],
        from_me=bool(row["from_me"]),
        sent_at=None if row["sent_at"] is None else _parse_stamp(row["sent_at"]),
        # A probe log has no text and never did, so its entries read as empty text. A text log
        # holds None where no text is kept (excluded, media only, already handed over).
        text=text or "",
        withheld=text is None,
        edit_id=row["edit_ref"],
        forwarded=bool(row["forwarded"]),
        quoted_message_id=row["quoted_ref"],
    )


# --- reading Neonize events (duck-typed: protobuf objects or test doubles) --------------------


def _get(obj: Any, name: str) -> Any:
    return None if obj is None else getattr(obj, name, None)


def _sub(obj: Any, name: str) -> Any:
    """A sub-message that is actually set. An unset protobuf sub-message reads as an empty
    default object, so presence is asked of the message itself when it can answer."""
    value = _get(obj, name)
    if value is None:
        return None
    has_field = getattr(obj, "HasField", None)
    if callable(has_field):
        try:
            if not has_field(name):
                return None
        except ValueError:
            return value  # not a singular message field: the value is what there is
    return value


def jid_text(jid: Any) -> str:
    """`user@server` of a Neonize JID, or '' when it is unset."""
    user, server = _get(jid, "User"), _get(jid, "Server")
    if not isinstance(user, str) or not isinstance(server, str) or not user or not server:
        return ""
    try:
        return normalize_jid(f"{user}@{server}")
    except ValueError:
        return ""


def _epoch(value: Any) -> datetime | None:
    if type(value) is not int or value <= 0:
        return None
    seconds = value / 1000 if value >= _MS_THRESHOLD else value
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _protocol_kind(proto: Any) -> str:
    # An unset enum reads as 0, which is REVOKE: when the message can say whether `type` was
    # set, an unset one is not a revoke.
    has_field = getattr(proto, "HasField", None)
    if callable(has_field):
        try:
            if not has_field("type"):
                return "other"
        except ValueError:
            pass  # no presence for this field: the value is all there is
    kind = _get(proto, "type")
    if isinstance(kind, str):
        return {"REVOKE": "revoke", "MESSAGE_EDIT": "edit"}.get(kind, "other")
    if type(kind) is int:
        return {_PROTO_REVOKE: "revoke", _PROTO_EDIT: "edit"}.get(kind, "other")
    return "other"


_WRAPPERS = (
    "ephemeralMessage",
    "viewOnceMessage",
    "viewOnceMessageV2",
    "documentWithCaptionMessage",
    "editedMessage",
)
_CAPTIONS = (
    ("extendedTextMessage", "text"),
    ("imageMessage", "caption"),
    ("videoMessage", "caption"),
    ("documentMessage", "caption"),
)
_MEDIA = (
    "imageMessage",
    "videoMessage",
    "audioMessage",
    "documentMessage",
    "stickerMessage",
    "contactMessage",
    "locationMessage",
    "pollCreationMessage",
)
_CONTEXT_CARRIERS = (
    "extendedTextMessage",
    "imageMessage",
    "videoMessage",
    "documentMessage",
    "audioMessage",
)


def _unwrap(message: Any) -> Any:
    for _ in range(4):
        for wrapper in _WRAPPERS:
            inner = _sub(_sub(message, wrapper), "message")
            if inner is not None:
                message = inner
                break
        else:
            return message
    return message


def _text_of(message: Any) -> str:
    for carrier, name in _CAPTIONS:
        value = _get(_sub(message, carrier), name)
        if isinstance(value, str) and value:
            return value
    value = _get(message, "conversation")
    return value if isinstance(value, str) else ""


def _context_flags(message: Any) -> tuple[bool, str | None]:
    for carrier in _CONTEXT_CARRIERS:
        context = _sub(_sub(message, carrier), "contextInfo")
        if context is not None:
            score = _get(context, "forwardingScore")
            forwarded = bool(_get(context, "isForwarded")) or (type(score) is int and score > 0)
            quoted = _get(context, "stanzaID")
            return forwarded, quoted if isinstance(quoted, str) and quoted else None
    return False, None


@dataclass(frozen=True, slots=True)
class ParsedMessage:
    """A message, edit or revoke read from a Neonize event. `text` is the only content field; it
    is used for the control feed and is never given to the log."""

    kind: LogKind
    chat: str
    sender: str
    message_id: str
    from_me: bool
    is_group: bool
    forwarded: bool
    quoted_id: str | None
    has_text: bool
    event_at: datetime | None  # the provider's time of this event
    edit_id: str | None = None
    text: str = field(default="", repr=False)


def parse_message_event(event: Any) -> ParsedMessage | None:
    """None for anything that is not a message, edit or revoke worth logging (a reaction, a
    key exchange, another protocol message). Raises `ValueError` on a malformed event."""
    info = _get(event, "Info")
    source = _get(info, "MessageSource")
    chat = jid_text(_get(source, "Chat"))
    sender = jid_text(_get(source, "Sender"))
    message_id = _get(info, "ID")
    if not chat or not sender or not isinstance(message_id, str) or not message_id:
        raise ValueError("event lacks a chat, sender or message ID")
    from_me = bool(_get(source, "IsFromMe"))
    is_group = bool(_get(source, "IsGroup")) or chat.endswith("@g.us")
    event_at = _epoch(_get(info, "Timestamp"))
    outer = _get(event, "Message")
    outer_proto = _sub(outer, "protocolMessage")
    raw_proto = _sub(_get(event, "Raw"), "protocolMessage")

    edit_proto = next((p for p in (outer_proto, raw_proto) if _protocol_kind(p) == "edit"), None)
    if bool(_get(event, "IsEdit")) or edit_proto is not None:
        target = _get(_sub(edit_proto, "key"), "ID") or message_id
        edited = _sub(edit_proto, "editedMessage")
        content = outer if edited is None else edited
        stamp = _get(edit_proto, "timestampMS") or _get(info, "Timestamp") or 0
        text = _text_of(_unwrap(content))
        forwarded, quoted = _context_flags(_unwrap(content))
        return ParsedMessage(
            LogKind.EDIT,
            chat,
            sender,
            target,
            from_me,
            is_group,
            forwarded,
            quoted,
            bool(text),
            event_at,
            edit_id=f"{target}:{stamp}",
            text=text,
        )

    if outer_proto is not None:
        if _protocol_kind(outer_proto) != "revoke":
            return None
        target = _get(_sub(outer_proto, "key"), "ID")
        if not isinstance(target, str) or not target:
            return None
        return ParsedMessage(
            LogKind.REVOKE, chat, sender, target, from_me, is_group, False, None, False, event_at
        )

    content = _unwrap(outer)
    text = _text_of(content)
    if not text and not any(_sub(content, name) is not None for name in _MEDIA):
        return None  # a reaction, a key distribution or an empty shell
    forwarded, quoted = _context_flags(content)
    return ParsedMessage(
        LogKind.MESSAGE,
        chat,
        sender,
        message_id,
        from_me,
        is_group,
        forwarded,
        quoted,
        bool(text),
        event_at,
        text=text,
    )


def _enum_name(parent: Any, field_name: str, value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        descriptor = parent.DESCRIPTOR.fields_by_name[field_name].enum_type
        return str(descriptor.values_by_number[value].name)
    except (AttributeError, KeyError, TypeError):
        return str(value)


@dataclass(frozen=True, slots=True)
class ParsedHistory:
    detail: dict[str, object]
    messages: tuple[ParsedMessage, ...]


def parse_history_event(event: Any, own_jid: str) -> ParsedHistory:
    """The messages of one history-sync chunk. The text rides along on each message; the bridge
    decides whether the log may keep it. `own_jid` names the owner's account, which history does
    not give as the sender of the owner's own messages."""
    data = _sub(event, "Data")
    if data is None:
        raise ValueError("history sync without data")
    own = own_jid or "self@unknown"
    parsed: list[ParsedMessage] = []
    conversations = list(_get(data, "conversations") or ())
    for conversation in conversations:
        for entry in _get(conversation, "messages") or ():
            web = _get(entry, "message")
            key = _get(web, "key")
            message_id = _get(key, "ID")
            chat_raw = _get(key, "remoteJID") or _get(conversation, "ID")
            if not isinstance(message_id, str) or not message_id or not isinstance(chat_raw, str):
                continue
            try:
                chat = normalize_jid(chat_raw)
            except ValueError:
                continue
            from_me = bool(_get(key, "fromMe"))
            participant = _get(key, "participant") or _get(web, "participant")
            if from_me:
                sender = own
            elif isinstance(participant, str) and participant:
                try:
                    sender = normalize_jid(participant)
                except ValueError:
                    sender = chat
            else:
                sender = chat
            content = _unwrap(_sub(web, "message"))
            text = _text_of(content)
            if not text and not any(_sub(content, name) is not None for name in _MEDIA):
                continue
            forwarded, quoted = _context_flags(content)
            parsed.append(
                ParsedMessage(
                    LogKind.MESSAGE,
                    chat,
                    sender,
                    message_id,
                    from_me,
                    chat.endswith("@g.us"),
                    forwarded,
                    quoted,
                    bool(text),
                    _epoch(_get(web, "messageTimestamp")),
                    text=text,
                )
            )
    stamps = [m.event_at for m in parsed if m.event_at is not None]
    detail: dict[str, object] = {
        "sync_type": _enum_name(data, "syncType", _get(data, "syncType")),
        "conversations": len(conversations),
        "messages": len(parsed),
        "oldest": None if not stamps else _stamp(min(stamps)),
        "newest": None if not stamps else _stamp(max(stamps)),
        "progress": _get(data, "progress") if type(_get(data, "progress")) is int else None,
    }
    return ParsedHistory(detail, tuple(parsed))


# --- the client seam -------------------------------------------------------------------------

Handler = Callable[[Any, Any], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class EventClasses:
    """The Neonize event classes the bridge subscribes to (handlers are keyed by class)."""

    message: type
    history_sync: type
    connected: type
    disconnected: type
    logged_out: type
    stream_replaced: type
    connect_failure: type
    keepalive_timeout: type
    keepalive_restored: type


class ReadOnlyClient:
    """The only face of the Neonize client that the bridge's read path holds. It has no send,
    receipt, presence or typing method, so those calls are impossible rather than avoided."""

    __slots__ = ("_client",)

    def __init__(self, client: Any) -> None:
        self._client = client

    def on(self, event_class: type, handler: Handler) -> None:
        self._client.event(event_class)(handler)

    def on_qr(self, callback: Callable[[Any, bytes], Awaitable[None]]) -> None:
        self._client.qr(callback)

    async def connect(self) -> Any:
        return await self._client.connect()

    async def stop(self) -> None:
        await self._client.stop()

    async def get_me(self) -> Any:
        return await self._client.get_me()

    async def get_joined_groups(self) -> Any:
        """The groups of the account, with their subjects (read-only lookup)."""
        return await self._client.get_joined_groups()

    async def get_all_contacts(self) -> Any:
        """The contact store of the session: saved and push names (read-only lookup)."""
        return await self._client.contact.get_all_contacts()

    @property
    def is_connected(self) -> bool:
        return bool(self._client.is_connected)


_LINK_LOST = frozenset({"logged_out", "stream_replaced", "not_paired"})

_QUIET_LOGGERS = (
    "neonize",
    "neonize.utils.log",
    "whatsmeow",
    "whatsmeow.Client",
    "Whatsmeow.Database",
)


def quiet_neonize_logging() -> None:
    """Keep the library from logging account identifiers and message traffic.

    whatsmeow logs lines such as "Successfully paired <jid>" at INFO, and Neonize forwards them
    to Python logging. Level ERROR drops them here, and `neonize.utils.log` is also the level
    handed to the Go side, so it does not even produce them.
    """
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.ERROR)


def _import_neonize() -> tuple[Any, Any]:
    """Import the async client and quiet its logging, without Neonize's import-time
    `logging.basicConfig` leaving an INFO handler on the root logger (it would print the
    application's own INFO records, and the library's, to stderr)."""
    root = logging.getLogger()
    level, handlers = root.level, list(root.handlers)
    try:
        client_module = importlib.import_module("neonize.aioze.client")
        events_module = importlib.import_module("neonize.aioze.events")
    except (ImportError, OSError):
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            f"the WhatsApp client is not installed; run "
            f"{install_command(windows=sys.platform == 'win32')} again",
        ) from None
    finally:
        for handler in list(root.handlers):
            if handler not in handlers:
                root.removeHandler(handler)
        root.setLevel(level)
    quiet_neonize_logging()
    return client_module, events_module


def open_neonize(session_db: Path) -> tuple[Any, EventClasses]:
    """The real async client and its event classes. Imported lazily: CI does not install the
    extra, and importing the module loads the Go library (it does not connect)."""
    client_module, events_module = _import_neonize()
    session_db.parent.mkdir(parents=True, exist_ok=True)
    client = client_module.NewAClient(str(session_db), uuid=CLIENT_UUID)
    classes = EventClasses(
        message=events_module.MessageEv,
        history_sync=events_module.HistorySyncEv,
        connected=events_module.ConnectedEv,
        disconnected=events_module.DisconnectedEv,
        logged_out=events_module.LoggedOutEv,
        stream_replaced=events_module.StreamReplacedEv,
        connect_failure=events_module.ConnectFailureEv,
        keepalive_timeout=events_module.KeepAliveTimeoutEv,
        keepalive_restored=events_module.KeepAliveRestoredEv,
    )
    return client, classes


def _neonize_jid(chat_id: str) -> Any:
    jid_module = importlib.import_module("neonize.utils.jid")
    user, _, server = chat_id.partition("@")
    return jid_module.build_jid(user, server)


# --- the bridge ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ControlChat:
    """The one chat that carries owner commands. `aliases` are other IDs of the same chat (the
    phone and LID forms of a self-chat); messages carry `chat_id` either way."""

    chat_id: str
    aliases: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class SentReply:
    provider_message_id: str
    chat_id: str
    connection_id: str
    sent_at: datetime


class NeonizeBridge:
    """`ChatBridge` over the bridge log, plus the control feed and the reply seam."""

    def __init__(
        self,
        *,
        data_dir: Path,
        client: Any,
        events: EventClasses,
        hasher: IdHasher,
        connection_id: ConnectionId,
        control_chat: ControlChat | None = None,
        selected_chats: Collection[str] = (),
        mode: BridgeMode = BridgeMode.PROBE,
        storage_checked: bool = False,
        exclusions: ChatExclusions | None = None,
        chat_names: ChatNames | None = None,
        record_log: bool = True,
        control_replies_enabled: bool = False,
        clock: Clock | None = None,
        jid_factory: Callable[[str], Any] | None = None,
    ) -> None:
        if mode is BridgeMode.TEXT and not storage_checked:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "text mode stores message text and is refused until the storage gate passed",
            )
        self._control_ids: frozenset[str] = frozenset()
        self._control: ControlChat | None = None
        if control_chat is not None:
            primary = _checked_chat(control_chat.chat_id, "the control chat")
            aliases = frozenset(
                _checked_chat(a, "a control chat alias") for a in control_chat.aliases
            )
            selected = {_checked_chat(chat, "a selected chat") for chat in selected_chats}
            if selected & ({primary} | aliases):
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "the control chat cannot also be a selected source chat",
                )
            self._control = ControlChat(primary, aliases)
            self._control_ids = frozenset({primary}) | aliases
        elif control_replies_enabled:
            raise PaError(ErrorCategory.INVALID_INPUT, "replies need a control chat")
        self._clock = clock or SystemClock()
        self._hasher = hasher
        self._connection_id = connection_id
        self._events = events
        self._client = ReadOnlyClient(client)
        # The raw client is kept only to send to the control chat, and only when enabled.
        self._reply_client = client if control_replies_enabled else None
        self._jid_factory = jid_factory or _neonize_jid
        self._log = BridgeLog(log_path(data_dir), self._clock, mode if record_log else None)
        self._exclusions = exclusions
        self._data_dir = data_dir
        self._names = chat_names
        self._record_log = record_log
        self._connected = False
        self._started = False
        self._ready = asyncio.Event()
        self.session_ended = asyncio.Event()  # logged out, replaced or failed: wait no longer
        self._connect_task: asyncio.Future[Any] | None = None
        self._failure: str | None = None
        self._fault: str | None = None
        self._own_jids: frozenset[str] = frozenset()
        self._account_jid = ""
        self._stopped = False
        self._self_chat_seen = False
        self._control_queue: asyncio.Queue[InboundMessage | None] = asyncio.Queue(CONTROL_QUEUE_MAX)
        self._sent_ids: deque[str] = deque(maxlen=SENT_ID_MEMORY)
        self.control_events_seen = 0
        self.control_dropped = 0
        self.control_echoes_suppressed = 0
        self.malformed_events = 0
        self.ignored_events = 0

    # --- state -------------------------------------------------------------------------------

    @property
    def epoch(self) -> str:
        return self._log.epoch

    @property
    def is_connected(self) -> bool:
        return self._connected and self._client.is_connected

    @property
    def self_chat_seen(self) -> bool:
        return self._self_chat_seen

    @property
    def own_jids(self) -> frozenset[str]:
        return self._own_jids

    @property
    def log(self) -> BridgeLog:
        return self._log

    @property
    def failure(self) -> str | None:
        """The category-level reason the session ended, or None. Never provider text."""
        return self._failure

    def account_ref(self) -> str | None:
        """Hashed identity of the linked account (its phone JID when known), or None."""
        return self._hasher.account(self._account_jid) if self._account_jid else None

    def prune(self, through_seq: int) -> None:
        self._log.prune_through(through_seq)

    def close(self) -> None:
        self._close_control_feed()
        self._log.close()

    # --- the ChatBridge seam -----------------------------------------------------------------

    async def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        if type(limit) is not int or limit < 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "read limit must be a positive integer")
        if self._fault is not None:
            raise BridgeError(f"the bridge log could not be written ({self._fault})")
        if self._failure in _LINK_LOST:
            # The library does not recover from these: say so, every time, instead of retrying.
            raise BridgeLoggedOut
        if not self.is_connected:
            raise BridgeDisconnected
        # SQLite on a worker thread, so a large page never stalls the event loop (r8 N3).
        return await asyncio.to_thread(self._log.read, after_seq, limit)

    def scrub_through(self, seq: int) -> int:
        """Blank the transit copy of the text up to the adapter's cursor `seq`, and delete the
        rows that are also a month old."""
        blanked = self._log.scrub_through(seq)
        self._log.prune_consumed(seq, self._clock.now() - LOG_KEEP)
        return blanked

    def excluded_chat_refs(self) -> frozenset[str]:
        return frozenset() if self._exclusions is None else self._exclusions.chats

    # --- lifecycle ---------------------------------------------------------------------------

    async def start(
        self,
        *,
        on_qr: Callable[[Any, bytes], Awaitable[None]] | None = None,
        connect_timeout_s: float = 60.0,
    ) -> None:
        """Subscribe, connect with the existing (or a new, QR-paired) session and wait until the
        session is up. Raises `PaError(source_unavailable)` on a timeout or a failed session."""
        if self._started:
            raise PaError(ErrorCategory.INVALID_INPUT, "the bridge was already started")
        self._started = True
        events, client = self._events, self._client
        client.on(events.message, self._on_message)
        client.on(events.history_sync, self._on_history)
        client.on(events.connected, self._connection_handler(LogKind.CONNECTED))
        client.on(events.disconnected, self._connection_handler(LogKind.DISCONNECTED))
        client.on(events.logged_out, self._connection_handler(LogKind.LOGGED_OUT))
        client.on(events.stream_replaced, self._connection_handler(LogKind.STREAM_REPLACED))
        client.on(events.connect_failure, self._connection_handler(LogKind.CONNECT_FAILURE))
        client.on(events.keepalive_timeout, self._connection_handler(LogKind.KEEPALIVE_TIMEOUT))
        client.on(events.keepalive_restored, self._connection_handler(LogKind.KEEPALIVE_RESTORED))
        # A session that needs a QR is not paired. Only `pair` may show one; anything else
        # fails at once instead of waiting for a scan that nobody is expecting.
        client.on_qr(on_qr or self._refuse_qr)
        task = await client.connect()
        if isinstance(task, asyncio.Future):
            self._connect_task = task
            task.add_done_callback(self._on_connect_task_done)
        try:
            async with asyncio.timeout(connect_timeout_s):
                await self._ready.wait()
        except TimeoutError:
            await self.stop()
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the WhatsApp session did not come up in time"
            ) from None
        if not self._connected:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"the WhatsApp session failed ({self._failure or 'unknown'})",
            )
        await self._load_identity()
        await self.refresh_names()

    async def stop(self) -> None:
        """End the session and the control feed. Best-effort: it runs in cleanup paths."""
        self._connected = False
        if self._stopped:
            return
        self._stopped = True
        try:
            await self._client.stop()
        except Exception as exc:  # teardown must not mask the real error
            self._failure = self._failure or f"stop failed ({type(exc).__name__})"
        task = self._connect_task
        if task is not None and not task.done():
            try:
                async with asyncio.timeout(10):
                    await asyncio.shield(task)
            except Exception:  # a timeout or the task's own error: either way it is cancelled
                task.cancel()
        self._close_control_feed()

    async def _refuse_qr(self, _client: Any, _payload: bytes) -> None:
        self._failure = "not_paired"
        self.session_ended.set()
        self._ready.set()

    def _on_connect_task_done(self, task: asyncio.Future[Any]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and not self._connected:
            self._failure = f"connect failed ({type(error).__name__})"  # type only: no text
            self._ready.set()

    async def _load_identity(self) -> None:
        try:
            me = await self._client.get_me()
        except Exception:  # identity is evidence, not a requirement to read
            return
        self._account_jid = jid_text(_get(me, "JID"))
        lid = jid_text(_get(me, "LID"))
        own = {self._account_jid, lid}
        self._own_jids = frozenset(own - {""})
        # The owner has two identifier forms (phone number and LID). Record both, as hashes, so
        # `john connect` can tell the owner's own rows from a different account's.
        forms = [form for form in (self._account_jid, lid) if form]
        if forms:
            with contextlib.suppress(OSError):
                _write_own_identity(self._data_dir, [self._hasher.sender(f) for f in forms])

    def _sender_ref(self, parsed: ParsedMessage) -> str:
        """The sender reference of a message. The owner's own messages carry the phone JID or
        the LID depending on the event; both map to one reference (the phone form)."""
        if self._account_jid and (parsed.from_me or parsed.sender in self._own_jids):
            return self._hasher.sender(self._account_jid)
        return self._hasher.sender(parsed.sender)

    async def refresh_names(self) -> None:
        """Read the group subjects and contact names the session knows and keep them locally for
        the owner's chat picker, for chats the bridge log already has only (the address book is
        not copied). A refresh never renews a name's retention: only message activity does. Best
        effort: a failure keeps what is stored. Nothing here is logged, and the names go nowhere
        but `chat-names.json`."""
        names = self._names
        if names is None or not self._connected or names.is_erased():
            return
        now = self._clock.now()
        try:
            known = self._log.last_activity()  # a chat's name ages from its last message
            for group in list(await self._client.get_joined_groups() or ())[:MAX_NAME_ROWS]:
                jid = jid_text(_get(group, "JID"))
                ref = self._hasher.chat(jid) if jid else ""
                if ref in known:
                    names.record(ref, _get(group, "GroupName"), now, bump=False, seen=known[ref])
            for contact in list(await self._client.get_all_contacts() or ())[:MAX_NAME_ROWS]:
                jid = jid_text(_get(contact, "JID"))
                ref = self._hasher.chat(jid) if jid else ""
                if ref not in known:
                    continue
                info = _get(contact, "Info")
                label = next(
                    (
                        text
                        for field_name in ("FullName", "FirstName", "PushName", "BusinessName")
                        if (text := _get(info, field_name))
                    ),
                    None,
                )
                if label:
                    names.record(ref, label, now, bump=False, seen=known[ref])
            names.flush(now, force=True)
        except Exception:  # best effort; the error text could carry a name
            return

    def _note_name(self, parsed: ParsedMessage, event: Any, now: datetime) -> None:
        """Keep chat activity fresh, and a contact's push name when a message brings one."""
        names = self._names
        if names is None:
            return
        chat_ref = self._hasher.chat(parsed.chat)
        names.touch(chat_ref, now)
        if not parsed.from_me and not parsed.is_group and not names.has(chat_ref):
            names.record(chat_ref, _get(_get(event, "Info"), "Pushname"), now)
        with contextlib.suppress(OSError):  # display data only: a full disk must not stop reading
            names.flush(now)

    # --- Neonize callbacks -------------------------------------------------------------------

    def _connection_handler(self, kind: LogKind) -> Handler:
        async def handle(_client: Any, _event: Any) -> None:
            self._record_connection(kind)

        return handle

    def _record_connection(self, kind: LogKind) -> None:
        if kind is LogKind.CONNECTED:
            self._connected = True
            self._failure = None
            self._ready.set()
        elif kind in _CONNECTION_DOWN:
            self._connected = False
            if kind is not LogKind.DISCONNECTED:
                self._failure = kind.value  # a category, never provider text
                self.session_ended.set()  # the library does not recover from these on its own
            self._ready.set()
        self._append(LogRow(kind, Origin.CONNECTION, self._clock.now()))

    async def _on_message(self, _client: Any, event: Any) -> None:
        try:
            parsed = parse_message_event(event)
        except (ValueError, TypeError, AttributeError):
            self.malformed_events += 1  # counted, never logged: it may carry chat content
            return
        if parsed is None:
            self.ignored_events += 1
            return
        self._note_chat(parsed.chat, parsed.from_me, parsed.sender)
        if parsed.chat not in self._control_ids:
            self._note_name(parsed, event, self._clock.now())
        if parsed.chat in self._control_ids:
            self.control_events_seen += 1
            self._offer_control(parsed)
            return
        self._append(self._live_row(parsed))

    async def _on_history(self, _client: Any, event: Any) -> None:
        try:
            history = parse_history_event(event, self._account_jid)
        except (ValueError, TypeError, AttributeError):
            self.malformed_events += 1
            return
        now = self._clock.now()
        rows = [LogRow(LogKind.HISTORY_SYNC, Origin.HISTORY, now, detail=history.detail)]
        for parsed in history.messages:
            self._note_chat(parsed.chat, parsed.from_me, parsed.sender)
            if parsed.chat in self._control_ids:
                continue  # an old command must never replay as a new one
            rows.append(self._history_row(parsed, now))
        self._append_all(rows)

    # --- rows --------------------------------------------------------------------------------

    def _live_row(self, parsed: ParsedMessage) -> LogRow:
        now = self._clock.now()
        chat_ref = self._hasher.chat(parsed.chat)
        message_ref = self._hasher.message(parsed.message_id)
        sent_at: datetime | None
        source: TimeSource | None
        if parsed.kind is LogKind.REVOKE:
            sent_at, source = None, None
        elif parsed.kind is LogKind.EDIT:
            # The contract wants the original send time; the edit event only has its own.
            original = self._log.original_sent_at(chat_ref, message_ref)
            sent_at = original or parsed.event_at or now
            source = (
                TimeSource.PROVIDER
                if original
                else TimeSource.EDIT_EVENT
                if parsed.event_at
                else TimeSource.OBSERVED
            )
        else:
            sent_at = parsed.event_at or now
            source = TimeSource.PROVIDER if parsed.event_at else TimeSource.OBSERVED
        return LogRow(
            parsed.kind,
            Origin.LIVE,
            now,
            chat_ref=chat_ref,
            sender_ref=self._sender_ref(parsed),
            message_ref=message_ref,
            edit_ref=None if parsed.edit_id is None else self._hasher.edit(parsed.edit_id),
            quoted_ref=None if parsed.quoted_id is None else self._hasher.message(parsed.quoted_id),
            from_me=parsed.from_me,
            forwarded=parsed.forwarded,
            has_text=parsed.has_text,
            is_group=parsed.is_group,
            sent_at=sent_at,
            time_source=source,
            text=self._text_to_keep(parsed, chat_ref),
        )

    def _history_row(self, parsed: ParsedMessage, now: datetime) -> LogRow:
        return LogRow(
            LogKind.MESSAGE,
            Origin.HISTORY,
            now,
            chat_ref=self._hasher.chat(parsed.chat),
            sender_ref=self._sender_ref(parsed),
            message_ref=self._hasher.message(parsed.message_id),
            quoted_ref=None if parsed.quoted_id is None else self._hasher.message(parsed.quoted_id),
            from_me=parsed.from_me,
            forwarded=parsed.forwarded,
            has_text=parsed.has_text,
            is_group=parsed.is_group,
            sent_at=parsed.event_at or now,
            time_source=TimeSource.PROVIDER if parsed.event_at else TimeSource.OBSERVED,
            text=self._text_to_keep(parsed, self._hasher.chat(parsed.chat)),
        )

    def _text_to_keep(self, parsed: ParsedMessage, chat_ref: str) -> str | None:
        """The text the log may hold for this message: only in text mode, only when there is
        text, and never for a chat the owner excluded (its rows are metadata only)."""
        if (
            self._log.mode is not BridgeMode.TEXT
            or not parsed.text
            or parsed.kind is LogKind.REVOKE
        ):
            return None
        if self._exclusions is not None and chat_ref in self._exclusions.chats:
            return None
        return parsed.text

    def _append(self, row: LogRow) -> None:
        self._append_all([row])

    def _append_all(self, rows: Sequence[LogRow]) -> None:
        if not self._record_log:
            return  # a reconnect that only learns the identity and the names writes no row
        try:
            self._log.append_many(rows)
        except sqlite3.Error as exc:
            # A callback cannot raise to anyone, so a lost event would be silent. Remember it:
            # `read` then fails loudly instead of serving a log with a hole in it.
            self._fault = type(exc).__name__

    def _note_chat(self, chat: str, from_me: bool, sender: str) -> None:
        if chat in self._own_jids or (from_me and not chat.endswith("@g.us") and chat == sender):
            self._self_chat_seen = True

    # --- control feed ------------------------------------------------------------------------

    def _offer_control(self, parsed: ParsedMessage) -> None:
        control = self._control
        if control is None:
            return
        if parsed.message_id in self._sent_ids:
            self.control_echoes_suppressed += 1  # our own reply coming back
            return
        revision = {LogKind.EDIT: f"edit:{parsed.edit_id}", LogKind.REVOKE: "revoked"}.get(
            parsed.kind, "1"
        )
        try:
            message = InboundMessage(
                connection_id=self._connection_id,
                provider_message_id=parsed.message_id,
                revision=revision,
                chat_id=control.chat_id,
                sender_handle=parsed.sender,
                sent_at=parsed.event_at or self._clock.now(),
                text=parsed.text,
                forwarded=parsed.forwarded,
                quoted_message_id=parsed.quoted_id,
                edited=parsed.kind is LogKind.EDIT,
                deleted=parsed.kind is LogKind.REVOKE,
                from_me=parsed.from_me,
            )
        except ValidationError:
            self.malformed_events += 1
            return
        try:
            self._control_queue.put_nowait(message)
        except asyncio.QueueFull:
            self.control_dropped += 1  # counted; a flood on the owner's own chat is a fault

    async def control_messages(self) -> AsyncGenerator[InboundMessage]:
        """Messages of the control chat, in arrival order, in memory only. Ends when the bridge
        stops. Nothing here is written to the log (AD-27)."""
        while True:
            message = await self._control_queue.get()
            if message is None:
                return
            yield message

    def _close_control_feed(self) -> None:
        try:
            self._control_queue.put_nowait(None)
        except asyncio.QueueFull:
            # Make room: the feed is ending, so the oldest unread message is the one to lose.
            self._control_queue.get_nowait()
            self._control_queue.put_nowait(None)

    # --- the reply seam ----------------------------------------------------------------------

    async def reply_to_control_chat(self, text: str) -> SentReply:
        """Send `text` to the control chat and nowhere else (the D6 notify path, D3.8).

        Disabled unless the bridge was built with `control_replies_enabled=True`. The recipient
        is trusted configuration, never an argument. The returned provider ID is remembered so
        the echo of this message is not treated as a command.
        """
        client, control = self._reply_client, self._control
        if client is None or control is None:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "control chat replies are not enabled")
        if not isinstance(text, str) or not text.strip() or len(text) > REPLY_MAX_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "reply text is empty or too long")
        if not self.is_connected:
            raise PaError(ErrorCategory.KNOWN_NOT_SENT, "the session is down; nothing was sent")
        try:
            recipient = self._jid_factory(control.chat_id)
        except Exception:  # the recipient could not be built: nothing was sent
            raise PaError(
                ErrorCategory.KNOWN_NOT_SENT, "the recipient could not be built"
            ) from None
        try:
            response = await client.send_message(recipient, text, link_preview=False)
        except Exception as exc:  # after the call began, the outcome is unknown
            raise PaError(
                ErrorCategory.UNKNOWN_AFTER_DISPATCH,
                f"the send did not return ({type(exc).__name__})",
            ) from None
        provider_id = _get(response, "ID")
        if not isinstance(provider_id, str) or not provider_id:
            raise PaError(
                ErrorCategory.UNKNOWN_AFTER_DISPATCH, "the send returned no provider message ID"
            )
        self._sent_ids.append(provider_id)
        return SentReply(provider_id, control.chat_id, self._connection_id, self._clock.now())


# --- the live bridge of `john run` -------------------------------------------------------------


class LiveWhatsAppBridge:
    """The `ChatBridge` that `john run` reads: a text-mode `NeonizeBridge` over the paired
    session, started lazily on the first read (the connect needs the running event loop).

    A session the library lost (logged out, replaced, never paired) is *not* retried: the bridge
    stays down and every read raises `BridgeLoggedOut`, which the adapter turns into one status
    line with the fix (`john whatsapp pair`, then start `john run` again). Any other failure to
    start (a timeout) is a plain `BridgeDisconnected`, so the supervisor's own backoff shows it
    and tries again later. Nothing here sends: the bridge is built without replies."""

    def __init__(
        self,
        data_dir: Path,
        secrets: SecretStore,
        clock: Clock | None = None,
        name_retention_days: int = 7,
    ) -> None:
        self._data_dir = data_dir
        self._secrets = secrets
        self._clock = clock or SystemClock()
        self._name_retention_days = name_retention_days
        self._bridge: NeonizeBridge | None = None
        self._lost = False
        self._starting = asyncio.Lock()

    @property
    def bridge(self) -> NeonizeBridge | None:
        return self._bridge

    async def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        if self._lost:
            raise BridgeLoggedOut
        bridge = await self._started()
        return await bridge.read(after_seq, limit)

    async def _started(self) -> NeonizeBridge:
        async with self._starting:
            if self._bridge is not None:
                return self._bridge
            try:
                client, classes = open_neonize(session_path(self._data_dir))
                bridge = NeonizeBridge(
                    data_dir=self._data_dir,
                    client=client,
                    events=classes,
                    hasher=IdHasher(load_or_create_hash_key(self._secrets)),
                    connection_id=ConnectionId("conn_whatsapp_live"),
                    mode=BridgeMode.TEXT,
                    storage_checked=True,  # only personal mode builds this supplier
                    exclusions=ChatExclusions(whatsapp_dir(self._data_dir)),
                    chat_names=ChatNames(
                        whatsapp_dir(self._data_dir), retention_days=self._name_retention_days
                    ),
                    clock=self._clock,
                )
            except PaError as exc:
                raise BridgeDisconnected from exc
            try:
                await bridge.start()
            except PaError:
                failure = bridge.failure
                await bridge.stop()
                bridge.close()
                if failure in _LINK_LOST:
                    self._lost = True  # the library does not recover; the owner links again
                    raise BridgeLoggedOut from None
                raise BridgeDisconnected from None
            self._bridge = bridge
            return bridge

    def scrub_through(self, seq: int) -> None:
        if self._bridge is not None:
            self._bridge.scrub_through(seq)

    async def aclose(self) -> None:
        bridge, self._bridge = self._bridge, None
        if bridge is not None:
            await bridge.stop()
            bridge.close()


class WhatsAppBridgeSupplier:
    """What `register_real_sources` calls for a bridge: the live bridge once a session exists
    (`john whatsapp pair` wrote `session.db`), None before, so an unpaired install reports the
    source as "not ready" and nothing connects."""

    def __init__(
        self,
        data_dir: Path,
        secrets: SecretStore,
        clock: Clock | None = None,
        name_retention_days: int = 7,
    ) -> None:
        self._data_dir = data_dir
        self._live = LiveWhatsAppBridge(data_dir, secrets, clock, name_retention_days)

    @property
    def live(self) -> LiveWhatsAppBridge:
        return self._live

    def __call__(self) -> LiveWhatsAppBridge | None:
        return self._live if session_path(self._data_dir).is_file() else None

    async def aclose(self) -> None:
        await self._live.aclose()


# --- pairing ---------------------------------------------------------------------------------


def render_qr_to_terminal(payload: bytes) -> None:
    """Draw the pairing QR in the terminal with segno (a Neonize dependency)."""
    segno = importlib.import_module("segno")
    segno.make_qr(payload).terminal(compact=True)


async def pair_account(
    bridge: NeonizeBridge,
    *,
    emit: Callable[[str], None],
    render_qr: Callable[[bytes], None] = render_qr_to_terminal,
    timeout_s: float = 240.0,
    linger_s: float = 60.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    allow_qr: bool = True,
) -> int:
    """Pair (or reconnect) and report only "paired" and the hashed account identity. With
    `allow_qr` False a session that needs a QR code fails at once instead of showing one.

    The session stays up for `linger_s` afterwards: WhatsApp sends the initial history right
    after linking and never again, and the probe needs that evidence. It is logged without text,
    like everything else. Returns 0 on success.
    """

    async def on_qr(_client: Any, payload: bytes) -> None:
        render_qr(payload)

    try:
        await bridge.start(on_qr=on_qr if allow_qr else None, connect_timeout_s=timeout_s)
        account = bridge.account_ref()
        emit("paired")
        emit(f"account {short_ref(account)}" if account else "account identity not available")
        await sleep(linger_s)
        await bridge.refresh_names()  # contacts sync some time after linking
        summary = bridge.log.summary()
        emit(
            f"history sync events: {len(summary.history_syncs)} (message text is kept only "
            "until it was processed)"
        )
        emit(
            "John AI reads all your chats, processes them and drops the raw text after "
            "PA_CHAT_BODY_DAYS days (7 by default); john sources excludes a chat."
        )
    except PaError as exc:
        emit(str(exc))
        return 1
    finally:
        await bridge.stop()
    return 0


PAIR_TIMEOUT_RANGE = (10.0, 600.0)
PAIR_LINGER_RANGE = (0.0, 600.0)


def _check_seconds(flag: str, value: float, bounds: tuple[float, float]) -> None:
    low, high = bounds
    if not (math.isfinite(value) and low <= value <= high):
        raise PaError(ErrorCategory.INVALID_INPUT, f"{flag} must be between {low:g} and {high:g}")


def _pairing_mode(settings: Settings | None) -> tuple[BridgeMode, bool]:
    """Pairing may write message text only after the same storage gate the live bridge needs:
    personal mode and a passed admission. Anything else (fixture mode, a failed gate, no
    settings) pairs in probe mode, which never stores text."""
    if settings is None or settings.mode is not RuntimeMode.PERSONAL:
        return BridgeMode.PROBE, False
    from pa.ops.storage import require_personal_admission

    try:
        require_personal_admission(settings)
    except PaError:
        return BridgeMode.PROBE, False
    return BridgeMode.TEXT, True


def run_whatsapp_pair_command(
    data_dir: Path,
    emit: Callable[[str], None],
    *,
    timeout_s: float,
    linger_s: float,
    settings: Settings | None = None,
    render_qr: Callable[[bytes], None] = render_qr_to_terminal,
    identity_only: bool = False,
) -> int:
    """`pa whatsapp pair`: show the QR, wait for the link, print "paired" and the hashed account.

    `identity_only` reconnects an already linked session to record the account's identity and the
    chat names: it writes no log row, never shows a QR code and keeps the erased-names marker.

    Run it with the spare test number's phone in hand (WhatsApp, Linked devices, Link a device).
    The session is written by Neonize to `<data_dir>/whatsapp/session.db`.
    """
    from pa.ops.live_probes import ensure_outside_repository

    try:
        _check_seconds("--timeout-seconds", timeout_s, PAIR_TIMEOUT_RANGE)
        _check_seconds("--linger-seconds", linger_s, PAIR_LINGER_RANGE)
        ensure_outside_repository(data_dir)
        key = load_or_create_hash_key(open_windows_secret_store())
        client, classes = open_neonize(session_path(data_dir))
        mode, checked = (BridgeMode.PROBE, False) if identity_only else _pairing_mode(settings)
        names = ChatNames(
            whatsapp_dir(data_dir),
            retention_days=7 if settings is None else settings.chat_body_days,
        )
        if not identity_only:
            names.clear_erased()  # a new link starts its names from nothing
        bridge = NeonizeBridge(
            data_dir=data_dir,
            client=client,
            events=classes,
            hasher=IdHasher(key),
            connection_id=ConnectionId("conn_whatsapp_probe"),
            mode=mode,
            storage_checked=checked,
            exclusions=ChatExclusions(whatsapp_dir(data_dir)),
            chat_names=names,
            record_log=not identity_only,
        )
    except PaError as exc:
        emit(str(exc))
        return 1
    try:
        return asyncio.run(
            pair_account(
                bridge,
                emit=emit,
                render_qr=render_qr,
                timeout_s=timeout_s,
                linger_s=linger_s,
                allow_qr=not identity_only,
            )
        )
    finally:
        bridge.close()
