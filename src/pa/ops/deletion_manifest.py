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
  `is_object_forgotten` answers for any revision. The intake path asks it beside `is_forgotten`
  (which stays revision-level), and reapply erases every stored revision of a listed object.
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
  Limits: an edit to a legacy line made before the first chained line is not detectable, and an
  attacker who puts back an older valid head together with the matching older file has rolled the
  manifest back undetected (the backup sidecar records the sequence to compare against).

The set of digests is cached and refreshed when the file's size changes, which covers an append
by this process and by another one.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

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
from pa.ops.secrets import SecretStore

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    from pa.db.store import Store

MANIFEST_FILE_NAME = "deletion-manifest.jsonl"
HEAD_FILE_NAME = "deletion-manifest.head"
LOCK_SUFFIX = ".lock"
DEFAULT_LOCK_TIMEOUT_S = 10.0
KEY_SECRET_NAME = "deletion_manifest_key"  # noqa: S105  # pragma: allowlist secret - the keyring entry name, not a secret
_KEY_CHECK_INPUT = b"pa-deletion-manifest-key-check-v1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FIELDS = frozenset({"seq", "kind", "hmac", "at"})
_CHAINED_FIELDS = _FIELDS | {"chain"}
_HEAD_FIELDS = frozenset({"seq", "chain", "key_check", "mac"})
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
    usable: dict[EntryKind, set[str]]
    unusable: int
    epoch_matches: bool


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


def _try_lock(stream: BinaryIO) -> None:
    if sys.platform == "win32":
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream: BinaryIO) -> None:
    with contextlib.suppress(OSError):
        if sys.platform == "win32":
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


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
    ) -> None:
        if len(key) < 16:
            raise PaError(ErrorCategory.INVALID_INPUT, "the deletion manifest key is too short")
        self.path = path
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
        with self._lock:
            self._reload()

    # Reading -----------------------------------------------------------------------------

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
            head, data = self._read_head(), self._read_bytes()
            scan = self._scan(data)
            self._verify_head(head, scan)
            return tuple(scan.entries)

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

    # Internals ---------------------------------------------------------------------------

    def _identity(self, owner_id: str, connection_id: str) -> tuple[str, str] | None:
        directory = self._directory
        return None if directory is None else directory(owner_id, connection_id)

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

    def _head_mac(self, seq: int, chain: str, key_check: str) -> str:
        message = canonical_json(["head", seq, chain, key_check])
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def _has(self, kind: EntryKind, digest: str) -> bool:
        with self._lock:
            self._refresh()
            return digest in self._usable.get(kind, ())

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
        if not isinstance(obj, dict) or set(obj) != _HEAD_FIELDS:
            return broken
        seq, chain, key_check, mac = obj["seq"], obj["chain"], obj["key_check"], obj["mac"]
        if (
            type(seq) is not int
            or seq < 0
            or not all(isinstance(v, str) and _DIGEST.fullmatch(v) for v in (chain, key_check, mac))
        ):
            return broken
        return _Head(seq, chain, key_check, mac)

    def _authentic(self, head: _Head | None) -> _Head | None:
        """The head when it was MACed with this key, otherwise None."""
        if (
            head is not None
            and head.key_check == self._key_check
            and hmac.compare_digest(head.mac, self._head_mac(head.seq, head.chain, head.key_check))
        ):
            return head
        return None

    def _scan(self, data: bytes) -> _Scan:
        size = len(data)
        torn_at: int | None = None
        if data and not data.endswith(b"\n"):
            torn_at = data.rfind(b"\n") + 1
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
            usable=usable,
            unusable=unusable,
            epoch_matches=epoch_check == self._key_check,
        )

    def _verify_head(self, head: _Head | None, scan: _Scan) -> None:
        highest = len(scan.entries)
        head = self._authentic(head)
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
        elif scan.ours_chained:
            raise _unreadable("the head file is missing or does not verify")

    def _reload(self) -> None:
        head = self._read_head()
        scan = self._scan(self._read_bytes())
        self._verify_head(head, scan)
        self._usable = scan.usable
        self._unusable = scan.unusable
        self._highest = len(scan.entries)
        self._epoch_matches = scan.epoch_matches
        self._torn_at = scan.torn_at
        self._size = scan.size
        self._tip_chain = scan.tip_chain
        self._ours_chained = scan.ours_chained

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
                # The tail as it is now: another process may have appended while we waited.
                self._refresh()
                fresh: list[tuple[EntryKind, str]] = []
                seen: set[tuple[EntryKind, str]] = set()
                for kind, digest in items:
                    if digest not in self._usable.get(kind, ()) and (kind, digest) not in seen:
                        seen.add((kind, digest))
                        fresh.append((kind, digest))
                if not fresh:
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
                if not self._ours_chained:
                    # Before the first chained line exists, so a head is never absent once a
                    # chained line is: its absence is then tampering, not a crash window.
                    self._write_head(self._highest, self._tip_chain)
                self._write(b"".join(lines))
                self._write_head(seq, previous)
                for kind, digest in fresh:
                    self._usable.setdefault(kind, set()).add(digest)
                self._epoch_matches = True
                self._ours_chained = True
                self._highest = seq
                self._tip_chain = previous
                self._size = self._stat_size()
                self._torn_at = None
                return len(fresh)

    def _write(self, payload: bytes) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            created = not self.path.exists()
            if self._torn_at is not None:
                with self.path.open("r+b") as handle:
                    handle.truncate(self._torn_at)
            with self.path.open("ab") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if created:
                _fsync_directory(self.path.parent)
        except OSError:
            raise _unavailable("cannot be written") from None

    def _write_head(self, seq: int, chain: str) -> None:
        body = json.dumps(
            {
                "seq": seq,
                "chain": chain,
                "key_check": self._key_check,
                "mac": self._head_mac(seq, chain, self._key_check),
            },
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
    return DeletionManifest(path, key, read_only=read_only)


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
    with store.db.reader() as conn:
        forgotten = conn.execute(
            "SELECT owner_id, connection_id FROM connections WHERE state = ?",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchall()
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
    before = manifest.highest_sequence
    for row in forgotten:
        key = (row["owner_id"], row["connection_id"])
        manifest.record_connection_forgotten(*key, now, events=held[key])
    for row in erased:
        manifest.record_event_erased(
            row["owner_id"], row["connection_id"], row["provider_id"], row["revision"], now
        )
    return manifest.highest_sequence - before


@dataclass(frozen=True, slots=True)
class ReapplyResult:
    connections_forgotten: int
    events_erased: int


def reapply_deletions(
    store: Store, manifest: DeletionManifest, mode: RuntimeMode, now: datetime
) -> ReapplyResult:
    """Erase everything the manifest lists that the database still holds.

    Uses the ordinary forget and erase paths, so the erasure triggers (derived facts, cached
    model output, staged copies, the search index) and the checkpoint all run. Connections go
    first: forgetting one erases its events, leaving only individually erased events to do. An
    event is listed under its connection ID or under its account, so a copy that holds it under
    another connection of the same account loses it too.
    """
    _attach(store, manifest)
    connections_forgotten = 0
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

    events_erased = 0
    with store.db.reader() as conn:
        retained = conn.execute(
            "SELECT e.event_id, e.owner_id, e.connection_id, e.provider_id, e.revision"
            " FROM source_events e JOIN connections c ON c.owner_id = e.owner_id"
            " AND c.connection_id = e.connection_id"
            " WHERE e.retention = 'retained' AND c.state <> ? ORDER BY e.seq",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchall()
    for row in retained:
        if manifest.has_event_listed(
            row["owner_id"], row["connection_id"], row["provider_id"], row["revision"]
        ) or manifest.is_object_forgotten(
            row["owner_id"], row["connection_id"], row["provider_id"]
        ):
            ctx = issue_trusted_context(OwnerId(row["owner_id"]), TrustedChannel.CLI, mode)
            erase_event_body(store, ctx, EventId(row["event_id"]))
            events_erased += 1
    return ReapplyResult(connections_forgotten, events_erased)


def synchronise_on_open(
    store: Store, manifest: DeletionManifest, mode: RuntimeMode, now: datetime | None = None
) -> ReapplyResult:
    """What `open_store` runs: write the missing lines first, then erase what the manifest
    lists. Reconcile must come first so an erasure that committed just before a crash is
    recorded before anything else can fail."""
    stamp = now if now is not None else datetime.now(UTC)
    reconcile_manifest(store, manifest, stamp)
    return reapply_deletions(store, manifest, mode, stamp)
