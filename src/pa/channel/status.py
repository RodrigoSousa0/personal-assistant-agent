"""Read-only queries behind the owner commands `/status`, `/tasks` and `/why` (D3.5).

Everything here returns counts, identifiers and timestamps. No query selects a message body,
a payload, a preview, a nonce, a cursor token or a provider principal, so a reply built from
these records cannot leak them. Every query filters by the trusted owner; another owner's rows
look absent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pa.core.ids import ActionId, ConnectionId, FactId
from pa.core.models import (
    ActionState,
    ConnectionState,
    FactReceipt,
    JobState,
    ObligationState,
    TrustedContext,
)
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.obligations.service import is_open

# Actions the owner may still have to act on or wait for. `unknown` stays in the list: it never
# retries on its own, so the owner needs to see it.
PENDING_ACTION_STATES = (
    ActionState.PROPOSED,
    ActionState.AWAITING_APPROVAL,
    ActionState.READY,
    ActionState.DISPATCHING,
    ActionState.UNKNOWN,
)


@dataclass(frozen=True, slots=True)
class ConnectionStatus:
    connection_id: ConnectionId
    state: ConnectionState
    generation: int
    last_published_at: datetime | None


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    connections: tuple[ConnectionStatus, ...]
    pending_jobs: int
    leased_jobs: int
    open_obligations: int
    awaiting_approval: int
    unknown_actions: int
    # Approvals still in `awaiting_approval` whose window has passed: nothing can approve them
    # any more, so they are counted apart and never shown as waiting.
    expired_approvals: int = 0


def read_status(store: Store, ctx: TrustedContext, now: datetime) -> StatusSnapshot:
    open_states = tuple(state.value for state in _open_obligation_states())
    marks = ",".join("?" for _ in open_states)
    with store.db.reader() as conn:
        # One snapshot, so the counts agree with each other.
        conn.execute("BEGIN")
        connections = conn.execute(
            "SELECT c.connection_id, c.state, c.generation,"
            " (SELECT MAX(s.published_at) FROM source_cursors s"
            "  WHERE s.owner_id = c.owner_id AND s.connection_id = c.connection_id) AS published"
            " FROM connections c WHERE c.owner_id = ? ORDER BY c.connection_id",
            (ctx.owner_id,),
        ).fetchall()
        jobs = dict(
            conn.execute(
                "SELECT state, COUNT(*) FROM jobs WHERE owner_id = ? AND state IN (?, ?)"
                " GROUP BY state",
                (ctx.owner_id, JobState.PENDING.value, JobState.LEASED.value),
            ).fetchall()
        )
        obligations = conn.execute(
            f"SELECT COUNT(*) FROM obligations WHERE owner_id = ? AND state IN ({marks})",  # noqa: S608 - placeholders only
            (ctx.owner_id, *open_states),
        ).fetchone()[0]
        actions = dict(
            conn.execute(
                "SELECT state, COUNT(*) FROM actions WHERE owner_id = ? AND state IN (?, ?)"
                " AND (state <> ? OR expires_at > ?) GROUP BY state",
                (
                    ctx.owner_id,
                    ActionState.AWAITING_APPROVAL.value,
                    ActionState.UNKNOWN.value,
                    ActionState.AWAITING_APPROVAL.value,
                    to_text(now),
                ),
            ).fetchall()
        )
        expired = conn.execute(
            "SELECT COUNT(*) FROM actions WHERE owner_id = ? AND state = ? AND expires_at <= ?",
            (ctx.owner_id, ActionState.AWAITING_APPROVAL.value, to_text(now)),
        ).fetchone()[0]
    return StatusSnapshot(
        connections=tuple(
            ConnectionStatus(
                connection_id=ConnectionId(row["connection_id"]),
                state=ConnectionState(row["state"]),
                generation=row["generation"],
                last_published_at=None if row["published"] is None else from_text(row["published"]),
            )
            for row in connections
        ),
        pending_jobs=jobs.get(JobState.PENDING.value, 0),
        leased_jobs=jobs.get(JobState.LEASED.value, 0),
        open_obligations=obligations,
        awaiting_approval=actions.get(ActionState.AWAITING_APPROVAL.value, 0),
        unknown_actions=actions.get(ActionState.UNKNOWN.value, 0),
        expired_approvals=expired,
    )


def _open_obligation_states() -> tuple[ObligationState, ...]:
    return tuple(state for state in ObligationState if is_open(state))


def pending_actions(
    store: Store, ctx: TrustedContext, obligation_id: str, now: datetime
) -> tuple[tuple[ActionId, ActionState], ...]:
    """Actions pinned to this obligation that are not finished, in creation order. An approval
    whose window has passed is not waiting any more and is left out."""
    marks = ",".join("?" for _ in PENDING_ACTION_STATES)
    with store.db.reader() as conn:
        found = conn.execute(
            f"SELECT action_id, state FROM actions WHERE owner_id = ? AND obligation_id = ?"  # noqa: S608 - placeholders only
            f" AND state IN ({marks}) AND (state <> ? OR expires_at > ?)"
            f" ORDER BY created_at, action_id",
            (
                ctx.owner_id,
                obligation_id,
                *(s.value for s in PENDING_ACTION_STATES),
                ActionState.AWAITING_APPROVAL.value,
                to_text(now),
            ),
        ).fetchall()
    return tuple((ActionId(row["action_id"]), ActionState(row["state"])) for row in found)


def fact_slot_revision(store: Store, ctx: TrustedContext, subject_id: str, predicate: str) -> int:
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT revision FROM fact_slots WHERE owner_id = ? AND subject_id = ?"
            " AND predicate = ?",
            (ctx.owner_id, subject_id, predicate),
        ).fetchone()
    return 0 if row is None else row["revision"]


def recorded_feedback(store: Store, ctx: TrustedContext, feedback_key: str) -> FactReceipt | None:
    """The content-free receipt of an earlier feedback with this key, if there is one."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT fact_id, fact_revision FROM feedback_receipts WHERE owner_id = ?"
            " AND feedback_key = ?",
            (ctx.owner_id, feedback_key),
        ).fetchone()
    if row is None:
        return None
    return FactReceipt(fact_id=FactId(row["fact_id"]), revision=row["fact_revision"])


def stored_event_identity(
    store: Store, ctx: TrustedContext, event_id: str
) -> tuple[str, datetime] | None:
    """The content hash and observation time of a stored event, or None. Never its text."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT content_hash, observed_at FROM source_events WHERE owner_id = ?"
            " AND event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
    if row is None:
        return None
    return row["content_hash"], from_text(row["observed_at"])
