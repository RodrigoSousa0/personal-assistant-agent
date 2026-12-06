"""Where a memory item came from, said without reading any source text (H5a part B2).

A label is built from structure only: the event's own flags (owner turn, `from_me`), its
connection's provider, its resource (the owner's terminal and app turns live under fixed
resources, `interface_of`), its date, and whether its text, retraction or erasure rows exist. No
body, handle, subject or digest text is read, so a label cannot resurrect or leak a source. A
source that is erased, retracted, unknown or another owner's reads the same fixed phrase, so a
label never tells those cases apart.

Dates are shown in Europe/Brussels, converted from the source's own instant, never the note's
creation time.

`SOURCE_NAMES` and `source_name` live here (moved from `pa.cli.voice`, which re-exports them) so
that `pa.memory` never imports `pa.cli`.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import OwnerInterface, RetentionState, TrustedContext
from pa.db.codec import event_from_row
from pa.db.store import Store
from pa.memory.conversation import CHAT_PROVIDER_PREFIX, interface_of
from pa.memory.evidence import require_owner_channel

__all__ = [
    "DATE_UNKNOWN",
    "GONE",
    "SOURCE_NAMES",
    "SourceLabel",
    "SourceSummary",
    "label_sources",
    "render_sources",
    "source_name",
    "summarise_sources",
]

SOURCE_NAMES = {
    "gmail": "Gmail",
    "google_calendar": "Google Calendar",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    # The owner's own app and terminal turns (H1a-2), never a source John reads.
    "local_owner": "App and terminal",
    # Synthetic providers of the demo mode: the word "fixture" is internal.
    "chat_fixture": "Demo chat",
    "calendar_fixture": "Demo calendar",
    "fake_mail": "Demo mail",
    "mail_fixture": "Demo mail",
}

# Equal to `pa.memory.notes.EVENT_REF_PREFIX` (pinned by a test): this module is reached from
# `pa.cli.voice`, so it must not import a chat module (`tests/policy/test_evaluation_closure`).
EVENT_REF_PREFIX = "event:"
# Equal to `pa.cli.render._SANE_YEARS` (pinned by a test): provider instants are untrusted and a
# year outside this band can overflow `astimezone`.
_SANE_YEARS = range(1900, 2201)
GONE = "a source that is gone"
DATE_UNKNOWN = "date unknown"
_UNKNOWN_PROVIDER = "source"
_KEPT_NO_LONGER = "text no longer kept"
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
_BATCH = 400
_INTERFACE_WORDS = {
    OwnerInterface.TELEGRAM: "Telegram",
    OwnerInterface.TERMINAL: "the terminal",
    OwnerInterface.APP: "the app",
}


def _sane(value: datetime) -> bool:
    return value.tzinfo is not None and value.year in _SANE_YEARS


def _day(value: datetime | None) -> str | None:
    """The Brussels date of `value`, or None when it is missing or cannot be converted."""
    if value is None or not _sane(value):
        return None
    try:
        return value.astimezone(_BRUSSELS).date().isoformat()
    except (OverflowError, ValueError):
        return None


def _stamp(value: datetime | None) -> float:
    if value is None or not _sane(value):
        return 0.0
    try:
        return value.timestamp()
    except (OverflowError, ValueError, OSError):
        return 0.0


def source_name(provider: str) -> str:
    known = SOURCE_NAMES.get(provider)
    if known:
        return known
    words = provider.replace("_", " ").replace("fixture", "demo").strip()
    return words.capitalize() or "Source"


@dataclass(frozen=True, slots=True)
class SourceLabel:
    """One source of a memory item. `at` is None for a source that is gone; `chat` is an opaque
    key of the conversation it came from (never shown), used only to count chats."""

    ref: str
    phrase: str
    at: datetime | None = None  # None: no sane date (or gone)
    chat: str | None = None
    text_kept: bool = True
    live: bool = False  # the source exists, is not retracted and is the owner's
    # A provider key of `SOURCE_NAMES` (live sources only), so the app can tell mail from chat.
    provider: str | None = None

    @property
    def gone(self) -> bool:
        return not self.live

    def text(self) -> str:
        """The label as one fragment: `your message in Telegram, 2026-10-26`."""
        if not self.live:
            return self.phrase
        parts = [self.phrase, _day(self.at) or DATE_UNKNOWN]
        if not self.text_kept:
            parts.append(_KEPT_NO_LONGER)
        return ", ".join(parts)


_SELECT = (
    "SELECT e.*, c.provider AS conn_provider,"
    " EXISTS (SELECT 1 FROM conversation_turns t WHERE t.owner_id = e.owner_id"
    "  AND t.event_id = e.event_id AND t.role = 'owner') AS owner_turn,"
    " EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
    "  AND r.event_id = e.event_id) AS retracted,"
    " EXISTS (SELECT 1 FROM source_bodies b WHERE b.owner_id = e.owner_id"
    "  AND b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped') AS has_text"
    " FROM source_events e LEFT JOIN connections c"
    " ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
    " WHERE e.owner_id = ? AND e.event_id IN ({marks})"
)


def label_sources(
    store: Store, ctx: TrustedContext, refs: Collection[str]
) -> dict[str, SourceLabel]:
    """A label for each reference in `refs` (every one gets an entry), by one read per 400
    events. Reads only flags, dates and existence; never a body."""
    require_owner_channel(ctx)
    out = {ref: SourceLabel(ref, GONE) for ref in refs}
    wanted = {
        ref.removeprefix(EVENT_REF_PREFIX): ref for ref in out if ref.startswith(EVENT_REF_PREFIX)
    }
    ids = list(wanted)
    with store.db.reader() as conn:
        for start in range(0, len(ids), _BATCH):
            batch = ids[start : start + _BATCH]
            sql = _SELECT.format(marks=", ".join("?" for _ in batch))
            for row in conn.execute(sql, (ctx.owner_id, *batch)):
                if row["retention"] != RetentionState.RETAINED.value or row["retracted"]:
                    continue
                event = event_from_row(row)
                at = next(
                    (
                        c
                        for c in (event.source_created_at, event.anchor.at, event.observed_at)
                        if c is not None and _sane(c)
                    ),
                    None,
                )
                if row["owner_turn"] and event.provider_id.startswith(CHAT_PROVIDER_PREFIX):
                    phrase = f"your message in {_INTERFACE_WORDS[interface_of(event.resource_id)]}"
                else:
                    # Only a name the code knows: a provider string never reaches a label raw.
                    name = SOURCE_NAMES.get(row["conn_provider"] or "", _UNKNOWN_PROVIDER)
                    phrase = (
                        f"your {name} message" if event.from_me else f"a contact's {name} message"
                    )
                out[wanted[event.event_id]] = SourceLabel(
                    wanted[event.event_id],
                    phrase,
                    at,
                    f"{event.connection_id}/{event.resource_id}",
                    bool(row["has_text"]),
                    True,
                    row["conn_provider"] if row["conn_provider"] in SOURCE_NAMES else None,
                )
    return out


def render_sources(labels: Sequence[SourceLabel], *, shown: int = 2) -> str:
    """`from A; B and 1 more`: newest first, at most `shown` named. Empty for no labels."""
    if not labels:
        return ""
    ordered = sorted(labels, key=lambda s: (s.gone, s.at is None, -_stamp(s.at)))
    named = "; ".join(s.text() for s in ordered[:shown])
    rest = len(ordered) - shown
    return f"from {named}" + (f" and {rest} more" if rest > 0 else "")


@dataclass(frozen=True, slots=True)
class SourceSummary:
    chats: int
    messages: int
    newest: datetime | None

    def text(self) -> str:
        if self.messages == 0:
            return "from sources that are gone"
        chats = f"{self.chats} chat" + ("" if self.chats == 1 else "s")
        messages = f"{self.messages} message" + ("" if self.messages == 1 else "s")
        day = _day(self.newest)
        newest = "" if day is None else f", newest {day}"
        return f"from {chats}, {messages}{newest}"


def summarise_sources(labels: Sequence[SourceLabel]) -> SourceSummary:
    """Counts over the sources that still exist: distinct chats, messages, the newest date."""
    live = [s for s in labels if s.live]
    dated = [s.at for s in live if s.at is not None and _day(s.at) is not None]
    return SourceSummary(
        chats=len({s.chat for s in live}),
        messages=len(live),
        newest=max(dated, key=_stamp, default=None),
    )
