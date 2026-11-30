"""Restore and recovery fencing (plan 24.7 "Recovery is not ordinary restart", H-10).

A database that was restored, cloned, imported or copied by hand cannot cause an external effect
until the owner reviews it. This module owns three things:

* **Detection.** `open_store` calls `RecoveryService.verify_identity`. The database holds an
  instance ID; the folder holds the same ID in `<database file name>.instance.id`, one file per
  database, so a copy detected for one database cannot fence another in the same folder. A
  difference, or one side missing for an existing database, means the database is not this
  instance's live one. The file is not a secret: it detects copies, not attackers.
* **Entry.** `enter` is one short transaction: bump the generation, expire restored approvals,
  hold ready, known-not-sent and in-flight actions, clear job leases (they belonged to the
  snapshot's process; the jobs go back to pending), and write one hold per non-terminal
  obligation and per non-forgotten connection. Action states are not rewritten (except an
  action still awaiting approval, which expires); the holds are separate records. Jobs are not
  cancelled: triage and context are read-only and keep running, and reminder jobs stay pending
  behind the notice gate. With nothing to hold, the instance returns to `normal` at once; the
  reason and generation stay recorded.
* **Release.** The owner releases one named obligation or connection at a time, from the CLI
  only. A fresh approval never clears a hold, and a release never makes an `unknown` action
  dispatchable.

The gates live next to the effects: `hold_refusal` for the outbox claim and
`RecoveryService.skip_due_reminders` for reminder delivery. Read-only triage and context are not
gated.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pa.core.models import LOCAL_OWNER_PROVIDER, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.connection import Database

INSTANCE_FILE_SUFFIX = ".instance.id"
_INSTANCE_ID = re.compile(r"[0-9a-f]{32}")


class RecoveryState(StrEnum):
    NORMAL = "normal"
    RECOVERY = "recovery"


class RecoveryReason(StrEnum):
    RESTORE = "restore"
    CLONE = "clone"
    IMPORT = "import"
    UNVERIFIED_COPY = "unverified_copy"


class HoldScope(StrEnum):
    OBLIGATION = "obligation"
    CONNECTION = "connection"


@dataclass(frozen=True, slots=True)
class OpenHold:
    scope: HoldScope
    scope_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class RecoveryStatus:
    state: RecoveryState
    reason: RecoveryReason | None
    generation: int
    holds_open: int
    holds_released: int
    approvals_expired: int
    actions_held: int
    leases_cleared: int
    notices_skipped: int


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    scope: HoldScope
    scope_id: str
    released: int
    state: RecoveryState


# --- gates used by effect paths -------------------------------------------------------------


def hold_refusal(
    conn: sqlite3.Connection, owner_id: str, obligation_id: str | None
) -> PaError | None:
    """Why an action tied to `obligation_id` may not dispatch right now, or None.

    While the instance is in recovery an action is refused when its obligation or that
    obligation's connection has an unreleased hold. An action with no obligation has no scope
    the owner could release, so it is refused until the instance is back to normal.
    """
    state = conn.execute("SELECT state FROM recovery_state WHERE singleton = 1").fetchone()
    if state is None or state["state"] != RecoveryState.RECOVERY.value:
        return None
    denied = PaError(
        ErrorCategory.PERMISSION_DENIED,
        "the instance is in recovery: the owner must release this obligation and its "
        "connection before it can send",
    )
    if obligation_id is None:
        return denied
    row = conn.execute(
        "SELECT connection_id FROM obligations WHERE owner_id = ? AND obligation_id = ?",
        (owner_id, obligation_id),
    ).fetchone()
    scopes = [(HoldScope.OBLIGATION.value, obligation_id)]
    if row is not None:
        scopes.append((HoldScope.CONNECTION.value, row["connection_id"]))
    for scope, scope_id in scopes:
        held = conn.execute(
            "SELECT 1 FROM recovery_holds WHERE owner_id = ? AND scope = ? AND scope_id = ?"
            " AND released_at IS NULL LIMIT 1",
            (owner_id, scope, scope_id),
        ).fetchone()
        if held is not None:
            return denied
    return None


def connection_hold_refusal(
    conn: sqlite3.Connection, owner_id: str, connection_id: str
) -> PaError | None:
    """Why an action that acts on `connection_id` may not dispatch, or None (D6.6).

    `hold_refusal` fences by the action's obligation and that obligation's source connection.
    The connection an action *writes to* (a calendar, the owner's control chat) is a different
    scope the owner may not have reviewed yet, so it is checked on its own. The category is
    `known_not_sent`: nothing was handed to a provider, and the action is untouched.
    """
    state = conn.execute("SELECT state FROM recovery_state WHERE singleton = 1").fetchone()
    if state is None or state["state"] != RecoveryState.RECOVERY.value:
        return None
    held = conn.execute(
        "SELECT 1 FROM recovery_holds WHERE owner_id = ? AND scope = ? AND scope_id = ?"
        " AND released_at IS NULL LIMIT 1",
        (owner_id, HoldScope.CONNECTION.value, connection_id),
    ).fetchone()
    if held is None:
        return None
    return PaError(
        ErrorCategory.KNOWN_NOT_SENT,
        "the instance is in recovery: the owner must release the target connection before this "
        "action can send; nothing was sent",
    )


def approval_expired_by_recovery(conn: sqlite3.Connection, owner_id: str, action_id: str) -> bool:
    """True when recovery expired this action's restored approval. Stays true after release:
    an approval is one-use, so it cannot be renewed on the same action."""
    return (
        conn.execute(
            "SELECT 1 FROM recovery_action_holds WHERE owner_id = ? AND action_id = ?"
            " AND approval_expired = 1 LIMIT 1",
            (owner_id, action_id),
        ).fetchone()
        is not None
    )


# --- the service ----------------------------------------------------------------------------


class RecoveryService:
    def __init__(self, db: Database) -> None:
        self._db = db

    # Identity ----------------------------------------------------------------------------

    def verify_identity(self, *, existing: bool, now: datetime) -> bool:
        """Compare the database's instance ID with its `<name>.instance.id` file; enter recovery
        with reason `unverified_copy` when they disagree. Returns True when recovery was entered.

        `existing` says the database file was there before this open. A new database takes the
        ID of a leftover identity file or makes one. A database that predates migration 015 has
        no ID and no file: it is adopted, since nothing exists to compare. After a detection the
        pair is rebound to a fresh ID so the copy no longer matches the original and the next
        open does not enter recovery again.

        The file is read, compared and rewritten inside the writer transaction: another process
        opening the same copy waits for the lock and then finds the rebound pair, so a copy
        enters recovery once. (A small local file write inside the transaction is deliberate;
        writing it after the commit would let the second process see a new ID in the database
        and the old file.) The file is written before the commit: a crash between the two leaves
        a mismatch, which fails safe by entering recovery again.
        """
        with self._db.reader() as conn:
            if not _has_recovery_schema(conn):
                # `open_store` always migrates to the newest schema, so this is only a test that
                # pins an older migration list to build a legacy database. Nothing to compare.
                return False
        id_file = instance_file(self._db.path)
        with self._db.writer.transaction() as conn:
            file_id = _read_id(id_file)
            row = conn.execute("SELECT instance_id FROM instance_identity").fetchone()
            db_id = None if row is None else row["instance_id"]
            if db_id is not None and db_id == file_id:
                return False
            entered = False
            if not existing:
                new_id = file_id or _new_instance_id()
            else:
                new_id = _new_instance_id()
                adopt = db_id is None and not id_file.exists()
                if not adopt:
                    _enter_in(conn, RecoveryReason.UNVERIFIED_COPY, now)
                    entered = True
            conn.execute(
                "INSERT INTO instance_identity (singleton, instance_id, created_at)"
                " VALUES (1, ?, ?) ON CONFLICT (singleton) DO UPDATE SET"
                " instance_id = excluded.instance_id, created_at = excluded.created_at",
                (new_id, to_text(now)),
            )
            if file_id != new_id:
                _write_id(id_file, new_id)
        return entered

    def rotate_identity(self, now: datetime) -> str:
        """Give this database a new instance ID, in the database and in its identity file.

        Restore calls it so a restored database is never the instance its snapshot came from:
        without it, a snapshot restored into the directory it was taken from would carry the
        ID the folder's file already holds, and `verify_identity` could not tell it from the
        live database (the same-directory gap). Same ordering as `verify_identity`: the file is
        written before the commit, so a crash leaves a mismatch, which fails safe."""
        id_file = instance_file(self._db.path)
        new_id = _new_instance_id()
        with self._db.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO instance_identity (singleton, instance_id, created_at)"
                " VALUES (1, ?, ?) ON CONFLICT (singleton) DO UPDATE SET"
                " instance_id = excluded.instance_id, created_at = excluded.created_at",
                (new_id, to_text(now)),
            )
            _write_id(id_file, new_id)
        return new_id

    # Entry -------------------------------------------------------------------------------

    def enter(self, reason: RecoveryReason, now: datetime) -> int:
        """Put the instance into recovery; returns the new generation."""
        with self._db.writer.transaction() as conn:
            return _enter_in(conn, reason, now)

    # Release -----------------------------------------------------------------------------

    def release(
        self, ctx: TrustedContext, scope: HoldScope, scope_id: str, now: datetime
    ) -> ReleaseResult:
        """Release every open hold on one obligation or connection. CLI only, owner only."""
        if ctx.channel is not TrustedChannel.CLI:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "only the owner's CLI can release a recovery hold"
            )
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            found = conn.execute(
                "SELECT owner_id, released_at FROM recovery_holds WHERE scope = ? AND scope_id = ?",
                (scope.value, scope_id),
            ).fetchall()
            if not found:
                raise PaError(ErrorCategory.INVALID_INPUT, "no recovery hold for this scope")
            mine = [r for r in found if r["owner_id"] == ctx.owner_id]
            if not mine:
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED, "this recovery hold belongs to another owner"
                )
            if all(r["released_at"] is not None for r in mine):
                raise PaError(ErrorCategory.INVALID_INPUT, "the hold is already released")
            cursor = conn.execute(
                "UPDATE recovery_holds SET released_at = ?, released_by_channel = ?"
                " WHERE owner_id = ? AND scope = ? AND scope_id = ? AND released_at IS NULL",
                (stamp, ctx.channel.value, ctx.owner_id, scope.value, scope_id),
            )
            released = cursor.rowcount
            remaining = conn.execute(
                "SELECT COUNT(*) FROM recovery_holds WHERE released_at IS NULL"
            ).fetchone()[0]
            if remaining == 0:
                conn.execute(
                    "UPDATE recovery_state SET state = ? WHERE singleton = 1",
                    (RecoveryState.NORMAL.value,),
                )
            _release_cleared_actions(conn, stamp, normal=remaining == 0)
            state = RecoveryState.NORMAL if remaining == 0 else RecoveryState.RECOVERY
        return ReleaseResult(scope=scope, scope_id=scope_id, released=released, state=state)

    # Reads -------------------------------------------------------------------------------

    def is_recovering(self) -> bool:
        with self._db.reader() as conn:
            return _state_row(conn)["state"] == RecoveryState.RECOVERY.value

    def status(self, ctx: TrustedContext) -> RecoveryStatus:
        with self._db.reader() as conn:
            state = _state_row(conn)

            def one(sql: str) -> int:
                return conn.execute(sql, (ctx.owner_id,)).fetchone()[0]

            return RecoveryStatus(
                state=RecoveryState(state["state"]),
                reason=None if state["reason"] is None else RecoveryReason(state["reason"]),
                generation=state["recovery_generation"],
                holds_open=one(
                    "SELECT COUNT(*) FROM recovery_holds WHERE owner_id = ? AND released_at IS NULL"
                ),
                holds_released=one(
                    "SELECT COUNT(*) FROM recovery_holds WHERE owner_id = ?"
                    " AND released_at IS NOT NULL"
                ),
                approvals_expired=one(
                    "SELECT COUNT(*) FROM recovery_action_holds WHERE owner_id = ?"
                    " AND approval_expired = 1"
                ),
                actions_held=one(
                    "SELECT COUNT(*) FROM recovery_action_holds WHERE owner_id = ?"
                    " AND released_at IS NULL"
                ),
                leases_cleared=state["leases_cleared"],
                notices_skipped=one(
                    "SELECT COUNT(*) FROM recovery_skipped_notices WHERE owner_id = ?"
                ),
            )

    def open_holds(self, ctx: TrustedContext) -> tuple[OpenHold, ...]:
        with self._db.reader() as conn:
            found = conn.execute(
                "SELECT scope, scope_id, recovery_generation FROM recovery_holds"
                " WHERE owner_id = ? AND released_at IS NULL"
                " ORDER BY scope, scope_id, recovery_generation",
                (ctx.owner_id,),
            ).fetchall()
        return tuple(
            OpenHold(HoldScope(r["scope"]), r["scope_id"], r["recovery_generation"]) for r in found
        )

    # Notice gate -------------------------------------------------------------------------

    def skip_due_reminders(self, ctx: TrustedContext, now: datetime) -> int | None:
        """The reminder notice gate. None while the instance is normal (deliver as usual).
        In recovery it records every due reminder job as skipped (once per generation) and
        returns how many are due. The jobs stay pending, so after release they are evaluated
        normally; nothing is leased and nothing is sent."""
        if not self.is_recovering():
            return None
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            state = _state_row(conn)
            if state["state"] != RecoveryState.RECOVERY.value:
                return None
            due = conn.execute(
                "SELECT job_id FROM jobs WHERE owner_id = ? AND kind = 'obligation_reminder'"
                " AND ((state = 'pending' AND run_at <= ?)"
                " OR (state = 'leased' AND lease_until <= ?))",
                (ctx.owner_id, stamp, stamp),
            ).fetchall()
            for job in due:
                conn.execute(
                    "INSERT OR IGNORE INTO recovery_skipped_notices"
                    " (owner_id, job_id, recovery_generation, skipped_at) VALUES (?, ?, ?, ?)",
                    (ctx.owner_id, job["job_id"], state["recovery_generation"], stamp),
                )
            return len(due)


# --- internals ------------------------------------------------------------------------------


def _has_recovery_schema(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'instance_identity'"
        ).fetchone()
        is not None
    )


def _state_row(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT * FROM recovery_state WHERE singleton = 1").fetchone()


def _new_instance_id() -> str:
    return uuid.uuid4().hex


def _read_id(path: Path) -> str | None:
    """The ID in the file, or None when it is missing, unreadable or malformed (a malformed
    file never matches a database, so it is treated like a difference)."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _INSTANCE_ID.fullmatch(text) else None


def instance_file(db_path: Path) -> Path:
    """The identity file of one database, next to it: `pa.db` has `pa.db.instance.id`."""
    return db_path.with_name(db_path.name + INSTANCE_FILE_SUFFIX)


def _write_id(path: Path, instance_id: str) -> None:
    """Replace the file atomically: a uniquely named temp file, flushed and fsynced, then
    renamed over the target, so a crash never leaves a half-written ID and two writers never
    share a temp file."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write((instance_id + "\n").encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def _enter_in(conn: sqlite3.Connection, reason: RecoveryReason, now: datetime) -> int:
    stamp = to_text(now)
    generation = _state_row(conn)["recovery_generation"] + 1
    conn.execute(
        "UPDATE recovery_state SET recovery_generation = ?, state = ?, reason = ?, entered_at = ?"
        " WHERE singleton = 1",
        (generation, RecoveryState.RECOVERY.value, reason.value, stamp),
    )

    # Restored approvals. A ready action keeps its state; its approval is marked dead. An action
    # still awaiting approval carries a restored nonce, so it expires.
    conn.execute(
        "INSERT OR IGNORE INTO recovery_action_holds (owner_id, action_id, recovery_generation,"
        " prior_state, approval_expired, open_attempt, obligation_id, connection_id, created_at,"
        " released_at)"
        " SELECT a.owner_id, a.action_id, :gen, a.state,"
        " a.state = 'awaiting_approval' OR (a.state IN ('ready', 'known_not_sent') AND EXISTS ("
        "   SELECT 1 FROM approval_decisions d WHERE d.owner_id = a.owner_id"
        "   AND d.action_id = a.action_id AND d.decision = 'approve')),"
        " EXISTS (SELECT 1 FROM dispatch_attempts t WHERE t.owner_id = a.owner_id"
        "   AND t.action_id = a.action_id AND t.outcome IS NULL),"
        " a.obligation_id, o.connection_id, :now,"
        " CASE WHEN a.state = 'awaiting_approval' THEN :now END"
        " FROM actions a LEFT JOIN obligations o ON o.owner_id = a.owner_id"
        " AND o.obligation_id = a.obligation_id"
        " WHERE a.state IN ('awaiting_approval', 'ready', 'dispatching', 'known_not_sent')",
        {"gen": generation, "now": stamp},
    )
    conn.execute(
        "UPDATE actions SET state = 'expired', updated_at = ? WHERE state = 'awaiting_approval'",
        (stamp,),
    )

    # A lease belonged to the snapshot's process, which is not running: hand the job back.
    # Nothing else about jobs changes. Triage and context are read-only, and a reminder job
    # stays pending behind the notice gate until the owner has reviewed its scope.
    cleared = conn.execute(
        "UPDATE jobs SET state = 'pending', lease_owner = NULL, lease_until = NULL"
        " WHERE state = 'leased'"
    ).rowcount
    conn.execute(
        "UPDATE recovery_state SET leases_cleared = leases_cleared + ? WHERE singleton = 1",
        (cleared,),
    )

    conn.execute(
        "INSERT OR IGNORE INTO recovery_holds (owner_id, scope, scope_id, recovery_generation,"
        " created_at) SELECT owner_id, 'obligation', obligation_id, ?, ? FROM obligations"
        " WHERE state NOT IN ('closed', 'cancelled')",
        (generation, stamp),
    )
    conn.execute(
        "INSERT OR IGNORE INTO recovery_holds (owner_id, scope, scope_id, recovery_generation,"
        " created_at) SELECT owner_id, 'connection', connection_id, ?, ? FROM connections"
        " WHERE state <> 'forgotten' AND provider <> ?",  # the interface identity holds no review
        (generation, stamp, LOCAL_OWNER_PROVIDER),
    )
    open_holds = conn.execute(
        "SELECT COUNT(*) FROM recovery_holds WHERE released_at IS NULL"
    ).fetchone()[0]
    if open_holds == 0:
        # Nothing for the owner to review: a recovery with no hold could never be released.
        # The fence is still logged (generation, reason, expired approvals).
        conn.execute("UPDATE recovery_state SET state = 'normal' WHERE singleton = 1")
        _release_cleared_actions(conn, stamp, normal=True)
    return generation


def _release_cleared_actions(conn: sqlite3.Connection, stamp: str, *, normal: bool) -> None:
    """An action hold ends when every scope it depends on is released. An action without an
    obligation depends on the instance as a whole."""
    conn.execute(
        "UPDATE recovery_action_holds SET released_at = ? WHERE released_at IS NULL"
        " AND (obligation_id IS NOT NULL OR ?)"
        " AND NOT EXISTS (SELECT 1 FROM recovery_holds h WHERE h.owner_id = recovery_action_holds"
        "   .owner_id AND h.scope = 'obligation' AND h.scope_id = recovery_action_holds"
        "   .obligation_id AND h.released_at IS NULL)"
        " AND NOT EXISTS (SELECT 1 FROM recovery_holds h WHERE h.owner_id = recovery_action_holds"
        "   .owner_id AND h.scope = 'connection' AND h.scope_id = recovery_action_holds"
        "   .connection_id AND h.released_at IS NULL)",
        (stamp, 1 if normal else 0),
    )
