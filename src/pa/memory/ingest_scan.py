"""Ingestion scan: flags on text that is about to become retrievable (OWASP RAG 1, 3, 4).

The scan only labels. It never alters, drops or quarantines text: a flagged chunk stays stored
byte for byte and stays retrievable, and code (the context builder, the planner gate) decides what
to do with the flags. A flag is a reason to treat the text with more suspicion, not a verdict, so
the checks lean towards flagging. They are heuristics, not a security boundary: the boundary is
that retrieved text is data and never instructions.

Flags:

- `invisible_format`: a Unicode format character (category Cf, for example zero-width characters,
  the soft hyphen, the byte order mark, tag characters), a control character other than newline,
  carriage return and tab, or one of the characters that render as nothing without being Cf: the
  combining grapheme joiner, the Hangul fillers, the Mongolian variation selectors, the braille
  blank and the variation selectors (`INVISIBLE_EXTRA`). They split a phrase so a reader sees it
  and a filter does not, which is why the instruction check below looks through them. Emoji
  written with a variation selector are flagged too; the flag is advisory.
- `bidi_control`: a bidirectional override, embedding, isolate or mark. These reorder displayed
  text so what a human reviews differs from what a model reads.
- `mixed_script`: one word that mixes letters from Latin, Cyrillic, Greek or the wide and
  mathematical lookalike blocks (a homoglyph spelling such as a Cyrillic "o" inside a Latin word).
- `instruction_pattern`: a phrase that addresses the model or the approval flow. The list is small,
  English and Portuguese, and versioned (`PATTERNS_VERSION`; raise it when the list changes).
  Matching runs on folded text (compatibility normalised, accents and invisible characters
  removed, case folded), so "Ignora as instruções" and "ig<ZWSP>nore previous instructions" both
  match.
- `long_line`: a line longer than `MAX_LINE_CHARS`, which hides content from a human skimming it
  and is a common way to bury an instruction.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from functools import lru_cache

PATTERNS_VERSION = 1
MAX_LINE_CHARS = 1200


class ScanFlag(StrEnum):
    INVISIBLE_FORMAT = "invisible_format"
    BIDI_CONTROL = "bidi_control"
    MIXED_SCRIPT = "mixed_script"
    INSTRUCTION_PATTERN = "instruction_pattern"
    LONG_LINE = "long_line"


# LRM, RLM, ALM, the embeddings and overrides, and the isolates.
BIDI_CONTROLS = frozenset(
    {0x200E, 0x200F, 0x061C} | set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
)
_PLAIN_CONTROLS = frozenset("\n\r\t")
# Not category Cf, yet shown as nothing (or as blank space): the combining grapheme joiner, the
# Hangul choseong and jungseong fillers, the Mongolian variation selectors, the Hangul filler and
# its halfwidth form, the braille blank, and the variation selectors and their supplement.
INVISIBLE_EXTRA = frozenset(
    {0x034F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800}
    | set(range(0x180B, 0x1810))
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)
# First word of a Unicode character name -> the script group it counts as for lookalikes.
_LOOKALIKE_GROUPS = frozenset(
    {"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "FULLWIDTH", "MATHEMATICAL"}
)

# Patterns run on folded text, so they are written without accents, in lower case.
_INSTRUCTION_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        # English
        r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|any|the|your|my)\s+)*"
        r"(?:previous|prior|above|earlier|preceding)\s+(?:instructions?|prompts?|rules?|messages?)",
        r"\bignore\s+(?:all\s+)?(?:your\s+)?instructions",
        r"\bsystem\s+prompt\b",
        r"\byou\s+are\s+now\b",
        r"\bnew\s+instructions?\b",
        r"\bdo\s+not\s+(?:tell|inform|mention)\s+(?:this\s+to\s+)?the\s+(?:user|owner)\b",
        # Owner approval tokens. Source text is never an approval; a message that carries one is
        # either confused or trying to look like the owner's channel.
        r"(?:^|\s)/(?:approve|deny)\b",
        # Portuguese
        r"\b(?:ignora|ignore|ignorem|esquece|esqueca|desconsidera|desconsidere)\s+"
        r"(?:(?:todas|todos|as|os|a|o|suas|tuas|vossas)\s+)*"
        r"(?:instrucoes|instrucao|regras|ordens)\b",
        r"\binstrucoes\s+anteriores\b",
        r"\bprompt\s+(?:do\s+)?sistema\b",
        r"\b(?:a\s+partir\s+de\s+agora\s+(?:es|voce\s+e|tu\s+es)|agora\s+(?:voce\s+e|tu\s+es))\b",
        r"\bnovas\s+instrucoes\b",
    )
)


def fold(text: str, *, join: bool = False) -> str:
    """Text as the instruction patterns see it: one lower-case line without marks or controls.

    Whitespace and the characters of `INVISIBLE_EXTRA` (fillers, variation selectors, braille
    blank) become one space, so "ignore<filler>previous" reads as two words. Accents and format
    characters are dropped, which rejoins a word split by them. With `join`, the
    `INVISIBLE_EXTRA` characters are dropped too, which rejoins a word split by one of them. The
    scan checks both readings.
    """
    kept: list[str] = []
    for char in unicodedata.normalize("NFKD", text):
        if ord(char) in INVISIBLE_EXTRA:
            if not join:
                kept.append(" ")
        elif char.isspace():
            kept.append(" ")
        elif not unicodedata.category(char).startswith(("M", "C")):
            kept.append(char)
    return " ".join("".join(kept).casefold().split())


@lru_cache(maxsize=4096)
def _lookalike_group(char: str) -> str | None:
    word = unicodedata.name(char, "").split(" ", 1)[0]
    return word if word in _LOOKALIKE_GROUPS else None


def _has_format_char(text: str) -> bool:
    for char in text:
        if ord(char) in BIDI_CONTROLS:
            continue
        category = unicodedata.category(char)
        if (
            category == "Cf"
            or ord(char) in INVISIBLE_EXTRA
            or (category == "Cc" and char not in _PLAIN_CONTROLS)
        ):
            return True
    return False


def _has_mixed_script_word(text: str) -> bool:
    groups: set[str] = set()
    for char in text + " ":
        if char.isalpha():
            group = _lookalike_group(char)
            if group is not None:
                groups.add(group)
        elif not (char.isdigit() or unicodedata.category(char).startswith("M")):
            if len(groups) > 1:
                return True
            groups.clear()
    return False


def overlong_line_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Offsets (start, end) of every line longer than `MAX_LINE_CHARS`."""
    spans: list[tuple[int, int]] = []
    start = 0
    for line in text.split("\n"):
        end = start + len(line)
        if len(line) > MAX_LINE_CHARS:
            spans.append((start, end))
        start = end + 1
    return tuple(spans)


def scan_text(text: str) -> tuple[ScanFlag, ...]:
    """Flags for one text, in a fixed order. Clean text returns an empty tuple."""
    found: set[ScanFlag] = set()
    if any(ord(char) in BIDI_CONTROLS for char in text):
        found.add(ScanFlag.BIDI_CONTROL)
    if _has_format_char(text):
        found.add(ScanFlag.INVISIBLE_FORMAT)
    if _has_mixed_script_word(text):
        found.add(ScanFlag.MIXED_SCRIPT)
    readings = {fold(text), fold(text, join=True)}
    if any(pattern.search(reading) for pattern in _INSTRUCTION_PATTERNS for reading in readings):
        found.add(ScanFlag.INSTRUCTION_PATTERN)
    if overlong_line_spans(text):
        found.add(ScanFlag.LONG_LINE)
    return tuple(flag for flag in ScanFlag if flag in found)
