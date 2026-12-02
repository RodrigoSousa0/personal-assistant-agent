"""`pa backup create|verify|restore` (D2.4, D11.1; AD-27 item 8; plan 24.7).

* **Create** copies the live database with SQLite's online backup API from a read-only connection,
  so the writer is never blocked and the copy is a consistent snapshot, then writes a JSON
  sidecar beside it (schema version, instance ID, SHA-256 of the file, the deletion manifest's
  highest sequence, per-connection cursor versions; IDs and hashes only). The sidecar is written
  last: a backup without one was interrupted and does not verify. From format 2 (D2.9) the
  sidecar carries a MAC, derived from the deletion manifest key, over every other field: hash and
  integrity checks alone cannot tell that someone swapped in an older backup that still holds
  erased text and edited the recorded hash to match. `verify` and `restore` refuse a sidecar whose
  MAC fails, that lacks one, or that is a format-1 sidecar, unless the owner passes
  `--accept-unauthenticated` (a warning then says so). The destination must be
  outside every git working tree. Only the newest `BACKUP_KEEP` backups are kept, because every
  older backup is a copy of text the owner may have since erased.
* **Verify** checks the hash, opens the copy read-only and immutable, runs `integrity_check` and
  refuses a schema newer than this code. It warns when the deletion manifest cannot protect the
  backup (its key was replaced) or is behind the backup.
* **Restore** never edits the live database in place. The verified copy is built into a sibling
  file: new instance ID, deletion manifest reapplied through the ordinary erase and forget paths,
  recovery entered with reason `restore` (approvals expire, holds apply, notices pause). Only a
  finished copy is renamed over the live database, under the exclusive instance lock; the new
  identity file goes first, so a crash between the two renames leaves a mismatch, which opens as
  recovery (`unverified_copy`) rather than as a trusted database. A deletion manifest that cannot
  be read, that is older than the backup, or whose key was replaced (unless the owner passes
  `--accept-lost-protection`) stops the restore before anything changes. Before building, the
  live database is reconciled into the manifest, so an erasure made by a process that had no
  manifest cannot be undone by the restore. The backup is copied first and the copy is what is
  verified and used, so the file cannot change between the check and the use.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pa.core.canonical import canonical_json
from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    UPDATE_BACKUP_TEXT,
    UPDATE_RESTART_TEXT,
    Database,
    schema_version,
)
from pa.db.store import Store, open_store
from pa.ops.deletion_manifest import (
    MANIFEST_FILE_NAME,
    DeletionManifest,
    applied_path,
    open_deletion_manifest,
    reapply_deletions,
    reconcile_manifest,
)
from pa.ops.recovery import RecoveryReason, instance_file
from pa.ops.secrets import SecretStore, open_windows_secret_store

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    import argparse

    from pa.ops.config import Settings

BACKUP_KEEP = 7
FORMAT_VERSION = 2
LEGACY_FORMAT_VERSION = 1  # no MAC; accepted only with the owner's explicit say-so
SIDECAR_MAC_PURPOSE = "backup-sidecar"
SIDECAR_SUFFIX = ".manifest.json"
RESTORING_SUFFIX = ".restoring"
LOCK_SUFFIX = ".instance.lock"
_STAMP = re.compile(r"\d{8}T\d{12}Z")
# Windows inherits the data folder's ACL; POSIX modes only mean something elsewhere.
_POSIX = os.name == "posix"


# --- records ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CursorVersion:
    connection_id: str
    query_fingerprint: str
    version: int


@dataclass(frozen=True, slots=True)
class BackupRecord:
    """The sidecar. Identifiers, counters and hashes only: no source text, no secrets."""

    schema_version: int
    instance_id: str
    sha256: str
    created_at: str
    deletion_manifest_sequence: int
    cursors: tuple[CursorVersion, ...]
    # Format 2 sidecars carry a MAC over every other field (D2.9); format 1 predates it.
    format_version: int = FORMAT_VERSION
    mac: str | None = None

    def _body(self) -> dict[str, object]:
        return {
            "format_version": self.format_version,
            "schema_version": self.schema_version,
            "instance_id": self.instance_id,
            "sha256": self.sha256,
            "created_at": self.created_at,
            "deletion_manifest_sequence": self.deletion_manifest_sequence,
            "cursors": [
                {
                    "connection_id": c.connection_id,
                    "query_fingerprint": c.query_fingerprint,
                    "version": c.version,
                }
                for c in self.cursors
            ],
        }

    def mac_input(self) -> bytes:
        """The bytes the MAC covers: every field except the MAC, in canonical form."""
        return canonical_json(self._body())

    def signed(self, manifest: DeletionManifest) -> BackupRecord:
        return replace(self, mac=manifest.mac(SIDECAR_MAC_PURPOSE, self.mac_input()))

    def to_json(self) -> str:
        body = self._body()
        if self.mac is not None:
            body["mac"] = self.mac
        return json.dumps(body, indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> BackupRecord:
        try:
            raw = json.loads(text)
            version = raw["format_version"]
            if version not in (LEGACY_FORMAT_VERSION, FORMAT_VERSION) or type(version) is not int:
                raise ValueError("format")
            allowed = {
                "format_version",
                "schema_version",
                "instance_id",
                "sha256",
                "created_at",
                "deletion_manifest_sequence",
                "cursors",
            } | ({"mac"} if version == FORMAT_VERSION else set())
            if not set(raw) <= allowed:
                raise ValueError("unknown field")  # a field the MAC would not cover
            mac = raw.get("mac")
            if mac is not None and not isinstance(mac, str):
                raise ValueError("mac")
            cursors = tuple(
                CursorVersion(
                    str(c["connection_id"]), str(c["query_fingerprint"]), int(c["version"])
                )
                for c in raw["cursors"]
            )
            return cls(
                schema_version=int(raw["schema_version"]),
                instance_id=str(raw["instance_id"]),
                sha256=str(raw["sha256"]),
                created_at=str(raw["created_at"]),
                deletion_manifest_sequence=int(raw["deletion_manifest_sequence"]),
                cursors=cursors,
                format_version=version,
                mac=mac,
            )
        except (ValueError, KeyError, TypeError):
            raise PaError(
                ErrorCategory.VERIFIER_FAILED, "the backup's manifest file is unreadable"
            ) from None


@dataclass(frozen=True, slots=True)
class CreatedBackup:
    path: Path
    record: BackupRecord
    pruned: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class VerifiedBackup:
    path: Path
    record: BackupRecord
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RestoreResult:
    backup_instance_id: str
    new_instance_id: str
    recovery_generation: int
    connections_forgotten: int
    events_erased: int
    warnings: tuple[str, ...]


# --- the instance lock -----------------------------------------------------------------------


@contextmanager
def instance_lock(db_path: Path) -> Iterator[Path]:
    """Exclusive, non-blocking OS lock on `<database>.instance.lock`.

    `pa run` (D3.7) must hold this same lock for as long as it runs; restore takes it and is
    refused while the supervisor has it. Closing the descriptor, including by process death,
    releases the lock. The file stays in place: unlinking it could let two processes lock
    different files for one database.
    """
    path = db_path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + LOCK_SUFFIX).open("a+b") as stream:
        try:
            if sys.platform == "win32":
                if stream.seek(0, os.SEEK_END) == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "another process holds the instance lock (is `john run` running?); stop it first",
            ) from None
        yield path


# --- helpers ---------------------------------------------------------------------------------


def _repo_root() -> Path:
    """The working tree this code runs from (src/pa/ops/backup.py is three levels down)."""
    return Path(__file__).resolve().parents[3]


def ensure_outside_repository(folder: Path) -> Path:
    """Refuse a backup folder inside any git working tree: the tree this code was loaded from
    (also covers a worktree whose `.git` is a file) or any ancestor holding a `.git` entry."""
    resolved = folder.expanduser().resolve()
    candidates = [resolved, *resolved.parents]
    if _repo_root() in candidates or any((c / ".git").exists() for c in candidates):
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "backups must stay outside the repository; choose another folder",
        )
    return resolved


def _restrict(path: Path, mode: int) -> None:
    """Owner-only permissions on POSIX; a no-op on Windows (the ACL is inherited)."""
    if _POSIX:
        path.chmod(mode)


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def sidecar_path(backup_db: Path) -> Path:
    return backup_db.with_name(backup_db.stem + SIDECAR_SUFFIX)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fsync_file(path: Path) -> None:
    with path.open("rb+") as handle:
        os.fsync(handle.fileno())


def _write_text_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".partial")
    try:
        with temporary.open("wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def _read_snapshot_facts(conn: sqlite3.Connection) -> tuple[int, str, tuple[CursorVersion, ...]]:
    version = schema_version(conn)
    row = conn.execute("SELECT instance_id FROM instance_identity").fetchone()
    instance_id = "" if row is None else row[0]
    cursors = tuple(
        CursorVersion(r[0], r[1], r[2])
        for r in conn.execute(
            "SELECT connection_id, query_fingerprint, version FROM source_cursors"
            " ORDER BY connection_id, query_fingerprint"
        )
    )
    return version, instance_id, cursors


# --- create ----------------------------------------------------------------------------------


def create_backup(
    store: Store, dest: Path, *, now: datetime, keep: int = BACKUP_KEEP
) -> CreatedBackup:
    """Snapshot `store` into `dest` and prune to the newest `keep` backups.

    The store must carry the deletion manifest: the sidecar records its sequence, which is what
    lets a later restore notice that the manifest has been truncated since."""
    manifest = store.deletion_manifest
    if manifest is None:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "open the store with its deletion manifest before taking a backup",
        )
    if keep < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "keep at least one backup")
    folder = ensure_outside_repository(dest)
    folder.mkdir(parents=True, exist_ok=True)
    _restrict(folder, 0o700)
    stamp = _stamp(now)
    target = folder / f"{stamp}.db"
    if target.exists() or sidecar_path(target).exists():
        raise PaError(ErrorCategory.INVALID_INPUT, "a backup with this timestamp already exists")

    # Read before copying: an entry appended during the copy is then not claimed by this
    # backup (the sequence only ever errs low, which a restore treats as covered).
    sequence = manifest.highest_sequence
    # A busy result is flagged by the writer; the online backup is a consistent snapshot anyway.
    store.writer.checkpoint()
    partial = target.with_name(target.name + ".partial")
    try:
        with store.db.reader() as source:
            copy = sqlite3.connect(partial)
            try:
                source.backup(copy)
                # One self-contained file: no -wal beside it to lose or to leak erased text.
                copy.execute("PRAGMA journal_mode = DELETE")
                version, instance_id, cursors = _read_snapshot_facts(copy)
            finally:
                copy.close()
        _fsync_file(partial)
        digest = _sha256(partial)
        partial.replace(target)
        _restrict(target, 0o600)  # inside the 0o700 folder, so there is no exposed window
        record = BackupRecord(
            schema_version=version,
            instance_id=instance_id,
            sha256=digest,
            created_at=to_text(now),
            deletion_manifest_sequence=sequence,
            cursors=cursors,
        ).signed(manifest)
        _write_text_atomic(sidecar_path(target), record.to_json())
        _restrict(sidecar_path(target), 0o600)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    return CreatedBackup(target, record, prune_backups(folder, keep))


def _newest_backup_covers(store: Store, dest: Path) -> bool:
    """Is the newest backup already a copy of this database as it is now?

    True only when its sidecar records the same schema version, instance and deletion-manifest
    sequence AND the backup file is not older than the database or its -wal (so nothing was
    committed since). A crash-looping start would otherwise add one backup per attempt and push
    the older daily backups out. Any doubt (no backup, unreadable sidecar, a newer write) is
    False: an extra backup is safe, a skipped one is not."""
    manifest = store.deletion_manifest
    found = list_backups(dest)
    if manifest is None or not found:
        return False
    newest = found[-1]
    try:
        record = BackupRecord.from_json(sidecar_path(newest).read_text(encoding="utf-8"))
        with store.db.reader() as conn:
            version = schema_version(conn)
            row = conn.execute("SELECT instance_id FROM instance_identity").fetchone()
        live = [store.db.path, store.db.path.with_name(store.db.path.name + "-wal")]
        written = max(p.stat().st_mtime_ns for p in live if p.exists())
        copied = newest.stat().st_mtime_ns
    except (OSError, ValueError, sqlite3.Error, KeyError, PaError):
        return False
    return (
        record.schema_version == version
        and row is not None
        and record.instance_id == row[0]
        and record.deletion_manifest_sequence == manifest.highest_sequence
        and copied >= written
    )


def backup_before_upgrade(
    store: Store, dest: Path, *, now: datetime, keep: int = BACKUP_KEEP
) -> CreatedBackup | None:
    """The backup an upgrade of an existing database must have first (DR1c, finding F8).

    None when the newest backup already is a copy of this exact state (a retry after a failed
    start). Any failure (an unwritable or repository folder, no deletion manifest, a name
    collision, a database error) becomes one `source_unavailable` refusal with the backup
    sentence, so the caller does not migrate and the owner is told to run `john doctor`. The
    cause is chained for the log, never shown."""
    try:
        if _newest_backup_covers(store, dest):
            return None
        return create_backup(store, dest, now=now, keep=keep)
    except (PaError, OSError, sqlite3.Error) as exc:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, UPDATE_BACKUP_TEXT, owner_visible=True
        ) from exc


def list_backups(folder: Path) -> list[Path]:
    """Backup files in `folder`, oldest first (the timestamp in the name sorts as time)."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.db") if _STAMP.fullmatch(p.stem))


def prune_backups(folder: Path, keep: int) -> tuple[Path, ...]:
    """Delete everything but the newest `keep` backups and their sidecars."""
    found = list_backups(folder)
    removed: list[Path] = []
    for old in found[: max(0, len(found) - keep)]:
        sidecar_path(old).unlink(missing_ok=True)
        old.unlink(missing_ok=True)
        removed.append(old)
    return tuple(removed)


# --- verify ----------------------------------------------------------------------------------


def _fail(message: str) -> PaError:
    return PaError(ErrorCategory.VERIFIER_FAILED, message)


def manifest_warnings(record: BackupRecord, manifest: DeletionManifest | None) -> tuple[str, ...]:
    if manifest is None:
        return ("the deletion manifest was not checked",)
    warnings: list[str] = []
    if manifest.unusable_entries:
        warnings.append(
            f"the deletion manifest key was replaced: {manifest.unusable_entries} earlier "
            "entries cannot match any identity, so they no longer prevent erased text from "
            "returning on a restore"
        )
    if manifest.highest_sequence < record.deletion_manifest_sequence:
        warnings.append(
            f"the deletion manifest is behind this backup (sequence {manifest.highest_sequence}, "
            f"backup {record.deletion_manifest_sequence}): entries were lost"
        )
    return tuple(warnings)


def _authenticate(
    record: BackupRecord, manifest: DeletionManifest | None, accept_unauthenticated: bool
) -> tuple[str, ...]:
    """Check the sidecar's MAC. Hash and integrity cannot do this: whoever can write the backup
    folder can swap in an older copy that still holds erased text and edit the recorded hash to
    match, so only a keyed MAC over the sidecar makes that visible.

    A sidecar that cannot be authenticated (an older format, a missing or wrong MAC, or no key to
    check it with: replacing the deletion manifest key makes every earlier MAC fail) is refused
    unless the owner accepts that, which is then reported as a warning."""
    if record.format_version >= FORMAT_VERSION and record.mac is not None and manifest is not None:
        expected = manifest.mac(SIDECAR_MAC_PURPOSE, record.mac_input())
        if hmac.compare_digest(record.mac, expected):
            return ()
        reason = "its MAC does not match (it was edited, or the deletion manifest key was replaced)"
    elif record.format_version < FORMAT_VERSION:
        reason = "it is an older sidecar with no MAC"
    elif record.mac is None:
        reason = "it has no MAC"
    else:
        reason = "the deletion manifest key is not available to check its MAC"
    if accept_unauthenticated:
        return (f"the backup's manifest file is not authenticated: {reason}",)
    raise _fail(
        f"the backup's manifest file cannot be authenticated: {reason}; repeat with "
        "--accept-unauthenticated only if you trust where this backup came from"
    )


def _read_record(
    backup_db: Path, manifest: DeletionManifest | None, accept_unauthenticated: bool
) -> tuple[BackupRecord, tuple[str, ...]]:
    """The sidecar and the warnings authenticating it produced."""
    try:
        text = sidecar_path(backup_db).read_text(encoding="utf-8")
    except OSError:
        raise _fail("the backup has no manifest file (interrupted, or removed)") from None
    record = BackupRecord.from_json(text)
    return record, _authenticate(record, manifest, accept_unauthenticated)


def _check_file(
    db_file: Path,
    record: BackupRecord,
    deletion_manifest: DeletionManifest | None,
    authentication_warnings: tuple[str, ...] = (),
) -> VerifiedBackup:
    """Hash, integrity and schema of `db_file` against `record`. Restore calls it on its own
    private copy of the backup, so what is checked is exactly what is then used."""
    if not db_file.is_file():
        raise _fail("the backup file does not exist")
    if _sha256(db_file) != record.sha256:
        raise _fail("the backup file does not match its recorded hash")
    uri = db_file.resolve().as_uri() + "?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        raise _fail("the backup is not a readable database") from None
    try:
        try:
            result = conn.execute("PRAGMA integrity_check").fetchall()
            version, instance_id, _ = _read_snapshot_facts(conn)
        except sqlite3.Error:
            raise _fail("the backup failed the database integrity check") from None
    finally:
        conn.close()
    if [r[0] for r in result] != ["ok"]:
        raise _fail("the backup failed the database integrity check")
    if version > SUPPORTED_SCHEMA_VERSION:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"the backup schema version {version} is newer than this code supports "
            f"({SUPPORTED_SCHEMA_VERSION}); upgrade the application",
        )
    if version != record.schema_version or instance_id != record.instance_id:
        raise _fail("the backup does not match its manifest file")
    return VerifiedBackup(
        db_file,
        record,
        authentication_warnings + manifest_warnings(record, deletion_manifest),
    )


def verify_backup(
    backup_db: Path,
    *,
    deletion_manifest: DeletionManifest | None = None,
    accept_unauthenticated: bool = False,
) -> VerifiedBackup:
    """Check the sidecar's MAC, then the hash, integrity and schema of one backup; raises
    `verifier_failed` (or `invalid_input` for a schema newer than this code) and otherwise
    returns warnings. The MAC needs the deletion manifest (its key): without it the sidecar
    cannot be authenticated, which is refused unless `accept_unauthenticated`."""
    if not backup_db.is_file():
        raise _fail("the backup file does not exist")
    record, warnings = _read_record(backup_db, deletion_manifest, accept_unauthenticated)
    return _check_file(backup_db, record, deletion_manifest, warnings)


# --- restore ---------------------------------------------------------------------------------


def _clear_sibling(path: Path) -> None:
    for candidate in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        instance_file(path),
    ):
        candidate.unlink(missing_ok=True)


def _reconcile_live_database(
    db_path: Path, manifest: DeletionManifest, now: datetime, safety_dir: Path
) -> None:
    """Record into the manifest whatever the live database has erased and the manifest lacks.

    A process that ran without the manifest (or crashed before appending) leaves erasures that
    only the live database knows; replacing it would delete the only record. This opens the
    file directly rather than through `open_store`, which would run the identity check and could
    change the live database recovery state. A live database that cannot be read stops the
    restore: skipping would silently risk exactly that loss. The database about to be replaced is
    then backed up into `safety_dir`, so a wrong restore can be undone."""
    try:
        if not db_path.is_file() or db_path.stat().st_size == 0:
            return
        # Never migrates: this runs under the instance lock, but a live file behind the code is
        # upgraded by `john run` after its backup, not by a restore that is about to replace it.
        database = Database(db_path, migrate=False)
        if database.pending is not None:
            database.close()
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, UPDATE_RESTART_TEXT, owner_visible=True)
        live = Store(database, manifest)
    except (sqlite3.Error, OSError):
        raise _fail(
            "the live database cannot be read, so its erasures cannot be recorded; "
            "nothing was changed"
        ) from None
    except PaError as exc:
        if exc.owner_visible:
            raise
        raise _fail(
            f"the live database cannot be opened ({exc.failure.message}); nothing was changed"
        ) from None
    try:
        reconcile_manifest(live, manifest, now)
        # keep=count+1: the default prune could delete the very backup being restored from.
        create_backup(live, safety_dir, now=now, keep=len(list_backups(safety_dir)) + 1)
    finally:
        live.close()


def restore_backup(
    backup_db: Path,
    db_path: Path,
    *,
    deletion_manifest_path: Path,
    secret_store: SecretStore,
    mode: RuntimeMode,
    now: datetime,
    accept_lost_protection: bool = False,
    accept_unauthenticated: bool = False,
    safety_dir: Path | None = None,
) -> RestoreResult:
    """Replace the database at `db_path` with the backup, as a recovery (see module docstring).

    Fails before changing anything when the instance lock is held, the deletion manifest is
    unreadable, older than the backup or under a replaced key, the live database cannot be
    read, or the backup does not verify (its sidecar's MAC included, unless the owner passes
    `accept_unauthenticated`)."""
    with instance_lock(db_path):
        manifest = open_deletion_manifest(
            deletion_manifest_path, secret_store, replace_lost_key=accept_lost_protection
        )
        if manifest.unusable_entries and not accept_lost_protection:
            # First, so the owner reads the real cause: a replaced key also fails every earlier
            # sidecar MAC, and the MAC message alone would hide it. Nothing is written yet.
            raise _fail(
                f"the deletion manifest key was replaced: {manifest.unusable_entries} "
                "earlier entries no longer match, so erased text could return; restore the "
                "key, or repeat with --accept-lost-protection to accept that loss (sidecars "
                "signed under the old key then also need --accept-unauthenticated)"
            )
        record, authentication = _read_record(backup_db, manifest, accept_unauthenticated)
        building = db_path.with_name(db_path.name + RESTORING_SUFFIX)
        _clear_sibling(building)
        try:
            # Copy first and check the copy: the file that was verified is the file used.
            shutil.copyfile(backup_db, building)
            verified = _check_file(building, record, manifest, authentication)
            _reconcile_live_database(
                db_path, manifest, now, safety_dir or db_path.parent / "backups"
            )
            if manifest.highest_sequence < record.deletion_manifest_sequence:
                raise _fail(
                    "the deletion manifest is older than the backup, so erasures were lost; "
                    "restore the manifest file first"
                )
            store = Store(Database(building), manifest)
            try:
                new_id = store.recovery.rotate_identity(now)
                reapplied = reapply_deletions(store, manifest, mode, now)
                generation = store.recovery.enter(RecoveryReason.RESTORE, now)
                store.writer.checkpoint()
            finally:
                store.close()
            _install(building, db_path)
        except BaseException:
            _clear_sibling(building)
            raise
        return RestoreResult(
            backup_instance_id=record.instance_id,
            new_instance_id=new_id,
            recovery_generation=generation,
            connections_forgotten=reapplied.connections_forgotten,
            events_erased=reapplied.events_erased,
            warnings=verified.warnings,
        )


def _install(building: Path, db_path: Path) -> None:
    """Rename the finished copy over the live database: identity file first, then database.

    The live database is checkpointed first, so removing its `-wal` cannot discard a commit if
    the replacement then fails; one that cannot be checkpointed (held open elsewhere) stops the
    restore with nothing changed."""
    try:
        if db_path.is_file():
            live = sqlite3.connect(db_path)
            try:
                busy = live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            finally:
                live.close()
            if busy != 0:
                raise OSError("live database busy")
        for suffix in ("-wal", "-shm"):
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        # The replaced database's applied watermark describes a database that is gone: the next
        # open of the restored one does a full pass.
        applied_path(db_path).unlink(missing_ok=True)
        instance_file(building).replace(instance_file(db_path))
        building.replace(db_path)
    except (OSError, sqlite3.Error):
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the live database could not be replaced (is another program holding it open?); "
            "if the identity file was already replaced it opens as an unverified copy until "
            "the restore is repeated",
        ) from None


# --- command line ----------------------------------------------------------------------------


def run_backup_command(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    *,
    secret_store: SecretStore | None = None,
    now: datetime | None = None,
) -> int:
    """`pa backup create|verify|restore`. Prints paths, IDs and counts, never message text."""
    stamp = now if now is not None else datetime.now(UTC)
    try:
        return _dispatch(args, settings, emit, secret_store, stamp)
    except PaError as exc:
        emit(f"{exc.category.value}: {exc.failure.message}")
        return 1
    except (OSError, sqlite3.Error) as exc:
        # The message never carries a path or row text, only the failure class.
        emit(f"backup: the file operation failed ({type(exc).__name__})")
        return 1


def _dispatch(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    secret_store: SecretStore | None,
    now: datetime,
) -> int:
    manifest_path = settings.data_dir / MANIFEST_FILE_NAME
    command: str = args.backup_command
    if command == "verify":
        # Hash, integrity and schema need no keyring; only the manifest comparison does.
        manifest = None
        try:
            manifest = open_deletion_manifest(
                manifest_path,
                secret_store if secret_store is not None else _runtime_secrets(),
                read_only=True,  # verify never writes the keyring or the manifest
            )
        except PaError as exc:
            emit(f"warning: deletion manifest not checked ({exc.failure.message})")
        verified = verify_backup(
            args.backup,
            deletion_manifest=manifest,
            accept_unauthenticated=bool(getattr(args, "accept_unauthenticated", False)),
        )
        emit(f"ok: hash, integrity and schema {verified.record.schema_version} verified")
        for warning in verified.warnings:
            emit(f"warning: {warning}")
        return 0
    secrets_ = secret_store if secret_store is not None else _runtime_secrets()
    if command == "create":
        if not args.db.is_file():
            emit("backup: no database at that path; nothing was created")
            return 1
        manifest = open_deletion_manifest(manifest_path, secrets_)
        with open_store(args.db, now=now, deletion_manifest=manifest, mode=settings.mode) as store:
            dest = args.dest if args.dest is not None else settings.data_dir / "backups"
            created = create_backup(store, dest, now=now, keep=args.keep)
        emit(f"backup {created.path}")
        emit(f"sha256 {created.record.sha256}")
        emit(f"deletion manifest sequence {created.record.deletion_manifest_sequence}")
        emit(f"pruned {len(created.pruned)} older backup(s)")
        return 0
    result = restore_backup(
        args.backup,
        args.db,
        deletion_manifest_path=manifest_path,
        secret_store=secrets_,
        mode=settings.mode,
        now=now,
        accept_lost_protection=args.accept_lost_protection,
        accept_unauthenticated=bool(getattr(args, "accept_unauthenticated", False)),
        safety_dir=settings.data_dir / "backups",
    )
    emit(
        "restored; instance rotated and recovery entered "
        f"(reason restore, generation {result.recovery_generation})"
    )
    emit(
        f"reapplied deletions: {result.connections_forgotten} connection(s) forgotten, "
        f"{result.events_erased} event(s) erased"
    )
    for warning in result.warnings:
        emit(f"warning: {warning}")
    emit("review with `john recovery status` and release holds one at a time")
    return 0


def _runtime_secrets() -> SecretStore:
    return open_windows_secret_store()
