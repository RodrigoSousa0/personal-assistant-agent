"""Styled owner text: what a span means, how Telegram draws it, and the words code may say.

One value, `Styled` (text plus spans), is shared by Telegram and the terminal. Telegram gets
`entities` computed by code from code-known offsets in UTF-16 units; it never gets `parse_mode`,
so a `<b>`, a `[x](http://...)` or a `**APPROVED**` in a source or a model text cannot become a
link, a mention or a command. The entity types are a closed list (bold, italic, code,
date_time and blockquote); no link, mention, custom emoji, pre or spoiler can be built here.

`RECORD` (a blockquote) is drawn only for the result lines code writes under a reply. The Markdown
converter never emits it, so the bar is a structural provenance cue: a model can type
"Added: ...", but it cannot draw it inside the bar.

The converter (`markdown_to_styled`) reads Markdown syntax characters only (`*`, `_`, `` ` ``,
`#`, `-`, digits followed by a dot), never words, so it is parsing and not language routing.

Words code does say (labels such as "Added" and the reason behind a refusal) come from one small
English and Portuguese catalogue keyed by the transport's language, English otherwise (AD-30
section 11.7). The typed category stays in the logs and the action record; the owner reads a
phrase. The marker, the date and the layout carry the meaning in every language.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Self
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import TimeWindow

MAX_SPANS = 64  # Telegram accepts more; a reply that needs more is not a phone message
MAX_FORMAT_CHARS = 1500  # a payload string is at most 2,000 characters
EN_DASH = "\u2013"


class Mark(StrEnum):
    """What a span means, not how it looks."""

    STRONG = "strong"  # Telegram bold, terminal bold
    SOFT = "soft"  # Telegram italic, terminal dim
    CODE = "code"  # Telegram code (tap to copy), terminal command style
    DATE = "date"  # Telegram date_time (weekday and date in the viewer's locale), terminal plain
    RECORD = "record"  # Telegram blockquote: code-written result lines only


_ENTITY_TYPE = {
    Mark.STRONG: "bold",
    Mark.SOFT: "italic",
    Mark.CODE: "code",
    Mark.DATE: "date_time",
    Mark.RECORD: "blockquote",
}
_MARK_OF_TYPE = {value: key for key, value in _ENTITY_TYPE.items()}
_FORMAT_CODE = {
    Mark.STRONG: "s",
    Mark.SOFT: "i",
    Mark.CODE: "c",
    Mark.DATE: "d",
    Mark.RECORD: "r",
}
_MARK_OF_CODE = {value: key for key, value in _FORMAT_CODE.items()}
DATE_FORMAT = "wd"  # weekday and short date, drawn by the client in the viewer's language
# Which entity types another may contain (Bot API nesting). Code and date hold nothing; a
# blockquote never sits inside anything.
_MAY_CONTAIN = {
    "blockquote": {"bold", "italic", "code", "date_time"},
    "bold": {"italic", "date_time"},
    "italic": {"bold", "date_time"},
    "code": set(),
    "date_time": set(),
}


def utf16_units(text: str) -> int:
    """Telegram counts offsets and lengths in UTF-16 code units: a character outside the basic
    plane (most emoji) is two. A lone surrogate is counted, not an error."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


@dataclass(frozen=True, slots=True)
class Span:
    mark: Mark
    start: int  # str indices, end exclusive
    end: int
    unix_time: int | None = None  # DATE only

    def __post_init__(self) -> None:
        if not 0 <= self.start < self.end:
            raise ValueError("a span covers at least one character")
        if (self.mark is Mark.DATE) != (self.unix_time is not None):
            raise ValueError("a date span, and only a date span, carries a time")

    def shifted(self, by: int) -> Span:
        return Span(self.mark, self.start + by, self.end + by, self.unix_time)


class Marker(StrEnum):
    """Why a result line exists, as a symbol. The Telegram glyph is a single emoji without a
    joiner (joiners are stripped from titles); the terminal gets a one-cell glyph."""

    DONE = "done"
    FAILED = "failed"
    UNKNOWN = "unknown"
    WAITING = "waiting"
    PROGRESS = "progress"
    REMINDER = "reminder"
    NEW = "new"


GLYPHS: dict[Marker, tuple[str, str]] = {  # (telegram, terminal ascii)
    Marker.DONE: ("✅", "+"),
    Marker.FAILED: ("❌", "x"),
    Marker.UNKNOWN: ("⚠️", "!"),
    Marker.WAITING: ("\U0001f449", "o"),
    Marker.PROGRESS: ("⏳", "..."),
    Marker.REMINDER: ("⏰", "!"),
    Marker.NEW: ("\U0001f195", "*"),
}
# One symbol per kind of task. A symbol, not a word: it reads the same in every language.
KIND_GLYPHS = {
    "travel": "✈️",
    "bill": "\U0001f9fe",
    "deadline": "⏳",
    "meeting": "\U0001f465",
    "other": "\U0001f4cc",
}


def kind_glyph(kind: str) -> str:
    return KIND_GLYPHS.get(kind, KIND_GLYPHS["other"])


HANDLE_CHARS = 6


def task_handle(obligation_id: str) -> str:
    """`#859af5`: `#` and the first six characters after `obl_`, what every owner-facing text
    shows instead of the 36-character ID. A shorter ID (a test seed) shows what there is. The
    full ID stays in the database, the button tokens, `--json` and the logs; the owner may type
    the handle back (`pa.channel.task_refs`)."""
    rest = obligation_id[4:] if obligation_id.startswith("obl_") else obligation_id
    return f"#{rest[:HANDLE_CHARS]}"


LONG_HANDLE_CHARS = 8


def task_handles(obligation_ids: Iterable[str]) -> dict[str, str]:
    """The handle of each ID for one list: six characters, and eight for the tasks whose six
    would look the same as another one's in this list (so the owner never types a handle that
    two shown tasks share). The same ID always maps to the same handle within the list."""
    unique = list(dict.fromkeys(obligation_ids))
    short = {oid: task_handle(oid) for oid in unique}
    counts = Counter(short.values())
    return {
        oid: handle
        if counts[handle] == 1
        else f"#{(oid[4:] if oid.startswith('obl_') else oid)[:LONG_HANDLE_CHARS]}"
        for oid, handle in short.items()
    }


_GLYPH_ASCII = {telegram: ascii_ for telegram, ascii_ in GLYPHS.values()}


@dataclass(frozen=True, slots=True)
class Styled:
    text: str
    spans: tuple[Span, ...] = ()

    def plain(self, *, ascii_markers: bool = False) -> str:
        """The text alone: the conversation log, minimal mode and the model's context keep this.
        `ascii_markers` swaps the marker emoji at the start of a result line for an ASCII glyph
        (the terminal under `JOHN_ASCII`)."""
        if not ascii_markers:
            return self.text
        return "\n".join(ascii_line(line) for line in self.text.split("\n"))

    def __str__(self) -> str:
        return self.text

    def format(self) -> str | None:
        """The compact `format` argument of a `notify_owner` payload, or None for no style."""
        return encode_format(self)

    def telegram_entities(self) -> list[dict[str, object]]:
        """Entities for `sendMessage`, with UTF-16 offsets computed once from the str indices."""
        if not self.spans:
            return []
        # Prefix sums over code points: one pass, not one encode per span.
        offsets = [0]
        for char in self.text:
            offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))
        entities: list[dict[str, object]] = []
        for span in sorted(self.spans, key=lambda s: (s.start, -s.end)):
            entity: dict[str, object] = {
                "type": _ENTITY_TYPE[span.mark],
                "offset": offsets[span.start],
                "length": offsets[span.end] - offsets[span.start],
            }
            if span.mark is Mark.DATE:
                entity["unix_time"] = span.unix_time
                entity["date_time_format"] = DATE_FORMAT
            entities.append(entity)
        return entities


def ascii_line(line: str) -> str:
    """`line` with a marker emoji at its start swapped for its ASCII glyph; any other line is
    returned as it is. The check is on the first symbol, not on any word."""
    for glyph, replacement in sorted(_GLYPH_ASCII.items(), key=lambda item: -len(item[0])):
        if line.startswith(glyph):
            return replacement + line[len(glyph) :]
    return line


class RecordLine(str):
    """A result line that code wrote, with the spans of its title and date.

    It is a `str` so the turn state, the logs and every join of lines keep working on text; the
    spans ride along for the one place that draws them (`compose_styled`)."""

    spans: tuple[Span, ...]

    def __new__(cls, text: str, spans: tuple[Span, ...] = ()) -> Self:
        line = super().__new__(cls, text)
        line.spans = spans
        return line


class StyledBuilder:
    """Appends segments and keeps the offsets, so no renderer counts characters by hand."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._spans: list[Span] = []
        self._length = 0

    @property
    def length(self) -> int:
        """The characters appended so far."""
        return self._length

    def add(self, text: str, mark: Mark | None = None) -> Self:
        if text:
            if mark is not None:
                if mark is Mark.DATE:
                    raise ValueError("use date() for a date")
                self._spans.append(Span(mark, self._length, self._length + len(text)))
            self._parts.append(text)
            self._length += len(text)
        return self

    def date(self, day: date) -> Self:
        """`2026-10-30`, drawn by the client as the weekday and date in the viewer's language.
        The time is noon Brussels, so the viewer's own zone cannot move the day."""
        text = day.isoformat()
        self._spans.append(Span(Mark.DATE, self._length, self._length + len(text), noon_unix(day)))
        self._parts.append(text)
        self._length += len(text)
        return self

    def moment(self, value: datetime) -> Self:
        """`2026-10-30 15:00`: the date as a date span, the clock as plain text. The zone
        abbreviation is added only in the hour that happens twice."""
        local = _local(value)
        self.date(local.date())
        return self.add(f" {local:%H:%M}" + _zone_if_repeated(local))

    def window(self, start: datetime, end: datetime) -> Self:
        """`2026-10-30 15:00-16:00` (en dash) inside one local day, otherwise both ends in full
        with a spaced en dash (`2026-10-30 23:00 - 2026-10-31 01:00`). A window touching the
        repeated hour is written in full too, because the wall time alone names two instants."""
        first, last = _local(start), _local(end)
        if first.date() == last.date() and not _repeated(first) and not _repeated(last):
            self.date(first.date())
            return self.add(f" {first:%H:%M}{EN_DASH}{last:%H:%M}")
        self.moment(start)
        self.add(f" {EN_DASH} ")
        return self.moment(end)

    def append(self, other: Styled) -> Self:
        """`other` at the end, with its spans moved to where its text now sits."""
        for span in other.spans:
            self._spans.append(span.shifted(self._length))
        self._parts.append(other.text)
        self._length += len(other.text)
        return self

    def clocks(self, start: datetime, end: datetime) -> Self:
        """`07:00-10:00` (en dash) for a span that begins and ends on one local day; otherwise
        the start's clock and the end in full (`23:00 - 2026-10-31 01:00`). The zone abbreviation
        is added only to a clock in the hour that happens twice."""
        first, last = _local(start), _local(end)
        self.add(f"{first:%H:%M}{_zone_if_repeated(first)}")
        if first.date() == last.date():
            return self.add(f"{EN_DASH}{last:%H:%M}{_zone_if_repeated(last)}")
        self.add(f" {EN_DASH} ")
        return self.moment(end)

    def due(self, window: TimeWindow, language: str | None = None) -> Self:
        """The one due-date rendering of every channel: an instant is a date and a clock, a day
        is a date, a range joins its ends with an en dash, and an unset window says so. A window
        marked uncertain ends with `?`. The words come from the catalogue."""
        self._window_of(window, language)
        dated = any((window.start, window.end, window.start_day, window.end_day))
        if window.uncertain and dated:
            self.add(" ?")
        return self

    def _window_of(self, window: TimeWindow, language: str | None) -> None:
        if window.start is not None and window.end is not None and window.start < window.end:
            self.window(window.start, window.end)
        elif window.start is not None:
            self.moment(window.start)
        elif window.start_day is not None and window.end_day is not None:
            # A day window's end is exclusive: 30 to 31 October is the 30th alone.
            last = max(window.start_day, window.end_day - timedelta(days=1))
            self.date(window.start_day)
            if last != window.start_day:
                self.add(EN_DASH).date(last)
        elif window.start_day is not None:
            self.date(window.start_day)
        elif window.end is not None:
            self.add(f"{label('by', language)} ").moment(window.end)
        elif window.end_day is not None:
            self.add(f"{label('by', language)} ").date(window.end_day)
        else:
            self.add(label("no_date", language))

    def build(self) -> Styled:
        return Styled("".join(self._parts), tuple(self._spans))

    def record(self) -> RecordLine:
        built = self.build()
        return RecordLine(built.text, built.spans)


_ZONE = ZoneInfo(OWNER_TIMEZONE)


def _local(value: datetime) -> datetime:
    return value.astimezone(_ZONE)


def _repeated(local: datetime) -> bool:
    return local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset()


def _zone_if_repeated(local: datetime) -> str:
    return f" {local:%Z}" if _repeated(local) else ""


def noon_unix(day: date) -> int:
    """12:00 Brussels on `day` as Unix time. Noon is never inside a clock change. Noon Brussels is
    10:00 or 11:00 UTC, so a viewer between UTC-10 and UTC+12 sees the same calendar date all
    year; outside that range it can be off by one day."""
    return int(datetime.combine(day, time(12), tzinfo=_ZONE).astimezone(UTC).timestamp())


# --- the compact `format` argument ------------------------------------------------------------


def encode_format(styled: Styled) -> str | None:
    """`s:0:18;c:40:36;d:22:10:1798110000;r:60:52` (mark, start and length in UTF-16 units, and
    the Unix time of a date). None when there is nothing to draw or when the spans are not ones
    the adapter would accept; text without style is always a safe send."""
    entities = styled.telegram_entities()
    if not entities or len(entities) > MAX_SPANS:
        return None
    try:
        validate_entities(entities, utf16_units(styled.text))
    except ValueError:
        return None
    items = []
    for entity in entities:
        code = _FORMAT_CODE[_MARK_OF_TYPE[str(entity["type"])]]
        item = f"{code}:{entity['offset']}:{entity['length']}"
        if entity["type"] == "date_time":
            item += f":{entity['unix_time']}"
        items.append(item)
    encoded = ";".join(items)
    return encoded if len(encoded) <= MAX_FORMAT_CHARS else None


_ITEM = re.compile(r"([sicdr]):([0-9]{1,5}):([0-9]{1,5})(?::([0-9]{1,11}))?")


def decode_format(text: str, units: int) -> list[dict[str, object]]:
    """The entities a `format` argument names, validated against a text of `units` UTF-16 units.
    Raises ValueError for anything that is not exactly what `encode_format` writes, so a
    malformed or hand-made value never reaches Telegram."""
    if not text or len(text) > MAX_FORMAT_CHARS:
        raise ValueError("the format is empty or too long")
    entities: list[dict[str, object]] = []
    for item in text.split(";"):
        found = _ITEM.fullmatch(item)
        if found is None:
            raise ValueError("the format has an item that is not well formed")
        code, offset, length, unix = found.groups()
        mark = _MARK_OF_CODE[code]
        if (mark is Mark.DATE) != (unix is not None):
            raise ValueError("only a date carries a time")
        entity: dict[str, object] = {
            "type": _ENTITY_TYPE[mark],
            "offset": int(offset),
            "length": int(length),
        }
        if unix is not None:
            entity["unix_time"] = int(unix)
            entity["date_time_format"] = DATE_FORMAT
        entities.append(entity)
    validate_entities(entities, units)
    return entities


def validate_entities(entities: list[dict[str, object]], units: int) -> None:
    """The closed rules of an entity list, shared by the encoder and the Telegram adapter:
    known types only, inside the text, at most `MAX_SPANS`, and nested the way the Bot API
    allows. Raises ValueError."""
    if not entities or len(entities) > MAX_SPANS:
        raise ValueError("a message carries 1-64 entities")
    boxes: list[tuple[int, int, str]] = []
    for entity in entities:
        kind, offset, length = entity.get("type"), entity.get("offset"), entity.get("length")
        if not isinstance(kind, str) or kind not in _MAY_CONTAIN:
            raise ValueError("this entity type is not allowed")
        allowed = {"type", "offset", "length"}
        if kind == "date_time":
            allowed |= {"unix_time", "date_time_format"}
            if (
                entity.get("date_time_format") != DATE_FORMAT
                or not isinstance(entity.get("unix_time"), int)
                or isinstance(entity.get("unix_time"), bool)
            ):
                raise ValueError("a date entity carries a time and the weekday format")
        if set(entity) != allowed:
            raise ValueError("an entity carries only its type, offset, length and date fields")
        if (
            not isinstance(offset, int)
            or not isinstance(length, int)
            or isinstance(offset, bool)
            or isinstance(length, bool)
            or offset < 0
            or length < 1
            or offset + length > units
        ):
            raise ValueError("an entity lies outside the text")
        boxes.append((offset, offset + length, kind))
    for index, (a_start, a_end, a_kind) in enumerate(boxes):
        for b_start, b_end, b_kind in boxes[index + 1 :]:
            if a_end <= b_start or b_end <= a_start:
                continue  # apart
            if (a_start, a_end) == (b_start, b_end):
                if a_kind == b_kind:
                    raise ValueError("the same range is marked twice")
                inner_outer = [(a_kind, b_kind), (b_kind, a_kind)]
                if not any(b in _MAY_CONTAIN[a] for a, b in inner_outer):
                    raise ValueError("these two styles cannot share a range")
                continue
            a_holds_b = a_start <= b_start and b_end <= a_end
            b_holds_a = b_start <= a_start and a_end <= b_end
            if a_holds_b and b_kind in _MAY_CONTAIN[a_kind]:
                continue
            if b_holds_a and a_kind in _MAY_CONTAIN[b_kind]:
                continue
            raise ValueError("entities overlap without nesting")


def format_for(original: str, sent: str, format_text: str | None) -> str | None:
    """The `format` that still fits `sent` when `original` was shortened or cut by a later
    step: only spans wholly inside the part both share survive. None when nothing does."""
    if format_text is None:
        return None
    if sent == original:
        return format_text
    common = 0
    for a, b in zip(original, sent, strict=False):
        if a != b:
            break
        common += 1
    limit = utf16_units(original[:common])
    kept = []
    for item in format_text.split(";"):
        found = _ITEM.fullmatch(item)
        if found is not None and int(found.group(2)) + int(found.group(3)) <= limit:
            kept.append(item)
    return ";".join(kept) or None


# --- the model's Markdown, structurally -------------------------------------------------------

_FENCE = re.compile(r"\s*```")
_HEADING = re.compile(r"\s{0,3}#{1,6}\s+(\S.*?)\s*$")
_BULLET = re.compile(r"(\s*)[-*+]\s+(\S.*)$")
_RULE = re.compile(r"\s*([-*_])(?:\s*\1){2,}\s*$")
_QUOTE = re.compile(r"\s*>\s?(.*)$")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")


def _boundary_open(line: str, index: int) -> bool:
    return index == 0 or not line[index - 1].isalnum()


def _boundary_close(line: str, end: int) -> bool:
    return end >= len(line) or not line[end].isalnum()


def _inline(line: str, *, inside_strong: bool = False) -> tuple[str, list[tuple[Mark, int, int]]]:
    """`**x**` and `__x__` to STRONG, `*x*` and `_x_` to SOFT, `` `x` `` to CODE, a Markdown link
    to `label (url)`. A marker with no closing partner on the line stays as written. STRONG holds
    SOFT only; CODE holds nothing."""
    out: list[str] = []
    spans: list[tuple[Mark, int, int]] = []
    length = 0
    i, n = 0, len(line)

    def emit(piece: str) -> None:
        nonlocal length
        out.append(piece)
        length += len(piece)

    while i < n:
        char = line[i]
        if char == "`" and not inside_strong:
            close = line.find("`", i + 1)
            if close > i + 1:
                spans.append((Mark.CODE, length, length + close - i - 1))
                emit(line[i + 1 : close])
                i = close + 1
                continue
        elif char == "[" and not inside_strong:
            link = _LINK.match(line, i)
            if link is not None:
                emit(f"{link.group(1)} ({link.group(2)})")
                i = link.end()
                continue
        elif char in "*_" and line.startswith(char * 2, i):
            token = char * 2
            close = line.find(token, i + 2)
            inner = line[i + 2 : close] if close > i + 2 else ""
            if (
                not inside_strong
                and inner
                and inner == inner.strip()
                and (char == "*" or (_boundary_open(line, i) and _boundary_close(line, close + 2)))
            ):
                text, inner_spans = _inline(inner, inside_strong=True)
                spans.append((Mark.STRONG, length, length + len(text)))
                spans.extend((m, s + length, e + length) for m, s, e in inner_spans)
                emit(text)
                i = close + 2
                continue
            emit(token)  # no partner: both characters stay as written
            i += 2
            continue
        elif char in "*_" and _boundary_open(line, i) and i + 1 < n and not line[i + 1].isspace():
            close = i + 1
            found = -1
            while True:
                close = line.find(char, close)
                if close < 0:
                    break
                if (
                    close > i + 1
                    and not line[close - 1].isspace()
                    and line[close - 1] != char
                    and _boundary_close(line, close + 1)
                    and line[close + 1 : close + 2] != char
                ):
                    found = close
                    break
                close += 1
            if found > 0:
                text, inner_spans = _inline(line[i + 1 : found], inside_strong=True)
                spans.append((Mark.SOFT, length, length + len(text)))
                spans.extend((m, s + length, e + length) for m, s, e in inner_spans)
                emit(text)
                i = found + 1
                continue
        emit(char)
        i += 1
    return "".join(out), spans


def markdown_to_styled(model_text: str) -> Styled:
    """The model's part of a reply as styled text. Block rules per line, inline rules inside a
    line; anything that does not close stays as the model wrote it. It never emits `RECORD`, so
    a "> quote" becomes plain text, and at most `MAX_SPANS` spans are made (the rest of the
    text stays as written)."""
    raw = model_text.split("\n")
    # A fence is only a fence when it closes; an open one stays as text.
    fences = [i for i, line in enumerate(raw) if _FENCE.match(line)]
    paired = set(fences[: len(fences) - (len(fences) % 2)])
    lines: list[str] = []
    spans: list[Span] = []
    in_fence = False
    offset = 0

    def put(text: str, found: list[tuple[Mark, int, int]]) -> None:
        nonlocal offset
        for mark, start, end in found:
            if end > start:
                spans.append(Span(mark, offset + start, offset + end))
        lines.append(text)
        offset += len(text) + 1

    for index, line in enumerate(raw):
        if len(spans) >= MAX_SPANS:
            put(line, [])
            continue
        if index in paired:
            in_fence = not in_fence
            continue  # the fence line itself is removed
        if in_fence:
            body = line.rstrip()
            lead = len(body) - len(body.lstrip())
            put(body, [(Mark.CODE, lead, len(body))] if body.strip() else [])
            continue
        if _RULE.fullmatch(line):
            continue
        heading = _HEADING.fullmatch(line)
        if heading is not None:
            text, found = _inline(heading.group(1))
            # One bold line: inner bold would only repeat it, and the Bot API refuses code
            # inside bold.
            found = [item for item in found if item[0] not in (Mark.STRONG, Mark.CODE)]
            put(text, [(Mark.STRONG, 0, len(text)), *found])
            continue
        bullet = _BULLET.fullmatch(line)
        if bullet is not None:
            indent = "  " if len(bullet.group(1)) >= 2 else ""
            text, found = _inline(bullet.group(2))
            prefix = f"{indent}• "
            put(prefix + text, [(m, s + len(prefix), e + len(prefix)) for m, s, e in found])
            continue
        quote = _QUOTE.fullmatch(line)
        if quote is not None:
            line = quote.group(1)
        text, found = _inline(line)
        put(text, found)
    capped = tuple(sorted(spans, key=lambda s: (s.start, -s.end)))[:MAX_SPANS]
    return Styled("\n".join(lines), capped)


# --- result lines under a reply ---------------------------------------------------------------


def _valid_spans(model: Styled, room: int) -> list[Span]:
    """The model spans that are valid on their own, at most `room` of them. Model text is
    untrusted: one bad span (bold over code) or too many must cost only itself, never the
    code-written record bar that follows."""
    kept: list[Span] = []
    units = utf16_units(model.text)
    for span in model.spans:
        if len(kept) >= max(room, 0):
            break
        try:
            validate_entities(Styled(model.text, (*kept, span)).telegram_entities(), units)
        except ValueError:
            continue
        kept.append(span)
    return kept


def compose_blocks(model: Styled, records: list[str]) -> Styled:
    """The model's text, one blank line, then the result lines inside one RECORD span. A line
    that is a `RecordLine` brings its own title and date spans; a plain line is just text."""
    if not records:
        return model
    body = "\n".join(records)
    record_spans = sum(len(line.spans) for line in records if isinstance(line, RecordLine)) + 1
    spans = list(_valid_spans(model, MAX_SPANS - record_spans))
    base = len(model.text) + 2 if model.text else 0
    cursor = base
    for line in records:
        if isinstance(line, RecordLine):
            spans.extend(span.shifted(cursor) for span in line.spans)
        cursor += len(line) + 1
    if body.strip():
        spans.append(Span(Mark.RECORD, base, base + len(body)))
    text = f"{model.text}\n\n{body}" if model.text else body
    return Styled(text, tuple(sorted(spans, key=lambda s: (s.start, -s.end))))


# --- fixed text that names commands -----------------------------------------------------------

WHY_MARK = "\u2139\ufe0f"  # the same symbol as the why button

# A command in text that code wrote: `/done`, `/snooze <id> <when>`, `/done obl_seed_1`. An ID has
# an underscore (`obl_`, `act_`, `conn_`). Only ever applied to fixed code-written text, never to
# anything a person, a model or a source wrote, so no outside text can become a code span.
_COMMAND = re.compile(r"(?<![\w/])/[a-z]+(?: (?:<[a-z]+>|[a-z]+_[A-Za-z0-9_.-]*[A-Za-z0-9_]))*")


def commands_as_code(text: str) -> Styled:
    """`text` with each command it names drawn as code (tap to copy). For fixed text only."""
    spans = tuple(Span(Mark.CODE, m.start(), m.end()) for m in _COMMAND.finditer(text))
    return Styled(text, spans[:MAX_SPANS])


def due_plain(window: TimeWindow, language: str | None = None) -> str:
    """The due date as plain text, for the terminal and the logs."""
    return StyledBuilder().due(window, language).build().text


def when_plain(value: datetime) -> str:
    """`2026-10-30 15:00` in the owner's zone, the abbreviation only in the repeated hour."""
    return StyledBuilder().moment(value).build().text


# --- words code says --------------------------------------------------------------------------

LABELS: dict[str, dict[str, str]] = {
    "en": {
        "added": "Added",
        "moved": "Moved",
        "deleted": "Deleted",
        "not_done": "Not done",
        "needs_ok": "Needs confirmation",
        "unknown": "Unknown",
        "in_progress": "In progress",
        "task_added": "Task added",
        "task_done": "Task done",
        "task_snoozed": "Task snoozed",
        "task_accepted": "Task accepted",
        "task_dismissed": "Task dismissed",
        "task_cancelled": "Task cancelled",
        "forgot": "Forgot",
        "searched": "Searched",
        "read_page": "Read",
        "program_footer": "From {name}, a program you added, {time}. John AI did not check it.",
        "saved": "Saved",
        "not_kept": "Not kept",
        "more_saved": "+{n} more (john memory)",
        "still_stored": "Still stored",
        "source_message": "the message it came from",
        "updated": "Updated",
        "pinned": "Pinned",
        "unpinned": "Unpinned",
        "skill_removed": "Skill removed",
        "skill_learned": "I learned a skill",
        "workflow_learned": "I learned a procedure",
        "awf_learned": "I learned a workflow",
        "awf_on": "Workflow on",
        "awf_removed": "Workflow removed",
        "awf_needs_code": "Needs your confirmation in the app to switch on.",
        "awf_used": "Used workflow",
        "workflow_on": "Procedure on",
        "workflow_not_now": "Procedure left off",
        "paused": "Paused",
        "resumed": "Resumed",
        "check_calendar": "check Google Calendar",
        "not_retried": "not retried",
        "being_sent": "the change is being sent",
        "already_saved": "Already saved",
        "due": "due",
        "until": "until",
        "no_date": "no date",
        "date_only": "date only",
        "more": "more",
        "by": "by",
        "invitation": "Invitation",
        "new_task": "New task",
        "possible_task": "Possible task",
        "date_unclear": "Date unclear",
        "source": "Source",
        "was_due": "was due",
        "due_cap": "Due",
        "more_new_tasks": "more new tasks",
        "more_new_task": "more new task",
        # D11.10: the plainer new-task notice and the short task handle.
        "suggested_task": "Suggested task",
        "ambiguous_task": "Two tasks start with that, type a few more characters, for example:",
        "reminders_together": "reminders came due together",
        "waiting_approval": "Waiting for your approval",
        "approval_rule": (
            "Nothing has changed yet. Only the exact approve line approves; "
            "\u201cyes\u201d is not enough."
        ),
        "valid_until": "Valid until",
        "on_your_phone": "On your phone",
        # TGUX: the single new-task notice says where it came from; a catch-up is one message.
        "from_source": "From",
        "noticed_tasks": "new things John AI noticed",
        "noticed_task": "new thing John AI noticed",
        "needs_your_ok": "Needs your OK",
        "add_to_calendar_q": "Add to your calendar?",
        "task_prepared": "Task prepared",
        "routine_update": "Routine update ready",
        "version": "Version",
        "was": "was",
        "accept_or_dismiss": "Accept to use it or Dismiss to drop it.",
        "status_proposed": "a next step is ready to review",
        "status_needs_context": "more context needed",
        "status_blocked": "needs your input",
        "status_finished": "preparation finished",
        "still_open": "Still open",
        "open_questions": "open questions",
        "open_question": "open question",
        "changes_wait": "changes wait for your approval",
        "change_waits": "change waits for your approval",
        "options": "options",
        "option": "option",
        "one_way": "one-way",
        "direct": "direct",
        "stop": "stop",
        "stops": "stops",
        "seen": "Seen",
        "not_confirmed": "availability not confirmed",
        "nothing_booked": "Nothing is booked.",
        "book_at": "Book at",
        "flights": "flights",
        "flight": "flight",
        "sign_in_again": "sign in again",
        "approval_expired_ask_again": "That approval expired before it could go out; ask again.",
        "refused_access": "Google refused the sign-in or access.",
        "open_tasks": "Open tasks",
        "proposed": "Proposed",
        "no_open_tasks": "No open tasks.",
        "status": "Status",
        "sources": "Sources",
        "tasks": "Tasks",
        "approvals": "Approvals",
        "open": "open",
        "waiting_you": "waiting for you",
        "waiting": "waiting",
        "last_read": "last read",
        "never": "never",
        "ok": "ok",
        "paused_state": "paused",
        "needs_attention": "needs attention",
        "problems": "Problems",
        "sync_failing": "sync failing",
        "quarantined": "quarantined",
        "oldest_gap": "oldest gap",
        "delete_not_applied": "delete not applied",
        "deletes_not_applied": "deletes not applied",
        "rebuild_cap_gap": "older mail not ingested (rebuild cap reached)",
        "running": "running",
        "snoozed_until": "Snoozed until",
        "done": "Done",
        "accepted": "Accepted",
        "dismissed": "Dismissed",
        "now_open_task": "it is now an open task",
        "not_tracked": "it will not be tracked",
        "approved": "Approved",
        "denied": "Denied",
        "ready_to_send": "it is ready to send",
        "will_not_proposed": "it will not be proposed again unchanged",
        "evidence": "Evidence",
        "next_action": "Next action",
        "pending_actions": "Pending actions",
        "none": "none",
        "task": "Task",
        "state": "State",
        "observed": "seen",
        "briefing_calendar": "Calendar",
        "briefing_due_today": "Due today",
        "briefing_due_week": "Due this week",
        "briefing_overdue": "Overdue",
        "briefing_stale": "Stale",
        "briefing_waiting": "Waiting for you",
        "briefing_waiting_others": "Waiting on others",
        "briefing_late": "late",
        "briefing_score": "Follow-through, last 7 days",
        "score_noticed": "noticed",
        "score_receipt": "closed with a receipt",
        "score_owner": "closed on your word",
        "score_cancelled": "cancelled",
        "score_median": "median",
        "briefing_unused_notes": "Notes not used in 60 days",
        "waiting_others": "waiting on others",
        "briefing_sources": "Sources",
        "briefing_daily": "Daily briefing",
        "briefing_weekly": "Weekly briefing",
        "all_day": "all day",
        "untitled": "untitled",
        "s_proposed": "proposed",
        "s_active": "open",
        "s_waiting_user": "waiting for you",
        "s_waiting_external": "waiting",
        "s_blocked": "blocked",
        "s_closed": "done",
        "s_cancelled": "dropped",
        "why_this_task": "Why this task",
        "seen_in": "Seen in",
        "messages": "messages",
        "message": "message",
        "no_longer_kept": "text no longer kept",
        "next_step": "Next step",
        "waiting_for_you_n": "waiting for you",
        "sources_active": "active",
        "tidied_old_tasks": "Tidied {n} outdated tasks from old messages",
        "closed_unanswered": "Closed {n} unanswered suggestions",
        "first_read": "ok",
        "more_tasks": "more",
        "not_running": "not running",
        "expired": "expired",
        "not_waiting": "Not waiting for a decision",
        "it_is": "it is",
        "not_active_task": "not an active task",
        "no_reminder_to_move": "so it has no reminder to move",
        "nothing_changed": "Nothing changed",
        "only_proposed": "Only proposed, not your task yet.",
        "is_already": "is already",
        "queued_dropped": "Queued work for it was dropped",
        "control_chat_paused": (
            "This is the control chat's own connection: /correct is refused until /resume."
        ),
        # Steps, task edits and waiting (AD-37, TV2-a): fixed words, never a title or a step text.
        "step_check_calendar": "Check the calendar",
        "step_research": "Look at the options",
        "step_decide": "Decide",
        "step_book": "Book it",
        "step_pay": "Pay",
        "step_submit": "Submit",
        "step_reply": "Reply",
        "step_confirm": "Check it went through",
        "step_custom": "Your own step",
        "s_step_todo": "to do",
        "s_step_done": "done",
        "s_step_skipped": "skipped",
        "plan": "Plan",
        "steps": "Steps",
        "already_waiting": "It is already waiting for someone else.",
        "plan_by": "by",
        "no_steps": "No steps yet.",
        "step_marked_done": "Step done",
        "step_marked_skipped": "Step skipped",
        "step_already_done": "That step is already done.",
        "step_already_skipped": "That step is already skipped.",
        "step_added": "Step added",
        "step_unknown": "That task has no step with that number.",
        "step_text_refused": "A step is one line of 1 to 120 characters.",
        "steps_full": "A task has at most 20 steps.",
        "title_refused": "A title is one line of 1 to 200 characters.",
        "renamed": "Renamed",
        "due_set": "Due date set",
        "due_unchanged": "That is already its due date.",
        "title_unchanged": "That is already its title.",
        "reminder_set": "Reminder set for",
        "reminder_replayed": "That reminder is already set for",
        "remind_full": "That task already has five reminders waiting.",
        "now_waiting": "Waiting for someone else — I will ask again on",
        "back_active": "Back on your list",
        "not_waiting_external": "it is not waiting for someone else",
        "cannot_change": "so it cannot be changed",
        "cannot_wait": "so it cannot wait",
        "cannot_remind": "so there is nothing to remind you of",
        "still_waiting": "Still waiting?",
        "follow_up_hint": "Take it back or finish it:",
        "task_rescheduled": "Due date changed",
        "task_waiting": "Task waiting for someone else",
        "task_resumed": "Task back on your list",
        # H4a: the words of the follow-through trail (Telegram short form).
        "tr_trail": "Trail",
        "tr_entry": "entry",
        "tr_unavailable": "Trail unavailable",
        "tr_time_out_of_range": "time out of range",
        "tr_entries": "entries",
        "tr_earlier": "earlier",
        "tr_at_least": "at least",
        "tr_terminal_shows": "the terminal shows them",
        "tr_not_recorded": "Not recorded",
        "tr_gap_chat": "chat",
        "tr_gap_owner_facts": "owner facts",
        "tr_gap_skill_learner": "skill learning",
        "tr_gap_briefer": "briefing",
        "tr_if_telegram": "Telegram",
        "tr_if_terminal": "the terminal",
        "tr_if_app": "the app",
        "tr_ch_cli": "terminal or app",
        "tr_ch_owner_chat": "Telegram",
        "tr_ch_fixture": "a test channel",
        "tr_ch_worker": "a background job",
        "tr_msg_from": "message from {name}",
        "tr_msg_yours": "your message in {where}",
        "tr_t_erased": "text erased",
        "tr_t_retracted": "deleted by the sender",
        "tr_t_removed": "source removed",
        "tr_t_dropped": "text no longer kept",
        "tr_t_unreadable": "text not readable",
        "tr_link_created": "a message made this task",
        "tr_link_linked": "a message was added to this task",
        "tr_link_reopened": "a message reopened this task",
        "tr_link_cancelled": "a message cancelled this task",
        "tr_link_unchanged": "a message changed nothing",
        "tr_link_no_match": "a message matched no task",
        "tr_link_ambiguous": "a message matched several tasks",
        "tr_created_as": "task created as {state}",
        "tr_became": "became {state}",
        "tr_by": "by {who}",
        "tr_by_owner": "you",
        "tr_by_sweep": "John AI's tidy-up",
        "tr_by_receipt": "a verified receipt",
        "tr_by_source": "a message",
        "tr_by_unknown": "unknown",
        "tr_redaction": "source erased, its text was cleared",
        "tr_role_triage": "reading · triage",
        "tr_role_specialist": "preparation · specialist",
        "tr_role_planner": "planning · planner",
        "tr_role_none": "a model run",
        "tr_call": "call",
        "tr_calls": "calls",
        "tr_rs_completed": "done",
        "tr_rs_waiting_user": "waiting for you",
        "tr_rs_waiting_external": "waiting",
        "tr_rs_denied": "denied",
        "tr_rs_unavailable": "unavailable",
        "tr_rs_failed": "failed",
        "tr_rs_budget_exhausted": "out of budget",
        "tr_rs_unknown": "result unknown",
        "tr_prep_ready": "preparation ready",
        "tr_prep_invalidated": "preparation set aside",
        "tr_step": "step {n}: {words}",
        "tr_so_template": "from the template",
        "tr_so_planner": "by the planner",
        "tr_so_owner": "by you",
        "tr_rem_derived": "reminder planned",
        "tr_rem_snooze": "snoozed reminder",
        "tr_rem_remind": "reminder you asked for",
        "tr_rem_follow_up": "follow-up planned",
        "tr_rem_pending": "pending",
        "tr_rem_done": "done",
        "tr_rem_cancelled": "cancelled",
        "tr_rem_held": "held",
        "tr_act_notify_owner": "notice",
        "tr_act_calendar_move_event": "calendar move",
        "tr_act_calendar_create_event": "calendar event",
        "tr_act_calendar_delete_event": "calendar removal",
        "tr_nk_reminder": "reminder",
        "tr_nk_reminder_digest": "reminder digest",
        "tr_nk_follow_up": "follow-up",
        "tr_nk_briefing": "briefing",
        "tr_nk_next_step": "next step",
        "tr_nk_new_task": "new task",
        "tr_nk_prepared": "prepared plan",
        "tr_nk_approval_request": "approval request",
        "tr_proposed": "{what} proposed",
        "tr_content_erased": "content erased",
        "tr_now": "now",
        "tr_as_proposed": "waiting for your approval",
        "tr_as_awaiting_approval": "waiting for your approval",
        "tr_as_ready": "approved, waiting its turn",
        "tr_as_dispatching": "in progress",
        "tr_as_confirmed": "done and confirmed",
        "tr_as_known_not_sent": "not sent",
        "tr_as_denied": "denied",
        "tr_as_expired": "expired",
        "tr_as_cancelled": "cancelled",
        "tr_unknown": "outcome unknown, not retried",
        "tr_d_approved": "approved in {where}",
        "tr_d_denied": "denied in {where}",
        "tr_d_confirmed": "confirmed in {where}",
        "tr_d_declined": "declined in {where}",
        "tr_d_expired": "confirmation expired",
        "tr_d_superseded": "confirmation replaced",
        "tr_d_reissued": "approval renewed in {where}",
        "tr_d_automatic": "no approval needed",
        "tr_d_direct": "asked in your chat turn",
        "tr_wrong_payload": "not for this version of the action",
        "tr_disp_confirmed": "attempt {n} confirmed",
        "tr_disp_known_not_sent": "attempt {n} not sent",
        "tr_disp_in_flight": "sending, no outcome recorded",
        "tr_rc": "receipt: {phase}",
        "tr_ph_accepted": "accepted",
        "tr_ph_delivered": "delivered",
        "tr_ph_read": "read",
        "tr_ph_domain_completed": "completed at the provider",
        "tr_close_receipt": "closed on a verified receipt",
        "tr_close_owner": "closed by you",
        "tr_close_unreadable": "closed, proof not readable",
        "tr_cancel_owner": "cancelled by you",
        "tr_cancel_sweep": "set aside by John AI",
        "tr_cancel_source": "cancelled by a message",
        "tr_cancel_unreadable": "cancelled, reason not readable",
        "tr_chat": "answered in {where}",
    },
    "pt": {
        "added": "Adicionado",
        "moved": "Movido",
        "deleted": "Apagado",
        "not_done": "Não feito",
        "needs_ok": "Precisa de confirmação",
        "unknown": "Desconhecido",
        "in_progress": "Em curso",
        "task_added": "Tarefa adicionada",
        "task_done": "Tarefa concluída",
        "task_snoozed": "Tarefa adiada",
        "task_accepted": "Tarefa aceite",
        "task_dismissed": "Tarefa descartada",
        "task_cancelled": "Tarefa cancelada",
        "forgot": "Esquecido",
        "searched": "Pesquisado",
        "read_page": "Lido",
        "program_footer": (
            "De {name}, um programa que adicionou, {time}. O John AI não o verificou."
        ),
        "saved": "Guardado",
        "not_kept": "Não guardado",
        "more_saved": "+{n} mais (john memory)",
        "still_stored": "Ainda guardada",
        "source_message": "a mensagem de onde veio",
        "updated": "Atualizado",
        "pinned": "Fixado",
        "unpinned": "Desafixado",
        "skill_removed": "Skill removida",
        "skill_learned": "Aprendi uma skill",
        "workflow_learned": "Aprendi um procedimento",
        "awf_learned": "Aprendi um fluxo de trabalho",
        "awf_on": "Fluxo de trabalho ligado",
        "awf_removed": "Fluxo de trabalho removido",
        "awf_needs_code": "Precisa da tua confirmação na app para ligar.",
        "awf_used": "Fluxo de trabalho usado",
        "workflow_on": "Procedimento ligado",
        "workflow_not_now": "Procedimento deixado desligado",
        "paused": "Em pausa",
        "resumed": "Retomado",
        "check_calendar": "confirma no Google Calendar",
        "not_retried": "não repetido",
        "being_sent": "a alteração está a ser enviada",
        "already_saved": "Já guardado",
        "due": "para",
        "until": "até",
        "no_date": "sem data",
        "date_only": "só a data",
        "more": "mais",
        "by": "até",
        "invitation": "Convite",
        "new_task": "Nova tarefa",
        "possible_task": "Possível tarefa",
        "date_unclear": "Data incerta",
        "source": "Fonte",
        "was_due": "era para",
        "due_cap": "Para",
        "more_new_tasks": "tarefas novas",
        "more_new_task": "tarefa nova",
        # D11.10: the plainer new-task notice and the short task handle.
        "suggested_task": "Tarefa sugerida",
        "ambiguous_task": (
            "Duas tarefas come\u00e7am assim, escreve mais alguns caracteres, por exemplo:"
        ),
        "reminders_together": "lembretes chegaram ao mesmo tempo",
        "waiting_approval": "À espera da tua aprovação",
        "approval_rule": (
            "Nada mudou ainda. Só a linha exata de aprovação aprova; \u201csim\u201d não chega."
        ),
        "valid_until": "Válido até",
        "on_your_phone": "No telemóvel",
        "from_source": "De",
        "noticed_tasks": "coisas novas que o John AI notou",
        "noticed_task": "coisa nova que o John AI notou",
        "needs_your_ok": "Precisa do teu OK",
        "add_to_calendar_q": "Adicionar ao calendário?",
        "task_prepared": "Tarefa preparada",
        "routine_update": "Atualização de rotina pronta",
        "version": "Versão",
        "was": "era",
        "accept_or_dismiss": "Aceita para a usar ou Dispensa para a descartar.",
        "status_proposed": "há um próximo passo para rever",
        "status_needs_context": "falta contexto",
        "status_blocked": "precisa de ti",
        "status_finished": "preparação concluída",
        "still_open": "Ainda em aberto",
        "open_questions": "perguntas em aberto",
        "open_question": "pergunta em aberto",
        "changes_wait": "alterações esperam a tua aprovação",
        "change_waits": "alteração espera a tua aprovação",
        "options": "opções",
        "option": "opção",
        "one_way": "só ida",
        "direct": "direto",
        "stop": "escala",
        "stops": "escalas",
        "seen": "Visto",
        "not_confirmed": "disponibilidade não confirmada",
        "nothing_booked": "Nada foi reservado.",
        "book_at": "Reserva em",
        "flights": "voos",
        "flight": "voo",
        "sign_in_again": "volta a iniciar sessão",
        "approval_expired_ask_again": (
            "Essa aprovação expirou antes de poder ser enviada; pede de novo."
        ),
        "refused_access": "A Google recusou o início de sessão ou o acesso.",
        "open_tasks": "Tarefas abertas",
        "proposed": "Propostas",
        "no_open_tasks": "Sem tarefas abertas.",
        "status": "Estado",
        "sources": "Fontes",
        "tasks": "Tarefas",
        "approvals": "Aprovações",
        "open": "abertas",
        "waiting_you": "à tua espera",
        "waiting": "à espera",
        "last_read": "última leitura",
        "never": "nunca",
        "ok": "ok",
        "paused_state": "em pausa",
        "needs_attention": "precisa de atenção",
        "problems": "Problemas",
        "sync_failing": "sincronização a falhar",
        "quarantined": "em quarentena",
        "oldest_gap": "lacuna mais antiga",
        "delete_not_applied": "apagamento não aplicado",
        "deletes_not_applied": "apagamentos não aplicados",
        "rebuild_cap_gap": "correio mais antigo não lido (limite de reconstrução atingido)",
        "running": "a funcionar",
        "snoozed_until": "Adiado para",
        "done": "Feito",
        "accepted": "Aceite",
        "dismissed": "Descartado",
        "now_open_task": "agora é uma tarefa aberta",
        "not_tracked": "não vai ser acompanhado",
        "approved": "Aprovado",
        "denied": "Recusado",
        "ready_to_send": "está pronto para enviar",
        "will_not_proposed": "não será proposto outra vez sem mudanças",
        "evidence": "Provas",
        "next_action": "Próximo passo",
        "pending_actions": "Ações pendentes",
        "none": "nenhuma",
        "task": "Tarefa",
        "state": "Estado",
        "observed": "visto",
        "briefing_calendar": "Calendário",
        "briefing_due_today": "Para hoje",
        "briefing_due_week": "Para esta semana",
        "briefing_overdue": "Em atraso",
        "briefing_stale": "Paradas",
        "briefing_waiting": "À tua espera",
        "briefing_waiting_others": "À espera de outros",
        "briefing_late": "em atraso",
        "briefing_score": "Acompanhamento, últimos 7 dias",
        "score_noticed": "notadas",
        "score_receipt": "fechadas com comprovativo",
        "score_owner": "fechadas pela tua palavra",
        "score_cancelled": "canceladas",
        "score_median": "mediana",
        "briefing_unused_notes": "Notas sem uso há 60 dias",
        "waiting_others": "à espera de outros",
        "briefing_sources": "Fontes",
        "briefing_daily": "Resumo do dia",
        "briefing_weekly": "Resumo da semana",
        "all_day": "o dia todo",
        "untitled": "sem título",
        "s_proposed": "proposta",
        "s_active": "aberta",
        "s_waiting_user": "à tua espera",
        "s_waiting_external": "à espera",
        "s_blocked": "bloqueada",
        "s_closed": "concluída",
        "s_cancelled": "descartada",
        "why_this_task": "Porque esta tarefa",
        "seen_in": "Vista em",
        "messages": "mensagens",
        "message": "mensagem",
        "no_longer_kept": "texto já não guardado",
        "next_step": "Próximo passo",
        "waiting_for_you_n": "à tua espera",
        "sources_active": "ativas",
        "tidied_old_tasks": "Limpei {n} tarefas desatualizadas de mensagens antigas",
        "closed_unanswered": "Fechei {n} sugestões sem resposta",
        "first_read": "ok",
        "more_tasks": "mais",
        "not_running": "parado",
        "expired": "expirada",
        "not_waiting": "Não está à espera de decisão",
        "it_is": "está",
        "not_active_task": "não é uma tarefa ativa",
        "no_reminder_to_move": "por isso não tem lembrete para mover",
        "nothing_changed": "Nada mudou",
        "only_proposed": "Só proposta, ainda não é tua.",
        "is_already": "já está",
        "queued_dropped": "O trabalho em fila foi cancelado",
        "control_chat_paused": (
            "É a ligação do próprio chat de controlo: /correct é recusado até /resume."
        ),
        "step_check_calendar": "Ver o calendário",
        "step_research": "Ver as opções",
        "step_decide": "Decidir",
        "step_book": "Reservar",
        "step_pay": "Pagar",
        "step_submit": "Entregar",
        "step_reply": "Responder",
        "step_confirm": "Confirmar que ficou feito",
        "step_custom": "O teu passo",
        "s_step_todo": "por fazer",
        "s_step_done": "feito",
        "s_step_skipped": "saltado",
        "plan": "Plano",
        "steps": "Passos",
        "already_waiting": "Já está à espera de outra pessoa.",
        "plan_by": "até",
        "no_steps": "Ainda sem passos.",
        "step_marked_done": "Passo feito",
        "step_marked_skipped": "Passo saltado",
        "step_already_done": "Esse passo já está feito.",
        "step_already_skipped": "Esse passo já foi saltado.",
        "step_added": "Passo adicionado",
        "step_unknown": "Essa tarefa não tem um passo com esse número.",
        "step_text_refused": "Um passo é uma linha de 1 a 120 caracteres.",
        "steps_full": "Uma tarefa tem no máximo 20 passos.",
        "title_refused": "Um título é uma linha de 1 a 200 caracteres.",
        "renamed": "Renomeada",
        "due_set": "Prazo definido",
        "due_unchanged": "Esse já é o prazo.",
        "title_unchanged": "Esse já é o título.",
        "reminder_set": "Lembrete marcado para",
        "reminder_replayed": "Esse lembrete já está marcado para",
        "remind_full": "Essa tarefa já tem cinco lembretes à espera.",
        "now_waiting": "À espera de outra pessoa — volto a perguntar em",
        "back_active": "De volta à tua lista",
        "not_waiting_external": "não está à espera de outra pessoa",
        "cannot_change": "por isso não se pode alterar",
        "cannot_wait": "por isso não pode ficar à espera",
        "cannot_remind": "por isso não há nada para lembrar",
        "still_waiting": "Ainda à espera?",
        "follow_up_hint": "Retoma-a ou termina-a:",
        "task_rescheduled": "Prazo alterado",
        "task_waiting": "Tarefa à espera de outra pessoa",
        "task_resumed": "Tarefa de volta à tua lista",
        # H4a: the words of the follow-through trail (Telegram short form).
        "tr_trail": "Percurso",
        "tr_entry": "entrada",
        "tr_unavailable": "Percurso indisponível",
        "tr_time_out_of_range": "hora fora do intervalo",
        "tr_entries": "entradas",
        "tr_earlier": "anteriores",
        "tr_at_least": "pelo menos",
        "tr_terminal_shows": "o terminal mostra-as",
        "tr_not_recorded": "Não registado",
        "tr_gap_chat": "conversa",
        "tr_gap_owner_facts": "factos sobre ti",
        "tr_gap_skill_learner": "aprendizagem de skills",
        "tr_gap_briefer": "resumos",
        "tr_if_telegram": "Telegram",
        "tr_if_terminal": "o terminal",
        "tr_if_app": "a app",
        "tr_ch_cli": "terminal ou app",
        "tr_ch_owner_chat": "Telegram",
        "tr_ch_fixture": "um canal de teste",
        "tr_ch_worker": "uma tarefa de fundo",
        "tr_msg_from": "mensagem de {name}",
        "tr_msg_yours": "a tua mensagem em {where}",
        "tr_t_erased": "texto apagado",
        "tr_t_retracted": "apagada por quem a enviou",
        "tr_t_removed": "fonte removida",
        "tr_t_dropped": "texto já não guardado",
        "tr_t_unreadable": "texto ilegível",
        "tr_link_created": "uma mensagem criou esta tarefa",
        "tr_link_linked": "uma mensagem juntou-se a esta tarefa",
        "tr_link_reopened": "uma mensagem reabriu esta tarefa",
        "tr_link_cancelled": "uma mensagem cancelou esta tarefa",
        "tr_link_unchanged": "uma mensagem não mudou nada",
        "tr_link_no_match": "uma mensagem não correspondeu a nenhuma tarefa",
        "tr_link_ambiguous": "uma mensagem correspondeu a várias tarefas",
        "tr_created_as": "tarefa criada como {state}",
        "tr_became": "passou a {state}",
        "tr_by": "por {who}",
        "tr_by_owner": "ti",
        "tr_by_sweep": "a limpeza do John AI",
        "tr_by_receipt": "um recibo verificado",
        "tr_by_source": "uma mensagem",
        "tr_by_unknown": "desconhecido",
        "tr_redaction": "fonte apagada, o texto foi limpo",
        "tr_role_triage": "leitura · triage",
        "tr_role_specialist": "preparação · specialist",
        "tr_role_planner": "planeamento · planner",
        "tr_role_none": "uma execução do modelo",
        "tr_call": "chamada",
        "tr_calls": "chamadas",
        "tr_rs_completed": "concluída",
        "tr_rs_waiting_user": "à espera de ti",
        "tr_rs_waiting_external": "à espera",
        "tr_rs_denied": "negada",
        "tr_rs_unavailable": "indisponível",
        "tr_rs_failed": "falhou",
        "tr_rs_budget_exhausted": "sem orçamento",
        "tr_rs_unknown": "resultado desconhecido",
        "tr_prep_ready": "preparação pronta",
        "tr_prep_invalidated": "preparação posta de lado",
        "tr_step": "passo {n}: {words}",
        "tr_so_template": "do modelo da tarefa",
        "tr_so_planner": "pelo planeador",
        "tr_so_owner": "por ti",
        "tr_rem_derived": "lembrete planeado",
        "tr_rem_snooze": "lembrete adiado",
        "tr_rem_remind": "lembrete que pediste",
        "tr_rem_follow_up": "seguimento planeado",
        "tr_rem_pending": "pendente",
        "tr_rem_done": "feito",
        "tr_rem_cancelled": "cancelado",
        "tr_rem_held": "em pausa",
        "tr_act_notify_owner": "aviso",
        "tr_act_calendar_move_event": "mudança no calendário",
        "tr_act_calendar_create_event": "evento no calendário",
        "tr_act_calendar_delete_event": "remoção no calendário",
        "tr_nk_reminder": "lembrete",
        "tr_nk_reminder_digest": "resumo de lembretes",
        "tr_nk_follow_up": "seguimento",
        "tr_nk_briefing": "resumo",
        "tr_nk_next_step": "próximo passo",
        "tr_nk_new_task": "nova tarefa",
        "tr_nk_prepared": "plano preparado",
        "tr_nk_approval_request": "pedido de aprovação",
        "tr_proposed": "{what} proposto",
        "tr_content_erased": "conteúdo apagado",
        "tr_now": "agora",
        "tr_as_proposed": "à espera da tua aprovação",
        "tr_as_awaiting_approval": "à espera da tua aprovação",
        "tr_as_ready": "aprovada, à espera da vez",
        "tr_as_dispatching": "em curso",
        "tr_as_confirmed": "feita e confirmada",
        "tr_as_known_not_sent": "não enviada",
        "tr_as_denied": "negada",
        "tr_as_expired": "expirada",
        "tr_as_cancelled": "cancelada",
        "tr_unknown": "resultado desconhecido, não repetido",
        "tr_d_approved": "aprovada em {where}",
        "tr_d_denied": "negada em {where}",
        "tr_d_confirmed": "confirmada em {where}",
        "tr_d_declined": "recusada em {where}",
        "tr_d_expired": "confirmação expirada",
        "tr_d_superseded": "confirmação substituída",
        "tr_d_reissued": "aprovação renovada em {where}",
        "tr_d_automatic": "não precisava de aprovação",
        "tr_d_direct": "pedida na tua conversa",
        "tr_wrong_payload": "não era para esta versão da ação",
        "tr_disp_confirmed": "tentativa {n} confirmada",
        "tr_disp_known_not_sent": "tentativa {n} não enviada",
        "tr_disp_in_flight": "a enviar, sem resultado registado",
        "tr_rc": "recibo: {phase}",
        "tr_ph_accepted": "aceite",
        "tr_ph_delivered": "entregue",
        "tr_ph_read": "lido",
        "tr_ph_domain_completed": "concluído no fornecedor",
        "tr_close_receipt": "fechada com um recibo verificado",
        "tr_close_owner": "fechada por ti",
        "tr_close_unreadable": "fechada, prova ilegível",
        "tr_cancel_owner": "cancelada por ti",
        "tr_cancel_sweep": "posta de lado pelo John AI",
        "tr_cancel_source": "cancelada por uma mensagem",
        "tr_cancel_unreadable": "cancelada, motivo ilegível",
        "tr_chat": "respondida em {where}",
    },
}

# Short phrases for the typed reasons. The key is an `ErrorCategory` value or a fixed reason of
# code; the typed value itself is never shown to the owner.
REASON: dict[str, dict[str, str]] = {
    "en": {
        "invalid_input": "that was not valid",
        "ambiguous": "more than one thing matches",
        "stale_revision": "it changed meanwhile, look again",
        "task_changed": "the task changed — /tasks",
        "permission_denied": "I am not allowed to do that",
        "approval_expired": "the approval ran out of time",
        "source_unavailable": "I cannot reach the service right now",
        "not_connected": "the calendar is not connected",
        "rate_limited": "too many changes in one message",
        "budget_exhausted": "that took too much work",
        "known_not_sent": "not sent — nothing changed",
        "unknown_after_dispatch": "may have been sent — check it; not retried",
        "verifier_failed": "I could not confirm the result — check it",
        "needs_confirmation": "needs your confirmation",
        "declined": "declined",
        # An interface that cannot write or confirm (AD-38 N1, S12).
        "unavailable_here": "not from here: use the computer or Telegram",
        # Why the owner-facts pass could not keep something (D4.19c); never the item's text.
        "facts_invalid": "too long or not valid",
        "facts_budget_exhausted": "memory is full of lines you set",
        "facts_verifier_failed": "I could not read it",
        "facts_given_up": "the model was not available",
        "facts_permission_denied": "I am not allowed to keep it",
        "facts_rate_limited": "too many at once",
    },
    "pt": {
        "invalid_input": "isso não era válido",
        "ambiguous": "há mais do que uma correspondência",
        "stale_revision": "mudou entretanto, vê outra vez",
        "task_changed": "a tarefa mudou — /tasks",
        "permission_denied": "não tenho permissão para isso",
        "approval_expired": "a aprovação expirou",
        "source_unavailable": "não consigo chegar ao serviço agora",
        "not_connected": "o calendário não está ligado",
        "rate_limited": "demasiadas alterações numa só mensagem",
        "budget_exhausted": "isso deu trabalho a mais",
        "known_not_sent": "não enviado — nada mudou",
        "unknown_after_dispatch": "pode ter sido enviado — confirma; não repetido",
        "verifier_failed": "não consegui confirmar o resultado — confirma",
        "needs_confirmation": "precisa da tua confirmação",
        "declined": "recusado",
        "unavailable_here": "não daqui: use o computador ou o Telegram",
        "facts_invalid": "demasiado longo ou inválido",
        "facts_budget_exhausted": "a memória está cheia de linhas definidas por ti",
        "facts_verifier_failed": "não consegui ler",
        "facts_given_up": "o modelo não estava disponível",
        "facts_permission_denied": "não tenho permissão para guardar",
        "facts_rate_limited": "demasiadas de uma vez",
    },
}
FALLBACK_REASON = {"en": "it could not be done", "pt": "não foi possível"}


def _tag(language: str | None) -> str:
    tag = (language or "en").lower().split("-")[0]
    return tag if tag in LABELS else "en"


def label(key: str, language: str | None = None) -> str:
    return LABELS[_tag(language)][key]


def reason(key: str, language: str | None = None) -> str:
    """The phrase for a typed reason; an unknown key gets a generic phrase, never the key."""
    tag = _tag(language)
    return REASON[tag].get(key, FALLBACK_REASON[tag])


__all__ = [
    "DATE_FORMAT",
    "EN_DASH",
    "GLYPHS",
    "HANDLE_CHARS",
    "KIND_GLYPHS",
    "LABELS",
    "LONG_HANDLE_CHARS",
    "MAX_SPANS",
    "REASON",
    "WHY_MARK",
    "Mark",
    "Marker",
    "RecordLine",
    "Span",
    "Styled",
    "StyledBuilder",
    "ascii_line",
    "commands_as_code",
    "compose_blocks",
    "decode_format",
    "due_plain",
    "encode_format",
    "format_for",
    "kind_glyph",
    "label",
    "markdown_to_styled",
    "noon_unix",
    "reason",
    "task_handle",
    "task_handles",
    "utf16_units",
    "validate_entities",
    "when_plain",
]
