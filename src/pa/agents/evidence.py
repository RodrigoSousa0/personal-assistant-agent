"""What the chat path reads as evidence: the typed items a search returns (D4.17c).

These are the types the old `ask` role defined and the chat agent still uses: an `EvidenceItem`
is one citable item (`ref` is what `/why` understands, `line` is rendered by code with every
untrusted string quoted), `EvidenceKind` says what it is, `Retriever` is the lexical or hybrid
search behind it, and `message_stamp` and `task_item` write the time and the task the way every
route renders them. Nothing here reads a message for its meaning, calls a model or writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

from pa.agents.ask_text import quote
from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import (
    EvidenceSearchResult,
    Obligation,
    RetrievalQuery,
    TemporalAnchor,
    TimeWindow,
    TrustedContext,
)
from pa.memory.chunk_index import anchor_source_at
from pa.memory.temporal_resolve import is_date_only_deadline

MAX_LINE_CHARS = 240
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)


class Retriever(Protocol):
    """The existing retrieval (lexical, or the hybrid wrapper): admission, scoping, retraction
    and erasure filters live inside it."""

    def search(self, ctx: TrustedContext, query: RetrievalQuery) -> EvidenceSearchResult: ...


class EvidenceKind(StrEnum):
    CALENDAR = "calendar"
    TASK = "task"
    FACT = "fact"
    MESSAGE = "message"
    STATEMENT = "statement"  # something the owner said earlier, or a profile line with a source
    # A page of a site the owner registered (D5.7): quoted web text, never the owner's words and
    # never support for a fact. Rendered in its own fence, apart from the owner's own evidence.
    REFERENCE = "reference"


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """A citable item. `ref` is what `/why` understands; `line` is rendered by code with every
    untrusted string quoted; `when` is the short time label used in source lines."""

    ref: str
    kind: EvidenceKind
    line: str
    when: str
    # Source events the item rests on. They are not shown as sources, but a stored reply cites
    # them too (`AskReply.stored_refs`), so erasing or retracting any of them scrubs the reply
    # through the same triggers an `event:` citation has.
    also: tuple[str, ...] = ()


def _local(value: datetime) -> datetime:
    return value.astimezone(_BRUSSELS)


def _day(value: datetime) -> str:
    local = _local(value)
    return f"{local:%a} {local.day} {local:%b %Y}"


def _hhmm(value: datetime) -> str:
    return _local(value).strftime("%H:%M")


def message_stamp(anchor: TemporalAnchor, observed_at: datetime) -> tuple[str, str]:
    """How a message's time reads in a source line: ("sent Tue 20 Oct 2026 19:45", the time part).
    The time is the one the message gives for itself (its anchor); a date-only anchor says so, and
    a message whose anchor has no usable instant falls back to when it was received."""
    instant = anchor_source_at(anchor)
    if instant is not None and anchor.at is not None:
        when = f"{_day(instant)} {_hhmm(instant)}"
        return f"sent {when}", when
    if instant is not None:
        when = _day(instant)
        return f"sent {when} (date only)", when
    when = f"{_day(observed_at)} {_hhmm(observed_at)}"
    return f"received {when}", when


def _due_text(due: TimeWindow) -> tuple[str, bool]:
    """The due value as code reads it, and whether it is a plain date (no time of day)."""
    if due.end is not None and due.zone is not None:
        if is_date_only_deadline(due):
            return f"{_day(due.end)} (date only)", True
        return f"{_day(due.end)} {_hhmm(due.end)}", False
    if due.start is not None:
        return f"{_day(due.start)} {_hhmm(due.start)}", False
    if due.start_day is not None:
        text = f"{due.start_day:%a} {due.start_day.day} {due.start_day:%b %Y} (date only)"
        return text, True
    if due.end_day is not None:
        text = f"{due.end_day:%a} {due.end_day.day} {due.end_day:%b %Y} (date only)"
        return text, True
    return "no date resolved", True


def task_item(obligation: Obligation) -> EvidenceItem:
    due_text, _ = _due_text(obligation.due)
    uncertain = ", uncertain" if obligation.due.uncertain else ""
    said = ""
    if obligation.due.label:
        said = f" | said as: {quote(obligation.due.label, 60)}"
    line = (
        f"task | state: {obligation.state.value} | kind: {obligation.kind.value} | "
        f"due: {due_text}{uncertain}{said} | title: {quote(obligation.title, 120)}"
    )
    return EvidenceItem(f"obligation:{obligation.obligation_id}", EvidenceKind.TASK, line, due_text)


@dataclass(frozen=True, slots=True)
class RetrievedMessages:
    """What a message search found. `complete` is True only when the search ran to a complete
    index status without an error: an empty result is then an absence, and only then may the
    prompt say that no message was sent. An incomplete index, a stale revision or a failure leave
    "none found" as the most that can be said."""

    items: list[EvidenceItem]
    complete: bool


__all__ = [
    "MAX_LINE_CHARS",
    "EvidenceItem",
    "EvidenceKind",
    "RetrievedMessages",
    "Retriever",
    "message_stamp",
    "task_item",
]
