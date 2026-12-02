"""Reminder-time policy: pure, so the daylight-saving cases are tested without a database.

The last section (D11.3b) is the one part that writes: `snooze_reminder` moves the owner's own
reminder in one short transaction. `snooze_target` and the lateness helpers are pure functions of
their arguments, like everything above them.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
import zoneinfo
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum

from pa.core.clock import OWNER_TIMEZONE, ensure_utc
from pa.core.ids import JobId, new_id
from pa.core.models import (
    AnchorProvenance,
    Job,
    JobKind,
    JobState,
    Obligation,
    ObligationState,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.jobs import JobRepository
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.memory.temporal import last_day
from pa.memory.temporal_resolve import (
    ANCHOR_EARLIEST,
    ANCHOR_LATEST,
    MAX_QUOTE_CHARS,
    Reason,
    ResolvedPrecision,
    ResolvedTime,
    due_window,
    resolve_time,
)


def next_digest_time(after: datetime, zone: zoneinfo.ZoneInfo, hour: int = 8) -> datetime:
    """The next `hour`:00 on the `zone` wall clock strictly after `after`, as aware UTC.

    The wall time is built in the zone and converted, so a day with a different UTC offset
    (25 Oct 2026, when 03:00 becomes 02:00) lands on the right instant. A wall time that does
    not exist that day moves forward to the first valid instant; one that happens twice uses
    its first occurrence. Both rules keep the result after `after`.
    """
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be 0-23, got {hour}")
    moment = ensure_utc(after)
    day = moment.astimezone(zone).date()
    while True:
        candidate = datetime.combine(day, time(hour), tzinfo=zone).astimezone(UTC)
        if candidate > moment:
            return candidate
        day += timedelta(days=1)


def _due_anchor(due: TimeWindow, zone: zoneinfo.ZoneInfo) -> tuple[date, datetime | None] | None:
    """The due day, and the due instant when there is one, of a certain due; None when the due
    is uncertain or names no date, because a guessed day must never move a reminder."""
    if due.uncertain:
        return None
    point = due.start or due.end
    if point is not None:
        point = ensure_utc(point)
        return point.astimezone(zoneinfo.ZoneInfo(due.zone) if due.zone else zone).date(), point
    named = due.start_day or due.end_day
    return (named, None) if named is not None else None


def _due_end(due: TimeWindow, point: datetime | None) -> datetime | None:
    """Where a timed due ends: its end instant when that is after the start, else `point`."""
    if (
        due.start is not None
        and due.end is not None
        and ensure_utc(due.end) > ensure_utc(due.start)
    ):
        return ensure_utc(due.end)
    return point


def reminder_time(
    requested_at: datetime, due: TimeWindow, zone: zoneinfo.ZoneInfo, hour: int = 8
) -> datetime:
    """When to remind about an obligation: the `hour`:00 of its due day, else the next digest.

    Only a certain due with a date moves the reminder; an uncertain or label-only due keeps the
    next-digest rule, because a guessed day must not silence a reminder for weeks. A due instant
    still ahead is reminded before it: at that morning's digest hour, or an hour before it when
    that is earlier, but never sooner than five minutes from now unless the due is nearer, and
    never at or after the due itself. A due already past falls back to the next digest. The
    result is always after `requested_at`.
    """
    now = ensure_utc(requested_at)
    base = next_digest_time(now, zone, hour)
    anchor = _due_anchor(due, zone)
    if anchor is None:
        return base
    day, point = anchor
    midnight = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
    candidate = next_digest_time(midnight - timedelta(seconds=1), zone, hour)
    if point is None:
        if candidate > now:
            return candidate
        if day != now.astimezone(zone).date():
            return base
        # Due today and the digest hour has passed: remind this evening, not the day after.
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
        return max(now + timedelta(minutes=5), min(base, end - timedelta(hours=1)))
    if point <= now:
        return base
    latest = min(
        max(now + timedelta(minutes=5), point - timedelta(hours=1)), point - timedelta(minutes=1)
    )
    if latest <= now:  # the due is under a minute away: split the time that is left
        latest = now + (point - now) / 2
    # Strictly after `requested_at` even when the split rounds to nothing (a due 1 us away).
    return max(min(candidate if candidate > now else base, latest), now + timedelta(microseconds=1))


FAR_DUE = timedelta(days=30)
HEADS_UP_LEAD = timedelta(days=7)


def heads_up_time(
    requested_at: datetime, due: TimeWindow, zone: zoneinfo.ZoneInfo, hour: int = 8
) -> datetime | None:
    """The one extra reminder for a certain due more than 30 days away: `hour`:00 on the wall
    clock seven days before the due day, as aware UTC. None for everything else.

    A reminder on the due day alone is too late to act on for something booked weeks ahead (a
    flight), and one set a month early is forgotten. Only a certain due with a date qualifies, by
    the same rule as `reminder_time`: an uncertain or label-only due never gets a heads-up, since
    a guessed day must not schedule anything. The lead is counted in calendar days on the wall
    clock, so the 25 October 2026 change moves nothing. The result is always more than 23 days
    after `requested_at`.
    """
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be 0-23, got {hour}")
    now = ensure_utc(requested_at)
    anchor = _due_anchor(due, zone)
    if anchor is None:
        return None
    day, point = anchor
    start = point or datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
    if start - now <= FAR_DUE:
        return None
    return datetime.combine(day - HEADS_UP_LEAD, time(hour), tzinfo=zone).astimezone(UTC)


# --- a reminder that arrives late (D11.3b) ----------------------------------------------------

# A reminder job is a one-shot, so there is no period to take half of (Hermes' grace window). The
# worker passes every few seconds; a quarter of an hour is far above any normal delay and far
# below the gap after an outage, so the label appears exactly when the owner would otherwise read
# an old reminder as new.
LATE_AFTER = timedelta(minutes=15)
_RECENT_DAYS = 7  # within a week the weekday names the day; beyond it the date does


def is_late(due_at: datetime, now: datetime) -> bool:
    """Is a reminder due at `due_at` being delivered more than `LATE_AFTER` after its time?"""
    return ensure_utc(now) - ensure_utc(due_at) > LATE_AFTER


def was_due_text(due_at: datetime, now: datetime) -> str:
    """When a late reminder was due, as the owner reads it: `08:00` the same Brussels day,
    `Sun 08:00` within the last week, `2026-10-25 08:00` before that. In the hour of 25 October
    2026 that happens twice the zone is added (`02:30 CEST`, `02:30 CET`), because the clock time
    alone names two moments."""
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    today = ensure_utc(now).astimezone(zone).date()
    same_day, weekday, dated = was_due_forms(due_at)
    age = (today - ensure_utc(due_at).astimezone(zone).date()).days
    if age <= 0:
        return same_day
    return weekday if age < _RECENT_DAYS else dated


def was_due_forms(due_at: datetime) -> tuple[str, str, str]:
    """The three ways `was_due_text` can write one due time: clock only, weekday and clock, date
    and clock. They depend on the due time alone, so a retry can recognise a notice it sent
    earlier whichever form the day then called for."""
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    due = ensure_utc(due_at).astimezone(zone)
    clock = due.strftime("%H:%M")
    wall = due.replace(tzinfo=None)
    first, second = wall.replace(tzinfo=zone, fold=0), wall.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        clock += f" {due.tzname()}"
    return clock, f"{due:%a} {clock}", f"{due.date().isoformat()} {clock}"


# --- /snooze (D11.3b) -------------------------------------------------------------------------

MAX_SNOOZE = timedelta(days=366)
_ELAPSED = re.compile(
    r"(?P<in>in )?(?P<count>\d{1,4}) ?(?P<unit>m|min|mins|minute|minutes|h|hr|hrs|hour|hours)"
)
# A clock time with nothing else around it ("14:00", "9am", "9:30 pm", "9h30"). Only this is given
# "today" or "tomorrow" in front of it; any other word makes the line unclear (review item 2).
_BARE_CLOCK = re.compile(r"\d{1,2}(?::\d{2})?(?: ?(?:am|pm))?|\d{1,2}h\d{2}", re.IGNORECASE)
_ZONE_WORD = re.compile(r"(?P<rest>.+?)\s+(?P<zone>CEST|CET)", re.IGNORECASE | re.DOTALL)
# Words the resolver skips without a trace. A snooze takes the owner's whole line, so a word the
# reader did not use ("friday maybe") is a reason to ask again, except these connectors.
_CONNECTORS = frozenset(
    {"at", "on", "in", "the", "of", "um", "em", "as", "às", "no", "na", "de", "do", "a", "o"}
)
_WORDS = re.compile(r"\w+")


class SnoozeProblem(StrEnum):
    UNREADABLE = "unreadable"  # no time in it, or words the reader did not use
    AMBIGUOUS = "ambiguous"  # it can be read more than one way
    REPEATED_HOUR = "repeated_hour"  # the hour that happens twice when the clocks go back
    SKIPPED_HOUR = "skipped_hour"  # the hour that does not exist when the clocks go forward
    NEEDS_TIME = "needs_time"  # a week, or a morning that has already passed: give a time
    HOURS_OR_CLOCK = "hours_or_clock"  # "14h": 14:00, or in 14 hours?
    PAST = "past"  # the moment has already passed
    TOO_FAR = "too_far"  # more than a year away


@dataclass(frozen=True, slots=True)
class SnoozeOutcome:
    """Exactly one of the two is set: the instant to remind at, or what stops it."""

    run_at: datetime | None = None
    problem: SnoozeProblem | None = None
    # The number the owner wrote, for the one question that repeats it (`HOURS_OR_CLOCK`).
    hours: int | None = None


def _refused(problem: SnoozeProblem) -> SnoozeOutcome:
    return SnoozeOutcome(problem=problem)


def _anchor(sent: datetime) -> TemporalAnchor:
    return TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.TRANSPORT_RECEIVED,
        at=sent,
        zone=OWNER_TIMEZONE,
    )


def _all_words_used(text: str, resolved: ResolvedTime) -> bool:
    """Every word of the line is one the reader used or a connector. Words before, after and
    between the recognised parts all count: "tomorrow maybe 9am" is not a certain 9am."""
    if not resolved.parts:
        return False
    rest = list(unicodedata.normalize("NFC", text))
    for part in resolved.parts:
        for index in range(part.start, min(part.end, len(rest))):
            rest[index] = " "
    leftover = "".join(rest).casefold()
    return all(word in _CONNECTORS for word in _WORDS.findall(leftover))


def _clock_only(text: str, sent: datetime) -> tuple[ResolvedTime, str] | None:
    """ "18:00" alone is its next occurrence after the message: tonight, else tomorrow. Returns the
    reading and the text it was read from."""
    for day_word in ("today", "tomorrow"):
        candidate = f"{day_word} {text}"
        resolved = resolve_time(candidate, _anchor(sent))
        if not resolved.resolved:
            return None
        if resolved.start is not None and resolved.start > sent:
            return resolved, candidate
    return None


def snooze_target(when: str, *, sent_at: datetime, now: datetime, hour: int = 8) -> SnoozeOutcome:
    """The instant to remind at for the owner's words `when`, or the one thing in the way.

    The words are read against the message's own time `sent_at` in Brussels (the D4.10 resolver),
    never against `now`: a "tomorrow 9am" sent on Saturday evening and handled on Tuesday was
    Sunday, which has passed, and is refused instead of becoming Wednesday. A day without a time
    is the digest hour of that day, the rule a due-day reminder follows. Nothing is guessed:

    - the hour that happens twice on 25 October 2026 is asked (`REPEATED_HOUR`) unless the owner
      adds `CEST` (the first) or `CET` (the second); the hour that does not exist is asked too;
    - a phrase the resolver marks uncertain, a deadline phrase ("by friday") and words it did not
      use are refused, not turned into a confident time;
    - a time already past, or more than a year away, is refused.

    Elapsed times ("30m", "2h", "in 2 hours") count real time from the message, so a change of
    the clocks in between does not move them.
    """
    sent = ensure_utc(sent_at)
    current = ensure_utc(now)
    if not ANCHOR_EARLIEST <= sent <= ANCHOR_LATEST:
        return _refused(SnoozeProblem.UNREADABLE)
    text = " ".join(when.split())
    if not text or len(text) > MAX_QUOTE_CHARS:
        return _refused(SnoozeProblem.UNREADABLE)
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)

    elapsed = _ELAPSED.fullmatch(text.casefold())
    if elapsed is not None:
        count = int(elapsed["count"])
        if elapsed["unit"] == "h" and elapsed["in"] is None and count <= 23:
            # "14h" is 14:00 where people write the hour that way, and a wait of 14 hours where
            # they do not. Say which; "in 14h", "14 hours" and "48h" are waits.
            return SnoozeOutcome(problem=SnoozeProblem.HOURS_OR_CLOCK, hours=count)
        minutes = count * (60 if elapsed["unit"].startswith("h") else 1)
        return _checked(sent + timedelta(minutes=minutes), current)

    zone_word: str | None = None
    word = _ZONE_WORD.fullmatch(text)
    if word is not None:
        text, zone_word = word["rest"], word["zone"].upper()

    resolved = resolve_time(text, _anchor(sent))
    if not resolved.resolved and Reason.TIME_WITHOUT_DATE in resolved.reasons:
        found = _clock_only(text, sent) if _BARE_CLOCK.fullmatch(text) else None
        if found is None:
            return _refused(SnoozeProblem.UNREADABLE)
        resolved, text = found
    if resolved.resolved and resolved.deadline:
        return _refused(SnoozeProblem.AMBIGUOUS)  # "by friday" is a limit, not a moment
    if not resolved.resolved or not _all_words_used(text, resolved):
        return _refused(SnoozeProblem.UNREADABLE)

    reasons = set(resolved.reasons)
    if Reason.PAST_DATE in reasons:
        return _refused(SnoozeProblem.PAST)
    if zone_word is not None and Reason.REPEATED_HOUR not in reasons:
        return _refused(SnoozeProblem.UNREADABLE)  # a zone word on a time that is not repeated
    if Reason.SKIPPED_HOUR in reasons:
        return _refused(SnoozeProblem.SKIPPED_HOUR)
    run_at: datetime | None = resolved.start
    if Reason.REPEATED_HOUR in reasons:
        if zone_word is None:
            return _refused(SnoozeProblem.REPEATED_HOUR)
        run_at = _pick_occurrence(resolved, zone, zone_word)
        if run_at is None:
            return _refused(SnoozeProblem.UNREADABLE)
        reasons.discard(Reason.REPEATED_HOUR)
    if reasons:
        return _refused(SnoozeProblem.AMBIGUOUS)

    if resolved.precision is not ResolvedPrecision.INSTANT:
        if resolved.precision is not ResolvedPrecision.DAY or resolved.start_day is None:
            return _refused(SnoozeProblem.NEEDS_TIME)
        midnight = datetime.combine(resolved.start_day, time.min, tzinfo=zone).astimezone(UTC)
        run_at = next_digest_time(midnight - timedelta(seconds=1), zone, hour)
        if run_at <= current:
            return _refused(SnoozeProblem.NEEDS_TIME)  # that morning has gone: give a time
    if run_at is None:
        return _refused(SnoozeProblem.UNREADABLE)
    return _checked(run_at, current)


def _pick_occurrence(
    resolved: ResolvedTime, zone: zoneinfo.ZoneInfo, zone_word: str
) -> datetime | None:
    """The instant of the repeated wall time whose zone abbreviation is `zone_word`."""
    if resolved.start is None:
        return None
    wall = resolved.start.astimezone(zone).replace(tzinfo=None)
    for fold in (0, 1):
        candidate = wall.replace(tzinfo=zone, fold=fold)
        if candidate.tzname() == zone_word:
            return candidate.astimezone(UTC)
    return None


def _checked(run_at: datetime, now: datetime) -> SnoozeOutcome:
    try:
        if run_at <= now:
            return _refused(SnoozeProblem.PAST)
        if run_at - now > MAX_SNOOZE:
            return _refused(SnoozeProblem.TOO_FAR)
    except OverflowError:
        return _refused(SnoozeProblem.UNREADABLE)
    return SnoozeOutcome(run_at=run_at)


SNOOZE_KEY_PREFIX = "snooze:"


@dataclass(frozen=True, slots=True)
class SnoozeResult:
    run_at: datetime
    # False when this very message had already moved the reminder (a replay): nothing changed.
    applied: bool


def snooze_reminder(
    store: Store,
    ctx: TrustedContext,
    obligation_id: str,
    *,
    expected_revision: int,
    run_at: datetime,
    receipt_key: str,
    now: datetime,
) -> SnoozeResult:
    """Move the owner's reminder for an active task to `run_at`, in one short transaction.

    The task itself is not touched (its revision stays), so nothing else moves with it. Only a
    reminder that the new time makes redundant is cancelled: an earlier pending one, which this
    one replaces, and any earlier snooze of this task, so a second snooze supersedes the first
    even when it asks for a sooner time. A later reminder (the due-day one, when a heads-up is
    snoozed) is kept, so snoozing never silences the reminder that comes after it. A task that
    changed since the caller read it is `stale_revision` and nothing is written. The new job's
    key names the transport message, so a replay finds it and changes nothing.
    """
    key = f"{SNOOZE_KEY_PREFIX}{obligation_id}:{receipt_key}"
    own_prefix = f"{SNOOZE_KEY_PREFIX}{obligation_id}:"
    with store.writer.transaction() as conn:
        current = ObligationRepository.get(conn, ctx.owner_id, obligation_id)
        if current is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
        if current.state is not ObligationState.ACTIVE:
            raise PaError(ErrorCategory.INVALID_INPUT, "only an active task has a reminder")
        if current.revision != expected_revision:
            raise PaError(ErrorCategory.STALE_REVISION, "the task changed since it was read")
        replay = conn.execute(
            "SELECT 1 FROM jobs WHERE owner_id = ? AND dedupe_key = ?", (ctx.owner_id, key)
        ).fetchone()
        if replay is not None:
            return SnoozeResult(run_at, applied=False)
        # `substr` and not LIKE: an obligation ID may hold "_", which LIKE reads as a wildcard.
        conn.execute(
            "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
            " WHERE owner_id = ? AND obligation_id = ? AND kind = ? AND state IN (?, ?)"
            " AND (run_at < ? OR substr(dedupe_key, 1, ?) = ?)"
            # The owner's own /remind is never replaced by a snooze.
            " AND substr(dedupe_key, 1, ?) <> ?",
            (
                JobState.CANCELLED.value,
                ctx.owner_id,
                obligation_id,
                JobKind.OBLIGATION_REMINDER.value,
                JobState.PENDING.value,
                JobState.LEASED.value,
                to_text(run_at),
                len(own_prefix),
                own_prefix,
                len(REMIND_KEY_PREFIX),
                REMIND_KEY_PREFIX,
            ),
        )
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=ctx.owner_id,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key=key,
                run_at=run_at,
                state=JobState.PENDING,
                obligation_id=current.obligation_id,
                obligation_revision=current.revision,
                created_at=now,
            ),
        )
    return SnoozeResult(run_at, applied=True)


# --- a snooze outlives a revision of its task (review of D11.3b, item 7) ----------------------
# `ObligationService._derive_reminder` cancels the reminders of an older revision and derives new
# ones. A pending snooze is the owner's own instruction, so it is carried over to the new revision
# unless the due date moved before it, and the reminders derived for the new revision that fall
# earlier than it are cancelled, exactly as the snooze did when it was made.

_CARRIED = "~r"


@dataclass(frozen=True, slots=True)
class PendingSnooze:
    dedupe_key: str
    run_at: datetime


def snooze_survives(run_at: datetime, due: TimeWindow, now: datetime) -> bool:
    """Does a snooze to `run_at` still make sense for a task now due as `due`? Not when the time
    has passed, and not when a certain due now ends before it (a reminder after the due is no
    reminder). A due that is uncertain or has no date says nothing against it."""
    moment = ensure_utc(run_at)
    if moment <= ensure_utc(now):
        return False
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    anchor = _due_anchor(due, zone)
    if anchor is None:
        return True
    day, point = anchor
    end = _due_end(due, point) or datetime.combine(
        (last_day(due) or day) + timedelta(days=1), time.min, tzinfo=zone
    ).astimezone(UTC)
    return moment < end


def pending_snoozes(conn: sqlite3.Connection, obligation: Obligation) -> tuple[PendingSnooze, ...]:
    """The task's pending snoozes that belong to an older revision than `obligation`'s."""
    prefix = f"{SNOOZE_KEY_PREFIX}{obligation.obligation_id}:"
    found = conn.execute(
        "SELECT dedupe_key, run_at FROM jobs WHERE owner_id = ? AND obligation_id = ?"
        " AND kind = ? AND state IN (?, ?) AND obligation_revision <> ?"
        " AND substr(dedupe_key, 1, ?) = ?",
        (
            obligation.owner_id,
            obligation.obligation_id,
            JobKind.OBLIGATION_REMINDER.value,
            JobState.PENDING.value,
            JobState.LEASED.value,
            obligation.revision,
            len(prefix),
            prefix,
        ),
    ).fetchall()
    return tuple(PendingSnooze(row["dedupe_key"], from_text(row["run_at"])) for row in found)


def carry_snoozes(
    conn: sqlite3.Connection,
    obligation: Obligation,
    carried: tuple[PendingSnooze, ...],
    now: datetime,
) -> None:
    """Re-create the snoozes that still make sense for the new revision, and cancel this
    revision's own reminders that would fire before them."""
    for snooze in carried:
        if not snooze_survives(snooze.run_at, obligation.due, now):
            continue
        key = f"{snooze.dedupe_key.split(_CARRIED)[0]}{_CARRIED}{obligation.revision}"
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=obligation.owner_id,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key=key,
                run_at=snooze.run_at,
                state=JobState.PENDING,
                obligation_id=obligation.obligation_id,
                obligation_revision=obligation.revision,
                created_at=ensure_utc(now),
            ),
        )
        conn.execute(
            "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
            " WHERE owner_id = ? AND obligation_id = ? AND kind = ? AND obligation_revision = ?"
            " AND state = ? AND dedupe_key <> ? AND run_at < ?",
            (
                JobState.CANCELLED.value,
                obligation.owner_id,
                obligation.obligation_id,
                JobKind.OBLIGATION_REMINDER.value,
                obligation.revision,
                JobState.PENDING.value,
                key,
                to_text(snooze.run_at),
            ),
        )


# --- /remind, /wait and the follow-up (AD-37 section 2) ---------------------------------------
# Three more finite jobs of the same kind, told apart by the plain prefix of their dedupe key (the
# reminder worker reads the prefix, so a hashed key could not be used): the owner's `/remind`, and
# the one follow-up of a task that waits for someone else. Each is derived from one owner message
# or one revision, and nothing reschedules itself (H-3). A pending one outlives a revision the way
# a snooze does: carried to the new revision while it is still ahead and before the due ends.

REMIND_KEY_PREFIX = "remind:"
FOLLOW_UP_KEY_PREFIX = "follow_up:"
MAX_PENDING_REMINDS = 5
FOLLOW_UP_DAYS = 3


def is_waiting_job(dedupe_key: str) -> bool:
    """Whether a reminder job is one a task that waits for someone else may still deliver: its
    follow-up, or a reminder the owner asked for. Every other reminder is the normal derived or
    snoozed one, and a waiting task delivers none of those."""
    return dedupe_key.startswith((FOLLOW_UP_KEY_PREFIX, REMIND_KEY_PREFIX))


def is_follow_up_job(dedupe_key: str) -> bool:
    return dedupe_key.startswith(FOLLOW_UP_KEY_PREFIX)


def due_has_passed(due: TimeWindow, now: datetime) -> bool:
    """Whether a certain, dated due is already over: its instant is at or before `now`, or its
    last day has ended. An uncertain or undated due is never over (it names no moment)."""
    anchor = _due_anchor(due, zoneinfo.ZoneInfo(OWNER_TIMEZONE))
    if anchor is None:
        return False
    day, point = anchor
    end = _due_end(due, point) or datetime.combine(
        (last_day(due) or day) + timedelta(days=1),
        time.min,
        tzinfo=zoneinfo.ZoneInfo(OWNER_TIMEZONE),
    ).astimezone(UTC)
    return end <= ensure_utc(now)


def due_day(due: TimeWindow) -> date | None:
    """The day a certain, dated due falls on; None when the due is uncertain or names no date."""
    anchor = _due_anchor(due, zoneinfo.ZoneInfo(OWNER_TIMEZONE))
    return None if anchor is None else anchor[0]


def follow_up_time(now: datetime, due: TimeWindow, asked: datetime | None) -> datetime:
    """When a waiting task asks the owner whether it is still waiting: the time they gave, else
    three days after `now` at the digest hour, and never later than the due's own reminder when
    the due is certain (a task is not left waiting silently past its date). Always after `now`
    when `asked` is, because the due's reminder is."""
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    moment = ensure_utc(now)
    if asked is None:
        day = moment.astimezone(zone).date() + timedelta(days=FOLLOW_UP_DAYS)
        midnight = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
        chosen = next_digest_time(midnight - timedelta(seconds=1), zone)
    else:
        chosen = ensure_utc(asked)
    if _due_anchor(due, zone) is not None:
        chosen = min(chosen, reminder_time(moment, due, zone))
    return chosen


def follow_up_key(obligation: Obligation) -> str:
    return f"{FOLLOW_UP_KEY_PREFIX}{obligation.obligation_id}:r{obligation.revision}"


def write_follow_up(
    conn: sqlite3.Connection, obligation: Obligation, run_at: datetime, now: datetime
) -> None:
    """The one follow-up job of this revision of a waiting task."""
    JobRepository.insert_job(
        conn,
        Job(
            job_id=JobId(new_id("job")),
            owner_id=obligation.owner_id,
            kind=JobKind.OBLIGATION_REMINDER,
            dedupe_key=follow_up_key(obligation),
            run_at=run_at,
            state=JobState.PENDING,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            created_at=ensure_utc(now),
        ),
    )


def _pending_with_prefix(
    conn: sqlite3.Connection, obligation: Obligation, prefix: str
) -> tuple[PendingSnooze, ...]:
    """The task's pending jobs under `prefix` of an older revision than `obligation`'s."""
    found = conn.execute(
        "SELECT dedupe_key, run_at FROM jobs WHERE owner_id = ? AND obligation_id = ?"
        " AND kind = ? AND state IN (?, ?) AND obligation_revision <> ?"
        " AND substr(dedupe_key, 1, ?) = ?",
        (
            obligation.owner_id,
            obligation.obligation_id,
            JobKind.OBLIGATION_REMINDER.value,
            JobState.PENDING.value,
            JobState.LEASED.value,
            obligation.revision,
            len(prefix),
            prefix,
        ),
    ).fetchall()
    return tuple(PendingSnooze(row["dedupe_key"], from_text(row["run_at"])) for row in found)


def pending_reminds(conn: sqlite3.Connection, obligation: Obligation) -> tuple[PendingSnooze, ...]:
    """The task's pending `/remind` jobs of an older revision than `obligation`'s."""
    return _pending_with_prefix(conn, obligation, f"{REMIND_KEY_PREFIX}{obligation.obligation_id}:")


def pending_follow_ups(
    conn: sqlite3.Connection, obligation: Obligation
) -> tuple[PendingSnooze, ...]:
    """The task's pending follow-up of an older revision than `obligation`'s."""
    return _pending_with_prefix(
        conn, obligation, f"{FOLLOW_UP_KEY_PREFIX}{obligation.obligation_id}:"
    )


def carry_reminds(
    conn: sqlite3.Connection,
    obligation: Obligation,
    carried: tuple[PendingSnooze, ...],
    now: datetime,
) -> None:
    """Re-create the `/remind` jobs that still make sense for the new revision. Unlike a snooze it
    cancels nothing of the new revision: a `/remind` is one more reminder, never a replacement."""
    for remind in carried:
        if not snooze_survives(remind.run_at, obligation.due, now):
            continue
        base = remind.dedupe_key.split(_CARRIED)[0]
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=obligation.owner_id,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key=f"{base}{_CARRIED}{obligation.revision}",
                run_at=remind.run_at,
                state=JobState.PENDING,
                obligation_id=obligation.obligation_id,
                obligation_revision=obligation.revision,
                created_at=ensure_utc(now),
            ),
        )


@dataclass(frozen=True, slots=True)
class RemindResult:
    run_at: datetime
    # False when this very message had already added the reminder (a replay): nothing changed.
    applied: bool


def add_reminder(
    store: Store,
    ctx: TrustedContext,
    obligation_id: str,
    *,
    expected_revision: int,
    run_at: datetime,
    receipt_key: str,
    now: datetime,
) -> RemindResult:
    """`/remind`: one more reminder job at exactly `run_at`, pinned to the task's current revision.

    It cancels nothing and writes no event, so the task's revision, its approvals and its other
    reminders stay as they are (the same reason `/snooze` writes none). It works for an active task
    and for one that waits for someone else. At most five are pending at a time (`rate_limited`
    for a sixth, nothing written); a job that has fired no longer counts. The key names the
    transport message, so a replay finds the job and changes nothing."""
    require_owner_channel(ctx)
    key = f"{REMIND_KEY_PREFIX}{obligation_id}:{receipt_key}"
    own_prefix = f"{REMIND_KEY_PREFIX}{obligation_id}:"
    with store.writer.transaction() as conn:
        current = ObligationRepository.get(conn, ctx.owner_id, obligation_id)
        if current is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
        if current.state not in {ObligationState.ACTIVE, ObligationState.WAITING_EXTERNAL}:
            raise PaError(ErrorCategory.INVALID_INPUT, "only an open task can be reminded of")
        if current.revision != expected_revision:
            raise PaError(ErrorCategory.STALE_REVISION, "the task changed since it was read")
        replay = conn.execute(
            "SELECT 1 FROM jobs WHERE owner_id = ? AND dedupe_key = ?", (ctx.owner_id, key)
        ).fetchone()
        if replay is not None:
            return RemindResult(run_at, applied=False)
        pending = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE owner_id = ? AND obligation_id = ? AND kind = ?"
            " AND state IN (?, ?) AND substr(dedupe_key, 1, ?) = ?",
            (
                ctx.owner_id,
                obligation_id,
                JobKind.OBLIGATION_REMINDER.value,
                JobState.PENDING.value,
                JobState.LEASED.value,
                len(own_prefix),
                own_prefix,
            ),
        ).fetchone()[0]
        if pending >= MAX_PENDING_REMINDS:
            raise PaError(ErrorCategory.RATE_LIMITED, "a task has at most five reminders waiting")
        if ensure_utc(run_at) <= ensure_utc(now):
            raise PaError(ErrorCategory.INVALID_INPUT, "a reminder is for a time that has not come")
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=ctx.owner_id,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key=key,
                run_at=run_at,
                state=JobState.PENDING,
                obligation_id=current.obligation_id,
                obligation_revision=current.revision,
                created_at=ensure_utc(now),
            ),
        )
    return RemindResult(run_at, applied=True)


# --- /due: the owner's words as the task's due -------------------------------------------------


def resolve_owner_words(text: str, sent_at: datetime) -> ResolvedTime:
    """The deterministic resolver (D4.10) on the owner's own words, from the message's own time.

    The writer is the owner, in Brussels: "10:00" is the 24-hour clock, and "for 1 hour" is a
    length, not a second time (both opt-ins; triage leaves them off). The one reader of the owner's
    chat task creation and of `/due`."""
    return resolve_time(
        text.strip(),
        _anchor(sent_at),
        owner_zone=OWNER_TIMEZONE,
        assume_24h=True,
        skip_duration=True,
    )


def _only_deadline_words_left(text: str, resolved: ResolvedTime, sent: datetime) -> bool:
    """Whether the only words the reader did not use are the ones that make the phrase a deadline
    ("by friday", "até sexta"). The resolver sets `deadline` and leaves its marker word in the
    text; which words those are is the resolver's own vocabulary, so it is asked, not copied: a
    leftover word is a marker when reading the text without it gives the same moment and no
    deadline. A phrase with any other leftover word is not read."""
    if not resolved.deadline or not resolved.parts:
        return False
    rest = list(unicodedata.normalize("NFC", text))
    for part in resolved.parts:
        for index in range(part.start, min(part.end, len(rest))):
            rest[index] = " "
    leftover = "".join(rest)
    for word in _WORDS.finditer(leftover.casefold()):
        if word.group() in _CONNECTORS:
            continue
        without = unicodedata.normalize("NFC", text)
        without = f"{without[: word.start()]} {without[word.end() :]}"
        other = resolve_owner_words(" ".join(without.split()), sent)
        if not (
            other.resolved
            and not other.deadline
            and other.start == resolved.start
            and other.due_at == resolved.due_at
        ):
            return False
    return True


@dataclass(frozen=True, slots=True)
class DueOutcome:
    """Exactly one of the two is set: the due to store, or what stops it."""

    window: TimeWindow | None = None
    problem: SnoozeProblem | None = None


def _no_due(problem: SnoozeProblem) -> DueOutcome:
    return DueOutcome(problem=problem)


def due_target(when: str, *, sent_at: datetime, now: datetime) -> DueOutcome:
    """The due the owner's words `when` name, or the one thing in the way.

    Read against the message's own time `sent_at` in Brussels, never `now`, as `snooze_target`
    reads: "friday 10:00" sent on a Thursday night and handled on Monday is the Friday that has
    gone, and is refused, not moved to the next one. Only a certain reading is used: the hour that
    happens twice on 25 October 2026 is asked unless the owner adds `CEST` or `CET`, the hour that
    does not exist, a phrase the resolver marks uncertain and words it did not use are refused. A
    day alone stays a day (date-only), an instant an instant, and "by friday" sets the end of the
    task's window, as triage does. A due already past is refused."""
    sent = ensure_utc(sent_at)
    current = ensure_utc(now)
    if not ANCHOR_EARLIEST <= sent <= ANCHOR_LATEST:
        return _no_due(SnoozeProblem.UNREADABLE)
    text = " ".join(when.split())
    if not text or len(text) > MAX_QUOTE_CHARS:
        return _no_due(SnoozeProblem.UNREADABLE)
    zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    zone_word: str | None = None
    word = _ZONE_WORD.fullmatch(text)
    if word is not None:
        text, zone_word = word["rest"], word["zone"].upper()
    resolved = resolve_owner_words(text, sent)
    if not resolved.resolved and Reason.TIME_WITHOUT_DATE in resolved.reasons:
        found = _clock_only(text, sent) if _BARE_CLOCK.fullmatch(text) else None
        if found is None:
            return _no_due(SnoozeProblem.UNREADABLE)
        resolved, text = found
    if not resolved.resolved or not (
        _all_words_used(text, resolved) or _only_deadline_words_left(text, resolved, sent)
    ):
        return _no_due(SnoozeProblem.UNREADABLE)
    reasons = set(resolved.reasons)
    if Reason.PAST_DATE in reasons:
        return _no_due(SnoozeProblem.PAST)
    if zone_word is not None and Reason.REPEATED_HOUR not in reasons:
        return _no_due(SnoozeProblem.UNREADABLE)  # a zone word on a time that is not repeated
    if Reason.SKIPPED_HOUR in reasons:
        return _no_due(SnoozeProblem.SKIPPED_HOUR)
    if Reason.REPEATED_HOUR in reasons:
        if zone_word is None:
            return _no_due(SnoozeProblem.REPEATED_HOUR)
        picked = _pick_occurrence(resolved, zone, zone_word)
        if picked is None:
            return _no_due(SnoozeProblem.UNREADABLE)
        resolved = replace(resolved, start=picked, end=picked, due_at=picked, reasons=())
        reasons.discard(Reason.REPEATED_HOUR)
    if reasons or resolved.precision is ResolvedPrecision.WINDOW:
        return _no_due(SnoozeProblem.AMBIGUOUS)
    try:
        if resolved.due_at is None or resolved.due_at <= current:
            return _no_due(SnoozeProblem.PAST)  # an instant that has gone, or a day that ended
        window = due_window(resolved, "", deadline=resolved.deadline).model_copy(
            update={"label": None}
        )
    except (OverflowError, ValueError):
        return _no_due(SnoozeProblem.UNREADABLE)
    return DueOutcome(window=window)
