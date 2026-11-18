"""External append-only deletion manifest (AD-16, AD-27 item 8, plan 24.7).

A backup restores whatever the database held when it was taken, including text the owner has
since forgotten or erased. The database cannot defend against that, so the record of what was
deleted lives outside it: one JSON line per erased event or forgotten connection, holding a keyed
hash (HMAC-SHA256) of the identity and never the identity itself. The key is random, per install
and kept in the keyring, so the file alone cannot be used to test guesses against it.

* **Order.** The database erase commits first, then the entry is appended and fsynced. A crash in
  between loses only the entry, and `reconcile_manifest` rebuilds it from the tombstones on the
  next open (idempotent: an identity is recorded once).
* **Reapply.** `reapply_deletions` erases whatever the manifest lists that a database still has,
  through the ordinary erase and forget paths, so every erasure trigger fires. `open_store` runs
  it on open, restore runs it on the restored copy, and `EventRepository` consults the manifest
  before it stores an event (a redelivered forgotten message, or a re-consent, cannot bring the
  text back).
* **Key loss.** A new key cannot match old entries: they are counted as `unusable_entries` and
  the protection they gave is gone. The manifest records each key's check value, so this is
  detected and reported (`backup verify` warns) instead of silently weakening.
* **Fail closed.** A manifest that cannot be parsed or verified raises; nothing is treated as
  "empty". The one tolerated defect is a torn final line (a crash mid-append, no trailing
  newline): its entry was never durable, so it is ignored and the next append truncates it.
* **Principal keys (D2.9).** An erased event and a forgotten connection are also recorded under
  the account (owner, provider, provider principal), not only under the connection ID. A
  forgotten account that consents again gets a new connection ID, which the connection-keyed
  lines do not match, so its erased messages could come back. Forgetting a connection therefore
  records a principal key for every event it held (the assistant's own history), plus a marker
  for the account. The account is not banned: a message the assistant never held is accepted.
  Provider and principal come from the connection row, through a directory that the connection
  repository attaches; a manifest used without one writes the connection-keyed lines only.
* **Objects (D2.9).** A provider can re-add an erased message as a new revision (Gmail
  `readded:<historyId>`), which no per-revision line matches. An erase therefore also writes an
  object-level line (owner, connection, provider ID) and its account-keyed twin, and
  `is_object_forgotten` answers for any revision, and reapply erases every stored revision of a
  listed object. `erase_event_body` erases the sibling revisions at once (same flow), so nothing
  waits for the next open. The event intake path asks both questions (D3.14b):
  `EventRepository.is_listed_forgotten` consults `is_object_forgotten` beside the revision-level
  `is_forgotten`, so a re-added revision of an erased object is refused at intake with
  `permission_denied`, even on a database that never held the erased row. An empty delete of the
  object is not refused.
* **Owner memory (D4.19e).** A note the owner forgot and a chat skill the owner removed are listed
  by keyed digest of (owner, note or skill ID), so a restored backup that still holds them loses
  them again (`reapply_deletions` goes through `OwnerNotes.forget` and `remove_chat_skill`). A
  forgotten note also lists a digest of (owner, source event, normalised text) per source event,
  which the owner-facts pass asks before it saves a statement (OD-10): the same message read again
  after a restore cannot bring the statement back, a new message that repeats it can. The file
  never holds a note's text. A v1.1.0 reader refuses these kinds, so the reader shipped first.
  `reconcile_manifest` rebuilds the ID lines from the `forget` and `remove` history rows (the text
  lines cannot be rebuilt: the text is scrubbed, so a crash between the commit and the append can
  lose only those). The notes service registers its erase (`register_note_eraser`) because the
  evaluation package reaches this module and must not import the chat modules; a listed note with
  no eraser registered is an error, not a skipped line.
  A busy file (`source_unavailable`, the one "try later" category) does not lose a forgotten
  note's lines: they need the text, which is scrubbed in the same transaction, so they are parked
  in `<manifest>.pending-<id>.json` (keyed digests only, MACed, written by temporary file and
  replace). The next append and `reconcile_manifest` drain them with dedupe and remove the files;
  the process that parked them answers from them at once. Any other failure, such as a manifest
  that does not verify, is raised to the caller after the commit.
* **One writer at a time.** An append holds an OS file lock (`<file>.lock`, `msvcrt` or `fcntl`)
  for its read-tail, append and fsync, so two processes cannot both claim one sequence number. A
  lock still held after `lock_timeout_s` ends in `source_unavailable`.
* **Chain and head.** Each new line carries `chain`, an HMAC of the previous chain value and the
  line's own fields. `deletion-manifest.head` records (highest sequence, chain) under the same
  key. On open, an edited, reordered or deleted line breaks the chain, and a cut-off tail leaves
  the head ahead of the file: both fail closed. The head is written after the lines are durable,
  so a crash leaves it at most one batch behind, which is accepted while the line at its sequence
  still matches. Lines written before this existed carry no chain: they are a legacy prefix,
  accepted as they are. The chain starts after them and covers the prefix's bytes from then on.
  An authentic head can only exist while our key epoch is the current one, so a line forged as a
  foreign `key` line (which would make everything after it unverified) is refused, and a missing
  head is refused as soon as any chained line exists. A head made under another key is ignored,
  which is how a lost key stays a reported loss instead of a bricked file.
* **Keyring high-water mark.** After each append batch the keyring also gets (sequence, chain) of
  the last chained line (`deletion_manifest_mark`). The file and its head sit in the same folder,
  so an attacker with that access can delete the head and cut the file back together; the mark is
  out of their reach. On open a file shorter than the mark, one that disagrees with it at the
  mark's sequence, or a missing or unverifiable head while a mark exists, is refused. Lines, then
  head, then mark are written in that order and read in the reverse order, so a crash or a
  concurrent writer can leave the mark behind the head and the head behind the file, never ahead.
  Limits: the mark does not exist before the first chained append, an edit to a legacy line made
  before then is not detectable, and putting back an older valid manifest, head and keyring entry
  together is a rollback no key can see (the backup sidecar records the sequence to compare).
* **Torn tail.** The torn bytes are read again and compared before they are cut off, and the file
  is re-read under the lock whenever a torn tail was seen, so a stale view never truncates a line
  another process has since completed.
* **Applied watermark.** `synchronise_on_open` records (manifest sequence and chain, the highest
  event sequence, the counts of erased events and forgotten connections, the instance ID) in a
  small MACed file beside the database. When nothing changed it does no digest work at all, when
  only new events arrived it checks just those, and any other change (a manifest line, an erasure)
  makes it do the full pass, because a keyed digest cannot be turned back into the event it names.
  A missing, invalid, foreign-key or other-database watermark means a full pass.

The set of digests is cached and refreshed when the file's size changes, which covers an append
by this process and by another one.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from pa.core.canonical import canonical_json
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.ops.file_lock import try_lock as _try_lock
from pa.ops.file_lock import unlock as _unlock
from pa.ops.secrets import SecretStore

if TYPE_CHECKING:
    from pa.db.store import Store

MANIFEST_FILE_NAME = "deletion-manifest.jsonl"
HEAD_FILE_NAME = "deletion-manifest.head"
LOCK_SUFFIX = ".lock"
DEFAULT_LOCK_TIMEOUT_S = 10.0
KEY_SECRET_NAME = "deletion_manifest_key"  # noqa: S105  # pragma: allowlist secret - the keyring entry name, not a secret
MARK_SECRET_NAME = "deletion_manifest_mark"  # noqa: S105  # pragma: allowlist secret - the keyring entry name, not a secret
REAPPLY_TURN_ID = "manifest-reapply"
PENDING_INFIX = ".pending-"
APPLIED_SUFFIX = ".manifest-applied"
APPLIED_PURPOSE = "applied-watermark"
_LOG = logging.getLogger(__name__)
_KEY_CHECK_INPUT = b"pa-deletion-manifest-key-check-v1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FIELDS = frozenset({"seq", "kind", "hmac", "at"})
_CHAINED_FIELDS = _FIELDS | {"chain"}
_HEAD_FIELDS = frozenset({"seq", "chain", "key_check", "mac"})
_HEAD_EPOCH_FIELDS = _HEAD_FIELDS | {"epoch_after"}
_LOCK_POLL_S = 0.02
_SHARING_ATTEMPTS = 50

# (provider, provider principal) of a connection, or None when the connection is unknown.
type ConnectionDirectory = Callable[[str, str], tuple[str, str] | None]


class EntryKind(StrEnum):
    EVENT_ERASED = "event_erased"
    CONNECTION_FORGOTTEN = "connection_forgotten"
    # Starts a key epoch: entries that follow were made under the key with this check value.
    KEY = "key"
    # Principal-keyed (D2.9): they survive a re-consent of the account under a new connection ID.
    PRINCIPAL_EVENT_ERASED = "principal_event_erased"
    PRINCIPAL_FORGOTTEN = "principal_forgotten"
    # Object-level (D2.9): every revision of an erased provider object, for a provider that can
    # re-add a message as a new revision (Gmail `readded:<historyId>`).
    OBJECT_ERASED = "object_erased"
    PRINCIPAL_OBJECT_ERASED = "principal_object_erased"
    # Owner memory (D4.19e): a note the owner forgot, a chat skill the owner removed, and the
    # (source event, normalised text) of a forgotten note, so a restored backup that predates the
    # owner-facts mark cannot save the same statement again from the same message. Identity only,
    # keyed: never the text.
    NOTE_FORGOTTEN = "note_forgotten"
    CHAT_SKILL_REMOVED = "chat_skill_removed"
    NOTE_TEXT_FORGOTTEN = "note_text_forgotten"


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    seq: int
    kind: EntryKind
    digest: str
    at: str
    chain: str | None = None


@dataclass(frozen=True, slots=True)
class _Head:
    seq: int
    chain: str
    key_check: str
    mac: str
    # Set only on the head written just before this key's first epoch line is appended to a
    # file that already holds another key's lines: "my epoch starts after line N".
    epoch_after: int | None = None


@dataclass(slots=True)
class _Scan:
    """What one pass over the file found; nothing here is trusted until `_verify_head` passes."""

    entries: list[ManifestEntry]
    torn_at: int | None
    size: int
    legacy_count: int
    start_chain: str
    tip_chain: str
    ours_chained: bool
    chained_any: bool
    torn_bytes: bytes
    chained_connections: set[str]
    usable: dict[EntryKind, set[str]]
    unusable: int
    epoch_matches: bool


@dataclass(frozen=True, slots=True)
class _Mark:
    """The keyring's copy of (sequence, chain) of the last chained line this key wrote."""

    seq: int
    chain: str
    key_check: str


def _unreadable(why: str) -> PaError:
    return PaError(
        ErrorCategory.VERIFIER_FAILED,
        f"the deletion manifest cannot be trusted ({why}); nothing was changed",
    )


def _unavailable(what: str) -> PaError:
    return PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"the deletion manifest {what}")


def _parse_line(raw: bytes, line_number: int, expected_seq: int) -> ManifestEntry:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _unreadable(f"line {line_number} is not JSON") from None
    if not isinstance(obj, dict) or set(obj) not in (_FIELDS, _CHAINED_FIELDS):
        raise _unreadable(f"line {line_number} has the wrong fields")
    seq, kind, digest, at = obj["seq"], obj["kind"], obj["hmac"], obj["at"]
    if type(seq) is not int or seq != expected_seq:
        raise _unreadable(f"line {line_number} breaks the sequence")
    try:
        entry_kind = EntryKind(kind)
    except ValueError:
        raise _unreadable(f"line {line_number} has an unknown kind") from None
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or not isinstance(at, str):
        raise _unreadable(f"line {line_number} is malformed")
    chain = obj.get("chain")
    if "chain" in obj and (not isinstance(chain, str) or not _DIGEST.fullmatch(chain)):
        raise _unreadable(f"line {line_number} has a malformed chain value")
    return ManifestEntry(seq, entry_kind, digest, at, chain)


# --- the OS lock -----------------------------------------------------------------------------


def lock_path_for(path: Path) -> Path:
    return path.with_name(path.name + LOCK_SUFFIX)


def head_path_for(path: Path) -> Path:
    """`deletion-manifest.head` beside `deletion-manifest.jsonl`; a manifest under another name
    gets its own head, so two files in one folder never share one."""
    return path.with_suffix(".head")


@contextmanager
def manifest_file_lock(path: Path, *, timeout_s: float = DEFAULT_LOCK_TIMEOUT_S) -> Iterator[None]:
    """Exclusive OS lock on `<manifest>.lock`, polled until `timeout_s`, then `source_unavailable`.

    The lock file stays in place (unlinking it could let two processes lock different files). A
    process that dies releases the lock, because the operating system drops it with the handle."""
    lock_file = lock_path_for(path)
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        stream = lock_file.open("a+b")
    except OSError:
        raise _unavailable("lock cannot be opened") from None
    with stream:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                _try_lock(stream)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise _unavailable("is locked by another process; try again") from None
                time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            _unlock(stream)


def _retry_sharing[T](operation: Callable[[], T]) -> T:
    """Windows refuses to open or replace a file another process holds open for a moment. The
    holders here keep it for microseconds, so a bounded retry rides it out."""
    for attempt in range(_SHARING_ATTEMPTS):
        try:
            return operation()
        except PermissionError:
            if attempt == _SHARING_ATTEMPTS - 1:
                raise
            time.sleep(_LOCK_POLL_S)
    raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises


def _normal_principal(principal: str) -> str:
    """Accounts compare case-insensitively and without padding (a mailbox is the same mailbox)."""
    return principal.strip().casefold()


class DeletionManifest:
    """The file plus the key. Constructing it reads the whole file (and raises if it cannot be
    trusted); every query after that is a set lookup."""

    def __init__(
        self,
        path: Path,
        key: bytes,
        *,
        read_only: bool = False,
        lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S,
        mark_store: SecretStore | None = None,
    ) -> None:
        """`mark_store` is where the keyring high-water mark lives (see the module docstring);
        without one the manifest still chains and heads its lines but has no mark."""
        if len(key) < 16:
            raise PaError(ErrorCategory.INVALID_INPUT, "the deletion manifest key is too short")
        self.path = path
        self._mark_store = mark_store
        self._batching = False
        self.head_path = head_path_for(path)
        self.read_only = read_only
        self._key = key
        self._lock_timeout_s = lock_timeout_s
        self._lock = threading.RLock()
        self._key_check = hmac.new(key, _KEY_CHECK_INPUT, hashlib.sha256).hexdigest()
        self._directory: ConnectionDirectory | None = None
        self._size = -1
        self._torn_at: int | None = None
        self._usable: dict[EntryKind, set[str]] = {}
        self._highest = 0
        self._unusable = 0
        self._epoch_matches = False
        self._tip_chain = ""
        self._ours_chained = False
        self._holding_lock = False
        self._deferred: set[tuple[EntryKind, str]] = set()
        self._chained_any = False
        self._torn_bytes = b""
        self._chained_connections: set[str] = set()
        with self._lock:
            self._reload()

    # Reading -----------------------------------------------------------------------------

    @property
    def tip(self) -> tuple[int, str]:
        """(highest sequence, chain value of the last line): identifies this manifest's state."""
        with self._lock:
            self._refresh()
            return self._highest, self._tip_chain

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Answer many lookups from the state read now, without a stat per lookup. Appends made
        inside it (by this object) are still visible; another process's are not until it ends."""
        with self._lock:
            self._refresh()
            outer, self._batching = self._batching, True
            try:
                yield
            finally:
                self._batching = outer

    @property
    def key_check(self) -> str:
        """Identifies this key without revealing it (the value a key epoch line records)."""
        return self._key_check

    @property
    def highest_sequence(self) -> int:
        with self._lock:
            self._refresh()
            return self._highest

    @property
    def unusable_entries(self) -> int:
        """Entries made under a different key: they no longer protect anything."""
        with self._lock:
            self._refresh()
            return self._unusable

    def entries(self) -> tuple[ManifestEntry, ...]:
        with self._lock:
            return tuple(self._load().entries)

    def attach_directory(self, directory: ConnectionDirectory) -> None:
        """Let the manifest resolve a connection ID to (provider, principal). The connection
        repository calls this; the last store attached is the one consulted."""
        self._directory = directory

    def mac(self, purpose: str, data: bytes) -> str:
        """A keyed MAC for another file (the backup sidecar), domain-separated by `purpose` so
        it can never equal a manifest line's or the head's MAC."""
        message = canonical_json(["pa-deletion-manifest-mac", purpose]) + b"\0" + data
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def event_digest(
        self, owner_id: str, connection_id: str, provider_id: str, revision: str
    ) -> str:
        return self._mac(EntryKind.EVENT_ERASED, owner_id, connection_id, provider_id, revision)

    def connection_digest(self, owner_id: str, connection_id: str) -> str:
        return self._mac(EntryKind.CONNECTION_FORGOTTEN, owner_id, connection_id)

    def principal_event_digest(
        self, owner_id: str, provider: str, principal: str, provider_id: str, revision: str
    ) -> str:
        return self._mac(
            EntryKind.PRINCIPAL_EVENT_ERASED,
            owner_id,
            provider,
            _normal_principal(principal),
            provider_id,
            revision,
        )

    def principal_digest(self, owner_id: str, provider: str, principal: str) -> str:
        return self._mac(
            EntryKind.PRINCIPAL_FORGOTTEN, owner_id, provider, _normal_principal(principal)
        )

    def object_digest(self, owner_id: str, connection_id: str, provider_id: str) -> str:
        return self._mac(EntryKind.OBJECT_ERASED, owner_id, connection_id, provider_id)

    def principal_object_digest(
        self, owner_id: str, provider: str, principal: str, provider_id: str
    ) -> str:
        return self._mac(
            EntryKind.PRINCIPAL_OBJECT_ERASED,
            owner_id,
            provider,
            _normal_principal(principal),
            provider_id,
        )

    def note_digest(self, owner_id: str, note_id: str) -> str:
        return self._mac(EntryKind.NOTE_FORGOTTEN, owner_id, note_id)

    def chat_skill_digest(self, owner_id: str, skill_id: str) -> str:
        return self._mac(EntryKind.CHAT_SKILL_REMOVED, owner_id, skill_id)

    def note_text_digest(self, owner_id: str, event_id: str, normalised_text: str) -> str:
        return self._mac(EntryKind.NOTE_TEXT_FORGOTTEN, owner_id, event_id, normalised_text)

    def is_note_forgotten(self, owner_id: str, note_id: str) -> bool:
        return self._has(EntryKind.NOTE_FORGOTTEN, self.note_digest(owner_id, note_id))

    def is_chat_skill_removed(self, owner_id: str, skill_id: str) -> bool:
        return self._has(EntryKind.CHAT_SKILL_REMOVED, self.chat_skill_digest(owner_id, skill_id))

    def is_note_text_forgotten(self, owner_id: str, event_id: str, normalised_text: str) -> bool:
        """Was a note with this text, written from this source event, forgotten? Per event and
        text (OD-10): a new message that states the fact again is a new statement."""
        return self._has(
            EntryKind.NOTE_TEXT_FORGOTTEN,
            self.note_text_digest(owner_id, event_id, normalised_text),
        )

    def has_event(self, owner_id: str, connection_id: str, provider_id: str, revision: str) -> bool:
        """Listed under the connection ID (the original key)."""
        return self._has(
            EntryKind.EVENT_ERASED,
            self.event_digest(owner_id, connection_id, provider_id, revision),
        )

    def has_connection(self, owner_id: str, connection_id: str) -> bool:
        return self._has(
            EntryKind.CONNECTION_FORGOTTEN, self.connection_digest(owner_id, connection_id)
        )

    def forgotten_batch_complete(self, owner_id: str, connection_id: str) -> bool:
        """True when this connection was forgotten by code that writes the whole batch (its
        account-keyed lines come first, its own line last, all chained), so reconcile has
        nothing to backfill. A connection forgotten before D2.9 has only the plain line."""
        with self._lock:
            if not self._batching:
                self._refresh()
            if self.connection_digest(owner_id, connection_id) not in self._chained_connections:
                return False
            identity = self._identity(owner_id, connection_id)
            return identity is not None and self._has(
                EntryKind.PRINCIPAL_FORGOTTEN, self.principal_digest(owner_id, *identity)
            )

    def principal_forgotten(self, owner_id: str, provider: str, principal: str) -> bool:
        """Was a connection of this account ever forgotten?"""
        return self._has(
            EntryKind.PRINCIPAL_FORGOTTEN, self.principal_digest(owner_id, provider, principal)
        )

    def has_event_listed(
        self, owner_id: str, connection_id: str, provider_id: str, revision: str
    ) -> bool:
        """Listed under the connection ID or under the connection's account."""
        if self.has_event(owner_id, connection_id, provider_id, revision):
            return True
        identity = self._identity(owner_id, connection_id)
        return identity is not None and self._has(
            EntryKind.PRINCIPAL_EVENT_ERASED,
            self.principal_event_digest(owner_id, *identity, provider_id, revision),
        )

    def is_object_forgotten_by_principal(
        self, owner_id: str, provider: str, principal: str, provider_id: str
    ) -> bool:
        """Was any revision of this provider object erased for this account? Revision-blind:
        a provider that re-adds an erased message as a new revision cannot bring it back."""
        return self._has(
            EntryKind.PRINCIPAL_OBJECT_ERASED,
            self.principal_object_digest(owner_id, provider, principal, provider_id),
        )

    def is_object_forgotten(self, owner_id: str, connection_id: str, provider_id: str) -> bool:
        """Was any revision of this provider object erased, under this connection or (through
        the connection's account) under another one? Written beside the per-revision lines at
        erase time. It does not cover a whole forgotten connection (`has_connection` does), and
        `is_forgotten` stays revision-level: the intake path asks both."""
        if self._has(
            EntryKind.OBJECT_ERASED, self.object_digest(owner_id, connection_id, provider_id)
        ):
            return True
        identity = self._identity(owner_id, connection_id)
        return identity is not None and self.is_object_forgotten_by_principal(
            owner_id, *identity, provider_id
        )

    def is_forgotten(
        self, owner_id: str, connection_id: str, provider_id: str, revision: str
    ) -> bool:
        """The intake question: was this revision erased, or its whole connection forgotten?"""
        return self.has_connection(owner_id, connection_id) or self.has_event_listed(
            owner_id, connection_id, provider_id, revision
        )

    # Appending ---------------------------------------------------------------------------

    def record_event_erased(
        self,
        owner_id: str,
        connection_id: str,
        provider_id: str,
        revision: str,
        now: datetime,
    ) -> bool:
        """Append unless already recorded; True when a line was written."""
        items = [
            (
                EntryKind.EVENT_ERASED,
                self.event_digest(owner_id, connection_id, provider_id, revision),
            ),
            (
                EntryKind.OBJECT_ERASED,
                self.object_digest(owner_id, connection_id, provider_id),
            ),
        ]
        identity = self._identity(owner_id, connection_id)
        if identity is not None:
            items.append(
                (
                    EntryKind.PRINCIPAL_EVENT_ERASED,
                    self.principal_event_digest(owner_id, *identity, provider_id, revision),
                )
            )
            items.append(
                (
                    EntryKind.PRINCIPAL_OBJECT_ERASED,
                    self.principal_object_digest(owner_id, *identity, provider_id),
                )
            )
        return self._append(items, now) > 0

    def record_connection_forgotten(
        self,
        owner_id: str,
        connection_id: str,
        now: datetime,
        *,
        events: Sequence[tuple[str, str]] = (),
    ) -> bool:
        """Record a forgotten connection. `events` are the (provider ID, revision) pairs it held:
        each also gets a principal key, so the same account consenting again as a new connection
        cannot bring them back. One batch, one fsync, the connection's own line last."""
        items: list[tuple[EntryKind, str]] = []
        identity = self._identity(owner_id, connection_id)
        if identity is not None:
            provider, principal = identity
            items.extend(
                (
                    EntryKind.PRINCIPAL_EVENT_ERASED,
                    self.principal_event_digest(owner_id, provider, principal, pid, revision),
                )
                for pid, revision in events
            )
            items.extend(
                (
                    EntryKind.PRINCIPAL_OBJECT_ERASED,
                    self.principal_object_digest(owner_id, provider, principal, pid),
                )
                for pid in dict.fromkeys(pid for pid, _ in events)
            )
            items.append(
                (
                    EntryKind.PRINCIPAL_FORGOTTEN,
                    self.principal_digest(owner_id, provider, principal),
                )
            )
        items.append(
            (EntryKind.CONNECTION_FORGOTTEN, self.connection_digest(owner_id, connection_id))
        )
        return self._append(items, now) > 0

    def record_note_forgotten(
        self,
        owner_id: str,
        note_id: str,
        event_ids: Sequence[str],
        normalised_text: str,
        now: datetime,
    ) -> bool:
        """Record a forgotten note: its ID line, and one (source event, normalised text) line per
        source event (OD-10). One batch, one fsync; a note forgotten twice adds nothing."""
        items = [(EntryKind.NOTE_FORGOTTEN, self.note_digest(owner_id, note_id))]
        items.extend(
            (
                EntryKind.NOTE_TEXT_FORGOTTEN,
                self.note_text_digest(owner_id, event_id, normalised_text),
            )
            for event_id in dict.fromkeys(event_ids)
        )
        return self._append_or_defer(items, now)

    def record_chat_skill_removed(self, owner_id: str, skill_id: str, now: datetime) -> bool:
        items = [(EntryKind.CHAT_SKILL_REMOVED, self.chat_skill_digest(owner_id, skill_id))]
        return self._append_or_defer(items, now)

    # Internals ---------------------------------------------------------------------------

    def _identity(self, owner_id: str, connection_id: str) -> tuple[str, str] | None:
        directory = self._directory
        if directory is None:
            return None
        identity = directory(owner_id, connection_id)
        if identity is None:
            # No identifier in the message: which connection is the attached store's to say.
            _LOG.warning(
                "the deletion manifest could not resolve a connection to its account; "
                "account-keyed lines were skipped for it"
            )
        return identity

    def _mac(self, kind: EntryKind, *parts: str) -> str:
        # A JSON array is unambiguous: no choice of separator can make two identities collide.
        message = canonical_json([kind.value, *parts])
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def _chain_start(self, legacy_count: int, legacy_sha256: str) -> str:
        """Where the chain begins: it covers the legacy prefix, so editing it later is detected."""
        message = canonical_json(["chain-start", legacy_count, legacy_sha256])
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def _chain_value(self, previous: str, seq: int, kind: EntryKind, digest: str, at: str) -> str:
        message = canonical_json(["chain", previous, seq, kind.value, digest, at])
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def _head_mac(
        self, seq: int, chain: str, key_check: str, epoch_after: int | None = None
    ) -> str:
        parts: list[object] = ["head", seq, chain, key_check]
        if epoch_after is not None:
            parts.append(["epoch-after", epoch_after])
        message = canonical_json(parts)
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def _has(self, kind: EntryKind, digest: str) -> bool:
        with self._lock:
            if not self._batching:
                self._refresh()
            return digest in self._usable.get(kind, ()) or (kind, digest) in self._deferred

    def _stat_size(self) -> int:
        try:
            return self.path.stat().st_size
        except FileNotFoundError:
            return 0
        except OSError:
            raise _unavailable("cannot be read") from None

    def _refresh(self) -> None:
        if self._stat_size() != self._size:
            self._reload()

    def _read_bytes(self) -> bytes:
        try:
            return _retry_sharing(self.path.read_bytes)
        except FileNotFoundError:
            return b""
        except OSError:
            raise _unavailable("cannot be read") from None

    def _read_head(self) -> _Head | None:
        """The head file, or None when there is none. Read before the lines: lines are made
        durable before the head moves, so the lines read afterwards are never behind it."""
        try:
            raw = _retry_sharing(self.head_path.read_bytes)
        except FileNotFoundError:
            return None
        except OSError:
            raise _unavailable("head file cannot be read") from None
        broken = _Head(-1, "", "", "")  # present but unusable: never authentic
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return broken
        if not isinstance(obj, dict) or set(obj) not in (_HEAD_FIELDS, _HEAD_EPOCH_FIELDS):
            return broken
        seq, chain, key_check, mac = obj["seq"], obj["chain"], obj["key_check"], obj["mac"]
        epoch_after = obj.get("epoch_after")
        if "epoch_after" in obj and (type(epoch_after) is not int or epoch_after < 1):
            return broken
        if (
            type(seq) is not int
            or seq < 0
            or not all(isinstance(v, str) and _DIGEST.fullmatch(v) for v in (chain, key_check, mac))
        ):
            return broken
        return _Head(seq, chain, key_check, mac, epoch_after)

    def _authentic(self, head: _Head | None) -> _Head | None:
        """The head when it was MACed with this key, otherwise None."""
        if (
            head is not None
            and head.key_check == self._key_check
            and hmac.compare_digest(
                head.mac,
                self._head_mac(head.seq, head.chain, head.key_check, head.epoch_after),
            )
        ):
            return head
        return None

    def _scan(self, data: bytes) -> _Scan:
        size = len(data)
        torn_at: int | None = None
        torn_bytes = b""
        if data and not data.endswith(b"\n"):
            torn_at = data.rfind(b"\n") + 1
            torn_bytes = data[torn_at:]
            data = data[:torn_at]
        legacy_sha = hashlib.sha256()
        legacy_count = 0
        previous = ""
        chained = False
        ours_chained = False
        epoch_check: str | None = None
        usable: dict[EntryKind, set[str]] = {}
        unusable = 0
        entries: list[ManifestEntry] = []
        chained_connections: set[str] = set()
        for number, raw in enumerate(data.split(b"\n")[:-1], start=1):
            entry = _parse_line(raw, number, number)
            entries.append(entry)
            if entry.chain is None:
                if chained:
                    raise _unreadable(f"line {number} has no chain value after chained lines")
                legacy_sha.update(raw + b"\n")
                legacy_count += 1
            else:
                if not chained:
                    chained = True
                    previous = self._chain_start(legacy_count, legacy_sha.hexdigest())
                # A line is verifiable only when its author's key is ours. Lines made under a
                # replaced key are opaque to us (they are already counted as lost protection).
                ours = (
                    entry.digest == self._key_check
                    if entry.kind is EntryKind.KEY
                    else epoch_check == self._key_check
                )
                if ours:
                    expected = self._chain_value(
                        previous, entry.seq, entry.kind, entry.digest, entry.at
                    )
                    if not hmac.compare_digest(entry.chain, expected):
                        raise _unreadable(f"line {number} breaks the chain")
                    ours_chained = True
                previous = entry.chain
            if entry.kind is EntryKind.KEY:
                epoch_check = entry.digest
            elif epoch_check == self._key_check:
                usable.setdefault(entry.kind, set()).add(entry.digest)
                if entry.kind is EntryKind.CONNECTION_FORGOTTEN and entry.chain is not None:
                    chained_connections.add(entry.digest)
            else:
                unusable += 1
        start = self._chain_start(legacy_count, legacy_sha.hexdigest())
        return _Scan(
            entries=entries,
            torn_at=torn_at,
            size=size,
            legacy_count=legacy_count,
            start_chain=start,
            tip_chain=previous if chained else start,
            ours_chained=ours_chained,
            chained_any=chained,
            torn_bytes=torn_bytes,
            chained_connections=chained_connections,
            usable=usable,
            unusable=unusable,
            epoch_matches=epoch_check == self._key_check,
        )

    def _read_mark(self) -> _Mark | None:
        """The keyring's high-water mark when it was made under this key, else None."""
        if self._mark_store is None:
            return None
        raw = self._mark_store.get(MARK_SECRET_NAME)
        if raw is None:
            return None
        try:
            obj = json.loads(raw)
            seq, chain, key_check = obj["seq"], obj["chain"], obj["key_check"]
            if (
                set(obj) != {"seq", "chain", "key_check"}
                or type(seq) is not int
                or seq < 1
                or not all(isinstance(v, str) and _DIGEST.fullmatch(v) for v in (chain, key_check))
            ):
                raise ValueError("shape")
        except (ValueError, KeyError, TypeError):
            raise _unreadable("the keyring's high-water mark is malformed") from None
        return _Mark(seq, chain, key_check) if key_check == self._key_check else None

    def _verify_head(self, raw_head: _Head | None, scan: _Scan, mark: _Mark | None) -> None:
        highest = len(scan.entries)
        head = self._authentic(raw_head)
        if mark is not None:
            if head is None:
                raise _unreadable(
                    "the head file is missing or does not verify although the keyring records "
                    "a high-water mark"
                )
            if highest < mark.seq:
                raise _unreadable("the manifest is shorter than the keyring's high-water mark")
            at_mark = scan.entries[mark.seq - 1].chain
            if at_mark is None or not hmac.compare_digest(mark.chain, at_mark):
                raise _unreadable("the manifest disagrees with the keyring's high-water mark")
        if head is not None:
            if head.seq > highest:
                raise _unreadable("the head file is ahead of the manifest, so lines were removed")
            if head.seq < scan.legacy_count:
                raise _unreadable("the head file points inside the unchained prefix")
            expected = (
                scan.start_chain
                if head.seq == scan.legacy_count
                else scan.entries[head.seq - 1].chain
            )
            if expected is None or not hmac.compare_digest(head.chain, expected):
                raise _unreadable("the head file does not match the manifest")
            self._check_epoch(head, scan, highest)
        elif scan.chained_any:
            if raw_head is None:
                raise _unreadable("the head file is missing although chained lines exist")
            if raw_head.seq < 0 or raw_head.key_check == self._key_check or scan.ours_chained:
                raise _unreadable("the head file is unreadable or does not verify")
            # A head made under another key is ignored: that is how a lost key stays a reported
            # loss (`unusable_entries`) instead of a bricked file.

    @staticmethod
    def _check_epoch(head: _Head, scan: _Scan, highest: int) -> None:
        """Only this key writes an authentic head, and only while its epoch is the current one: a
        foreign `key` line forged into the file would make every line after it unverified, so it
        cannot be let through. The one exception is made by the head itself: when a replaced key
        starts its epoch on a file that holds another key's lines, the head is written first with
        `epoch_after` = the last foreign line. A crash then leaves either the file still ending
        at that line, or our own (verified) key line directly after it."""
        if head.epoch_after is None:
            if head.seq > scan.legacy_count and not scan.epoch_matches:
                raise _unreadable("the key epoch at the end of the file is not this install's")
            return
        after = head.epoch_after
        if not scan.epoch_matches:
            if head.seq == after == highest:
                return  # crashed before the epoch line was written: still the foreign tail
            raise _unreadable("the key epoch at the end of the file is not this install's")
        if head.seq != after or after >= highest or scan.entries[after].kind is not EntryKind.KEY:
            raise _unreadable("the epoch head does not lead into this install's key line")

    def _load(self) -> _Scan:
        """Read and verify everything: mark first, then head, then lines (the reverse of the
        write order, so a concurrent writer can only leave them ahead of what was read)."""
        mark = self._read_mark()
        head = self._read_head()
        scan = self._scan(self._read_bytes())
        self._verify_head(head, scan, mark)
        self._backfill_mark(self._authentic(head), scan, mark)
        return scan

    def _backfill_mark(self, head: _Head | None, scan: _Scan, mark: _Mark | None) -> None:
        """An install made before the mark existed, or one whose mark write failed and was only
        logged, gets its mark from the head it has just verified, so the truncation check that
        needs one is not off until the next append."""
        if (
            self.read_only
            or self._mark_store is None
            or mark is not None
            or head is None
            or head.epoch_after is not None
            or head.seq <= scan.legacy_count
            or not scan.epoch_matches
        ):
            return
        if self._holding_lock:
            return  # inside an append, which writes the mark itself
        # Under the file lock, so a writer in another process cannot be overtaken: the mark and
        # the head are read again there, and the mark is written only when it is still missing or
        # older than a verified head. It is never lowered.
        try:
            with manifest_file_lock(self.path, timeout_s=self._lock_timeout_s):
                head = self._authentic(self._read_head())
                current = self._read_mark()
                if (
                    head is None
                    or head.epoch_after is not None
                    or head.seq <= scan.legacy_count
                    or (current is not None and current.seq >= head.seq)
                ):
                    return
                self._write_mark(head.seq, head.chain)
        except PaError:
            # Best effort: the next open tries again. (A busy lock, or an unreadable keyring.)
            _LOG.warning("the deletion manifest high-water mark could not be backfilled")

    def _reload(self) -> None:
        scan = self._load()
        self._chained_any = scan.chained_any
        self._torn_bytes = scan.torn_bytes
        self._chained_connections = scan.chained_connections
        self._usable = scan.usable
        self._unusable = scan.unusable
        self._highest = len(scan.entries)
        self._epoch_matches = scan.epoch_matches
        self._torn_at = scan.torn_at
        self._size = scan.size
        self._tip_chain = scan.tip_chain
        self._ours_chained = scan.ours_chained

    def _append_or_defer(self, items: list[tuple[EntryKind, str]], now: datetime) -> bool:
        """`_append`, except that a busy or unreadable file (`source_unavailable`, the one category
        that means "try later") parks the lines in a pending file instead of losing them: the
        text they were made from is already scrubbed, so they cannot be made again. Every other
        failure (a manifest that does not verify, a bad call) propagates, fail closed."""
        try:
            return self._append(items, now) > 0
        except PaError as exc:
            if exc.category is not ErrorCategory.SOURCE_UNAVAILABLE:
                raise
            self._defer(items)
            return True

    def drain_pending(self, now: datetime) -> int:
        """Move parked lines into the manifest (deduplicated) and remove the pending files.
        Returns the number of lines written."""
        if self.read_only or not self._pending_paths():
            return 0
        with self._lock:
            self._refresh()
            with manifest_file_lock(self.path, timeout_s=self._lock_timeout_s):
                self._holding_lock = True
                try:
                    return self._append_locked([], now)
                finally:
                    self._holding_lock = False

    def _pending_paths(self) -> list[Path]:
        try:
            return sorted(self.path.parent.glob(self.path.name + PENDING_INFIX + "*.json"))
        except OSError:
            raise _unavailable("pending records cannot be listed") from None

    def _pending_mac(self, items: list[list[str]]) -> str:
        return self.mac("pending", canonical_json(items))

    def _defer(self, items: list[tuple[EntryKind, str]]) -> None:
        """One small file per parked batch, written atomically (temporary file, then replace), so
        two processes never share one. It holds keyed digests only, never a text or an ID."""
        rows = [[kind.value, digest] for kind, digest in items]
        body = json.dumps(
            {"items": rows, "key_check": self._key_check, "mac": self._pending_mac(rows)},
            sort_keys=True,
        )
        target = self.path.with_name(
            self.path.name + PENDING_INFIX + secrets.token_hex(8) + ".json"
        )
        temporary = target.with_name(target.name + ".partial")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("wb") as handle:
                handle.write(body.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            _retry_sharing(lambda: temporary.replace(target))
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise _unavailable("is busy and its pending record cannot be written") from None
        self._deferred.update(items)

    def _read_pending(self) -> tuple[list[Path], list[tuple[EntryKind, str]]]:
        """The usable parked lines. A file that does not verify raises (nothing is skipped); one
        made under another key is left alone, as that key's manifest lines are."""
        paths: list[Path] = []
        entries: list[tuple[EntryKind, str]] = []
        for path in self._pending_paths():
            try:
                obj = json.loads(_retry_sharing(path.read_bytes).decode("utf-8"))
                rows = obj["items"]
                if (
                    set(obj) != {"items", "key_check", "mac"}
                    or not isinstance(rows, list)
                    or not all(
                        isinstance(r, list)
                        and len(r) == 2
                        and all(isinstance(v, str) for v in r)
                        and _DIGEST.fullmatch(r[1])
                        for r in rows
                    )
                    or not isinstance(obj["key_check"], str)
                ):
                    raise ValueError("shape")
                kinds = [(EntryKind(r[0]), r[1]) for r in rows]
            except (OSError, ValueError, KeyError, TypeError):
                raise _unreadable("a pending record is unreadable") from None
            if obj["key_check"] != self._key_check:
                continue
            if not hmac.compare_digest(str(obj["mac"]), self._pending_mac(rows)):
                raise _unreadable("a pending record does not verify")
            paths.append(path)
            entries.extend(kinds)
        return paths, entries

    def _append(self, items: list[tuple[EntryKind, str]], now: datetime) -> int:
        """Append the lines for `items` not yet recorded, as one locked batch; returns how many
        (not counting a key epoch line)."""
        if self.read_only:
            raise PaError(ErrorCategory.INVALID_INPUT, "the deletion manifest was opened read-only")
        with self._lock:
            self._refresh()
            if all(digest in self._usable.get(kind, ()) for kind, digest in items):
                return 0
            with manifest_file_lock(self.path, timeout_s=self._lock_timeout_s):
                self._holding_lock = True
                try:
                    return self._append_locked(items, now)
                finally:
                    self._holding_lock = False

    def _append_locked(self, items: list[tuple[EntryKind, str]], now: datetime) -> int:
        """The body of `_append`, run with the file lock held."""
        # The tail as it is now: another process may have appended while we waited. A
        # torn tail seen earlier is re-read in full, since the size alone cannot say the
        # bytes are still the ones that were seen.
        if self._torn_at is not None:
            self._reload()
        else:
            self._refresh()
        fresh: list[tuple[EntryKind, str]] = []
        seen: set[tuple[EntryKind, str]] = set()
        # Lines parked while the file was busy go in with this batch (D4.19e).
        parked_paths, parked = self._read_pending()
        for kind, digest in [*items, *parked]:
            if digest not in self._usable.get(kind, ()) and (kind, digest) not in seen:
                seen.add((kind, digest))
                fresh.append((kind, digest))
        if not fresh:
            self._drop_pending(parked_paths)
            return 0
        stamp = to_text(now)
        pending = list(fresh)
        if not self._epoch_matches:
            pending.insert(0, (EntryKind.KEY, self._key_check))
        seq, previous = self._highest, self._tip_chain
        lines: list[bytes] = []
        for kind, digest in pending:
            seq += 1
            previous = self._chain_value(previous, seq, kind, digest, stamp)
            lines.append(_encode(seq, kind, digest, stamp, previous))
        if not self._chained_any:
            # Before the first chained line exists, so a head is never absent once a
            # chained line is: its absence is then tampering, not a crash window.
            self._write_head(self._highest, self._tip_chain)
        elif not self._epoch_matches:
            # The first line of a new key's epoch on a file of another key's lines (a
            # replaced key). Head first, so a crash between the lines and the final
            # head cannot leave an epoch the old head does not lead into.
            self._write_head(self._highest, self._tip_chain, epoch_after=self._highest)
        self._write(b"".join(lines))
        self._write_head(seq, previous)
        for kind, digest in fresh:
            self._usable.setdefault(kind, set()).add(digest)
            if kind is EntryKind.CONNECTION_FORGOTTEN:
                self._chained_connections.add(digest)
        self._epoch_matches = True
        self._ours_chained = True
        self._chained_any = True
        self._highest = seq
        self._tip_chain = previous
        self._size = self._stat_size()
        self._torn_at = None
        self._torn_bytes = b""
        self._write_mark(seq, previous)
        self._drop_pending(parked_paths)
        return len(fresh)

    def _drop_pending(self, paths: list[Path]) -> None:
        """After the lines are durable. A crash before this leaves the files, and the next drain
        finds every line already recorded and only removes them."""
        for path in paths:
            with contextlib.suppress(OSError):
                path.unlink()
        self._deferred.clear()

    def _write_mark(self, seq: int, chain: str) -> None:
        """Last of the three writes. A keyring that cannot be written leaves the mark behind the
        file, which weakens only the truncation check for the lines after it, so it is logged and
        the (durable) append stands instead of failing an erasure that already happened."""
        if self._mark_store is None:
            return
        body = json.dumps(
            {"seq": seq, "chain": chain, "key_check": self._key_check}, sort_keys=True
        )
        try:
            self._mark_store.set(MARK_SECRET_NAME, body)
        except PaError:
            _LOG.warning(
                "the deletion manifest high-water mark could not be written to the keyring"
            )

    def _write(self, payload: bytes) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            created = not self.path.exists()
            if self._torn_at is not None:
                with self.path.open("r+b") as handle:
                    handle.seek(self._torn_at)
                    if handle.read() != self._torn_bytes:
                        # Cutting here would destroy whatever completed that line since.
                        raise _unreadable("the end of the file changed since it was read")
                    handle.truncate(self._torn_at)
            with self.path.open("ab") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if created:
                _fsync_directory(self.path.parent)
        except OSError:
            raise _unavailable("cannot be written") from None

    def _write_head(self, seq: int, chain: str, *, epoch_after: int | None = None) -> None:
        fields: dict[str, object] = {
            "seq": seq,
            "chain": chain,
            "key_check": self._key_check,
            "mac": self._head_mac(seq, chain, self._key_check, epoch_after),
        }
        if epoch_after is not None:
            fields["epoch_after"] = epoch_after
        body = json.dumps(
            fields,
            sort_keys=True,
            separators=(",", ":"),
        )
        temporary = self.head_path.with_name(self.head_path.name + ".partial")
        try:
            self.head_path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("wb") as handle:
                handle.write(body.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            _retry_sharing(lambda: temporary.replace(self.head_path))
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise _unavailable("head file cannot be written") from None


def _encode(seq: int, kind: EntryKind, digest: str, stamp: str, chain: str) -> bytes:
    line = json.dumps(
        {"seq": seq, "kind": kind.value, "hmac": digest, "at": stamp, "chain": chain},
        sort_keys=True,
        separators=(",", ":"),
    )
    return (line + "\n").encode("utf-8")


def _fsync_directory(folder: Path) -> None:
    """Make a new file's directory entry durable. Windows cannot open a directory this way."""
    if os.name == "nt":
        return
    with contextlib.suppress(OSError):
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def open_deletion_manifest(
    path: Path,
    secret_store: SecretStore,
    *,
    read_only: bool = False,
    replace_lost_key: bool = False,
) -> DeletionManifest:
    """The manifest at `path` with this install's key.

    The key lives in the keyring and nowhere else. It is created on first use, which means the
    file has no entries yet. A key that is missing while the file already has entries is an
    error, not a reason to make a new key: a new key would silently strip the protection of
    every earlier entry. The owner either restores the keyring entry or accepts the loss
    deliberately (`pa backup restore --accept-lost-protection` after replacing the key).

    `replace_lost_key` is the owner's explicit acceptance of that loss: a new key is made and
    the old entries become `unusable_entries`.

    `read_only` (used by `backup verify`) never writes the keyring and refuses appends; with no
    key and no entries it uses a throwaway key that is not stored."""
    stored = secret_store.get(KEY_SECRET_NAME)
    if stored is None:
        if _has_entries(path) and not replace_lost_key:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED,
                "the deletion manifest has entries but its key is missing from the keyring; "
                "restore the key (a new one would void every earlier entry)",
            )
        stored = secrets.token_hex(32)
        if not read_only:
            secret_store.set(KEY_SECRET_NAME, stored)
    try:
        key = bytes.fromhex(stored)
    except ValueError:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, "the stored deletion manifest key is malformed"
        ) from None
    return DeletionManifest(path, key, read_only=read_only, mark_store=secret_store)


def _has_entries(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False
    except OSError:
        raise _unavailable("cannot be read") from None


# --- keeping the database and the manifest in step -------------------------------------------


def _attach(store: Store, manifest: DeletionManifest) -> None:
    """Point the manifest's connection directory at this store (idempotent)."""
    manifest.attach_directory(store.connections.identity_of)


def reconcile_manifest(store: Store, manifest: DeletionManifest, now: datetime) -> int:
    """Record every erasure the database knows about and the manifest does not.

    This is the recovery for a crash between the erase commit and the append. An event erased
    because its whole connection was forgotten needs no line of its own: the connection's batch
    covers it (connection line, account marker and one principal key per event, which this
    recomputes, so a connection forgotten before principal keys existed is backfilled once).
    Returns the number of lines written; a second call writes none.
    """
    _attach(store, manifest)
    drained = manifest.drain_pending(now)
    with store.db.reader() as conn:
        forgotten = [
            row
            for row in conn.execute(
                "SELECT owner_id, connection_id FROM connections WHERE state = ?",
                (ConnectionState.FORGOTTEN.value,),
            ).fetchall()
            if not manifest.forgotten_batch_complete(row["owner_id"], row["connection_id"])
        ]
        held = {
            (row["owner_id"], row["connection_id"]): [
                (r["provider_id"], r["revision"])
                for r in conn.execute(
                    "SELECT provider_id, revision FROM source_events"
                    " WHERE owner_id = ? AND connection_id = ? ORDER BY seq",
                    (row["owner_id"], row["connection_id"]),
                )
            ]
            for row in forgotten
        }
        erased = conn.execute(
            "SELECT e.owner_id, e.connection_id, e.provider_id, e.revision FROM source_events e"
            " JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
            " WHERE e.retention = 'erased' AND c.state <> ? ORDER BY e.seq",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchall()
        # Owner memory (D4.19e): the history keeps the ID of what the owner forgot or removed.
        # The (event, text) lines cannot be rebuilt (the text is scrubbed), so a crash between
        # the commit and the append can lose only those.
        notes_forgotten = conn.execute(
            "SELECT DISTINCT owner_id, note_id FROM owner_note_history WHERE op = 'forget'"
        ).fetchall()
        skills_removed = conn.execute(
            "SELECT DISTINCT owner_id, skill_id FROM chat_skill_history WHERE op = 'remove'"
        ).fetchall()
    before = manifest.highest_sequence
    for row in forgotten:
        key = (row["owner_id"], row["connection_id"])
        manifest.record_connection_forgotten(*key, now, events=held[key])
    for row in erased:
        manifest.record_event_erased(
            row["owner_id"], row["connection_id"], row["provider_id"], row["revision"], now
        )
    for row in notes_forgotten:
        if not manifest.is_note_forgotten(row["owner_id"], row["note_id"]):
            manifest.record_note_forgotten(row["owner_id"], row["note_id"], (), "", now)
    for row in skills_removed:
        if not manifest.is_chat_skill_removed(row["owner_id"], row["skill_id"]):
            manifest.record_chat_skill_removed(row["owner_id"], row["skill_id"], now)
    return manifest.highest_sequence - before + drained


@dataclass(frozen=True, slots=True)
class ReapplyResult:
    connections_forgotten: int
    events_erased: int
    notes_forgotten: int = 0
    skills_removed: int = 0


def reapply_deletions(
    store: Store,
    manifest: DeletionManifest,
    mode: RuntimeMode,
    now: datetime,
    *,
    after_event_seq: int = 0,
) -> ReapplyResult:
    """Erase everything the manifest lists that the database still holds.

    Uses the ordinary forget and erase paths, so the erasure triggers (derived facts, cached
    model output, staged copies, the search index) and the checkpoint all run. Connections go
    first: forgetting one erases its events, leaving only individually erased events to do. An
    event is listed under its connection ID or under its account, or its provider object is, so
    a copy that holds it under another connection of the same account loses it too, and so does
    every stored revision of an erased object.

    `after_event_seq` limits the event pass to events stored after that database sequence (the
    caller knows the older ones were checked against the same manifest). The manifest is read
    once for the whole pass instead of once per event.
    """
    _attach(store, manifest)
    connections_forgotten = 0
    events_erased = 0
    with manifest.batch():
        with store.db.reader() as conn:
            live = conn.execute(
                "SELECT owner_id, connection_id FROM connections WHERE state <> ?",
                (ConnectionState.FORGOTTEN.value,),
            ).fetchall()
        for row in live:
            if manifest.has_connection(row["owner_id"], row["connection_id"]):
                ctx = issue_trusted_context(OwnerId(row["owner_id"]), TrustedChannel.CLI, mode)
                store.connections.set_connection_state(
                    ctx, ConnectionId(row["connection_id"]), ConnectionState.FORGOTTEN, now
                )
                connections_forgotten += 1

        with store.db.reader() as conn:
            retained = conn.execute(
                "SELECT e.event_id, e.owner_id, e.connection_id, e.provider_id, e.revision"
                " FROM source_events e JOIN connections c ON c.owner_id = e.owner_id"
                " AND c.connection_id = e.connection_id"
                " WHERE e.retention = 'retained' AND c.state <> ? AND e.seq > ? ORDER BY e.seq",
                (ConnectionState.FORGOTTEN.value, after_event_seq),
            ).fetchall()
        for row in retained:
            if not (
                manifest.has_event_listed(
                    row["owner_id"], row["connection_id"], row["provider_id"], row["revision"]
                )
                or manifest.is_object_forgotten(
                    row["owner_id"], row["connection_id"], row["provider_id"]
                )
            ):
                continue
            with store.db.reader() as conn:
                still = conn.execute(
                    "SELECT retention FROM source_events WHERE event_id = ?", (row["event_id"],)
                ).fetchone()
            if still is None or still["retention"] != "retained":
                continue  # a sibling revision erased earlier in this pass took it along
            ctx = issue_trusted_context(OwnerId(row["owner_id"]), TrustedChannel.CLI, mode)
            erase_event_body(store, ctx, EventId(row["event_id"]))
            events_erased += 1
        notes_forgotten, skills_removed = _reapply_memory(store, manifest, mode, now)
    return ReapplyResult(connections_forgotten, events_erased, notes_forgotten, skills_removed)


# Set by `pa.memory.notes` when it is imported. The owner-notes tables are written by the notes
# service only (tests/policy/test_skill_boundaries.py) and the evaluation package reaches this
# module without importing the chat modules (tests/policy/test_evaluation_closure.py), so the
# reapply cannot import the service: the service registers its erase here. A listed note that
# cannot be erased because nothing registered is an error, never a skipped line.
type NoteEraser = Callable[[Store, str, str, RuntimeMode, datetime], bool]
_NOTE_ERASER: NoteEraser | None = None


def register_note_eraser(eraser: NoteEraser | None) -> None:
    global _NOTE_ERASER  # one process-wide registration, set at import
    _NOTE_ERASER = eraser


def _reapply_memory(
    store: Store, manifest: DeletionManifest, mode: RuntimeMode, now: datetime
) -> tuple[int, int]:
    """Forget the notes and remove the chat skills the manifest lists, through the ordinary
    `OwnerNotes.forget` (the registered eraser) and `SkillRegistry.remove_chat_skill`, so their
    history is scrubbed the same way. Runs after the event pass: an erased event has already
    taken its derived notes along."""
    from pa.core.clock import VirtualClock
    from pa.skills.registry import SkillRegistry

    with store.db.reader() as conn:
        notes = conn.execute("SELECT owner_id, note_id FROM owner_notes").fetchall()
        skills = conn.execute("SELECT owner_id, name, skill_id FROM chat_skills").fetchall()
    forgotten = removed = 0
    for row in notes:
        if not manifest.is_note_forgotten(row["owner_id"], row["note_id"]):
            continue
        if _NOTE_ERASER is None:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED,
                "the deletion manifest lists a note this database still holds, but the notes "
                "service is not loaded to forget it; nothing was changed",
            )
        forgotten += _NOTE_ERASER(store, row["owner_id"], row["note_id"], mode, now)
    if skills:
        registry = SkillRegistry(store, VirtualClock(now))
        for row in skills:
            if manifest.is_chat_skill_removed(row["owner_id"], row["skill_id"]):
                ctx = issue_trusted_context(OwnerId(row["owner_id"]), TrustedChannel.CLI, mode)
                registry.remove_chat_skill(ctx, row["name"], turn_id=REAPPLY_TURN_ID)
                removed += 1
    return forgotten, removed


# --- the applied watermark -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Applied:
    """What a database looked like, and which manifest it was checked against, when the last
    synchronisation finished. Every field is read from the database or the manifest, never
    trusted from the file alone (the file only says what was true then)."""

    manifest_seq: int
    manifest_chain: str
    event_seq: int
    erased_events: int
    forgotten_connections: int
    instance_id: str

    def body(self) -> bytes:
        return canonical_json(
            [
                "applied",
                self.manifest_seq,
                self.manifest_chain,
                self.event_seq,
                self.erased_events,
                self.forgotten_connections,
                self.instance_id,
            ]
        )


def applied_path(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + APPLIED_SUFFIX)


def _current_state(store: Store, manifest: DeletionManifest) -> _Applied:
    tip_seq, tip_chain = manifest.tip
    with store.db.reader() as conn:
        event_seq, erased = conn.execute(
            "SELECT COALESCE(MAX(seq), 0), COALESCE(SUM(retention = 'erased'), 0)"
            " FROM source_events"
        ).fetchone()
        forgotten = conn.execute(
            "SELECT COUNT(*) FROM connections WHERE state = ?",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchone()[0]
        row = conn.execute("SELECT instance_id FROM instance_identity").fetchone()
    return _Applied(tip_seq, tip_chain, event_seq, erased, forgotten, "" if row is None else row[0])


def _read_applied(store: Store, manifest: DeletionManifest) -> _Applied | None:
    """The watermark beside the database, or None when it is missing or does not verify (a
    full pass then runs). It is MACed under the manifest key, so a copy made under another key,
    or edited, never skips work."""
    try:
        obj = json.loads(applied_path(store.db.path).read_bytes().decode("utf-8"))
        saved = _Applied(
            obj["manifest_seq"],
            obj["manifest_chain"],
            obj["event_seq"],
            obj["erased_events"],
            obj["forgotten_connections"],
            obj["instance_id"],
        )
        ints = (
            saved.manifest_seq,
            saved.event_seq,
            saved.erased_events,
            saved.forgotten_connections,
        )
        if (
            set(obj) != {*saved.__slots__, "mac"}
            or any(type(v) is not int or v < 0 for v in ints)
            or not isinstance(saved.manifest_chain, str)
            or not isinstance(saved.instance_id, str)
        ):
            return None
        if not hmac.compare_digest(str(obj["mac"]), manifest.mac(APPLIED_PURPOSE, saved.body())):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return saved


def _write_applied(store: Store, manifest: DeletionManifest) -> None:
    """Best effort: a watermark that cannot be written only means the next open does a full pass."""
    state = _current_state(store, manifest)
    body = json.dumps(
        {
            "manifest_seq": state.manifest_seq,
            "manifest_chain": state.manifest_chain,
            "event_seq": state.event_seq,
            "erased_events": state.erased_events,
            "forgotten_connections": state.forgotten_connections,
            "instance_id": state.instance_id,
            "mac": manifest.mac(APPLIED_PURPOSE, state.body()),
        },
        sort_keys=True,
    )
    path = applied_path(store.db.path)
    temporary = path.with_name(path.name + ".partial")
    try:
        temporary.write_bytes(body.encode("utf-8"))
        temporary.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()


def synchronise_on_open(
    store: Store, manifest: DeletionManifest, mode: RuntimeMode, now: datetime | None = None
) -> ReapplyResult:
    """What `open_store` runs: write the missing lines first, then erase what the manifest
    lists. Reconcile must come first so an erasure that committed just before a crash is
    recorded before anything else can fail.

    The work is proportional to what changed since the last open. A watermark beside the database
    (see the module docstring) says which manifest state and which database state were checked
    last: with both unchanged nothing is computed; with only new events, only those are checked
    (reconcile has nothing to do, since no erasure happened); anything else is a full pass."""
    stamp = now if now is not None else datetime.now(UTC)
    _attach(store, manifest)
    now_state = _current_state(store, manifest)
    saved = _read_applied(store, manifest)
    result = ReapplyResult(0, 0)
    if (
        saved is not None
        and saved.instance_id == now_state.instance_id
        and (saved.manifest_seq, saved.manifest_chain)
        == (now_state.manifest_seq, now_state.manifest_chain)
        and saved.erased_events == now_state.erased_events
        and saved.forgotten_connections == now_state.forgotten_connections
        and saved.event_seq <= now_state.event_seq
    ):
        if saved.event_seq < now_state.event_seq:
            result = reapply_deletions(
                store, manifest, mode, stamp, after_event_seq=saved.event_seq
            )
    else:
        reconcile_manifest(store, manifest, stamp)
        result = reapply_deletions(store, manifest, mode, stamp)
    _write_applied(store, manifest)
    return result
