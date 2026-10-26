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
* **Fail closed.** A manifest that cannot be parsed raises; nothing is treated as "empty". The one
  tolerated defect is a torn final line (a crash mid-append, no trailing newline): its entry was
  never durable, so it is ignored and the next append truncates it.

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
import threading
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
from pa.ops.secrets import SecretStore

if TYPE_CHECKING:
    from pa.db.store import Store

MANIFEST_FILE_NAME = "deletion-manifest.jsonl"
KEY_SECRET_NAME = "deletion_manifest_key"  # noqa: S105  # pragma: allowlist secret - the keyring entry name, not a secret
_KEY_CHECK_INPUT = b"pa-deletion-manifest-key-check-v1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FIELDS = frozenset({"seq", "kind", "hmac", "at"})


class EntryKind(StrEnum):
    EVENT_ERASED = "event_erased"
    CONNECTION_FORGOTTEN = "connection_forgotten"
    # Starts a key epoch: entries that follow were made under the key with this check value.
    KEY = "key"


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    seq: int
    kind: EntryKind
    digest: str
    at: str


def _unreadable(why: str) -> PaError:
    return PaError(
        ErrorCategory.VERIFIER_FAILED,
        f"the deletion manifest cannot be trusted ({why}); nothing was changed",
    )


def _parse_line(raw: bytes, line_number: int, expected_seq: int) -> ManifestEntry:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _unreadable(f"line {line_number} is not JSON") from None
    if not isinstance(obj, dict) or set(obj) != _FIELDS:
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
    return ManifestEntry(seq, entry_kind, digest, at)


class DeletionManifest:
    """The file plus the key. Constructing it reads the whole file (and raises if it cannot be
    trusted); every query after that is a set lookup."""

    def __init__(self, path: Path, key: bytes, *, read_only: bool = False) -> None:
        if len(key) < 16:
            raise PaError(ErrorCategory.INVALID_INPUT, "the deletion manifest key is too short")
        self.path = path
        self.read_only = read_only
        self._key = key
        self._lock = threading.RLock()
        self._key_check = hmac.new(key, _KEY_CHECK_INPUT, hashlib.sha256).hexdigest()
        self._size = -1
        self._torn_at: int | None = None
        self._usable: dict[EntryKind, set[str]] = {}
        self._highest = 0
        self._unusable = 0
        self._epoch_matches = False
        with self._lock:
            self._reload()

    # Reading -----------------------------------------------------------------------------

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
            return tuple(self._read_entries()[0])

    def event_digest(
        self, owner_id: str, connection_id: str, provider_id: str, revision: str
    ) -> str:
        return self._mac(EntryKind.EVENT_ERASED, owner_id, connection_id, provider_id, revision)

    def connection_digest(self, owner_id: str, connection_id: str) -> str:
        return self._mac(EntryKind.CONNECTION_FORGOTTEN, owner_id, connection_id)

    def has_event(self, owner_id: str, connection_id: str, provider_id: str, revision: str) -> bool:
        return self._has(
            EntryKind.EVENT_ERASED,
            self.event_digest(owner_id, connection_id, provider_id, revision),
        )

    def has_connection(self, owner_id: str, connection_id: str) -> bool:
        return self._has(
            EntryKind.CONNECTION_FORGOTTEN, self.connection_digest(owner_id, connection_id)
        )

    def is_forgotten(
        self, owner_id: str, connection_id: str, provider_id: str, revision: str
    ) -> bool:
        """The intake question: was this revision erased, or its whole connection forgotten?"""
        return self.has_connection(owner_id, connection_id) or self.has_event(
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
        digest = self.event_digest(owner_id, connection_id, provider_id, revision)
        return self._append(EntryKind.EVENT_ERASED, digest, now)

    def record_connection_forgotten(self, owner_id: str, connection_id: str, now: datetime) -> bool:
        digest = self.connection_digest(owner_id, connection_id)
        return self._append(EntryKind.CONNECTION_FORGOTTEN, digest, now)

    # Internals ---------------------------------------------------------------------------

    def _mac(self, kind: EntryKind, *parts: str) -> str:
        # A JSON array is unambiguous: no choice of separator can make two identities collide.
        message = canonical_json([kind.value, *parts])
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
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the deletion manifest cannot be read"
            ) from None

    def _refresh(self) -> None:
        if self._stat_size() != self._size:
            self._reload()

    def _read_entries(self) -> tuple[list[ManifestEntry], int | None, int]:
        """(entries, offset of a torn final line or None, size of the file as read)."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return [], None, 0
        except OSError:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the deletion manifest cannot be read"
            ) from None
        size = len(data)
        torn_at: int | None = None
        if data and not data.endswith(b"\n"):
            torn_at = data.rfind(b"\n") + 1
            data = data[:torn_at]
        entries = [
            _parse_line(raw, number, number)
            for number, raw in enumerate(data.split(b"\n")[:-1], start=1)
        ]
        return entries, torn_at, size

    def _reload(self) -> None:
        entries, torn_at, size = self._read_entries()
        usable: dict[EntryKind, set[str]] = {}
        unusable = 0
        epoch_check: str | None = None
        for entry in entries:
            if entry.kind is EntryKind.KEY:
                epoch_check = entry.digest
                continue
            if epoch_check == self._key_check:
                usable.setdefault(entry.kind, set()).add(entry.digest)
            else:
                unusable += 1
        self._usable = usable
        self._unusable = unusable
        self._highest = entries[-1].seq if entries else 0
        self._epoch_matches = epoch_check == self._key_check
        self._torn_at = torn_at
        self._size = size

    def _append(self, kind: EntryKind, digest: str, now: datetime) -> bool:
        if self.read_only:
            raise PaError(ErrorCategory.INVALID_INPUT, "the deletion manifest was opened read-only")
        with self._lock:
            self._refresh()
            if digest in self._usable.get(kind, ()):
                return False
            lines: list[bytes] = []
            seq = self._highest
            stamp = to_text(now)
            if not self._epoch_matches:
                seq += 1
                lines.append(_encode(seq, EntryKind.KEY, self._key_check, stamp))
            seq += 1
            lines.append(_encode(seq, kind, digest, stamp))
            self._write(b"".join(lines))
            if not self._epoch_matches:
                self._epoch_matches = True
            self._usable.setdefault(kind, set()).add(digest)
            self._highest = seq
            self._size = self._stat_size()
            self._torn_at = None
            return True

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
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the deletion manifest cannot be written"
            ) from None


def _encode(seq: int, kind: EntryKind, digest: str, stamp: str) -> bytes:
    line = json.dumps(
        {"seq": seq, "kind": kind.value, "hmac": digest, "at": stamp},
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
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the deletion manifest cannot be read"
        ) from None


# --- keeping the database and the manifest in step -------------------------------------------


def reconcile_manifest(store: Store, manifest: DeletionManifest, now: datetime) -> int:
    """Record every erasure the database knows about and the manifest does not.

    This is the recovery for a crash between the erase commit and the append. An event erased
    because its whole connection was forgotten needs no line of its own: the connection's line
    covers it. Returns the number of lines written; a second call writes none.
    """
    with store.db.reader() as conn:
        forgotten = conn.execute(
            "SELECT owner_id, connection_id FROM connections WHERE state = ?",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchall()
        erased = conn.execute(
            "SELECT e.owner_id, e.connection_id, e.provider_id, e.revision FROM source_events e"
            " JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
            " WHERE e.retention = 'erased' AND c.state <> ? ORDER BY e.seq",
            (ConnectionState.FORGOTTEN.value,),
        ).fetchall()
    written = 0
    for row in forgotten:
        written += manifest.record_connection_forgotten(row["owner_id"], row["connection_id"], now)
    for row in erased:
        written += manifest.record_event_erased(
            row["owner_id"], row["connection_id"], row["provider_id"], row["revision"], now
        )
    return written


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
    first: forgetting one erases its events, leaving only individually erased events to do.
    """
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
        if manifest.has_event(
            row["owner_id"], row["connection_id"], row["provider_id"], row["revision"]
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
