"""Retrieved evidence for the `ask` role: typed memory, and messages with their neighbours
(D4.14b).

`AskService` builds its evidence in code. Until now facts were chosen by keyword overlap on a
slot's entity name and predicate, and messages by the lexical projection with the question's
longest words. This module is the same contract on top of the retrieval index, without the prompt
or the model:

* **Memory hits** (`memory_items`): facts, obligations and owner-profile lines found by the hybrid
  search over the `memory` corpus (so "who looks after my teeth?" finds the dentist), returned as
  typed items `fact:<id>` and `obligation:<id>` (an owner-profile line is a `fact:` of its head
  fact, labelled "you told me"). Every line is rendered from
  the live record after the owner, validity, retraction and erasure checks (`MemoryIndex`); a
  stale index entry cannot put a value in front of the model.
* **Messages** (`message_items`): the hybrid search over the owner's messages, restricted to the
  day range the question named when the caller resolved one (the message's own time, not when it
  was ingested), each hit followed by up to two labelled neighbours of the same chat, and every
  line carrying the ingestion-scan flags of its text. Flags are advice: nothing is dropped.

Items are `ask.EvidenceItem`, so the existing alias, citation and time-check code applies
unchanged. Retrieved text stays untrusted: it is quoted as data like every other source line.
Nothing here writes, enqueues or calls a model.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pa.agents.ask import (
    MAX_LINE_CHARS,
    DayWindow,
    EvidenceItem,
    EvidenceKind,
    RetrievedMessages,
    _task_item,  # pyright: ignore[reportPrivateUsage]  # one rendering of a task for every route
    message_stamp,
)
from pa.agents.ask_text import fold, quote
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    EventKind,
    EvidenceExcerpt,
    IndexStatus,
    RetrievalQuery,
    TrustedContext,
)
from pa.core.results import PaError
from pa.db.store import Store
from pa.memory.calendar_projection import local_day_start
from pa.memory.chunk_index import HybridEvidenceRetriever, anchor_source_at
from pa.memory.flags import event_flags
from pa.memory.ingest_scan import ScanFlag
from pa.memory.memory_index import MemoryIndex, MemoryKind, MemoryRecord
from pa.memory.retrieval import Neighbour

# Sent times outside these years are corrupt or hostile (a transport accepts dates up to 9999).
PAST_DAYS_EARLIEST_YEAR = 1971
PAST_DAYS_LATEST_YEAR = 2199
MAX_QUERY_CHARS = 256  # the search query limit (RetrievalQuery.query)
MAX_MEMORY_ITEMS = 5
MAX_MESSAGE_ITEMS = 5
MAX_NEIGHBOUR_ITEMS = 4
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
_RELATION = {-2: "two before", -1: "just before", 1: "just after", 2: "two after"}


# --- days in the past -----------------------------------------------------------------------------
#
# `temporal_resolve` reads deadlines, so it refuses a day that has already passed ("last Tuesday")
# for the obligations it serves. A question about the past needs exactly those days, to search the
# messages sent then. A reading that could mean two days is widened to cover both and says so.

_WEEKDAYS = {
    "monday": 0, "segunda": 0, "tuesday": 1, "terca": 1, "wednesday": 2, "quarta": 2,
    "thursday": 3, "quinta": 3, "friday": 4, "sexta": 4, "saturday": 5, "sabado": 5,
    "sunday": 6, "domingo": 6,
}  # fmt: skip
_NAMES = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_LAST_WEEKDAY = re.compile(
    rf"\b(?:last\s+({_NAMES})|({_NAMES})(?:\s+feira)?\s+passad[ao]|"
    rf"na\s+({_NAMES})(?:\s+feira)?\s+passad[ao])\b"
)
_LAST_WEEK = re.compile(r"\b(?:last\s+week|semana\s+passada|na\s+semana\s+passada)\b")
_DAY_BEFORE_YESTERDAY = re.compile(r"\b(?:day\s+before\s+yesterday|anteontem)\b")


def _window(first: date, last: date, reasons: tuple[str, ...] = ()) -> DayWindow:
    """The local days `first` through `last` (inclusive) as a resolved window."""
    start, end = local_day_start(first), local_day_start(last + timedelta(days=1))
    one = f"{first:%a} {first.day} {first:%b %Y}"
    label = (
        one
        if first == last
        else (f"{first:%a} {first.day} {first:%b} - {last:%a} {last.day} {last:%b %Y}")
    )
    return DayWindow(start, end, label, resolved=True, reasons=reasons)


def resolve_past_days(question: str, sent_at: datetime) -> DayWindow | None:
    """The past days a question names ("last Tuesday", "terça passada", "last week",
    "anteontem"), resolved in Europe/Brussels against the time the question was sent; None when it
    names none. "Last Tuesday" is the most recent Tuesday before the day of the question; when
    that Tuesday is in the same calendar week as the question, the previous week's Tuesday is a
    fair reading too, so the window covers both days and carries the reason
    `last_weekday_ambiguous`."""
    try:
        sent = ensure_utc(sent_at)
        # A sent time is a transport's claim. Outside these years the date arithmetic below (and
        # the day boundaries) would overflow or leave the supported range; there is no answer.
        if not PAST_DAYS_EARLIEST_YEAR <= sent.year <= PAST_DAYS_LATEST_YEAR:
            return None
        return _past_window(fold(question), sent.astimezone(_BRUSSELS).date())
    except (OverflowError, ValueError, PaError):
        return None


def _past_window(text: str, today: date) -> DayWindow | None:
    found = _LAST_WEEKDAY.search(text)
    if found is not None:
        weekday = _WEEKDAYS[next(g for g in found.groups() if g)]
        nearest = today - timedelta(days=(today.weekday() - weekday) % 7 or 7)
        in_this_week = nearest.isocalendar()[:2] == today.isocalendar()[:2]
        if in_this_week:
            return _window(nearest - timedelta(days=7), nearest, ("last_weekday_ambiguous",))
        return _window(nearest, nearest)
    if _LAST_WEEK.search(text):
        monday = today - timedelta(days=today.weekday() + 7)
        return _window(monday, monday + timedelta(days=6))
    if _DAY_BEFORE_YESTERDAY.search(text):
        day = today - timedelta(days=2)
        return _window(day, day)
    return None


def _one_line(text: str) -> str:
    """A question as one line of at most the search query limit."""
    return " ".join(text.split())[:MAX_QUERY_CHARS]


def _within(excerpt: EvidenceExcerpt, bounds: tuple[datetime, datetime]) -> bool:
    instant = anchor_source_at(excerpt.anchor)
    return instant is not None and bounds[0] <= instant < bounds[1]


def _union_flags(groups: Iterable[Sequence[ScanFlag]]) -> tuple[ScanFlag, ...]:
    seen = {flag for group in groups for flag in group}
    return tuple(flag for flag in ScanFlag if flag in seen)


def _flag_note(flags: Sequence[ScanFlag]) -> str:
    return f" | flags: {', '.join(flag.value for flag in flags)}" if flags else ""


MAX_ALSO_REFS = 4


def memory_item(record: MemoryRecord, flags: Sequence[ScanFlag] = ()) -> EvidenceItem | None:
    """One memory record as typed evidence, or None for a kind with no rendering.

    `flags` are the ingestion-scan flags of the source events the record rests on (advice, shown
    on the line in the same quoted, capped form as on a message line). The item also carries those
    events (`also`), so a stored reply is scrubbed when any of them is erased or retracted."""
    also = tuple(f"event:{event}" for event in record.supports[:MAX_ALSO_REFS])
    note = _flag_note(flags)
    if record.kind is MemoryKind.OBLIGATION and record.obligation is not None:
        task = _task_item(record.obligation)
        return replace(task, line=task.line + note, also=also)
    if record.kind is MemoryKind.FACT and record.predicate is not None:
        subject = quote(record.label, 60)
        line = f"fact | {subject} | {record.predicate}: {quote(record.text, 120)}{note}"
        return EvidenceItem(record.ref, EvidenceKind.FACT, line, record.predicate, also)
    if record.kind is MemoryKind.PROFILE and record.lines:
        # What the owner told John, labelled as owner-stated: a statement, not a source's claim.
        told = "; ".join(quote(line, 80) for line in record.lines)
        return EvidenceItem(
            record.ref,
            EvidenceKind.STATEMENT,
            f"you told me | {record.label}: {told}{note}",
            "profile",
            also,
        )
    return None


@dataclass(frozen=True, slots=True)
class _Found:
    """One search as items: the events they cite, how many were hits (not neighbours), and
    whether the index was complete."""

    items: list[EvidenceItem]
    events: tuple[EventId, ...]
    hits: int
    complete: bool


class AskRetrieval:
    """Evidence for one question. `memory` and `messages` are optional: a missing source gives no
    items, never an error, so the structured routes keep working without the index."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        memory: MemoryIndex | None = None,
        messages: HybridEvidenceRetriever | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._memory = memory
        self._messages = messages

    # --- typed memory -----------------------------------------------------------------------

    def memory_items(
        self,
        ctx: TrustedContext,
        query: str,
        *,
        sent_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        limit: int = MAX_MEMORY_ITEMS,
    ) -> list[EvidenceItem]:
        """Facts valid at `sent_at`, obligations and profile lines that answer `query`, best
        first, as `fact:` and `obligation:` evidence. A source that fails to answer
        gives no items."""
        if self._memory is None:
            return []
        try:
            records = self._memory.search(
                ctx,
                query,
                valid_at=ensure_utc(sent_at),
                connection_ids=connection_ids,
                known_at=max(ensure_utc(self._clock.now()), ensure_utc(sent_at)),
                limit=limit,
            )
            flags = event_flags(
                self._store,
                ctx,
                [event for record in records for event in record.supports[:MAX_ALSO_REFS]],
            )
        except (PaError, sqlite3.Error, ValueError):
            # A corrupt row or an unreadable index is no evidence, not an error.
            return []
        items: list[EvidenceItem] = []
        for record in records:
            found = _union_flags(flags.get(event, ()) for event in record.supports[:MAX_ALSO_REFS])
            item = memory_item(record, found)
            if item is not None:
                items.append(item)
        return items[:limit]

    # --- messages ---------------------------------------------------------------------------

    def past_days(self, question: str, sent_at: datetime) -> DayWindow | None:
        """The past days a question names, for a caller that has none of its own (see
        `resolve_past_days`)."""
        return resolve_past_days(question, sent_at)

    def message_items(
        self,
        ctx: TrustedContext,
        query: str,
        *,
        sent_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        window: DayWindow | None = None,
        exclude: Sequence[EventId] = (),
        limit: int = MAX_MESSAGE_ITEMS,
    ) -> list[EvidenceItem]:
        """The items of `message_search`, without the completeness."""
        return self.message_search(
            ctx,
            query,
            sent_at=sent_at,
            connection_ids=connection_ids,
            window=window,
            exclude=exclude,
            limit=limit,
        ).items

    def message_search(
        self,
        ctx: TrustedContext,
        query: str,
        *,
        sent_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        window: DayWindow | None = None,
        exclude: Sequence[EventId] = (),
        limit: int = MAX_MESSAGE_ITEMS,
    ) -> RetrievedMessages:
        """Messages that answer `query`: the hits, then their neighbours. `window` is the day
        range the question named (only a resolved one narrows the search, by the message's own
        time); `exclude` are events shown anyway.

        A window that contains the moment of the question ("today", "this week") may hold only a
        few messages. When it yields fewer than half the slots the rest are filled with the best
        hits from before the window, each labelled "sent before <window>", so a thin day does not
        leave the answer thin. `complete` says the search(es) ran to a complete index status."""
        if self._messages is None or not connection_ids:
            return RetrievedMessages([], complete=False)
        ranged = window is not None and window.resolved
        source_range = (window.start, window.end) if window is not None and ranged else None
        first = self._search(ctx, query, sent_at, connection_ids, source_range, exclude, limit)
        if (
            window is None
            or source_range is None
            or window.end <= ensure_utc(sent_at)  # a past day is strict; see AskService
            or first.hits >= -(-limit // 2)
        ):
            return RetrievedMessages(first.items, first.complete)
        shown = [*exclude, *first.events]
        rest = self._search(
            ctx, query, sent_at, connection_ids, None, shown, limit - first.hits, before=window
        )
        return RetrievedMessages([*first.items, *rest.items], first.complete and rest.complete)

    def _search(
        self,
        ctx: TrustedContext,
        query: str,
        sent_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        source_range: tuple[datetime, datetime] | None,
        exclude: Sequence[EventId],
        limit: int,
        *,
        before: DayWindow | None = None,
    ) -> _Found:
        """One hybrid search, as items. With `before`, only hits sent before that window are kept
        (and no neighbours), each labelled as such."""
        if self._messages is None:
            return _Found([], (), 0, complete=False)
        try:
            found = self._messages.search_with_provenance(
                ctx,
                RetrievalQuery(
                    connection_ids=connection_ids,
                    cutoff=max(ensure_utc(self._clock.now()), ensure_utc(sent_at)),
                    query=_one_line(query),
                    limit=max(1, limit),
                    excerpt_chars=MAX_LINE_CHARS,
                ),
                neighbours=before is None,
                exclude=exclude,
                source_range=source_range,
            )
            hit_flags = event_flags(
                self._store, ctx, [e.evidence.source_event_id for e in found.result.excerpts]
            )
        except (PaError, ValueError):
            return _Found([], (), 0, complete=False)
        complete = found.result.index_status is IndexStatus.COMPLETE
        items: dict[str, EvidenceItem] = {}
        hit_when: dict[str, str] = {}
        hits = 0
        for excerpt in found.result.excerpts:
            if excerpt.event_kind is EventKind.CALENDAR_CHANGE:
                continue  # the agenda reads calendar events, with their times checked
            event_id = excerpt.evidence.source_event_id
            if before is not None:
                instant = anchor_source_at(excerpt.anchor)
                if event_id in exclude or instant is None or instant >= before.start:
                    continue
            item = self._message(
                excerpt,
                flags=hit_flags.get(event_id, ()),
                label="message",
                before=before.label if before is not None else None,
            )
            if item.ref in items:
                continue
            items[item.ref] = item
            hit_when[event_id] = item.when
            hits += 1
        shown = 0
        for near in found.neighbours:
            ref = f"event:{near.excerpt.evidence.source_event_id}"
            if ref in items or shown >= MAX_NEIGHBOUR_ITEMS:
                continue
            if source_range is not None and not _within(near.excerpt, source_range):
                continue  # a named day scopes the neighbours too, not only the hits
            items[ref] = self._neighbour(near, hit_when.get(near.next_to))
            shown += 1
        events = tuple(EventId(ref.removeprefix("event:")) for ref in items)
        return _Found(list(items.values()), events, hits, complete=complete)

    def _neighbour(self, near: Neighbour, hit_time: str | None) -> EvidenceItem:
        """A neighbour is labelled with where it sits: the relation and the hit's own time."""
        relation = _RELATION.get(near.offset, "next to")
        anchor = f"the message sent {hit_time}" if hit_time else "a message above"
        return self._message(near.excerpt, flags=near.flags, label=f"message {relation} {anchor}")

    @staticmethod
    def _message(
        excerpt: EvidenceExcerpt,
        *,
        flags: Sequence[ScanFlag],
        label: str,
        before: str | None = None,
    ) -> EvidenceItem:
        """A message line. The time is the one the message gives for itself (its anchor) when it
        has one, and the ingestion time otherwise. A message added to fill a thin window says
        which window it was sent before."""
        stamp, when = message_stamp(excerpt.anchor, excerpt.evidence.observed_at)
        if before is not None:
            stamp = f"sent before {before} ({when})"
        text = quote(excerpt.text, MAX_LINE_CHARS)
        line = f"{label} | {stamp} | text: {text}{_flag_note(flags)}"
        return EvidenceItem(
            f"event:{excerpt.evidence.source_event_id}", EvidenceKind.MESSAGE, line, when
        )
