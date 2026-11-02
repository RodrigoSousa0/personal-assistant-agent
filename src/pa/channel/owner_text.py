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
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Self
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE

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


GLYPHS: dict[Marker, tuple[str, str]] = {  # (telegram, terminal ascii)
    Marker.DONE: ("✅", "+"),
    Marker.FAILED: ("❌", "x"),
    Marker.UNKNOWN: ("⚠️", "!"),
    Marker.WAITING: ("\U0001f449", "o"),
    Marker.PROGRESS: ("⏳", "..."),
    Marker.REMINDER: ("⏰", "!"),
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
        "saved": "Saved",
        "updated": "Updated",
        "skill_updated": "Skill updated",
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
        "saved": "Guardado",
        "updated": "Atualizado",
        "skill_updated": "Skill atualizada",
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
        "rate_limited": "too many changes in one message",
        "budget_exhausted": "that took too much work",
        "known_not_sent": "not sent — nothing changed",
        "unknown_after_dispatch": "may have been sent — check it; not retried",
        "verifier_failed": "I could not confirm the result — check it",
        "needs_confirmation": "needs your confirmation",
        "declined": "declined",
    },
    "pt": {
        "invalid_input": "isso não era válido",
        "ambiguous": "há mais do que uma correspondência",
        "stale_revision": "mudou entretanto, vê outra vez",
        "task_changed": "a tarefa mudou — /tasks",
        "permission_denied": "não tenho permissão para isso",
        "approval_expired": "a aprovação expirou",
        "source_unavailable": "não consigo chegar ao serviço agora",
        "rate_limited": "demasiadas alterações numa só mensagem",
        "budget_exhausted": "isso deu trabalho a mais",
        "known_not_sent": "não enviado — nada mudou",
        "unknown_after_dispatch": "pode ter sido enviado — confirma; não repetido",
        "verifier_failed": "não consegui confirmar o resultado — confirma",
        "needs_confirmation": "precisa da tua confirmação",
        "declined": "recusado",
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
    "LABELS",
    "MAX_SPANS",
    "REASON",
    "Mark",
    "Marker",
    "RecordLine",
    "Span",
    "Styled",
    "StyledBuilder",
    "ascii_line",
    "compose_blocks",
    "decode_format",
    "encode_format",
    "format_for",
    "label",
    "markdown_to_styled",
    "noon_unix",
    "reason",
    "utf16_units",
    "validate_entities",
]
