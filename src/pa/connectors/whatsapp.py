"""WhatsApp adapter: a `SourceAdapter` over a narrow `ChatBridge` event log (D3.2; AD-3, H-5).

A linked-device bridge (Neonize or similar) pushes events; it has no query cursor. The seam is
therefore a bridge-side, append-only log with a rising sequence number. The live bridge process
appends its callbacks to that log and is owner-gated (D1.4); this module only reads the log. The
adapter's cursor token is the last sequence it published, so the D3.1 batch, publication and
rebuild machinery applies unchanged: a first sync reads the retained history, an incremental
sync reads after the token, and a token the bridge no longer holds is `CursorExpired(410)`.

The adapter reports and never decides. It never sends, never pairs, never routes owner commands
(the router does that) and never touches the database. Message text is untrusted. The kind,
author, chat and time come from bridge fields, which the linked session authenticates, never
from text; the body is stored as text and nothing in it is read as an instruction.

Selection comes before content: an event from a chat that is not selected is skipped before its
text is read, and so is an assistant echo and a revoke. The echo check uses the assistant's own
stored send IDs, not `from_me`, because the owner's own typing (and a note in their self-chat)
carries `from_me` too and is real source content.

Flags that the router and triage must still see (`from_me`, forwarded, quoted) are event
columns (migration 019, AD-27 item 4): this adapter sets them from the bridge fields and the body
is the message text alone, verbatim apart from surrogate cleanup and the size cap. A text that
imitates the old `[wa from_me=...]` header is therefore just text and cannot change a flag.
Because the flags are no longer in the body, the revision digest covers them: the same text with
other flags is a new revision of the message, as it was when the header was part of the body.

`split_message_header` stays only to read events stored before migration 019 (their body still
starts with the adapter's header; the migration backfilled their flag columns and marked them
`legacy_header`, and bodies are never rewritten because their hashes are event identity). It is
told the provider and returns None (flags unknown, fail closed) for anything that is not a
WhatsApp body. Callers may use it only for events marked legacy: a new body that starts with
header-looking text is content.

Identity: `provider_id` is `<chat_id>/<message_id>` (`/` is outside the ID alphabet), because
message IDs are only unique within a chat. A message's revision is `msg:` plus the full hex digest
of its body, so an identical redelivery is a duplicate and one with other text or flags is a new
revision instead of two contents under one identity. An edit is `edit:<edit_id>:<digest>` for the
same reason; a revoke is `revoked:<sender hash>` (see `revoke_revision`: only an author can
delete, so two senders' revokes are two events). The echo lookup uses the raw message ID with the
chat and connection, and only for events from the owner's own account (`from_me`, or the sender
is the principal): a contact cannot suppress their own message by reusing an assistant ID.

Not covered: media, reactions, receipts and group membership events (the bridge does not log
them here), and a bridge whose sequence restarts at a number above the stored token (undetectable
without a bridge epoch; a restart below the token is caught and rebuilt).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import unicodedata
import uuid
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pa.channel.owner_router import SentMessageLookup
from pa.core.canonical import content_hash, payload_hash, stable_key
from pa.core.clock import Clock, SystemClock, check_zone, ensure_utc
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    SYNC_BATCH_MAX_BYTES,
    SYNC_BATCH_MAX_ITEMS,
    SYNC_PAGE_MAX_ITEMS,
    AnchorProvenance,
    CursorExpired,
    EventKind,
    ProviderPage,
    QuarantineReason,
    RejectedItem,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.sync import DELETE_REJECT_PREFIX, staged_size, with_coverage_gap

WHATSAPP_PROVIDER = "whatsapp"
WHATSAPP_BODY_MAX_BYTES = 64 * 1024
WHATSAPP_TRUNCATION_MARKER = "\n[truncated: message exceeded 64 KiB]"
# A revision is derived from the stored body (the full 64-hex SHA-256, so a collision cannot make
# two contents share an identity), so an identical redelivery is the same event (a duplicate)
# while one with other text or flags is a new revision of the same message instead of two
# contents under one identity, which the event store refuses.
REVISION_MESSAGE_PREFIX = "msg:"
PROVIDER_ID_SEPARATOR = "/"
REVISION_REVOKED = "revoked"  # prefix; see `revoke_revision`
REVISION_EDIT_PREFIX = "edit:"
_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,128}")
_SURROGATES = re.compile("[\ud800-\udfff]")
_SEQ_MAX_DIGITS = 18
_HEADER = re.compile(r"\[wa from_me=(yes|no) forwarded=(yes|no) quoted=([^\s\]]*)\]\n?")


# --- the narrow bridge this adapter reads through ----------------------------------------------


class BridgeError(Exception):
    """Any failure of the bridge call itself (the adapter reports it as source_unavailable)."""


class BridgeHistoryGone(BridgeError):
    """`after_seq` is older than the bridge's retained history: events in between are lost."""


class BridgeDisconnected(BridgeError):
    """The linked-device session is down; the bridge cannot be read until it reconnects."""


class BridgeLoggedOut(BridgeDisconnected):
    """The linked-device session was logged out, replaced or refused. The library does not
    recover from it: the owner links the device again (`john whatsapp pair`), then restarts."""


class BridgeEventKind(StrEnum):
    MESSAGE = "message"
    EDIT = "edit"
    REVOKE = "revoke"


@dataclass(frozen=True)
class BridgeEvent:
    """One entry of the bridge's log. Every field except `text` is a transport fact.

    `sent_at` is the time the original message was sent (an edit does not move it); it may be
    None only on a revoke, whose own time is not the message's. `sender_zone` is the sender's
    zone when the bridge knows it and is never defaulted. `text` is untrusted content and is
    read only for a message or edit in a selected chat. `withheld` means the bridge holds no
    text for this entry (a chat the owner excluded, a media-only message, text it no longer
    keeps): the adapter moves past it, without reading `text`, and stages nothing.
    """

    seq: int
    kind: BridgeEventKind
    message_id: str
    chat_id: str
    sender_handle: str
    from_me: bool
    sent_at: datetime | None
    sender_zone: str | None = None
    text: str = ""
    edit_id: str | None = None
    forwarded: bool = False
    quoted_message_id: str | None = None
    withheld: bool = False


@dataclass(frozen=True, slots=True)
class BridgeEvents:
    """One read of the log: events with `seq > after_seq` in ascending order, at most `limit`.

    `last_seq` is the highest sequence the bridge has appended (0 when it has none) and
    `history_floor` the oldest sequence it still holds (1 on a log that never pruned), so
    `last_seq >= history_floor - 1` always.
    """

    events: tuple[BridgeEvent, ...]
    last_seq: int
    history_floor: int


class ChatBridge(Protocol):
    """The one read call the adapter needs. The live implementation is owner-gated (D1.4)."""

    async def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        """`after_seq` None reads from the oldest retained event. Raises `BridgeHistoryGone`
        when events after `after_seq` were pruned (`after_seq + 1 < history_floor`) and
        `BridgeDisconnected` while the session is down."""
        ...


# --- the owner's exclusions --------------------------------------------------------------------

EXCLUSIONS_FILE_NAME = "excluded-chats.json"
MAX_EXCLUSIONS_BYTES = 1024 * 1024  # a damaged or hostile file must not be read whole


@dataclass(frozen=True, slots=True)
class ExclusionRead:
    """One read of the exclusions. `readable` is False when the file exists but cannot be
    trusted (unreadable, malformed, over the cap): the caller must then withhold all text, since
    it cannot tell which chats the owner excluded. `chats` is then the last good set."""

    chats: frozenset[str]
    readable: bool = True


class ChatExclusions:
    """The chats the owner said John AI must never read, as hashed chat references (never a
    phone number or a name), kept in `<whatsapp folder>/excluded-chats.json`. Everything else is
    read (AD-31). The file is re-read when its modification stamp or size changes, so a change
    made by `john sources` while `john run` is up takes effect at the next read without a file
    read per message. Only the owner's commands write it.

    Fail closed: a file that exists but is unreadable or malformed does not mean "no exclusions".
    `read()` says so (`readable=False`) and keeps the last good set in memory."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._stamp: tuple[int, int] | None = None
        self._last = ExclusionRead(frozenset())

    @property
    def path(self) -> Path:
        return self.folder / EXCLUSIONS_FILE_NAME

    def read(self) -> ExclusionRead:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            self._stamp = None
            self._last = ExclusionRead(frozenset())  # never written, or the owner removed it
            return self._last
        except OSError:
            return ExclusionRead(self._last.chats, readable=False)
        stamp = (info.st_mtime_ns, info.st_size)
        if stamp == self._stamp:
            return self._last
        try:
            with self.path.open("rb") as stream:
                raw_bytes = stream.read(MAX_EXCLUSIONS_BYTES + 1)
            if len(raw_bytes) > MAX_EXCLUSIONS_BYTES:
                raise ValueError("too large")
            data = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, ValueError):
            return ExclusionRead(self._last.chats, readable=False)
        raw = data.get("chats") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return ExclusionRead(self._last.chats, readable=False)
        self._stamp = stamp
        self._last = ExclusionRead(
            frozenset(item for item in raw if isinstance(item, str) and item)
        )
        return self._last

    @property
    def chats(self) -> frozenset[str]:
        """The excluded chats (the last good set while the file cannot be read)."""
        return self.read().chats

    def write(self, chats: frozenset[str]) -> None:
        payload = json.dumps({"chats": sorted(chats)})
        if len(payload.encode("utf-8")) > MAX_EXCLUSIONS_BYTES:
            raise PaError(ErrorCategory.INVALID_INPUT, "too many excluded chats to store")
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as stream:
                stream.write(payload.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self._stamp = None  # the next read checks the file it just wrote


# --- chat names (local display data) -----------------------------------------------------------

CHAT_NAMES_FILE_NAME = "chat-names.json"
OWN_IDENTITY_FILE_NAME = "own-identity.json"  # hashed sender references of the linked account
MAX_CHAT_NAMES_BYTES = 2 * 1024 * 1024
CHAT_NAME_MAX_CHARS = 60
MAX_CHAT_NAMES = 5000
NAMES_FLUSH_SECONDS = 300  # activity stamps reach the disk at most this often


def clean_chat_name(raw: object) -> str | None:
    """A chat name as display data: no control, format (bidi, zero-width) or line-break
    characters, spaces collapsed, at most `CHAT_NAME_MAX_CHARS`. None when nothing is left. The
    name is untrusted text from a contact or a group admin and is only ever rendered as data."""
    if not isinstance(raw, str):
        return None
    kept: list[str] = []
    for char in raw:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    text = " ".join("".join(kept).split())
    return text[:CHAT_NAME_MAX_CHARS].rstrip() or None


def _stamp_text(moment: datetime) -> str:
    return ensure_utc(moment).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` atomically, the temporary file created owner-only (0600) under a
    unique name so concurrent writers cannot collide and the content is never readable by others,
    not even briefly. Windows ignores the mode bits and relies on the user-private `%LOCALAPPDATA%`
    ACL of the data folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


class ChatNames:
    """Display names of chats (a group subject, a contact's saved or push name), kept only so the
    owner can tell the chats apart when choosing what to exclude. They are personal data: the file
    `<whatsapp folder>/chat-names.json` is written atomically with owner-only permissions, keyed
    by the hashed chat reference, and is read by the owner's own commands (`john onboard`,
    `john sources`) only. Names never reach the database, the model context, a digest, a log line
    or Telegram.

    Retention: a name is kept while its chat had message activity within `retention_days` (at
    least one); older names are dropped on read and on write. Only message activity (`touch`)
    renews that, never a refresh from the contact list.

    Erasure beats the running bridge, which holds the names in memory: `erase` leaves a marker
    file that `flush` honours (it then writes nothing and drops its entries), and `flush` notices a
    name another process removed from the file (`forget`) and drops it too. A new connection
    clears the marker (`clear_erased`).

    The writer is the running bridge; readers call `names()`."""

    ERASED_FILE_NAME = "chat-names.erased"

    def __init__(
        self, folder: Path, *, retention_days: int = 7, clock: Clock | None = None
    ) -> None:
        self.folder = folder
        # Zero means "drop the text at once" for message bodies; a name still needs a day to be
        # useful in the picker.
        self._retention = timedelta(days=max(1, retention_days))
        self._clock = clock or SystemClock()
        self._entries: dict[str, tuple[str, datetime]] | None = None
        self._on_disk: set[str] = set()
        self._dirty = False
        self._flushed_at: datetime | None = None

    @property
    def path(self) -> Path:
        return self.folder / CHAT_NAMES_FILE_NAME

    @property
    def marker(self) -> Path:
        return self.folder / self.ERASED_FILE_NAME

    def is_erased(self) -> bool:
        return self.marker.exists()

    def clear_erased(self) -> None:
        """A new connection starts from nothing: lift the erased marker."""
        with contextlib.suppress(OSError):
            self.marker.unlink(missing_ok=True)

    def _read_file(self) -> dict[str, tuple[str, datetime]]:
        entries: dict[str, tuple[str, datetime]] = {}
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_CHAT_NAMES_BYTES + 1)
            if len(raw) <= MAX_CHAT_NAMES_BYTES:
                data = json.loads(raw.decode("utf-8"))
                items = data.get("names") if isinstance(data, dict) else None
                for ref, item in (items or {}).items():
                    name = clean_chat_name(item.get("name")) if isinstance(item, dict) else None
                    seen = item.get("seen") if isinstance(item, dict) else None
                    if isinstance(ref, str) and name and isinstance(seen, str):
                        entries[ref] = (name, ensure_utc(datetime.fromisoformat(seen)))
        except (OSError, ValueError, AttributeError, TypeError):
            return {}  # display data only: a damaged file is rebuilt, never trusted
        return entries

    def _prune(self, entries: dict[str, tuple[str, datetime]], now: datetime) -> None:
        for ref in [r for r, (_, seen) in entries.items() if now - seen > self._retention]:
            del entries[ref]

    def _load(self) -> dict[str, tuple[str, datetime]]:
        if self._entries is None:
            self.path.with_name(self.path.name + ".partial").unlink(missing_ok=True)
            entries = self._read_file()
            self._on_disk = set(entries)
            self._entries = entries
        self._prune(self._entries, self._clock.now())
        return self._entries

    def names(self) -> dict[str, str]:
        """chat reference -> name, without the names past retention. Empty when the file is
        missing, erased or damaged."""
        return {ref: name for ref, (name, _) in self._load().items()}

    def has(self, ref: str) -> bool:
        return ref in self._load()

    def record(
        self,
        ref: str,
        name: object,
        now: datetime,
        *,
        bump: bool = True,
        seen: datetime | None = None,
    ) -> bool:
        """Remember `name` for `ref` (cleaned and capped); False when it is not a usable name.
        With `bump=False` an existing entry keeps its activity stamp (a contact-list refresh is
        not activity); a new entry starts at `seen` (the chat's last activity) or `now`."""
        cleaned = clean_chat_name(name)
        if cleaned is None:
            return False
        entries = self._load()
        old = entries.get(ref)
        if old is None and len(entries) >= MAX_CHAT_NAMES:
            return False
        stamp = now if bump else (old[1] if old is not None else seen or now)
        entries[ref] = (cleaned, stamp)
        if old is None or old[0] != cleaned:
            self._dirty = True
        return True

    def touch(self, ref: str, now: datetime) -> None:
        """The chat had message activity: keep its name from expiring (written at the next
        `flush`)."""
        entries = self._load()
        old = entries.get(ref)
        if old is not None and now > old[1]:
            entries[ref] = (old[0], now)

    def flush(self, now: datetime, *, force: bool = False) -> None:
        """Write the file when a name changed, or when the stamps are a few minutes old. Writes
        nothing after an erase, and drops names another process removed from the file."""
        entries = self._load()
        if self.is_erased():
            entries.clear()
            self._on_disk.clear()
            self._dirty = False
            return
        due = self._flushed_at is None or now - self._flushed_at >= timedelta(
            seconds=NAMES_FLUSH_SECONDS
        )
        if not (force or self._dirty or (entries and due)):
            return
        if self._on_disk:  # something we wrote or read earlier that is gone now was erased
            on_disk = set(self._read_file())
            for ref in self._on_disk - on_disk:
                entries.pop(ref, None)
        self._prune(entries, now)
        payload = json.dumps(
            {
                "names": {
                    ref: {"name": name, "seen": _stamp_text(seen)}
                    for ref, (name, seen) in sorted(entries.items())
                }
            }
        )
        write_private(self.path, payload)
        self._on_disk = set(entries)
        self._dirty = False
        self._flushed_at = now

    def forget(self, ref: str, now: datetime) -> None:
        """Drop one chat's name (the owner erased what was read from that chat). A running
        bridge notices at its next flush."""
        entries = self._read_file()
        if entries.pop(ref, None) is not None:
            self._on_disk = set(entries)
            self._entries = entries
            self._prune(entries, now)
            write_private(
                self.path,
                json.dumps(
                    {
                        "names": {
                            r: {"name": n, "seen": _stamp_text(s)}
                            for r, (n, s) in sorted(entries.items())
                        }
                    }
                ),
            )

    def erase(self) -> None:
        """Delete the file and leave the erased marker, so a bridge that is still running cannot
        write the names back."""
        self._entries = {}
        self._on_disk = set()
        self._dirty = False
        for path in (self.path, self.path.with_name(self.path.name + ".partial")):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            write_private(self.marker, "erased")


class ExcludingBridge:
    """A `ChatBridge` that hands over no text for an excluded chat, whatever bridge is behind it.

    The real bridge also avoids storing the text; this wrapper is the one place the exclusion is
    enforced for every bridge, so a row logged before the owner excluded the chat is still not
    read. The event stays in the page (the cursor must move past it) with `text=None`. When the
    exclusions cannot be read, no text is handed over for this read: reading a chat the owner
    excluded costs more than a message that is withheld because of a damaged file."""

    def __init__(self, inner: ChatBridge, exclusions: ChatExclusions) -> None:
        self._inner = inner
        self._exclusions = exclusions

    async def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        result = await self._inner.read(after_seq, limit)
        state = self._exclusions.read()
        if state.readable and not state.chats:
            return result
        events = tuple(
            replace(event, text="", withheld=True)
            if not state.readable or event.chat_id in state.chats
            else event
            for event in result.events
        )
        return replace(result, events=events)


# --- normalization -----------------------------------------------------------------------------


def clean_text(text: str) -> str:
    """Replace lone surrogates with U+FFFD. They cannot be encoded as UTF-8, so one in a body
    would otherwise fail the hash or the insert for the whole batch; replacing keeps the
    message and shows the damage instead of dropping it silently."""
    return _SURROGATES.sub("�", text)


def message_body(text: str) -> str:
    """The message text as the stored body, capped at `WHATSAPP_BODY_MAX_BYTES`. A cut text
    ends with `WHATSAPP_TRUNCATION_MARKER` so the truncation is visible."""
    full = clean_text(text)
    encoded = full.encode("utf-8")
    if len(encoded) <= WHATSAPP_BODY_MAX_BYTES:
        return full
    room = WHATSAPP_BODY_MAX_BYTES - len(WHATSAPP_TRUNCATION_MARKER.encode("utf-8"))
    # errors="ignore" drops a code point cut in half by the byte limit.
    return encoded[:room].decode("utf-8", errors="ignore") + WHATSAPP_TRUNCATION_MARKER


@dataclass(frozen=True, slots=True)
class MessageHeader:
    from_me: bool
    forwarded: bool
    quoted_message_id: str | None


def split_message_header(body: str, *, provider: str) -> tuple[MessageHeader, str] | None:
    """The bridge flags and the message text of a stored WhatsApp body written before
    migration 019 (an event marked `legacy_header`). Never call it on a newer body.

    None means "flags unknown: fail closed", never "no flags". It is returned for a body of
    another provider (an email that starts with a header-looking line is just text), for a
    revoke's empty body, and for a body that does not start with the adapter's header, which
    includes any excerpt that does not begin at offset 0 of the stored body. Only the first
    line counts: a header typed inside the text is just text.
    """
    if provider != WHATSAPP_PROVIDER:
        return None
    match = _HEADER.match(body)
    if match is None:
        return None
    from_me, forwarded, quoted = match.groups()
    header = MessageHeader(from_me == "yes", forwarded == "yes", quoted or None)
    return header, body[match.end() :]


def revoke_revision(sender_handle: str) -> str:
    """The revision of a revoke: `revoked:` plus 16 hex digits of the sender's hash.

    The sender is part of the identity because only an author can delete a message and the
    event store dedupes by (connection, provider ID, revision). With one constant revision, a
    participant's forged revoke, stored and refused, would make the real author's revoke of the
    same message a silent duplicate and the message would stay in use for good. A repeat of the
    same sender's revoke is still a duplicate."""
    return f"{REVISION_REVOKED}:{hashlib.sha256(sender_handle.encode()).hexdigest()[:16]}"


def _invalid(what: str) -> PaError:
    # Never echoes the offending value: it is bridge or chat content.
    return PaError(ErrorCategory.INVALID_INPUT, f"whatsapp {what} is invalid")


def _unavailable(what: str) -> PaError:
    return PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"whatsapp bridge {what}")


def _check_id(value: object, what: str) -> str:
    """Every ID is checked before it can become a `provider_id`, whose reserved prefix
    (`owner_command:`) must never be reachable from chat data."""
    if (
        not isinstance(value, str)
        or _ID.fullmatch(value) is None
        or value.casefold().startswith(OWNER_COMMAND_PROVIDER_PREFIX)
    ):
        raise _invalid(what)
    return value


def _is_safe_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and _ID.fullmatch(value) is not None
        and not value.casefold().startswith(OWNER_COMMAND_PROVIDER_PREFIX)
    )


def _check_seq(value: object, what: str, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= 10**_SEQ_MAX_DIGITS:
        raise _invalid(what)
    return value


def _parse_seq(value: str | None, what: str) -> int | None:
    """A cursor or page token is this module's own decimal sequence."""
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > _SEQ_MAX_DIGITS:
        raise _invalid(what)
    return int(value)


class WhatsAppAdapter:
    """Satisfies `SourceAdapter` for one owner, one connection and a fixed set of chats.

    Built by trusted code: `principal` is the linked account's handle and `selected_chats` the
    chat IDs to read, or None for every chat the bridge holds text for (AD-31: all chats are
    read; the owner's exclusions are applied where the bridge hands text over). Nothing in a
    message can add a chat to a selection.
    """

    provider = WHATSAPP_PROVIDER

    def __init__(
        self,
        bridge: ChatBridge,
        *,
        owner_id: OwnerId,
        connection_id: ConnectionId,
        principal: str,
        selected_chats: Collection[str] | None = None,
        sent_messages: SentMessageLookup,
        clock: Clock | None = None,
        batch_max_items: int = SYNC_BATCH_MAX_ITEMS,
        batch_max_bytes: int = SYNC_BATCH_MAX_BYTES,
    ) -> None:
        if batch_max_items < 1 or batch_max_bytes < 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "the batch cap must be at least 1")
        self.batch_max_items = batch_max_items
        self.batch_max_bytes = batch_max_bytes
        if selected_chats is not None and not selected_chats:
            raise PaError(ErrorCategory.INVALID_INPUT, "a WhatsApp adapter needs selected chats")
        self._selected = (
            None
            if selected_chats is None
            else frozenset(_check_id(chat, "chat id") for chat in selected_chats)
        )
        self._bridge = bridge
        self._owner_id = owner_id
        self._connection_id = connection_id
        self._principal = principal
        self._sent = sent_messages
        self._clock = clock or SystemClock()

    def query_fingerprint(self) -> str:
        chats = "all" if self._selected is None else sorted(self._selected)
        return payload_hash({"provider": WHATSAPP_PROVIDER, "chats": chats})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        if batch.owner_id != self._owner_id or batch.connection_id != self._connection_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "batch belongs to another connection")
        try:
            # A resumed page token is the sequence the previous page reached; it replaces the
            # cursor token as the place to read after.
            after = _parse_seq(page if page is not None else token, "sequence token")
            return await self._read_page(
                batch, after, rebuilding=token is None, rebuild_start=token is None and page is None
            )
        except BridgeHistoryGone:
            return CursorExpired(provider_status=410)
        except BridgeLoggedOut:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "WhatsApp was logged out; run john whatsapp pair, then start john run again",
            ) from None
        except BridgeDisconnected:
            raise _unavailable("is disconnected") from None  # the cause can carry chat text
        except PaError:
            raise
        except Exception as exc:
            # Bridge and lookup text can carry chat content, so only the type is kept and the
            # cause is not chained.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, f"whatsapp adapter failed ({type(exc).__name__})"
            ) from None

    async def _read_page(
        self, batch: SyncBatch, after: int | None, *, rebuilding: bool, rebuild_start: bool
    ) -> ProviderPage | CursorExpired:
        result = await self._bridge.read(after, SYNC_PAGE_MAX_ITEMS)
        head = _check_seq(result.last_seq, "last sequence")
        floor = _check_seq(result.history_floor, "history floor", minimum=1)
        capped = False
        if rebuild_start and head - (floor - 1) > self.batch_max_items:
            # A rebuild that reads from the floor and stages more than the batch cap is abandoned
            # and repeats every run. Sequences are dense, so starting `cap` before the head keeps
            # the newest events within the cap (a message in an unselected chat only makes the
            # batch smaller); the older log is not ingested and one coverage-gap row says so.
            after = head - self.batch_max_items
            result = await self._bridge.read(after, SYNC_PAGE_MAX_ITEMS)
            head = _check_seq(result.last_seq, "last sequence")
            capped = True
        # A bridge that does not raise still tells the truth in its floor. A head below the
        # token means the log restarted: events were lost, so rebuild instead of trusting it.
        if after is not None and (after + 1 < floor or head < after):
            return CursorExpired(provider_status=410)
        start = after if after is not None else floor - 1
        events = result.events
        if len(events) > SYNC_PAGE_MAX_ITEMS or head < start:
            raise _unavailable("returned an inconsistent page")
        reached = start
        for event in events:
            seq = _check_seq(event.seq, "sequence", minimum=1)
            if seq <= reached:
                # The same or an earlier sequence again would be read forever.
                raise _unavailable("returned a page that makes no progress")
            reached = seq
        if reached > head:
            raise _unavailable("returned an event beyond its last sequence")
        more = reached < head
        if more and not events:
            raise _unavailable("returned an empty page before its last sequence")

        staged: list[StagedEvent] = []
        rejected: list[RejectedItem] = []
        used_bytes = batch.staged_bytes
        last_seq = start
        for event in events:
            item = self._staged(batch, event)
            if isinstance(item, RejectedItem):
                rejected.append(item)
                last_seq = event.seq
            elif item is None:
                last_seq = event.seq
            else:
                item_bytes = staged_size(item.body, item.event)
                if rebuilding and (
                    batch.staged_items + len(staged) >= self.batch_max_items
                    or used_bytes + item_bytes > self.batch_max_bytes
                ):
                    if batch.staged_items + len(staged) > 0:
                        # A live arrival during a multi-page rebuild, or large messages, would
                        # otherwise push the batch over its cap and abandon it in a loop. Finish
                        # this rebuild at the last sequence already staged; the next incremental
                        # sync picks up from here with nothing lost.
                        flagged = with_coverage_gap(tuple(rejected)) if capped else tuple(rejected)
                        return ProviderPage(
                            items=tuple(staged), final_token=str(last_seq), rejected=flagged
                        )
                    capped = True
                    last_seq = event.seq
                    continue
                staged.append(item)
                used_bytes += item_bytes
                last_seq = event.seq
        # The gap row rides the first page, so it is recorded even if a later page fails to stage.
        flagged = with_coverage_gap(tuple(rejected)) if capped else tuple(rejected)
        if more:
            return ProviderPage(items=tuple(staged), next_page=str(reached), rejected=flagged)
        return ProviderPage(items=tuple(staged), final_token=str(reached), rejected=flagged)

    # --- selection and normalization -------------------------------------------------------

    def _staged(self, batch: SyncBatch, event: BridgeEvent) -> StagedEvent | RejectedItem | None:
        # Selection before content: nothing below reads `text` until the event is wanted.
        if not isinstance(event.chat_id, str) or (
            self._selected is not None and event.chat_id not in self._selected
        ):
            return None
        try:
            chat_id = _check_id(event.chat_id, "chat id")
            kind = BridgeEventKind(event.kind)
            if event.withheld is True:
                # Metadata only (an excluded chat, media, text already handed over): nothing to
                # read and nothing to stage, a revoke in an excluded chat included.
                return None
            message_id = _check_id(event.message_id, "message id")
            # An echo is the assistant's own send coming back, so it comes from the owner's linked
            # account: `from_me`, or the sender is the account itself (a bridge that misreports
            # `from_me` on that send is still suppressed). A contact who reuses a sent message ID
            # has neither and is kept.
            from_owner_account = event.from_me is True or event.sender_handle == self._principal
            if from_owner_account and self._sent.find(self._connection_id, chat_id, message_id):
                return None
            return self._normalized(batch, event, kind, message_id)
        except PaError as exc:
            if exc.category is not ErrorCategory.INVALID_INPUT:
                raise
            return self._rejected(event)
        except (ValueError, TypeError, OverflowError):
            # One malformed event (bad kind, date, zone or ID) must not surface the bridge's text
            # or chain a cause that carries it, and it must not end the batch: the next run would
            # meet the same event again and a source would stop on one message (D3.20b B4). It is
            # set aside, content-free, and the events around it are staged.
            return self._rejected(event)

    @staticmethod
    def _rejected(event: BridgeEvent) -> RejectedItem:
        """Identifiers and a reason only. The chat and message IDs name the row when usable; an
        unusable one cannot name anything, so the log sequence does (`#` is outside the ID
        alphabet, so no real message collides). The revision is the sequence too: the same
        event read again is the same row."""
        chat = event.chat_id if _is_safe_id(event.chat_id) else f"#chat{event.seq}"
        ident = event.message_id if _is_safe_id(event.message_id) else f"#{event.seq}"
        # A revoke that could not be read is a delete that was not applied: its own revision
        # prefix lets the status say so (the message it targets may still be in use).
        prefix = DELETE_REJECT_PREFIX if event.kind == BridgeEventKind.REVOKE else "rejected:"
        return RejectedItem(
            provider_id=f"{chat}{PROVIDER_ID_SEPARATOR}{ident}",
            revision=f"{prefix}{event.seq}",
            reason=QuarantineReason.INVALID_ITEM,
        )

    def _normalized(
        self, batch: SyncBatch, event: BridgeEvent, kind: BridgeEventKind, message_id: str
    ) -> StagedEvent:
        author = _check_id(event.sender_handle, "sender handle")
        # The chat is part of the identity: the same message ID in two chats is two messages. `/`
        # is outside the ID alphabet, so the pair cannot be confused with another pair.
        provider_id = f"{event.chat_id}{PROVIDER_ID_SEPARATOR}{message_id}"
        if kind is BridgeEventKind.REVOKE:
            # A revoke carries no message text and its own time is not the message's, so it
            # has an empty body and an unknown anchor, as a deletion does for Gmail.
            return self._staged_event(
                batch,
                provider_id=provider_id,
                revision=revoke_revision(author),
                kind=EventKind.DELETE,
                chat_id=event.chat_id,
                author=author,
                sent_at=None,
                zone=None,
                body="",
            )
        if not isinstance(event.sent_at, datetime):
            raise _invalid("sent time")
        sent_at = ensure_utc(event.sent_at)
        zone = None if event.sender_zone is None else check_zone(event.sender_zone)
        text = event.text  # the one read of the untrusted text
        flags = (event.from_me, event.forwarded)
        if not all(type(flag) is bool for flag in flags) or not isinstance(text, str):
            raise _invalid("flags or text")
        quoted = (
            None
            if event.quoted_message_id is None
            else _check_id(event.quoted_message_id, "quoted message id")
        )
        body = message_body(text)
        # The flags are not in the body, so they are part of the revision identity instead.
        digest = payload_hash(
            {
                "body": content_hash(body),
                "from_me": event.from_me,
                "forwarded": event.forwarded,
                "quoted": quoted,
            }
        ).removeprefix("sha256:")
        if kind is BridgeEventKind.EDIT:
            revision = f"{REVISION_EDIT_PREFIX}{_check_id(event.edit_id, 'edit id')}:{digest}"
            event_kind = EventKind.EDIT
        else:
            revision = REVISION_MESSAGE_PREFIX + digest
            event_kind = EventKind.MESSAGE
        return self._staged_event(
            batch,
            provider_id=provider_id,
            revision=revision,
            kind=event_kind,
            chat_id=event.chat_id,
            author=author,
            sent_at=sent_at,
            zone=zone,
            body=body,
            from_me=event.from_me,
            forwarded=event.forwarded,
            quoted=quoted,
        )

    def _staged_event(
        self,
        batch: SyncBatch,
        *,
        provider_id: str,
        revision: str,
        kind: EventKind,
        chat_id: str,
        author: str,
        sent_at: datetime | None,
        zone: str | None,
        body: str,
        from_me: bool = False,
        forwarded: bool = False,
        quoted: str | None = None,
    ) -> StagedEvent:
        # The ID is a function of the event identity, so a replayed message is the same event.
        digest = stable_key(
            "event", batch.owner_id, batch.connection_id, provider_id, revision
        )  # fmt: skip
        if sent_at is None:
            anchor = TemporalAnchor(
                precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
            )
        else:
            anchor = TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=sent_at,
                zone=zone,
            )
        return StagedEvent(
            event=SourceEvent(
                event_id=EventId("evt_" + digest[7:39]),
                owner_id=batch.owner_id,
                connection_id=batch.connection_id,
                connection_generation=batch.connection_generation,
                provider_id=provider_id,
                revision=revision,
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=kind,
                provider_principal=self._principal,
                resource_id=chat_id,
                author_handle=author,
                source_created_at=sent_at,
                anchor=anchor,
                observed_at=self._clock.now(),
                content_hash=content_hash(body),
                from_me=from_me,
                forwarded=forwarded,
                quoted_message_id=quoted,
            ),
            body=body,
        )
