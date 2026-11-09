"""Deterministic resolution of a time quote against the source message's own anchor (D4.10).

Triage keeps the words a message used ("até sexta", "Friday 20 November", "amanhã às 9h").
This module turns them into a typed value in code, with no model call, so reminders, planning
and evaluation can use a due date. Its rules:

- **The anchor is the message's `sent_at` in the sender's zone**, never the processing time. The
  function has no clock input at all, so a message processed three days late resolves the same.
- **Ambiguity never becomes a confident date.** A quote that cannot be read is `unresolved`
  with one reason; a quote that can be read two ways is resolved to the likelier reading and
  marked uncertain with the reason ("next Friday" sent on a Wednesday, "9:30" with no am/pm,
  02:30 on 25 Oct 2026, "the 20th" with no month: the nearest 20th is a guess at the month).
  Alternatives ("Friday or Saturday"), negation, recurrence and before/after bounds are
  unresolved.
- **A date-only value is a day, not an instant.** Its `due_at` for a deadline ("by", "até") is
  23:59:59 on the last local day, in the source zone, as a UTC instant; `date_only` stays set.
- **Years are bounded to the anchor year plus or minus two**, and a quote is capped at
  `MAX_QUOTE_CHARS`: the quote is untrusted model output.

"next Friday" rule (English): sent on a Friday it is a week later; earlier in the week than
Friday it is the Friday of the following calendar week, flagged because it can also mean the
coming Friday; later in the week than Friday the coming Friday already lies in next week. The
Portuguese "próxima sexta" and "sexta que vem" name the nearest coming Friday (a week on when sent
on a Friday), the common reading there. A bare "Friday" sent on a Friday is a week on, flagged.

Offsets in `parts` and `span` index the quote after Unicode composition (NFC), which only
differs from the input for decomposed text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE, check_zone
from pa.core.models import TemporalAnchor, TemporalPrecision, TimeWindow

MAX_QUOTE_CHARS = 120
YEAR_BOUND = 2
# How far back a day and month with no year still means that recent day (see `_calendar_day`).
RECENT_PAST_DAYS = 90
MAX_RELATIVE_DAYS = 366
# A sent time outside these bounds is a corrupt or hostile timestamp; date arithmetic near
# datetime.min/max would overflow, so the resolver refuses it before doing any.
ANCHOR_EARLIEST = datetime(1900, 1, 1, tzinfo=UTC)
ANCHOR_LATEST = datetime(2200, 12, 31, 23, 59, 59, tzinfo=UTC)
_DIGIT = re.compile(r"\d", re.ASCII)
# A length ("for 90 minutes", "por 2 horas"), only looked for when a caller opts in with
# `skip_duration`: its number is not a second time, so it must not leave the result unsure.
_DURATION = re.compile(
    r"(?<![\w:/.-])\d{1,3}(?:[.,]\d{1,2})?\s*(?:hours?|hrs?|minutes?|mins?|horas?|minutos?)(?!\w)",
    re.ASCII,
)


class ResolvedPrecision(StrEnum):
    INSTANT = "instant"
    DAY = "day"
    WINDOW = "window"


class Reason(StrEnum):
    # Unresolved
    EMPTY = "empty"
    QUOTE_TOO_LONG = "quote_too_long"
    ANCHOR_UNKNOWN = "anchor_unknown"
    ANCHOR_OUT_OF_RANGE = "anchor_out_of_range"
    PAST_REFERENCE = "past_reference"
    SUSPICIOUS_TEXT = "suspicious_text"
    NO_TEMPORAL_EXPRESSION = "no_temporal_expression"
    RECURRING = "recurring"
    ALTERNATIVES = "alternatives"
    NEGATED = "negated"
    MULTIPLE_DATES = "multiple_dates"
    MULTIPLE_TIMES = "multiple_times"
    WEEKDAY_DATE_MISMATCH = "weekday_date_mismatch"
    INVALID_DATE = "invalid_date"
    INVALID_TIME = "invalid_time"
    YEAR_OUT_OF_RANGE = "year_out_of_range"
    COUNT_OUT_OF_RANGE = "count_out_of_range"
    BEFORE_AFTER_UNSUPPORTED = "before_after_unsupported"
    HOLIDAY_PERIOD = "holiday_period"
    HOLIDAY_PASSED = "holiday_passed"
    TIME_WITHOUT_DATE = "time_without_date"
    SPAN_WITH_TIME = "span_with_time"
    # Uncertain
    ZONE_UNKNOWN = "zone_unknown"
    PAST_DATE = "past_date"
    SAME_WEEKDAY = "same_weekday"
    THIS_WEEKDAY_WRAPS = "this_weekday_wraps"
    NEXT_WEEKDAY_AMBIGUOUS = "next_weekday_ambiguous"
    NEXT_WEEKEND_AMBIGUOUS = "next_weekend_ambiguous"
    SAME_DAY_OF_MONTH = "same_day_of_month"
    BARE_DAY_OF_MONTH = "bare_day_of_month"
    NUMERIC_ORDER_AMBIGUOUS = "numeric_order_ambiguous"
    AM_PM_UNSPECIFIED = "am_pm_unspecified"
    MIDNIGHT_AMBIGUOUS = "midnight_ambiguous"
    REPEATED_HOUR = "repeated_hour"
    SKIPPED_HOUR = "skipped_hour"
    SPAN_DEADLINE = "span_deadline"
    UNPARSED_NUMBER = "unparsed_number"


@dataclass(frozen=True, slots=True)
class Part:
    """One recognised piece of the quote, as offsets into it."""

    kind: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ResolvedTime:
    """The outcome. `end` and `end_day` are exclusive; an instant has `start == end`.

    `due_at` is the instant a deadline on this value falls due: the instant itself, or
    23:59:59 on the last local day of a date-only value, in `zone`, as UTC.
    """

    resolved: bool
    zone: str
    reasons: tuple[Reason, ...]
    precision: ResolvedPrecision | None = None
    start: datetime | None = None
    end: datetime | None = None
    start_day: date | None = None
    end_day: date | None = None
    due_at: datetime | None = None
    date_only: bool = False
    deadline: bool = False
    parts: tuple[Part, ...] = ()
    matched_text: str = ""

    @property
    def certain(self) -> bool:
        return self.resolved and not self.reasons

    @property
    def span(self) -> tuple[int, int] | None:
        if not self.parts:
            return None
        return min(p.start for p in self.parts), max(p.end for p in self.parts)


# --- vocabulary ---------------------------------------------------------------------------------
# Accents are folded away before matching, so each word is listed once, without diacritics.

_WEEKDAYS = {
    "en": {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6,
    },
    "pt": {
        "segunda": 0, "terca": 1, "quarta": 2, "quinta": 3,
        "sexta": 4, "sabado": 5, "domingo": 6,
    },
}  # fmt: skip
# No three-letter abbreviation that is also a word ("mar", "set", "out", "mai", "may" as a verb
# is accepted only because the full month name is spelt the same).
_MONTHS = {
    "en": {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
        "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
        "jan": 1, "feb": 2, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
        "oct": 10, "nov": 11, "dec": 12,
    },
    "pt": {
        "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
        "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
        "jan": 1, "fev": 2, "abr": 4, "jun": 6, "jul": 7, "ago": 8, "dez": 12, "nov": 11,
    },
}  # fmt: skip
_RELATIVE = {
    "en": {"day after tomorrow": 2, "tomorrow": 1, "tmrw": 1, "today": 0, "yesterday": -1},
    "pt": {"depois de amanha": 2, "amanha": 1, "hoje": 0, "ontem": -1},
}
# "cal": calendar-week rule, "near": nearest coming day, "this": this week's day.
_MODIFIERS = {
    "en": {"next": "cal", "coming": "near", "upcoming": "near", "this": "this"},
    "pt": {
        "proxima": "near", "proximo": "near",
        "esta": "this", "este": "this", "nesta": "this", "neste": "this",
    },
}  # fmt: skip
_MARKERS = {
    "en": r"by|until|till|due|deadline|no\s+later\s+than",
    "pt": r"ate|prazo|vence",
}
_ALTERNATIVES = {"en": r"or|either|and/or", "pt": r"ou"}
_NEGATIONS = {
    "en": (
        r"not|never|except|excluding|without|unable|impossible|cannot"
        # Any one mark (or a space, which NFKD leaves for an acute accent) may stand in
        # for the apostrophe: straight, curly, grave, acute, modifier letter.
        r"|(?:isn|aren|can|won|don|doesn|didn)[^\w]?t"
    ),
    "pt": r"nao|nunca|exceto|menos|sem(?!\s+falta)|nem|impossivel",
}
# Words that point back in time: a due date is never "last Monday", and resolving the weekday
# alone would put it in the future.
_PAST = {
    "en": r"last|previous|past|ago|gone|prior|earlier",
    "pt": r"passad[oa]s?|passou|anterior(?:es)?|atras|previ[oa]|preterit[oa]s?|ultim[oa]s?",
}
_RECURRING = {
    "en": r"every|each|weekly|daily|monthly|yearly",
    "pt": r"tod[oa]s?|cada|semanal|semanais|diari[oa]s?|mensal|mensais",
}
_BEFORE_AFTER = {
    "en": r"before|after|since|prior\s+to",
    "pt": r"antes|depois|apos|desde",
}
_LANGS = ("en", "pt")


def _alt(words: Iterable[str]) -> str:
    """Regex alternation, longest word first so a prefix never wins."""
    return "|".join(
        re.escape(w).replace(r"\ ", r"\s+") for w in sorted(words, key=len, reverse=True)
    )


@dataclass(frozen=True, slots=True)
class _Grammar:
    langs: tuple[str, ...]
    weekdays: dict[str, int]
    months: dict[str, int]
    relative: dict[str, int]
    modifiers: dict[str, str]
    patterns: dict[str, re.Pattern[str]]
    marker: re.Pattern[str]
    alternatives: re.Pattern[str]
    negation: re.Pattern[str]
    past: re.Pattern[str]
    recurring: re.Pattern[str]
    before_after: re.Pattern[str]


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.ASCII)


@cache
def _grammar(lang: str | None) -> _Grammar:
    langs = _LANGS if lang is None else (lang,)
    weekdays = {w: n for code in langs for w, n in _WEEKDAYS[code].items()}
    months = {w: n for code in langs for w, n in _MONTHS[code].items()}
    relative = {w: n for code in langs for w, n in _RELATIVE[code].items()}
    modifiers = {w: n for code in langs for w, n in _MODIFIERS[code].items()}
    wd, mo, rel, mod = _alt(weekdays), _alt(months), _alt(relative), _alt(modifiers)
    pt = "pt" in langs
    en = "en" in langs
    left = r"(?<![\w/:.-])"
    # A time may be introduced by a preposition; English ones read as 12-hour by default and the
    # Portuguese "às" as 24-hour, so the two are kept apart.
    pre_en = r"(?:(?:at|around)\s+|@\s*)" if en else r"(?!)"
    pre_pt = r"(?:(?:as|pelas|por\s+volta\s+das|a)\s+)" if pt else r"(?!)"
    ampm = r"(?:am|pm|a\.m\.|p\.m\.)"
    pre = rf"(?P<pre>{pre_en}|{pre_pt})?"
    patterns: dict[str, re.Pattern[str]] = {
        "iso": _rx(rf"{left}(\d{{4}})-(\d{{2}})-(\d{{2}})(?![\w/:-])"),
        "slash": _rx(rf"{left}(\d{{1,2}})([/-])(\d{{1,2}})(?:\2(\d{{4}}|\d{{2}}))?(?![\w/:]|-\d)"),
        "dots": _rx(rf"{left}(\d{{1,2}})\.(\d{{1,2}})\.(\d{{4}})(?![\w/:])"),
        "dm_text": _rx(
            rf"{left}(\d{{1,2}})(?:st|nd|rd|th|o)?(?:\s+(?:of|de)\s+|\s*[-/]\s*|\s+)({mo})\b"
            rf"(?:\s*,?\s*(?:(?:of|de)\s+)?(\d{{4}})(?![\w:/]))?"
        ),
        "md_text": _rx(
            rf"\b({mo})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\w:/]|\.\d)"
            rf"(?:\s*,?\s*(\d{{4}})(?![\w:/]))?"
        ),
        "xmas_before": _rx(r"\bbefore\s+christmas(?:\s+(?:day|eve))?\b|\bantes\s+d[eo]\s+natal\b"),
        "xmas": _rx(r"\bchristmas(?:\s+(?:day|eve))?\b|\bnatal\b"),
        "weekend": _rx(
            r"\b(?:this|next)\s+weekend\b|\b(?:(?:n|d)?este|proximo)\s+fim[\s-]+de[\s-]+semana\b"
            r"|\bfim[\s-]+de[\s-]+semana\s+que\s+vem\b"
        ),
        "eom": _rx(
            r"\bend\s+of\s+(?:(?:the|this|next)\s+)?month\b"
            r"|\b(?:fim|final)\s+(?:d[oe]\s+(?:proximo\s+)?|deste\s+)mes(?:\s+que\s+vem)?\b"
        ),
        "week": _rx(
            r"\b(?:this|next)\s+week\b|\b(?:(?:n|d)?est[ae]|proxima)\s+semana\b"
            r"|\bsemana\s+que\s+vem\b"
        ),
        "month": _rx(
            r"\b(?:this|next)\s+month\b|\b(?:(?:n|d)?est[ae]|proximo)\s+mes\b"
            r"|\bmes\s+que\s+vem\b"
        ),
        "in_n": _rx(
            r"\bin\s+(\d{1,6})\s+(day|week)s?\b|\b(?:em|daqui\s+a)\s+(\d{1,6})\s+(dia|semana)s?\b"
        ),
        "rel": _rx(rf"\b({rel})\b"),
        "wd": _rx(rf"\b(?:({mod})\s+)?({wd})(?:[- ]?feira)?(?:\s+(que\s+vem))?\b"),
        "dom_pt": _rx(r"\bdia\s+(\d{1,2})(?![\w:/-])"),
        "dom_en": _rx(r"\b(\d{1,2})(?:st|nd|rd|th)\b"),
        "t_colon": _rx(
            rf"{pre}(?<![\w:/.-])(\d{{1,2}}):(\d{{2}})(?::(\d{{2}}))?"
            rf"(?:\s*({ampm})(?!\w)|(?![\w:/]))"
        ),
        "t_h": _rx(rf"{pre}(?<![\w:/.-])(\d{{1,2}})\s*h(?![a-z])(?:(\d{{2}})(?![\w:]))?"),
        "t_ampm": _rx(rf"{pre}(?<![\w:/.-])(\d{{1,2}})\s*({ampm})(?!\w)"),
        "t_bare": _rx(
            rf"(?<!\w)(?:{pre_en}|(?:as|pelas|por\s+volta\s+das)\s+)(\d{{1,2}})(?![\w:/.-])"
        ),
        "noon": _rx(r"\b(?:noon|midday|meio[- ]?dia)\b"),
        "midnight": _rx(r"\b(?:midnight|meia[- ]?noite)\b"),
    }
    word = r"(?<!\w)(?:{})(?!\w)"
    return _Grammar(
        langs=langs,
        weekdays=weekdays,
        months=months,
        relative=relative,
        modifiers=modifiers,
        patterns=patterns,
        marker=_rx(word.format("|".join(_MARKERS[c] for c in langs))),
        alternatives=_rx(word.format("|".join(_ALTERNATIVES[c] for c in langs))),
        negation=_rx(word.format("|".join(_NEGATIONS[c] for c in langs))),
        past=_rx(word.format("|".join(_PAST[c] for c in langs))),
        recurring=_rx(word.format("|".join(_RECURRING[c] for c in langs))),
        before_after=_rx(word.format("|".join(_BEFORE_AFTER[c] for c in langs))),
    )


# --- normalisation ------------------------------------------------------------------------------


def _fold(text: str) -> str:
    """Lower-case, accent-free text of the same length, so offsets stay exact.

    A control, format or separator character becomes a space: it can neither hide a word from
    the patterns nor join two of them.
    """
    out: list[str] = []
    for ch in text:
        if unicodedata.category(ch)[0] in {"C", "Z"}:
            out.append(" ")
            continue
        decomposed = unicodedata.normalize("NFKD", ch.lower())
        out.append(decomposed[0] if decomposed else " ")
    return "".join(out)


# --- extraction ---------------------------------------------------------------------------------

_BLANK = "\x01"
_CLOCK = {"t_colon", "t_h", "t_ampm", "t_bare", "noon", "midnight"}
_PRIMARY_SPANS = {"week", "weekend", "month", "eom", "xmas_before"}
_ORDER = (
    "iso", "slash", "dots", "dm_text", "md_text", "xmas_before", "xmas", "weekend", "eom",
    "week", "month", "in_n", "rel", "wd", "dom_pt", "dom_en",
    "t_colon", "t_h", "t_ampm", "t_bare", "noon", "midnight",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Item:
    kind: str
    start: int
    end: int
    data: tuple[Any, ...]


def _extract(folded: str, grammar: _Grammar) -> tuple[list[_Item], str]:
    """Recognised pieces in priority order, none overlapping, and the text that is left."""
    work = list(folded)
    items: list[_Item] = []
    for kind in _ORDER:
        for match in grammar.patterns[kind].finditer("".join(work)):
            start, end = match.span()
            if any(work[i] == _BLANK for i in range(start, end)):
                continue
            data = _data(kind, match, grammar)
            if data is None:
                continue
            items.append(_Item(kind, start, end, data))
            for i in range(start, end):
                work[i] = _BLANK
    items.sort(key=lambda item: item.start)
    return items, "".join(work)


def _int(value: str | None) -> int:
    return int(value) if value else 0


def _data(kind: str, m: re.Match[str], grammar: _Grammar) -> tuple[Any, ...] | None:
    """The fields of a match, or None when it only looks like its kind (a bare "9-10")."""
    g = m.groups()
    if kind == "iso":
        return (_int(g[2]), _int(g[1]), _int(g[0]), False)
    if kind == "slash":
        if g[1] == "-" and g[3] is None:
            return None
        year = None if g[3] is None else (_int(g[3]) if len(g[3]) == 4 else 2000 + _int(g[3]))
        return (_int(g[0]), _int(g[2]), year, True)
    if kind == "dots":
        return (_int(g[0]), _int(g[1]), _int(g[2]), False)
    if kind == "dm_text":
        return (_int(g[0]), grammar.months[g[1]], None if g[2] is None else _int(g[2]), False)
    if kind == "md_text":
        return (_int(g[1]), grammar.months[g[0]], None if g[2] is None else _int(g[2]), False)
    if kind in {"week", "weekend", "month", "eom"}:
        text = m.group(0)
        later = "next" in text or "proxim" in text or "que vem" in text
        return ("next" if later else "this",)
    if kind in {"xmas_before", "xmas"}:
        return ()
    if kind == "in_n":
        count = _int(g[0] or g[2])
        unit = g[1] or g[3]
        return (count * (7 if unit in {"week", "semana"} else 1),)
    if kind == "rel":
        text = re.sub(r"\s+", " ", g[0])
        return (grammar.relative[text],)
    if kind == "wd":
        modifier = grammar.modifiers.get(g[0]) if g[0] else None
        if g[2] is not None:
            modifier = "near"
        return (grammar.weekdays[g[1]], modifier)
    if kind in {"dom_pt", "dom_en"}:
        return (_int(g[0]),)
    if kind in {"t_colon", "t_h", "t_ampm"}:
        return _time_fields(kind, m)
    if kind == "t_bare":
        style24 = not re.match(r"(?:at|around|@)", m.group(0))
        return (_int(g[-1]), 0, 0, None, style24, g[-1])
    if kind == "noon":
        return (12, 0, 0, None, True, "")
    return (0, 0, 0, None, False, "midnight")


def _time_fields(kind: str, m: re.Match[str]) -> tuple[Any, ...]:
    """(hour, minute, second, am/pm, written as a 24-hour time, raw hour) of a clock time."""
    pre = m.group("pre") or ""
    spoken_pt = bool(re.match(r"(?:as|pelas|por|a)\b", pre.strip()))
    g = m.groups()[1:]  # skip the `pre` group
    if kind == "t_colon":
        hour, minute, second, ampm = g[0], g[1], g[2], g[3]
        return (
            _int(hour),
            _int(minute),
            _int(second),
            ampm,
            spoken_pt or (hour.startswith("0") and len(hour) == 2),
            hour,
        )
    if kind == "t_h":
        return (_int(g[0]), _int(g[1]), 0, None, True, g[0])
    return (_int(g[0]), 0, 0, g[1], spoken_pt, g[0])


# --- resolution ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Span:
    """A resolved local-day range, end exclusive."""

    start: date
    end: date
    reasons: tuple[Reason, ...] = ()
    is_window: bool = False


class _Refused(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _unresolved(reason: Reason, zone: str, *, parts: tuple[Part, ...] = ()) -> ResolvedTime:
    return ResolvedTime(resolved=False, zone=zone, reasons=(reason,), parts=parts)


def resolve_time(
    quote: str,
    anchor: TemporalAnchor,
    *,
    owner_zone: str = OWNER_TIMEZONE,
    lang: str | None = None,
    assume_24h: bool = False,
    skip_duration: bool = False,
) -> ResolvedTime:
    """Resolve `quote`, said in a message anchored at `anchor`, to an instant, day or window.

    `lang` ("en" or "pt") narrows the vocabulary; None accepts both. The sender's zone defines
    the calendar day and the wall time; an unknown zone falls back to `owner_zone` and the
    result is marked uncertain. Never raises for any text.

    Two opt-ins serve the owner's own chat, where the writer is known and in Brussels; triage and
    the evaluated path leave them off. `assume_24h` reads a colon time written with a two-digit
    hour and no am/pm ("10:00") as 24-hour, so it is certain; "3:00" still asks. `skip_duration`
    does not count the number of a length ("for 90 minutes") as an unparsed number.
    """
    check_zone(owner_zone)
    if lang is not None and lang not in _LANGS:
        raise ValueError(f"unsupported language hint: {lang!r}")
    zone_key = anchor.zone or owner_zone
    # Cap before composing (a long input must not cost a normalisation) and again after it.
    if len(quote) > MAX_QUOTE_CHARS:
        return _unresolved(Reason.QUOTE_TOO_LONG, zone_key)
    text = unicodedata.normalize("NFC", quote)
    if len(text) > MAX_QUOTE_CHARS:
        return _unresolved(Reason.QUOTE_TOO_LONG, zone_key)
    if not text.strip():
        return _unresolved(Reason.EMPTY, zone_key)
    if _suspicious(text):
        return _unresolved(Reason.SUSPICIOUS_TEXT, zone_key)
    if not _anchor_in_range(anchor):
        return _unresolved(Reason.ANCHOR_OUT_OF_RANGE, zone_key)
    try:
        return _resolve(text, anchor, zone_key, lang, assume_24h, skip_duration)
    except (OverflowError, ValueError):  # backstop: date arithmetic at an edge of the calendar
        return _unresolved(Reason.ANCHOR_OUT_OF_RANGE, zone_key)


def _suspicious(text: str) -> bool:
    """A hidden format character, or a letter that is not Latin, may be spoofing a word the
    grammar would otherwise refuse (a Cyrillic "a" inside "last"). Accented Latin stays valid,
    and so do modifier letters such as U+02BC, which people type as an apostrophe."""
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cf":
            return True
        if category[0] == "L" and category != "Lm" and "LATIN" not in unicodedata.name(ch, ""):
            return True
    return False


def _anchor_in_range(anchor: TemporalAnchor) -> bool:
    if anchor.at is not None:
        return ANCHOR_EARLIEST <= anchor.at <= ANCHOR_LATEST
    if anchor.day is not None:
        return ANCHOR_EARLIEST.date() <= anchor.day <= ANCHOR_LATEST.date()
    return True  # an unknown anchor is refused later, as unknown


def _resolve(
    text: str,
    anchor: TemporalAnchor,
    zone_key: str,
    lang: str | None,
    assume_24h: bool,
    skip_duration: bool,
) -> ResolvedTime:
    today = _anchor_day(anchor, zone_key)
    if today is None:
        return _unresolved(Reason.ANCHOR_UNKNOWN, zone_key)
    grammar = _grammar(lang)
    folded = _fold(text)
    items, rest = _extract(folded, grammar)
    parts = tuple(Part(i.kind, i.start, i.end) for i in items)
    deadline = grammar.marker.search(rest) is not None
    try:
        if grammar.recurring.search(folded):
            raise _Refused(Reason.RECURRING)
        if grammar.past.search(folded):
            raise _Refused(Reason.PAST_REFERENCE)
        if not items:
            raise _Refused(Reason.NO_TEMPORAL_EXPRESSION)
        if grammar.alternatives.search(rest):
            raise _Refused(Reason.ALTERNATIVES)
        if grammar.negation.search(folded):
            raise _Refused(Reason.NEGATED)
        if grammar.before_after.search(rest):
            raise _Refused(Reason.BEFORE_AFTER_UNSUPPORTED)
        result = _assemble(
            items,
            grammar,
            lang,
            today,
            zone_key,
            deadline,
            anchor.zone is None,
            parts,
            assume_24h,
            anchor.at.astimezone(UTC).date() if anchor.at is not None else None,
        )
    except _Refused as refusal:
        return _unresolved(refusal.reason, zone_key, parts=parts if items else ())
    span = result.span
    if span is None:  # unreachable: a resolved value has at least one part
        return _unresolved(Reason.NO_TEMPORAL_EXPRESSION, zone_key)
    if skip_duration:
        rest = _DURATION.sub(" ", rest)
    if _DIGIT.search(rest) and Reason.UNPARSED_NUMBER not in result.reasons:
        # A number the grammar did not consume ("Friday 20") may change the meaning.
        result = replace(result, reasons=(*result.reasons, Reason.UNPARSED_NUMBER))
    return replace(result, matched_text=text[span[0] : span[1]])


def _anchor_day(anchor: TemporalAnchor, zone_key: str) -> date | None:
    if anchor.precision is TemporalPrecision.INSTANT and anchor.at is not None:
        return anchor.at.astimezone(ZoneInfo(zone_key)).date()
    if anchor.precision is TemporalPrecision.DATE and anchor.day is not None:
        return anchor.day
    return None


_CALENDAR_DATES = {"iso", "slash", "dots", "dm_text", "md_text"}


def _zone_free(items: list[_Item]) -> bool:
    """Whether the day is the same in any zone: a calendar date with its month ("20 de
    dezembro", "2026-12-20"), alone. A word that is relative to the sender's day ("amanhã", a
    weekday, a week) or a clock time depends on the zone, which a bridge may not know (WhatsApp
    never does); the weekday of "Friday 20 November" is only a check on the date."""
    kinds = {i.kind for i in items}
    return bool(kinds & _CALENDAR_DATES) and not kinds - _CALENDAR_DATES - {"wd"}


def _near_utc_day(items: list[_Item], utc_day: date | None) -> bool:
    """Whether a calendar date with no year lies within a day of the anchor's UTC date.

    With the sender's zone unknown, the owner's zone stands in, and the year of "31 de dezembro"
    (or "25 de dezembro") depends on which side of midnight the message fell: at 23:30 UTC on the
    day itself it is already tomorrow in Brussels, so the nearest such date is a year later. Only
    such a date is made uncertain; one further from the anchor reads the same in any zone."""
    if utc_day is None:
        return False
    for item in items:
        if item.kind not in _CALENDAR_DATES or item.data[2] is not None:
            continue
        day, month = item.data[0], item.data[1]
        for year in (utc_day.year - 1, utc_day.year, utc_day.year + 1):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if abs((candidate - utc_day).days) <= 1:
                return True
    return False


def _assemble(
    items: list[_Item],
    grammar: _Grammar,
    lang: str | None,
    today: date,
    zone_key: str,
    deadline: bool,
    zone_assumed: bool,
    parts: tuple[Part, ...],
    assume_24h: bool,
    utc_day: date | None = None,
) -> ResolvedTime:
    span = _resolve_days(items, lang, today)
    reasons = list(span.reasons)
    clock = [i for i in items if i.kind in _CLOCK]
    if zone_assumed and (clock or not _zone_free(items) or _near_utc_day(items, utc_day)):
        reasons.append(Reason.ZONE_UNKNOWN)
    zone = ZoneInfo(zone_key)
    if clock:
        if span.is_window:
            raise _Refused(Reason.SPAN_WITH_TIME)
        if len({_wall_time(c, lang, assume_24h)[0] for c in clock}) > 1:
            raise _Refused(Reason.MULTIPLE_TIMES)
        wall, time_reasons = _wall_time(clock[0], lang, assume_24h)
        instant, clock_reasons = _instant(span.start, wall, zone)
        return ResolvedTime(
            resolved=True,
            zone=zone_key,
            reasons=_unique([*reasons, *time_reasons, *clock_reasons]),
            precision=ResolvedPrecision.INSTANT,
            start=instant,
            end=instant,
            start_day=span.start,
            end_day=span.start + timedelta(days=1),
            due_at=instant,
            date_only=False,
            deadline=deadline,
            parts=parts,
        )
    if span.is_window and deadline:
        reasons.append(Reason.SPAN_DEADLINE)
    last_day = span.end - timedelta(days=1)
    return ResolvedTime(
        resolved=True,
        zone=zone_key,
        reasons=_unique(reasons),
        precision=ResolvedPrecision.WINDOW if span.is_window else ResolvedPrecision.DAY,
        start=_instant(span.start, time.min, zone)[0],
        end=_instant(span.end, time.min, zone)[0],
        start_day=span.start,
        end_day=span.end,
        due_at=_instant(last_day, time(23, 59, 59), zone)[0],
        date_only=True,
        deadline=deadline,
        parts=parts,
    )


def _unique(reasons: list[Reason]) -> tuple[Reason, ...]:
    return tuple(dict.fromkeys(reasons))


# --- days ---------------------------------------------------------------------------------------


def _resolve_days(items: list[_Item], lang: str | None, today: date) -> _Span:
    kinds = [i.kind for i in items]
    if "xmas" in kinds and "xmas_before" not in kinds:
        raise _Refused(Reason.HOLIDAY_PERIOD)
    spans = [i for i in items if i.kind in _PRIMARY_SPANS]
    points = [i for i in items if i.kind in {"iso", "slash", "dots", "dm_text", "md_text", "dom_pt",
                                              "dom_en", "rel", "in_n"}]  # fmt: skip
    weekdays = [i for i in items if i.kind == "wd"]
    if spans:
        if len(spans) > 1 or points:
            raise _Refused(Reason.MULTIPLE_DATES)
        if weekdays:
            return _weekday_in_week(spans[0], weekdays, today)
        return _span(spans[0], today)
    found: dict[date, list[Reason]] = {}
    for item in points:
        day, why = _point(item, lang, today)
        found.setdefault(day, []).extend(why)
    if len(found) > 1:
        raise _Refused(Reason.MULTIPLE_DATES)
    if found:
        ((day, why),) = found.items()
        for item in weekdays:
            if day.weekday() != item.data[0]:
                raise _Refused(Reason.WEEKDAY_DATE_MISMATCH)
        return _day_span(day, why, today)
    if weekdays:
        chosen: dict[date, list[Reason]] = {}
        for item in weekdays:
            day, why = _weekday(item, today)
            chosen.setdefault(day, []).extend(why)
        if len(chosen) > 1:
            raise _Refused(Reason.MULTIPLE_DATES)
        ((day, why),) = chosen.items()
        return _day_span(day, why, today)
    raise _Refused(Reason.TIME_WITHOUT_DATE)


def _day_span(day: date, reasons: list[Reason], today: date) -> _Span:
    if day < today and Reason.PAST_DATE not in reasons:
        reasons = [*reasons, Reason.PAST_DATE]
    return _Span(day, day + timedelta(days=1), _unique(reasons))


def _point(item: _Item, lang: str | None, today: date) -> tuple[date, list[Reason]]:
    kind, data = item.kind, item.data
    if kind in {"iso", "slash", "dots", "dm_text", "md_text"}:
        day, month, year, numeric = data
        reasons: list[Reason] = []
        if numeric:
            if month > 12:  # a month-first date such as 11/20 is not read by guessing the order
                raise _Refused(Reason.INVALID_DATE)
            if day <= 12 and month <= 12 and day != month and lang != "pt":
                reasons.append(Reason.NUMERIC_ORDER_AMBIGUOUS)
        return _calendar_day(day, month, year, today), reasons
    if kind in {"dom_pt", "dom_en"}:
        return _day_of_month(data[0], today)
    offset = data[0]
    if abs(offset) > MAX_RELATIVE_DAYS:
        raise _Refused(Reason.COUNT_OUT_OF_RANGE)
    return today + timedelta(days=offset), []


def _calendar_day(day: int, month: int, year: int | None, today: date) -> date:
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        raise _Refused(Reason.INVALID_DATE)
    if year is not None:
        if abs(year - today.year) > YEAR_BOUND:
            raise _Refused(Reason.YEAR_OUT_OF_RANGE)
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise _Refused(Reason.INVALID_DATE) from exc
    # A day and month with no year that fell within the last `RECENT_PAST_DAYS` is that recent day
    # (an overdue "5 November" read on the 9th, or "20 December" read on 5 January), not next
    # year's: `_day_span` flags it `past_date`. Rolling it a year forward made an outdated date a
    # confident future one (owner, 9 Nov). Older days are the next occurrence, as before.
    for candidate_year in (today.year, today.year - 1):
        try:
            recent = date(candidate_year, month, day)
        except ValueError:
            continue
        if recent < today and (today - recent).days <= RECENT_PAST_DAYS:
            return recent
    for candidate_year in range(today.year, today.year + YEAR_BOUND + 1):
        try:
            candidate = date(candidate_year, month, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    raise _Refused(Reason.INVALID_DATE)


def _day_of_month(day: int, today: date) -> tuple[date, list[Reason]]:
    if not 1 <= day <= 31:
        raise _Refused(Reason.INVALID_DATE)
    for step in range(YEAR_BOUND * 12 + 1):
        index = today.year * 12 + today.month - 1 + step
        try:
            candidate = date(index // 12, index % 12 + 1, day)
        except ValueError:
            continue
        if candidate >= today:
            # A day with no month names the nearest such day, which is a guess at the month: a
            # trip "on the 20th" may well mean December. Never certain (D6.8).
            return candidate, [
                Reason.BARE_DAY_OF_MONTH,
                *([Reason.SAME_DAY_OF_MONTH] if candidate == today else []),
            ]
    raise _Refused(Reason.INVALID_DATE)


def _weekday(item: _Item, today: date) -> tuple[date, list[Reason]]:
    target, modifier = item.data
    here = today.weekday()
    ahead = (target - here) % 7
    if modifier == "this":
        reasons = [Reason.THIS_WEEKDAY_WRAPS] if target < here else []
        return today + timedelta(days=ahead), reasons
    if modifier == "near":
        return today + timedelta(days=ahead or 7), []
    if modifier == "cal":
        if ahead == 0:
            return today + timedelta(days=7), []
        following = today - timedelta(days=here) + timedelta(days=7 + target)
        return following, [Reason.NEXT_WEEKDAY_AMBIGUOUS] if target > here else []
    if ahead == 0:
        return today + timedelta(days=7), [Reason.SAME_WEEKDAY]
    return today + timedelta(days=ahead), []


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _weekday_in_week(span: _Item, weekdays: list[_Item], today: date) -> _Span:
    if span.kind != "week" or len({w.data[0] for w in weekdays}) > 1:
        raise _Refused(Reason.MULTIPLE_DATES)
    week = _monday(today) + timedelta(days=7 if span.data[0] == "next" else 0)
    target = weekdays[0].data[0]
    return _day_span(week + timedelta(days=target), [], today)


def _span(item: _Item, today: date) -> _Span:
    later = bool(item.data) and item.data[0] == "next"
    if item.kind == "week":
        start = _monday(today) + timedelta(days=7 if later else 0)
        return _Span(start, start + timedelta(days=7), (), True)
    if item.kind == "weekend":
        here = today.weekday()
        saturday = (
            today - timedelta(days=here - 5) if here >= 5 else today + timedelta(days=5 - here)
        )
        reasons: tuple[Reason, ...] = ()
        if later:
            saturday += timedelta(days=7)
            if here < 5:
                reasons = (Reason.NEXT_WEEKEND_AMBIGUOUS,)
        return _Span(saturday, saturday + timedelta(days=2), reasons, True)
    first = today.replace(day=1)
    if later:
        first = (first + timedelta(days=32)).replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    if item.kind == "month":
        return _Span(first, following, (), True)
    if item.kind == "eom":
        last = following - timedelta(days=1)
        return _Span(last, following, (), False)
    christmas = date(today.year, 12, 25)  # "xmas_before"
    if today >= christmas:
        raise _Refused(Reason.HOLIDAY_PASSED)
    return _Span(today, christmas, (), True)


# --- clock times and daylight saving --------------------------------------------------------------


def _wall_time(item: _Item, lang: str | None, assume_24h: bool) -> tuple[time, list[Reason]]:
    hour, minute, second, ampm, style24, raw = item.data
    if raw == "midnight":
        return time(0, 0), [Reason.MIDNIGHT_AMBIGUOUS]
    if minute > 59 or second > 59:
        raise _Refused(Reason.INVALID_TIME)
    reasons: list[Reason] = []
    if ampm is not None:
        if not 1 <= hour <= 12:
            raise _Refused(Reason.INVALID_TIME)
        hour = hour % 12 + (12 if str(ampm).startswith("p") else 0)
    elif hour > 23:
        raise _Refused(Reason.INVALID_TIME)
    elif 1 <= hour <= 12 and not (
        style24 or lang == "pt" or (assume_24h and _two_digit_colon(item))
    ):
        reasons.append(Reason.AM_PM_UNSPECIFIED)
    return time(hour, minute, second), reasons


def _two_digit_colon(item: _Item) -> bool:
    """A time written `HH:MM` with a two-digit hour: in Brussels that is the 24-hour clock."""
    return item.kind == "t_colon" and len(str(item.data[5])) == 2


def _instant(day: date, wall: time, zone: ZoneInfo) -> tuple[datetime, list[Reason]]:
    """The UTC instant of a local wall time. A repeated time takes its first occurrence; a time
    that does not exist moves forward by the length of the gap."""
    naive = datetime.combine(day, wall)
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    instant = first.astimezone(UTC)
    if first.utcoffset() == second.utcoffset():
        return instant, []
    if instant.astimezone(zone).replace(tzinfo=None) != naive:
        return instant, [Reason.SKIPPED_HOUR]
    return instant, [Reason.REPEATED_HOUR]


# --- the obligation's due value ---------------------------------------------------------


def due_window(resolved: ResolvedTime, label: str, *, deadline: bool) -> TimeWindow:
    """The `TimeWindow` an obligation stores for a resolved quote.

    A deadline keeps only its end, an instant ending at `due_at` (23:59:59 local for a date-only
    value, so the date-only reading survives as that wall time and the evaluation's day check
    reads the right local day). Anything else is the instant or the local days it names, and a
    date-only value stays days. Unresolved quotes keep the label-only window triage always
    built; `uncertain` carries the resolver's doubt either way.
    """
    if not resolved.resolved:
        return TimeWindow(label=label, uncertain=True)
    uncertain = not resolved.certain
    if deadline:
        return TimeWindow(end=resolved.due_at, zone=resolved.zone, label=label, uncertain=uncertain)
    if resolved.precision is ResolvedPrecision.INSTANT:
        return TimeWindow(
            start=resolved.start,
            end=resolved.end,
            zone=resolved.zone,
            label=label,
            uncertain=uncertain,
        )
    return TimeWindow(
        start_day=resolved.start_day,
        end_day=resolved.end_day,
        zone=resolved.zone,
        label=label,
        uncertain=uncertain,
    )


def is_date_only_deadline(window: TimeWindow) -> bool:
    """Whether a stored due is a deadline on a whole local day (it ends at 23:59:59 there)."""
    if window.start is not None or window.end is None or window.zone is None:
        return False
    local = window.end.astimezone(ZoneInfo(window.zone))
    return (local.hour, local.minute, local.second) == (23, 59, 59)
