"""Read-only queries behind the owner commands `/status`, `/tasks` and `/why` (D3.5).

Everything here returns counts, identifiers and timestamps. No query selects a message body,
a payload, a preview, a nonce, a cursor token or a provider principal, so a reply built from
these records cannot leak them. Every query filters by the trusted owner; another owner's rows
look absent.
"""

from __future__ import annotations

import zoneinfo
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from pa.channel.owner_text import label
from pa.core.clock import OWNER_TIMEZONE
from pa.core.ids import ActionId, ConnectionId, FactId
from pa.core.models import (
    LOCAL_OWNER_PROVIDER,
    ActionState,
    ConnectionState,
    FactReceipt,
    JobState,
    ObligationState,
    TrustedContext,
)
from pa.core.results import ErrorCategory
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.db.sync import COVERAGE_GAP_PREFIX, DELETE_REJECT_PREFIX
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


# The supervisor's one-time tidy of tasks made from old messages leaves this standing note in its
# health lines (counts only); `john status` and `/status` show it for that run and no later one.
TIDIED_NOTE = "tidied"


# The prune pass leaves this one when it closes suggestions nobody answered (counts only).
CLOSED_NOTE = "closed"


def closed_text(count: int, language: str | None = None) -> str:
    return label("closed_unanswered", language).format(n=count)


def tidied_text(count: int, language: str | None = None) -> str:
    return label("tidied_old_tasks", language).format(n=count)


@dataclass(frozen=True, slots=True)
class ConnectionStatus:
    connection_id: ConnectionId
    state: ConnectionState
    generation: int
    last_published_at: datetime | None
    # Open (not released) quarantined revisions and when the oldest was first seen (D3.9).
    # Counts and a time only; never an identifier of the poison item, let alone its content.
    # These count poison items only; the two kinds below are not poison and have their own line.
    quarantined: int = 0
    oldest_gap_at: datetime | None = None
    # A rebuild stopped at the batch cap: older items were not ingested (D3.20b).
    coverage_gaps: int = 0
    # Deletes (a cancelled event, a revoked message) that could not be applied (D3.20b).
    unapplied_deletes: int = 0
    # Longest current run of failed syncs across the connection's queries, and its category.
    sync_failures: int = 0
    last_failure: ErrorCategory | None = None
    # When the supervisor reads the failing query again (its backoff), if one is pending.
    next_due_at: datetime | None = None


def sync_detail(connection: ConnectionStatus, now: datetime) -> str:
    """The extra `/status` text for one source: empty for a healthy source with no gaps."""
    parts: list[str] = []
    if connection.sync_failures and connection.last_failure is not None:
        parts.append(f"sync failing ({connection.last_failure.value} x{connection.sync_failures})")
    if connection.quarantined and connection.oldest_gap_at is not None:
        age = age_text(now - connection.oldest_gap_at)
        parts.append(f"{connection.quarantined} quarantined, oldest gap {age}")
    if connection.unapplied_deletes:
        many = connection.unapplied_deletes > 1
        parts.append(
            f"{connection.unapplied_deletes} {'deletes' if many else 'delete'} not applied"
        )
    if connection.coverage_gaps:
        parts.append("older mail not ingested (rebuild cap reached)")
    return "".join(f", {part}" for part in parts)


def age_text(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    for unit, size in (("d", 86_400), ("h", 3_600), ("min", 60)):
        if seconds >= size:
            return f"{seconds // size} {unit}"
    return f"{seconds} s"


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    connections: tuple[ConnectionStatus, ...]
    pending_jobs: int
    leased_jobs: int
    open_obligations: int
    awaiting_approval: int
    # `unknown` actions John can still check against the provider.
    unknown_actions: int
    # Approvals still in `awaiting_approval` whose window has passed: nothing can approve them
    # any more, so they are counted apart and never shown as waiting.
    expired_approvals: int = 0
    # `unknown` actions nothing can look up (a Telegram notice, or an action whose content was
    # erased): the owner checks them by hand, and the reconciler never asks about them.
    unknown_by_hand: int = 0


# The `unknown` actions that no provider lookup can resolve: the Bot API cannot list a bot's sent
# messages, and an erased payload has nothing to compare a record with. One definition, used by
# the count shown to the owner and by the reconciler's choice of what to ask.
UNCHECKABLE_ACTION_SQL = "(capability = 'notify_owner' OR payload_json IS NULL OR redacted = 1)"


def read_status(store: Store, ctx: TrustedContext, now: datetime) -> StatusSnapshot:
    open_states = tuple(state.value for state in _open_obligation_states())
    marks = ",".join("?" for _ in open_states)
    with store.db.reader() as conn:
        # One snapshot, so the counts agree with each other.
        conn.execute("BEGIN")
        connections = conn.execute(
            "SELECT c.connection_id, c.state, c.generation,"
            " (SELECT MAX(s.published_at) FROM source_cursors s"
            "  WHERE s.owner_id = c.owner_id AND s.connection_id = c.connection_id) AS published,"
            " (SELECT COUNT(*) FROM sync_quarantine q WHERE q.owner_id = c.owner_id"
            "  AND q.connection_id = c.connection_id AND q.released_at IS NULL"
            "  AND q.provider_id NOT LIKE ? AND q.revision NOT LIKE ?) AS quarantined,"
            " (SELECT MIN(q.first_seen_at) FROM sync_quarantine q WHERE q.owner_id = c.owner_id"
            "  AND q.connection_id = c.connection_id AND q.released_at IS NULL"
            "  AND q.provider_id NOT LIKE ? AND q.revision NOT LIKE ?) AS oldest_gap,"
            " (SELECT COUNT(*) FROM sync_quarantine q WHERE q.owner_id = c.owner_id"
            "  AND q.connection_id = c.connection_id AND q.released_at IS NULL"
            "  AND q.provider_id LIKE ?) AS coverage_gaps,"
            " (SELECT COUNT(*) FROM sync_quarantine q WHERE q.owner_id = c.owner_id"
            "  AND q.connection_id = c.connection_id AND q.released_at IS NULL"
            "  AND q.revision LIKE ?) AS unapplied_deletes,"
            " (SELECT t.consecutive_failures FROM source_sync_state t WHERE t.owner_id = c.owner_id"
            "  AND t.connection_id = c.connection_id"
            "  ORDER BY t.consecutive_failures DESC, t.query_fingerprint LIMIT 1) AS failures,"
            " (SELECT t.last_failure_category FROM source_sync_state t"
            "  WHERE t.owner_id = c.owner_id AND t.connection_id = c.connection_id"
            "  ORDER BY t.consecutive_failures DESC, t.query_fingerprint LIMIT 1) AS failure_kind,"
            " (SELECT t.next_due_at FROM source_sync_state t"
            "  WHERE t.owner_id = c.owner_id AND t.connection_id = c.connection_id"
            "  ORDER BY t.consecutive_failures DESC, t.query_fingerprint LIMIT 1) AS next_due"
            # The local owner connection is the interface, not a source (H1a-2).
            " FROM connections c WHERE c.owner_id = ? AND c.provider <> ? AND c.state <> ?"
            " ORDER BY c.connection_id",
            (
                f"{COVERAGE_GAP_PREFIX}%",
                f"{DELETE_REJECT_PREFIX}%",
                f"{COVERAGE_GAP_PREFIX}%",
                f"{DELETE_REJECT_PREFIX}%",
                f"{COVERAGE_GAP_PREFIX}%",
                f"{DELETE_REJECT_PREFIX}%",
                ctx.owner_id,
                LOCAL_OWNER_PROVIDER,
                ConnectionState.FORGOTTEN.value,  # forgotten ones are hidden, as in the repository
            ),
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
        by_hand = conn.execute(
            "SELECT COUNT(*) FROM actions WHERE owner_id = ? AND state = ?"  # noqa: S608 - fixed fragment
            f" AND {UNCHECKABLE_ACTION_SQL}",
            (ctx.owner_id, ActionState.UNKNOWN.value),
        ).fetchone()[0]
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
                quarantined=row["quarantined"],
                oldest_gap_at=None if row["oldest_gap"] is None else from_text(row["oldest_gap"]),
                coverage_gaps=row["coverage_gaps"],
                unapplied_deletes=row["unapplied_deletes"],
                sync_failures=row["failures"] or 0,
                last_failure=None
                if row["failure_kind"] is None
                else ErrorCategory(row["failure_kind"]),
                next_due_at=None if row["next_due"] is None else from_text(row["next_due"]),
            )
            for row in connections
        ),
        pending_jobs=jobs.get(JobState.PENDING.value, 0),
        leased_jobs=jobs.get(JobState.LEASED.value, 0),
        open_obligations=obligations,
        awaiting_approval=actions.get(ActionState.AWAITING_APPROVAL.value, 0),
        unknown_actions=actions.get(ActionState.UNKNOWN.value, 0) - by_hand,
        unknown_by_hand=by_hand,
        expired_approvals=expired,
    )


def week_start(now: datetime) -> datetime:
    """The UTC instant the owner's last seven days began: local midnight six days before today,
    so the window follows the owner's calendar through a daylight-saving change."""
    tz = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    first = now.astimezone(tz).date() - timedelta(days=6)
    return datetime.combine(first, time.min, tzinfo=tz).astimezone(UTC)


def model_runs_week(
    store: Store, ctx: TrustedContext, now: datetime, hosted_model: str
) -> tuple[int, int]:
    """`(runs, runs on the hosted model)` over the owner's last seven days. The provider is told
    from the run's model, as the app's daily line does; counts only, never a prompt."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(model_id = ?), 0) FROM runs"
            " WHERE owner_id = ? AND started_at >= ? AND started_at <= ?",
            (hosted_model, ctx.owner_id, to_text(week_start(now)), to_text(now)),
        ).fetchone()
    return row[0], row[1]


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
