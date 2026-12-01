"""Obligation repository over migration 003's `obligations`, `obligation_events`,
`obligation_links` and the reminder columns of `jobs`.

The write helpers take the caller's connection and never open a transaction: the obligation
service runs one command's reads and writes inside a single `Writer.transaction()`. The public
reads open their own short read-only connection and are scoped to the context's owner, so
another owner's rows are indistinguishable from missing ones.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from pa.core.ids import EventId, ObligationId, OwnerId
from pa.core.models import (
    ClosurePredicate,
    ConnectionState,
    EvidenceRef,
    JobKind,
    JobState,
    LinkIntent,
    LinkOutcome,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RetentionState,
    TimeWindow,
    TrustedContext,
    is_owner_authored,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.connection import Database

_EVIDENCE = TypeAdapter(tuple[EvidenceRef, ...])
_OPEN_EXCLUDED = (ObligationState.CLOSED.value, ObligationState.CANCELLED.value)


def origin_of(obligation: Obligation) -> str:
    """The `obligations.origin` value an obligation's evidence implies (migration 040): `owner`
    for a task the owner created (`is_owner_authored`), `source` for everything else."""
    return "owner" if is_owner_authored(obligation) else "source"


@dataclass(frozen=True, slots=True)
class ObligationEvent:
    """One revision of an obligation: what moved, why, from which window, on what evidence."""

    revision: int
    from_state: ObligationState | None
    to_state: ObligationState
    reason: str
    window_id: str | None
    evidence: tuple[EvidenceRef, ...]
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class ObligationRedaction:
    """Erasure of one source redacted this obligation's derived text (migration 011's trigger).

    `obligation_revision` is the revision at that moment: redaction does not bump the revision,
    so this row is the only record that the title, due label and next action were cleared."""

    obligation_revision: int
    source_event_id: EventId
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class StoredLink:
    """The single outcome recorded for a window, including 'nothing matched'."""

    intent: LinkIntent
    outcome: LinkOutcome
    obligation_id: ObligationId | None
    revision: int | None
    recorded_at: datetime


def obligation_from_row(row: sqlite3.Row) -> Obligation:
    return Obligation(
        obligation_id=ObligationId(row["obligation_id"]),
        owner_id=OwnerId(row["owner_id"]),
        creation_key=row["creation_key"],
        kind=ObligationKind(row["kind"]),
        title=row["title"],
        state=ObligationState(row["state"]),
        due=TimeWindow.model_validate_json(row["due_json"]),
        tentative=bool(row["tentative"]),
        evidence=_EVIDENCE.validate_json(row["evidence_json"]),
        revision=row["revision"],
        next_action=row["next_action"],
        closure=ClosurePredicate(row["closure"]),
        receipt_id=row["receipt_id"],
        created_at=from_text(row["created_at"]),
        updated_at=from_text(row["updated_at"]),
    )


def _link_from_row(row: sqlite3.Row) -> StoredLink:
    return StoredLink(
        intent=LinkIntent(row["intent"]),
        outcome=LinkOutcome(row["outcome"]),
        obligation_id=None if row["obligation_id"] is None else ObligationId(row["obligation_id"]),
        revision=row["revision"],
        recorded_at=from_text(row["recorded_at"]),
    )


class ObligationRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- reads inside the caller's transaction ---------------------------------------------

    @staticmethod
    def require_evidence(
        conn: sqlite3.Connection,
        command: ObligationLinkCommand,
        evidence: Sequence[EvidenceRef],
        *,
        allow_erased: bool = False,
    ) -> None:
        """Fence derivative publication against erasure and connection changes.

        This must use the same writer transaction as the obligation writes: an earlier
        check would let erasure commit between validation and publication (plan 24.8).
        Missing and foreign-owner evidence are indistinguishable to the caller.

        `allow_erased` lets an *erased* source pass the retention check and nothing else; the
        revision, provider, chat, connection state and generation checks still apply. Only the
        cancellation of an obligation whose own support was erased uses it: cancelling removes
        work and cannot bring erased content back, whereas linking or reopening would.
        """
        for ref in evidence:
            row = conn.execute(
                "SELECT e.retention, e.revision, e.provider_id, e.connection_id, e.resource_id,"
                " e.connection_generation, c.state, c.generation, EXISTS (SELECT 1 FROM"
                " source_retractions r WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)"
                " AS retracted FROM source_events e"
                " JOIN connections c ON c.owner_id = e.owner_id"
                " AND c.connection_id = e.connection_id WHERE e.owner_id = ? AND e.event_id = ?",
                (command.owner_id, ref.source_event_id),
            ).fetchone()
            erased = row is not None and row["retention"] == RetentionState.ERASED.value
            if row is None or (
                row["retention"] != RetentionState.RETAINED.value and not (allow_erased and erased)
            ):
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "supporting evidence is unavailable"
                )
            # A revision of a deleted provider object cannot support linking or reopening; like
            # erased support, it may still be named by a cancellation, which only removes work.
            if row["retracted"] and not allow_erased:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "supporting evidence is unavailable"
                )
            if (
                row["revision"] != ref.revision
                or row["provider_id"] != ref.provider_id
                or row["connection_id"] != command.connection_id
                or row["resource_id"] != command.resource_id
            ):
                raise PaError(ErrorCategory.INVALID_INPUT, "evidence does not match its source")
            if row["state"] != ConnectionState.ACTIVE.value:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "source connection is not active")
            if row["connection_generation"] != row["generation"]:
                raise PaError(ErrorCategory.STALE_REVISION, "source connection generation changed")

    @staticmethod
    def get(conn: sqlite3.Connection, owner_id: OwnerId, obligation_id: str) -> Obligation | None:
        row = conn.execute(
            "SELECT * FROM obligations WHERE owner_id = ? AND obligation_id = ?",
            (owner_id, obligation_id),
        ).fetchone()
        return None if row is None else obligation_from_row(row)

    @staticmethod
    def by_creation_key(
        conn: sqlite3.Connection, owner_id: OwnerId, creation_key: str
    ) -> Obligation | None:
        row = conn.execute(
            "SELECT * FROM obligations WHERE owner_id = ? AND creation_key = ?",
            (owner_id, creation_key),
        ).fetchone()
        return None if row is None else obligation_from_row(row)

    @staticmethod
    def open_candidates(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        connection_id: str,
        resource_id: str,
        kind: ObligationKind,
    ) -> tuple[Obligation, ...]:
        """The owner's not-closed, not-cancelled obligations of one kind in one chat, oldest
        first, so the same chat state always gives the same order."""
        rows = conn.execute(
            "SELECT * FROM obligations WHERE owner_id = ? AND connection_id = ?"
            " AND resource_id = ? AND kind = ? AND state NOT IN (?, ?) ORDER BY rowid",
            (owner_id, connection_id, resource_id, kind.value, *_OPEN_EXCLUDED),
        ).fetchall()
        return tuple(obligation_from_row(r) for r in rows)

    @staticmethod
    def link_row(conn: sqlite3.Connection, owner_id: OwnerId, window_id: str) -> StoredLink | None:
        row = conn.execute(
            "SELECT * FROM obligation_links WHERE owner_id = ? AND window_id = ?",
            (owner_id, window_id),
        ).fetchone()
        return None if row is None else _link_from_row(row)

    @staticmethod
    def window_chat(
        conn: sqlite3.Connection, owner_id: OwnerId, window_id: str
    ) -> tuple[str, str] | None:
        """(connection_id, resource_id) of the owner's window, or None if there is none."""
        row = conn.execute(
            "SELECT connection_id, resource_id FROM conversation_windows"
            " WHERE owner_id = ? AND window_id = ?",
            (owner_id, window_id),
        ).fetchone()
        return None if row is None else (row["connection_id"], row["resource_id"])

    # --- writes inside the caller's transaction --------------------------------------------

    @staticmethod
    def insert(
        conn: sqlite3.Connection, obligation: Obligation, connection_id: str, resource_id: str
    ) -> None:
        """Write a new obligation. `origin` comes from its evidence (`origin_of`), never from a
        caller, and the database keeps it fixed from here on (migration 040)."""
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at, origin)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                obligation.obligation_id,
                obligation.owner_id,
                obligation.creation_key,
                connection_id,
                resource_id,
                obligation.kind.value,
                obligation.title,
                obligation.state.value,
                int(obligation.tentative),
                obligation.due.model_dump_json(),
                _EVIDENCE.dump_json(obligation.evidence).decode(),
                obligation.revision,
                obligation.next_action,
                obligation.closure.value,
                obligation.receipt_id,
                to_text(obligation.created_at),
                to_text(obligation.updated_at),
                origin_of(obligation),
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, obligation: Obligation, expected_revision: int) -> None:
        """Compare-and-set on the revision: a concurrent change is a typed error, not a
        silent overwrite.

        The same `UPDATE` also requires the row's stored `origin` to be the one the new evidence
        implies (`origin_of`), so an evidence change can never turn a task the owner created into
        a chat derivative or the other way round: the chat erasures select by that column
        (migration 040). When no row is written, the row is read again in this transaction: a
        revision that moved is `stale_revision` (it takes precedence), and a matching revision
        with another origin is `invalid_input`. Either way nothing is written."""
        origin = origin_of(obligation)
        cursor = conn.execute(
            "UPDATE obligations SET state = ?, tentative = ?, evidence_json = ?, revision = ?,"
            " receipt_id = ?, updated_at = ? WHERE owner_id = ? AND obligation_id = ?"
            " AND revision = ? AND origin = ?",
            (
                obligation.state.value,
                int(obligation.tentative),
                _EVIDENCE.dump_json(obligation.evidence).decode(),
                obligation.revision,
                obligation.receipt_id,
                to_text(obligation.updated_at),
                obligation.owner_id,
                obligation.obligation_id,
                expected_revision,
                origin,
            ),
        )
        if cursor.rowcount == 1:
            return
        stored = conn.execute(
            "SELECT revision, origin FROM obligations WHERE owner_id = ? AND obligation_id = ?",
            (obligation.owner_id, obligation.obligation_id),
        ).fetchone()
        if (
            stored is not None
            and stored["revision"] == expected_revision
            and stored["origin"] != origin
        ):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "an update cannot change whether the owner created the obligation",
            )
        raise PaError(ErrorCategory.STALE_REVISION, "obligation changed while being updated")

    @staticmethod
    def update_details(
        conn: sqlite3.Connection, obligation: Obligation, expected_revision: int
    ) -> None:
        """Write the owner's edit of the title or the due (AD-37: `/rename`, `/due`), with the
        same compare-and-set as `update`. These are the two columns `update` never writes, so a
        source link keeps the title and due it was created with.

        Erasure redacts the title without moving the revision (migration 010), so the revision
        alone cannot fence a title read earlier: read `obligation` in the same writer transaction
        as this write. Only the title, the due, the revision and `updated_at` are written."""
        cursor = conn.execute(
            "UPDATE obligations SET title = ?, due_json = ?, revision = ?, updated_at = ?"
            " WHERE owner_id = ? AND obligation_id = ? AND revision = ?",
            (
                obligation.title,
                obligation.due.model_dump_json(),
                obligation.revision,
                to_text(obligation.updated_at),
                obligation.owner_id,
                obligation.obligation_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "obligation changed while being updated")

    @staticmethod
    def insert_event(
        conn: sqlite3.Connection,
        obligation: Obligation,
        from_state: ObligationState | None,
        reason: str,
        window_id: str | None,
        evidence: Sequence[EvidenceRef],
    ) -> None:
        conn.execute(
            "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state,"
            " to_state, reason, window_id, evidence_json, recorded_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                obligation.owner_id,
                obligation.obligation_id,
                obligation.revision,
                None if from_state is None else from_state.value,
                obligation.state.value,
                reason,
                window_id,
                _EVIDENCE.dump_json(tuple(evidence)).decode(),
                to_text(obligation.updated_at),
            ),
        )

    @staticmethod
    def insert_link(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        window_id: str,
        intent: LinkIntent,
        outcome: LinkOutcome,
        obligation_id: str | None,
        revision: int | None,
        recorded_at: datetime,
    ) -> None:
        conn.execute(
            "INSERT INTO obligation_links (owner_id, window_id, intent, outcome, obligation_id,"
            " revision, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                owner_id,
                window_id,
                intent.value,
                outcome.value,
                obligation_id,
                revision,
                to_text(recorded_at),
            ),
        )

    @staticmethod
    def cancel_reminders(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        obligation_id: str,
        keep_revision: int | None,
    ) -> None:
        """Cancel and unlease the obligation's pending or leased reminders, except those for
        `keep_revision` (None cancels them all). Finished reminders are history and stay."""
        conn.execute(
            "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
            " WHERE owner_id = ? AND obligation_id = ? AND kind = ? AND state IN (?, ?)"
            " AND (? IS NULL OR obligation_revision IS NOT ?)",
            (
                JobState.CANCELLED.value,
                owner_id,
                obligation_id,
                JobKind.OBLIGATION_REMINDER.value,
                JobState.PENDING.value,
                JobState.LEASED.value,
                keep_revision,
                keep_revision,
            ),
        )

    @staticmethod
    def has_reminder(
        conn: sqlite3.Connection, owner_id: OwnerId, obligation_id: str, revision: int
    ) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM jobs WHERE owner_id = ? AND obligation_id = ? AND kind = ?"
                " AND obligation_revision = ?",
                (owner_id, obligation_id, JobKind.OBLIGATION_REMINDER.value, revision),
            ).fetchone()
            is not None
        )

    # --- owner-scoped reads ----------------------------------------------------------------

    def get_obligation(self, ctx: TrustedContext, obligation_id: str) -> Obligation | None:
        with self._db.reader() as conn:
            return self.get(conn, ctx.owner_id, obligation_id)

    def list_obligations(
        self,
        ctx: TrustedContext,
        state: ObligationState | None = None,
        *,
        updated_before: datetime | None = None,
    ) -> tuple[Obligation, ...]:
        """The owner's obligations in creation order, optionally only those in one state and
        only those last changed before `updated_before` (stored times compare as text)."""
        sql = "SELECT * FROM obligations WHERE owner_id = ?"
        params: list[str] = [ctx.owner_id]
        if state is not None:
            sql += " AND state = ?"
            params.append(state.value)
        if updated_before is not None:
            sql += " AND updated_at < ?"
            params.append(to_text(updated_before))
        with self._db.reader() as conn:
            rows = conn.execute(sql + " ORDER BY rowid", params).fetchall()
        return tuple(obligation_from_row(r) for r in rows)

    def history(self, ctx: TrustedContext, obligation_id: str) -> tuple[ObligationEvent, ...]:
        with self._db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM obligation_events WHERE owner_id = ? AND obligation_id = ?"
                " ORDER BY revision",
                (ctx.owner_id, obligation_id),
            ).fetchall()
        return tuple(
            ObligationEvent(
                revision=r["revision"],
                from_state=None if r["from_state"] is None else ObligationState(r["from_state"]),
                to_state=ObligationState(r["to_state"]),
                reason=r["reason"],
                window_id=r["window_id"],
                evidence=_EVIDENCE.validate_json(r["evidence_json"]),
                recorded_at=from_text(r["recorded_at"]),
            )
            for r in rows
        )

    def link_for_window(self, ctx: TrustedContext, window_id: str) -> StoredLink | None:
        with self._db.reader() as conn:
            return self.link_row(conn, ctx.owner_id, window_id)

    def redactions(
        self, ctx: TrustedContext, obligation_id: str
    ) -> tuple[ObligationRedaction, ...]:
        """When erasure redacted this obligation's text, oldest first. Another owner's
        obligation yields the same empty result as an unknown one."""
        with self._db.reader() as conn:
            rows = conn.execute(
                "SELECT obligation_revision, source_event_id, recorded_at FROM"
                " obligation_redactions WHERE owner_id = ? AND obligation_id = ?"
                " ORDER BY recorded_at, source_event_id",
                (ctx.owner_id, obligation_id),
            ).fetchall()
        return tuple(
            ObligationRedaction(
                obligation_revision=r["obligation_revision"],
                source_event_id=EventId(r["source_event_id"]),
                recorded_at=from_text(r["recorded_at"]),
            )
            for r in rows
        )


def find_ids_by_prefix(
    conn: sqlite3.Connection,
    owner_id: OwnerId,
    prefix: str,
    states: Sequence[ObligationState] | None = None,
    limit: int = 3,
) -> list[str]:
    """IDs of this owner's obligations whose ID starts with `obl_` and `prefix` (D11.10), in ID
    order, at most `limit`, optionally only in `states`. Read-only; the owner is part of the
    query, so another owner's obligation never matches. `%`, `_` and the escape character in
    `prefix` are escaped, so the caller's text is only ever literal."""
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    sql = (
        "SELECT obligation_id FROM obligations WHERE owner_id = ?"
        " AND obligation_id LIKE ? ESCAPE '\\'"
    )
    args: list[object] = [owner_id, f"obl\\_{escaped}%"]
    if states is not None:
        sql += f" AND state IN ({','.join('?' for _ in states)})"
        args.extend(state.value for state in states)
    sql += " ORDER BY obligation_id LIMIT ?"
    args.append(limit)
    return [row["obligation_id"] for row in conn.execute(sql, args).fetchall()]
