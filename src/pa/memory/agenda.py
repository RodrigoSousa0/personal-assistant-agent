"""The owner's agenda: calendar events with their titles, read for the `ask` role (D4.11).

`calendar_projection` deliberately never reads an event's text, because planning needs busy time
and nothing else. A question like "What time is my meeting today?" needs the title, so this reader
joins `calendar_slots` to the stored body of the event each row was projected from. It does not
change the projection and it applies the projection's own validity rules (`_VALID`): an active
connection at the generation the slot was projected under, the account that wrote the event, the
head revision of its provider object, and no cancelled events. On top of that it leaves out
anything retracted or erased and any event whose stored body is gone.

The title and description are written by whoever created or edited the event, which may be a
third party who sent an invite. They are returned as plain strings and are untrusted data: the
caller quotes them, and nothing here (or in the `ask` role) acts on them.

Reading is owner-bound through the trusted context and uses only the reader connection: it writes
nothing. The window is the projection's `check_window` (non-empty, at most 31 days, years
1970-2200), so an untrusted date cannot reach date arithmetic unchecked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from pa.core.ids import EventId
from pa.core.models import TrustedContext
from pa.db.codec import from_text, to_text
from pa.db.connection import Database
from pa.memory.calendar_projection import _VALID, check_window

MAX_EVENTS = 60
MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 2000


# The projection's validity rules (`_VALID`, a code-owned constant) plus: the revision is still
# retained, was not retracted, and its stored text exists. Every value is bound.
_QUERY = (
    "SELECT s.event_id, s.start_utc, s.end_utc, s.all_day, s.status, s.source_zone,"  # noqa: S608 - constants only
    " s.start_date, s.end_date, s.organizer_is_owner, s.has_other_attendees,"
    " (SELECT b.body FROM source_bodies b WHERE b.owner_id = s.owner_id"
    " AND b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped') AS body"
    + _VALID
    + " AND h.event_id = s.event_id AND e.retention = 'retained'"
    " AND NOT EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
    " AND r.event_id = e.event_id)"
    " AND s.start_utc < ? AND s.end_utc > ?"
    " ORDER BY s.start_utc, s.end_utc, s.event_id LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class AgendaEvent:
    """One calendar event as the owner sees it. `title` and `description` are untrusted text.

    `start` and `end` are aware UTC; an all-day event spans the owner's local days
    (`start_date` to `end_date`, the end exclusive) and `end` is the start of the day after.
    """

    event_id: EventId
    start: datetime
    end: datetime
    all_day: bool
    status: str  # "confirmed" or "tentative"
    zone: str | None
    title: str
    description: str
    start_date: date | None = None
    end_date: date | None = None
    # H1: the title could have been chosen by someone else (the owner is not the organizer, or
    # other people are on the event). Rendering such a title taints the turn.
    third_party: bool = False


@dataclass(frozen=True, slots=True)
class AgendaReport:
    window_start: datetime
    window_end: datetime
    events: tuple[AgendaEvent, ...]
    truncated: bool  # more than MAX_EVENTS overlapped the window; the earliest are returned


def split_text(body: str) -> tuple[str, str]:
    """The `summary:` line and the `description:` text from the part of a stored calendar body
    after its first blank line (the header ends there, so event text cannot alter a header)."""
    _, _, text = body.partition("\n\n")
    title = ""
    lines = text.split("\n")
    rest = 0
    if lines and lines[0].startswith("summary: "):
        title = lines[0][len("summary: ") :]
        rest = 1
    description = ""
    if len(lines) > rest and lines[rest].rstrip() == "description:":
        description = "\n".join(lines[rest + 1 :]).strip()
    return title.strip()[:MAX_TITLE_CHARS], description[:MAX_DESCRIPTION_CHARS]


class AgendaReader:
    """Read side for the owner's events. Every method takes the trusted context."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def events(self, ctx: TrustedContext, start: datetime, end: datetime) -> AgendaReport:
        """Events that overlap `[start, end)`, earliest first. `invalid_input` for a window that is
        reversed, longer than 31 days or outside the supported years."""
        start, end = check_window(start, end)
        with self._db.reader() as conn:
            rows = conn.execute(
                _QUERY, (ctx.owner_id, to_text(end), to_text(start), MAX_EVENTS + 1)
            ).fetchall()
        events: list[AgendaEvent] = []
        for row in rows[:MAX_EVENTS]:
            if row["body"] is None or row["start_utc"] is None or row["end_utc"] is None:
                continue  # the text is gone; an event without it is not shown
            try:
                title, description = split_text(row["body"])
                events.append(
                    AgendaEvent(
                        event_id=EventId(row["event_id"]),
                        start=from_text(row["start_utc"]),
                        end=from_text(row["end_utc"]),
                        all_day=bool(row["all_day"]),
                        status=row["status"],
                        zone=row["source_zone"],
                        title=title,
                        description=description,
                        start_date=None
                        if row["start_date"] is None
                        else date.fromisoformat(row["start_date"]),
                        end_date=None
                        if row["end_date"] is None
                        else date.fromisoformat(row["end_date"]),
                        third_party=(
                            not row["organizer_is_owner"] or bool(row["has_other_attendees"])
                        ),
                    )
                )
            except (ValueError, OverflowError):
                continue  # a damaged row is skipped; its content is never echoed
        return AgendaReport(
            window_start=start,
            window_end=end,
            events=tuple(events),
            truncated=len(rows) > MAX_EVENTS,
        )


__all__ = ["MAX_EVENTS", "AgendaEvent", "AgendaReader", "AgendaReport", "split_text"]
