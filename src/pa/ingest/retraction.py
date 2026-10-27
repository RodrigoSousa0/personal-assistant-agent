"""Retraction: what a provider delete does (AD-27 owner decision 2; H-6).

A delete or revoke says the provider object is gone. The assistant keeps the text and the history
(only the owner's forget or erase deletes text), but it must never retrieve or use the retracted
revisions again, and work built on them must not go on unattended:

1. every other stored revision of the object gets a `source_retractions` row. Retrieval, the chunk
   index, evidence validation, context building and triage windows exclude such events, and the
   migration's trigger drops their derived index rows;
2. a triage job still pending for a retracted event is cancelled;
3. an open obligation whose evidence cites a retracted revision moves to `waiting_user` (the
   existing "needs the owner" state) with the reason `source_retracted`, through the same
   `obligation_events` history as every other transition, and its reminders are cancelled;
4. a pending action (`proposed`, `awaiting_approval`, `ready`) whose obligation was flagged or
   whose evidence cites a retracted revision is cancelled through the gateway's compare-and-set
   `set_state`. An action that was dispatched, or whose outcome is unknown or retryable
   (`dispatching`, `known_not_sent`, `unknown`, `confirmed`), is never touched: the provider may
   already have acted, and the outcome belongs to the receipt path.

It runs inside the writer transaction that records the delete (see `EventRepository`), so the head,
the retraction and the dependents commit together or not at all, and the window in which retracted
text could still be retrieved or acted on does not exist. It is deterministic SQL and records: no
model, network or file I/O. It is idempotent: only revisions that were not yet retracted drive
effects, so a repeated delete changes nothing, and `source_retractions` and `retraction_effects`
primary keys back that up.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection

from pa.actions.proposals import action_from_row, set_state
from pa.core.ids import ActionId, EventId, JobId, ObligationId, OwnerId
from pa.core.models import (
    ActionState,
    EventKind,
    JobKind,
    JobState,
    ObligationState,
    RetractionResult,
    SourceEvent,
    TransitionCommand,
    TrustedContext,
)
from pa.db.codec import event_from_row, to_text
from pa.db.obligations import ObligationRepository, obligation_from_row
from pa.db.store import Store

RETRACTION_REASON = "source_retracted"
# States in which nothing has left the building yet. `known_not_sent` is a failed attempt that
# the gateway may retry on the owner's say-so, so it is a dispatched action for this purpose.
CANCELLABLE_ACTION_STATES = (
    ActionState.PROPOSED,
    ActionState.AWAITING_APPROVAL,
    ActionState.READY,
)
_CLOSED = (ObligationState.CLOSED.value, ObligationState.CANCELLED.value)


def delete_binds(
    delete_author: str,
    target_author: str | None,
    target_from_me: bool,
    target_principal: str,
) -> bool:
    """Whether a chat delete sent by `delete_author` may retract a revision.

    Only the author can delete a message, so the sender of the delete must be the revision's
    author. A revision written from the owner's own account (`from_me`) has the connection's
    principal as its author. A revision with no known author is never bound (fail safe). Group
    admin revokes are therefore ignored.
    """
    return delete_author == target_author or (target_from_me and delete_author == target_principal)


def retract_object_in(
    conn: sqlite3.Connection, delete: SourceEvent, *, sweep: bool = False
) -> RetractionResult:
    """Retract the earlier revisions of `delete`'s object and handle their dependents, inside
    the caller's writer transaction. `delete` is already stored and is the object's head.

    Only revisions retracted by this call drive effects, which makes a repeated delete a no-op.
    `sweep` instead considers every retracted revision of the object, for the catch-up of
    deletes stored before migration 019 (their retraction rows came from the migration, which
    could not touch obligations or actions); effects already recorded are skipped by key.
    """
    owner, at = delete.owner_id, delete.observed_at
    # A delete with a sender retracts only that sender's revisions (`delete_binds`, in SQL).
    by_author = (
        ""
        if delete.author_handle is None
        else " AND (e.author_handle = ? OR (e.from_me = 1 AND e.provider_principal = ?))"
    )
    author_params = (
        () if delete.author_handle is None else (delete.author_handle, delete.author_handle)
    )
    rows = conn.execute(
        "SELECT e.event_id FROM source_events e WHERE e.owner_id = ? AND e.connection_id = ?"  # noqa: S608 - by_author is one of two fixed fragments
        " AND e.provider_id = ? AND e.event_kind <> ? AND e.event_id <> ?"
        " AND NOT EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
        " AND r.event_id = e.event_id)" + by_author + " ORDER BY e.seq",
        (
            owner,
            delete.connection_id,
            delete.provider_id,
            EventKind.DELETE.value,
            delete.event_id,
            *author_params,
        ),
    ).fetchall()
    fresh = tuple(EventId(r["event_id"]) for r in rows)
    for event_id in fresh:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (owner, event_id, delete.event_id, to_text(at)),
        )
    scope = fresh
    if sweep:
        scope = tuple(
            EventId(r["event_id"])
            for r in conn.execute(
                "SELECT e.event_id FROM source_events e JOIN source_retractions r"
                " ON r.owner_id = e.owner_id AND r.event_id = e.event_id"
                " WHERE e.owner_id = ? AND e.connection_id = ? AND e.provider_id = ?"
                " ORDER BY e.seq",
                (owner, delete.connection_id, delete.provider_id),
            )
        )
    if not scope:
        return RetractionResult(delete_event_id=delete.event_id, provider_id=delete.provider_id)

    cancelled_jobs = _cancel_triage_jobs(conn, delete, scope)
    flagged = _flag_obligations(conn, delete, scope)
    cancelled_actions = _cancel_actions(conn, delete, scope, flagged)
    return RetractionResult(
        delete_event_id=delete.event_id,
        provider_id=delete.provider_id,
        retracted_event_ids=fresh,
        flagged_obligation_ids=flagged,
        cancelled_action_ids=cancelled_actions,
        cancelled_job_ids=cancelled_jobs,
    )


def retract_late_arrival_in(
    conn: sqlite3.Connection, event: SourceEvent, delete_event_id: EventId
) -> None:
    """A revision that arrives after its object's delete is a head it cannot replace (an edit
    published after a revoke, or an older revision delivered late). It is stored for history and
    retracted at once, so it never reaches triage or retrieval. Nothing can depend on it yet."""
    conn.execute(
        "INSERT OR IGNORE INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
        " retracted_at) VALUES (?, ?, ?, ?)",
        (event.owner_id, event.event_id, delete_event_id, to_text(event.observed_at)),
    )


def reapply_retractions(store: Store, ctx: TrustedContext) -> tuple[RetractionResult, ...]:
    """Re-run retraction for every delete head of the owner, in one transaction, and return the
    results that did something. Idempotent. It exists for databases migrated from before 019,
    whose deletes were backfilled as retractions without obligation or action effects; calling
    it again later is a safe no-op."""
    results: list[RetractionResult] = []
    with store.writer.transaction() as conn:
        rows = conn.execute(
            "SELECT e.* FROM source_heads h JOIN source_events e"
            " ON e.owner_id = h.owner_id AND e.event_id = h.event_id"
            " WHERE h.owner_id = ? AND h.event_kind = ? ORDER BY e.seq",
            (ctx.owner_id, EventKind.DELETE.value),
        ).fetchall()
        for row in rows:
            result = retract_object_in(conn, event_from_row(row), sweep=True)
            if result.flagged_obligation_ids or result.cancelled_action_ids:
                results.append(result)
    return tuple(results)


# --- dependents ------------------------------------------------------------------------------


def _record_effect(
    conn: sqlite3.Connection, delete: SourceEvent, effect: str, target_id: str
) -> bool:
    """True when this effect was not recorded before for this provider object (the first, and
    only, time it happens). Two delete events of one object (a redelivered revoke under another
    revision token) therefore never act twice on the same obligation, action or job."""
    seen = conn.execute(
        "SELECT 1 FROM retraction_effects x JOIN source_events d"
        " ON d.owner_id = x.owner_id AND d.event_id = x.retracted_by_event_id"
        " WHERE x.owner_id = ? AND x.effect = ? AND x.target_id = ?"
        " AND d.connection_id = ? AND d.provider_id = ?",
        (delete.owner_id, effect, target_id, delete.connection_id, delete.provider_id),
    ).fetchone()
    if seen is not None:
        return False
    conn.execute(
        "INSERT INTO retraction_effects (owner_id, retracted_by_event_id, effect, target_id,"
        " reason, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            delete.owner_id,
            delete.event_id,
            effect,
            target_id,
            RETRACTION_REASON,
            to_text(delete.observed_at),
        ),
    )
    return True


def _cancel_triage_jobs(
    conn: sqlite3.Connection, delete: SourceEvent, scope: Collection[EventId]
) -> tuple[JobId, ...]:
    owner = delete.owner_id
    cancelled: list[JobId] = []
    marks = ", ".join("?" for _ in scope)
    rows = conn.execute(
        "SELECT job_id FROM jobs WHERE owner_id = ? AND kind = ? AND state IN (?, ?)"  # noqa: S608 - marks holds only "?" placeholders
        f" AND source_event_id IN ({marks}) ORDER BY rowid",
        (
            owner,
            JobKind.TRIAGE_SOURCE_EVENT.value,
            JobState.PENDING.value,
            JobState.LEASED.value,
            *scope,
        ),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL WHERE job_id = ?",
            (JobState.CANCELLED.value, row["job_id"]),
        )
        if _record_effect(conn, delete, "job_cancelled", row["job_id"]):
            cancelled.append(JobId(row["job_id"]))
    return tuple(cancelled)


def _flag_obligations(
    conn: sqlite3.Connection, delete: SourceEvent, scope: Collection[EventId]
) -> tuple[ObligationId, ...]:
    """Move open obligations that cite a retracted revision to `waiting_user`.

    An obligation already waiting for the owner needs no new revision, only the record of why.
    Closed and cancelled obligations are history and are left alone.
    """
    owner, at = delete.owner_id, delete.observed_at
    flagged: list[ObligationId] = []
    wanted = set(scope)
    rows = conn.execute(
        "SELECT * FROM obligations WHERE owner_id = ? AND state NOT IN (?, ?) ORDER BY rowid",
        (owner, *_CLOSED),
    ).fetchall()
    for row in rows:
        # Cheap text test before parsing: an event ID is an opaque token inside the JSON.
        if not any(event_id in row["evidence_json"] for event_id in wanted):
            continue
        obligation = obligation_from_row(row)
        if not any(ref.source_event_id in wanted for ref in obligation.evidence):
            continue
        if not _record_effect(conn, delete, "obligation_flagged", obligation.obligation_id):
            continue
        if obligation.state is not ObligationState.WAITING_USER:
            moved = obligation.transitioned(
                TransitionCommand(
                    obligation_id=obligation.obligation_id,
                    expected_revision=obligation.revision,
                    to_state=ObligationState.WAITING_USER,
                    reason=RETRACTION_REASON,
                    # `updated_at` never goes backwards when an old delete is applied late.
                    requested_at=max(at, obligation.updated_at),
                )
            )
            ObligationRepository.update(conn, moved, obligation.revision)
            ObligationRepository.insert_event(
                conn, moved, obligation.state, RETRACTION_REASON, None, ()
            )
            # Reminders were derived from the retracted claim.
            ObligationRepository.cancel_reminders(conn, owner, obligation.obligation_id, None)
        flagged.append(obligation.obligation_id)
    return tuple(flagged)


def _cancel_actions(
    conn: sqlite3.Connection,
    delete: SourceEvent,
    scope: Collection[EventId],
    flagged: Collection[ObligationId],
) -> tuple[ActionId, ...]:
    """Cancel pending actions that derive from the retracted text: through a flagged obligation,
    or by citing a retracted revision in their own evidence."""
    owner, at = delete.owner_id, delete.observed_at
    cancelled: list[ActionId] = []
    wanted = set(scope)
    marks = ", ".join("?" for _ in CANCELLABLE_ACTION_STATES)
    rows = conn.execute(
        "SELECT * FROM actions WHERE owner_id = ? AND state IN"  # noqa: S608 - marks holds only "?" placeholders
        f" ({marks}) ORDER BY created_at, action_id",
        (owner, *(state.value for state in CANCELLABLE_ACTION_STATES)),
    ).fetchall()
    for row in rows:
        action = action_from_row(row)
        derives = action.obligation_id in flagged or any(
            ref.source_event_id in wanted for ref in action.evidence
        )
        if not derives:
            continue
        set_state(conn, action, action.state, ActionState.CANCELLED, max(at, action.updated_at))
        _record_effect(conn, delete, "action_cancelled", action.action_id)
        cancelled.append(action.action_id)
    return tuple(cancelled)


# --- reads -----------------------------------------------------------------------------------


def retraction_result(
    conn: sqlite3.Connection, owner: OwnerId, delete_event_id: EventId
) -> RetractionResult | None:
    """What the stored delete event retracted and did, rebuilt from the tables, or None when the
    event is not a stored delete of this owner."""
    row = conn.execute(
        "SELECT provider_id, event_kind FROM source_events WHERE owner_id = ? AND event_id = ?",
        (owner, delete_event_id),
    ).fetchone()
    if row is None or row["event_kind"] != EventKind.DELETE.value:
        return None
    retracted = tuple(
        EventId(r["event_id"])
        for r in conn.execute(
            "SELECT r.event_id FROM source_retractions r JOIN source_events e"
            " ON e.owner_id = r.owner_id AND e.event_id = r.event_id"
            " WHERE r.owner_id = ? AND r.retracted_by_event_id = ? ORDER BY e.seq",
            (owner, delete_event_id),
        )
    )
    effects: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT effect, target_id FROM retraction_effects WHERE owner_id = ?"
        " AND retracted_by_event_id = ? ORDER BY rowid",
        (owner, delete_event_id),
    ):
        effects.setdefault(r["effect"], []).append(r["target_id"])
    return RetractionResult(
        delete_event_id=delete_event_id,
        provider_id=row["provider_id"],
        retracted_event_ids=retracted,
        flagged_obligation_ids=tuple(
            ObligationId(t) for t in effects.get("obligation_flagged", ())
        ),
        cancelled_action_ids=tuple(ActionId(t) for t in effects.get("action_cancelled", ())),
        cancelled_job_ids=tuple(JobId(t) for t in effects.get("job_cancelled", ())),
    )


__all__ = [
    "CANCELLABLE_ACTION_STATES",
    "RETRACTION_REASON",
    "delete_binds",
    "reapply_retractions",
    "retract_late_arrival_in",
    "retract_object_in",
    "retraction_result",
]
