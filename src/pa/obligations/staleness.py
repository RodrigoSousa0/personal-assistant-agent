"""When a suggestion is too old to be worth the owner's attention (D3.x, 9 Nov).

The first mailbox read brings 90 days of history, and a message weeks old that mentions a date
long gone must not become a fresh task. Everything here decides on dates and types only: the
source message's own time, the resolved due, the creation time and the obligation's state. It
never reads what the text says.

- `gate_reason` is the gate at creation (triage): `stale:past_due` or `stale:old_undated`.
- `expire_unanswered` is the periodic sweep that cancels undecided proposals whose date is long
  gone.
- `tidy_stale_on_arrival` is the one-time tidy of tasks that earlier versions made from history.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import (
    ObligationState,
    SourceEvent,
    TemporalAnchor,
    TimeWindow,
    TrustedContext,
)
from pa.db.codec import event_from_row
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.memory.temporal import last_day

logger = logging.getLogger(__name__)

# How long after its date has ended an undecided suggestion stays before it tidies itself away.
# The owner asked for no outdated tasks (9 Nov): a day is enough to answer one about "today".
PROPOSAL_EXPIRY = timedelta(days=1)
# An undated suggestion nobody answered in this long is dropped.
UNDATED_PROPOSAL_MAX_AGE = timedelta(days=30)
EXPIRY_BATCH = 50

STALE_PAST_DUE = "stale:past_due"
STALE_OLD_UNDATED = "stale:old_undated"
REASON_EXPIRED = "expired_unanswered"
REASON_STALE_ON_ARRIVAL = "stale_on_arrival"

_ZONE = ZoneInfo(OWNER_TIMEZONE)


def is_dated(due: TimeWindow) -> bool:
    """A due that carries a resolved date, however sure the resolver was. A label-only due has
    none: nothing in it proves a day has passed."""
    return any((due.start, due.end, due.start_day, due.end_day))


def ended_at(due: TimeWindow) -> datetime | None:
    """The instant a due has fully ended, or None when it has no date.

    A deadline (an end with no start) or a range ends at its end. An event at a set time (the
    resolver writes it as `start == end`) or a start with no end lasts until the end of the
    start's day in Brussels: a meeting "at 18:00" is not over for a reader who sees it at 18:30
    that day. Days end at the end of the last day on the owner's calendar (so "today" is not past
    until midnight in Brussels, DST included)."""
    try:
        if due.end is not None and (due.start is None or due.end > due.start):
            return due.end
        if due.start is not None:
            day = due.start.astimezone(_ZONE).date()
            return datetime.combine(day + timedelta(days=1), time(0), tzinfo=_ZONE).astimezone(UTC)
        day = last_day(due)  # `end_day` is exclusive; its last covered day ends at midnight
        if day is None:
            return None
        following: date = day + timedelta(days=1)
        return datetime.combine(following, time(0), tzinfo=_ZONE).astimezone(UTC)
    except (OverflowError, ValueError):
        return None  # a date at the edge of the calendar proves nothing about the past


def event_time(event: SourceEvent) -> datetime | None:
    """When the author wrote it: the anchor the resolver uses, else the provider's creation
    time, else the end of the anchor's local day. None when the source gives no time (the
    observation time is when we looked, not when it was written)."""
    anchor: TemporalAnchor = event.anchor
    if anchor.at is not None:
        return anchor.at
    if event.source_created_at is not None:
        return event.source_created_at
    if anchor.day is not None:
        try:
            following = anchor.day + timedelta(days=1)
            return datetime.combine(following, time(0), tzinfo=_ZONE).astimezone(UTC)
        except (OverflowError, ValueError):
            return None
    return None


def newest_source_age(events: Iterable[SourceEvent]) -> timedelta | None:
    """How old the newest of `events` already was when John first saw it (its `observed_at`
    minus its own time), or None when there is none or any has no time (an unknown time cannot
    prove the mail is old). The same events give the same answer at creation and in the tidy."""
    found: list[tuple[datetime, SourceEvent]] = []
    for event in events:
        written = event_time(event)
        if written is None:
            return None
        found.append((written, event))
    if not found:
        return None
    written, newest = max(found, key=lambda pair: pair[0])
    return newest.observed_at - written


def gate_reason(
    due: TimeWindow, age: timedelta | None, now: datetime, undated_max_age: timedelta
) -> str | None:
    """Why a suggestion is stale at `now`, or None when it stands. Only an upsert is judged; a
    cancellation always counts.

    A due that has fully ended by `now` is never a task, however fresh the message: the owner
    asked for no outdated tasks (9 Nov), and a date already over is one (a meeting a backlog held
    until after it happened included). An undated suggestion is judged by how old its newest
    source already was when John first saw it (`age`); an unknown age proves nothing."""
    if is_dated(due):
        ended = ended_at(due)
        return STALE_PAST_DUE if ended is not None and ended < now else None
    if age is None:
        return None
    if age > undated_max_age:
        return STALE_OLD_UNDATED
    return None


def sweep_reason(
    due: TimeWindow, created_at: datetime, updated_at: datetime, now: datetime
) -> str | None:
    """Why an undecided proposal has gone stale at `now`: it is more than `PROPOSAL_EXPIRY` since
    the latest of its date's end, its creation and its last change; or it has no date and was
    last touched more than `UNDATED_PROPOSAL_MAX_AGE` ago. Mail that arrives today about an old
    date is a fresh suggestion, not a stale one."""
    if is_dated(due):
        ended = ended_at(due)
        if ended is None:
            return None
        newest = max(ended, created_at, updated_at)
        return REASON_EXPIRED if now - newest > PROPOSAL_EXPIRY else None
    return REASON_EXPIRED if now - updated_at > UNDATED_PROPOSAL_MAX_AGE else None


def expire_unanswered(
    store: Store, ctx: TrustedContext, now: datetime, limit: int = EXPIRY_BATCH
) -> int:
    """Cancel the owner's undecided proposals that went stale, at most `limit` per pass.

    State-based, so a repeat finds nothing new. A proposal that changed since it was read
    (`stale_revision`) is skipped, never forced; one the owner decided is no longer proposed.
    Returns how many were cancelled."""
    from pa.obligations.service import ObligationService, is_owner_authored

    service = ObligationService(store)
    repo = ObligationRepository(store.db)
    cancelled = 0
    # Untouched for longer than the shortest expiry is necessary for every sweep reason, so the
    # store returns only those instead of every proposal on each pass.
    for obligation in repo.list_obligations(
        ctx, ObligationState.PROPOSED, updated_before=now - PROPOSAL_EXPIRY
    ):
        if cancelled >= limit:
            break
        if is_owner_authored(obligation):
            continue
        if sweep_reason(obligation.due, obligation.created_at, obligation.updated_at, now) is None:
            continue
        if service.cancel_unattended(
            ctx,
            obligation.obligation_id,
            expected_revision=obligation.revision,
            reason=REASON_EXPIRED,
            now=now,
        ):
            cancelled += 1
    return cancelled


TIDY_BATCH = 300


@dataclass(frozen=True, slots=True)
class TidyReport:
    examined: int
    cancelled: int
    # False when the batch limit stopped the pass: more may be left, so the caller must not
    # record the tidy as done.
    complete: bool = True


def tidy_stale_on_arrival(
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    undated_max_age: timedelta,
    limit: int = TIDY_BATCH,
) -> TidyReport:
    """Cancel tasks that earlier versions made from old messages: triage-made, still at
    revision 1 (nobody decided, edited or linked anything), proposed or active, and stale by the
    creation gate at the time they were made, from the same evidence events the gate saw. A dated
    task is judged by its due alone, so an unknown source time does not save it; an undated one
    whose source time cannot be found is left alone. A task whose evidence event is gone (erased)
    is left alone either way, and so is any task the owner engaged with (`cancel_unattended`
    refuses). At most `limit` are cancelled
    per call; the pass is then incomplete and the next one continues, since a cancelled task is
    not a candidate again."""
    from pa.obligations.service import ObligationService, is_owner_authored

    service = ObligationService(store)
    repo = ObligationRepository(store.db)
    examined = cancelled = 0
    candidates = [
        o
        for state in (ObligationState.PROPOSED, ObligationState.ACTIVE)
        for o in repo.list_obligations(ctx, state)
        if o.revision == 1 and not is_owner_authored(o)
    ]
    for obligation in candidates:
        if cancelled >= limit:
            return TidyReport(examined, cancelled, complete=False)
        examined += 1
        events = _evidence_events(store, ctx, [r.source_event_id for r in obligation.evidence])
        if events is None:
            continue
        reason = gate_reason(
            obligation.due, newest_source_age(events), obligation.created_at, undated_max_age
        )
        if reason is None:
            continue
        if service.cancel_unattended(
            ctx,
            obligation.obligation_id,
            expected_revision=obligation.revision,
            reason=REASON_STALE_ON_ARRIVAL,
            now=now,
        ):
            cancelled += 1
    return TidyReport(examined, cancelled)


def _evidence_events(
    store: Store, ctx: TrustedContext, event_ids: Iterable[str]
) -> list[SourceEvent] | None:
    """The source events behind an obligation, or None when one is missing."""
    found: list[SourceEvent] = []
    with store.db.reader() as conn:
        for event_id in dict.fromkeys(event_ids):
            row = conn.execute(
                "SELECT * FROM source_events WHERE owner_id = ? AND event_id = ?",
                (ctx.owner_id, event_id),
            ).fetchone()
            if row is None:
                return None
            found.append(event_from_row(row))
    return found


__all__ = [
    "EXPIRY_BATCH",
    "PROPOSAL_EXPIRY",
    "REASON_EXPIRED",
    "REASON_STALE_ON_ARRIVAL",
    "STALE_OLD_UNDATED",
    "STALE_PAST_DUE",
    "TIDY_BATCH",
    "UNDATED_PROPOSAL_MAX_AGE",
    "TidyReport",
    "ended_at",
    "event_time",
    "expire_unanswered",
    "gate_reason",
    "is_dated",
    "newest_source_age",
    "sweep_reason",
    "tidy_stale_on_arrival",
]
