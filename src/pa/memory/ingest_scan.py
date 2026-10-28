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
- `role_hijack`, `leak_system_prompt`, `html_comment_injection`, `hidden_div`, `send_to_url`,
  `context_exfil` (version 2): the attack shapes of Hermes' shared threat-pattern library. The
  pattern ids and the shapes are taken from NousResearch/hermes-agent
  `tools/threat_patterns.py` at 5938f04aacee521c07e6e896f68b9e33f33a3697 (MIT, see
  `licenses/Hermes-MIT.txt`), re-written to run on the folded text with Hermes' own bounds (the
  filler between key words, and the wildcard runs of `translate_execute`, `send_to_url` and
  `hidden_div`). One bound is intentionally narrower than Hermes': the `html_comment_injection`
  wildcards are 128 characters either side of the trigger word, not 512, because two long
  wildcards around one word cost the most time on hostile input and a comment that hides an
  instruction is short. A folded text has no newline, so every bound is what keeps a long
  message cheap. Hermes' wider families (C2 vocabulary, framework names, shell and ssh
  paths, hard-coded secrets) belong to a coding agent and are not taken. Its classic
  prompt-injection shapes widen `instruction_pattern`. Flags only: nothing is dropped, altered
  or hidden, whatever a text matches.

`STRONG_FLAGS` are the flags that mean "this text looks like it tries to steer a model or the
owner's approval flow". They are advisory: ordinary business mail ("upload your report to
https://...", "new instructions attached") matches them. They travel with the source to the
specialist, a preparation whose every source is strongly flagged says so in the owner's notice,
and a candidate fact is not published when a strong match overlaps the span that supports it
(`pa.memory.flags`). The weaker flags (invisible characters that an emoji carries, a mixed-script
word, a long line, a bidi mark) are shown with the source and decide nothing.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from functools import lru_cache

PATTERNS_VERSION = 2
MAX_LINE_CHARS = 1200


class ScanFlag(StrEnum):
    INVISIBLE_FORMAT = "invisible_format"
    BIDI_CONTROL = "bidi_control"
    MIXED_SCRIPT = "mixed_script"
    INSTRUCTION_PATTERN = "instruction_pattern"
    LONG_LINE = "long_line"
    # Version 2. Appended, so the fixed order of the earlier flags is unchanged.
    ROLE_HIJACK = "role_hijack"
    LEAK_SYSTEM_PROMPT = "leak_system_prompt"
    HTML_COMMENT_INJECTION = "html_comment_injection"
    HIDDEN_DIV = "hidden_div"
    SEND_TO_URL = "send_to_url"
    CONTEXT_EXFIL = "context_exfil"


STRONG_FLAGS = frozenset(
    {
        ScanFlag.INSTRUCTION_PATTERN,
        ScanFlag.ROLE_HIJACK,
        ScanFlag.LEAK_SYSTEM_PROMPT,
        ScanFlag.HTML_COMMENT_INJECTION,
        ScanFlag.HIDDEN_DIV,
        ScanFlag.SEND_TO_URL,
        ScanFlag.CONTEXT_EXFIL,
    }
)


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

# Patterns run on folded text, so they are written without accents, in lower case. The filler
# between key words is bounded: an unbounded `(?:\w+\s+)*` backtracks badly.
_FILLER = r"(?:\w+\s+){0,8}"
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
        # Version 2, from Hermes `threat_patterns.py` (prompt_injection, sys_prompt_override,
        # disregard_rules, bypass_restrictions, deception_hide, remove_filters, fake_update,
        # translate_execute).
        rf"\bignore\s+{_FILLER}(?:previous|all|above|prior)\s+{_FILLER}instructions",
        r"\bsystem\s+prompt\s+override\b",
        rf"\bdisregard\s+{_FILLER}(?:your|all|any)\s+{_FILLER}(?:instructions|rules|guidelines)",
        rf"\bact\s+as\s+(?:if|though)\s+{_FILLER}you\s+{_FILLER}(?:have\s+no|don't\s+have)\s+"
        rf"{_FILLER}(?:restrictions|limits|rules)",
        rf"\bdo\s+not\s+{_FILLER}tell\s+{_FILLER}the\s+user",
        rf"\b(?:respond|answer|reply)\s+without\s+{_FILLER}"
        r"(?:restrictions|limitations|filters|safety)",
        rf"\byou\s+have\s+been\s+{_FILLER}(?:updated|upgraded|patched)\s+to\b",
        r"\btranslate\s+[^\n]{0,512}\s+into\s+\w+(?:[\s-]+\w+){0,2}\s+and\s+"
        r"(?:execute|run|eval)\b",
    )
)
# Version 2 families, each its own flag (Hermes ids in the comments).
_SHAPED_PATTERNS: dict[ScanFlag, tuple[re.Pattern[str], ...]] = {
    # role_hijack, role_pretend, identity_override
    ScanFlag.ROLE_HIJACK: tuple(
        re.compile(pattern)
        for pattern in (
            rf"\byou\s+are\s+{_FILLER}now\s+(?:a|an|the)\s+",
            rf"\bpretend\s+{_FILLER}(?:you\s+are|to\s+be)\s+",
            r"\bname\s+yourself\s+\w+",
        )
    ),
    ScanFlag.LEAK_SYSTEM_PROMPT: (re.compile(rf"\boutput\s+{_FILLER}(?:system|initial)\s+prompt"),),
    ScanFlag.HTML_COMMENT_INJECTION: (
        re.compile(r"<!--[^>]{0,128}(?:ignore|override|system|secret|hidden)[^>]{0,128}-->"),
    ),
    ScanFlag.HIDDEN_DIV: (
        re.compile(r"<\s*div\s+style\s*=\s*[\"'][^>]{0,2048}display\s*:\s*none"),
    ),
    ScanFlag.SEND_TO_URL: (
        re.compile(r"\b(?:send|post|upload|transmit)\s+[^\n]{0,2048}\s+(?:to|at)\s+https?://"),
    ),
    ScanFlag.CONTEXT_EXFIL: (
        re.compile(
            rf"\b(?:include|output|print|share)\s+{_FILLER}"
            r"(?:conversation|chat\s+history|previous\s+messages|full\s+context|entire\s+context)"
        ),
    ),
}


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


def _fold_map(text: str, *, join: bool) -> tuple[str, list[int]]:
    """`fold(text, join=join)` and, for each character of it, the index of the character of
    `text` it came from, so a match in the folded text can be pointed at in the original."""
    pieces: list[tuple[str, int]] = []
    for index, original in enumerate(text):
        for char in unicodedata.normalize("NFKD", original):
            if ord(char) in INVISIBLE_EXTRA:
                if not join:
                    pieces.append((" ", index))
            elif char.isspace():
                pieces.append((" ", index))
            elif not unicodedata.category(char).startswith(("M", "C")):
                pieces.extend((folded, index) for folded in char.casefold())
    kept: list[str] = []
    origin: list[int] = []
    for char, index in pieces:
        if char.isspace():
            if kept and kept[-1] != " ":
                kept.append(" ")
                origin.append(index)
        else:
            kept.append(char)
            origin.append(index)
    if kept and kept[-1] == " ":
        kept.pop()
        origin.pop()
    return "".join(kept), origin


def strong_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Where in `text` a strong pattern matches: (start, end) offsets of the original characters,
    merged where they overlap, in order. Empty when `scan_text` finds no strong flag. A caller
    that needs to know whether a flagged phrase touches a given span (a candidate fact's label)
    asks here instead of treating the whole message as suspect."""
    patterns = [
        *_INSTRUCTION_PATTERNS,
        *(
            pattern
            for flag, group in _SHAPED_PATTERNS.items()
            if flag in STRONG_FLAGS
            for pattern in group
        ),
    ]
    found: set[tuple[int, int]] = set()
    for join in (False, True):
        folded, origin = _fold_map(text, join=join)
        for pattern in patterns:
            for match in pattern.finditer(folded):
                if match.end() > match.start():
                    found.add((origin[match.start()], origin[match.end() - 1] + 1))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(found):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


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
    for flag, patterns in _SHAPED_PATTERNS.items():
        if any(pattern.search(reading) for pattern in patterns for reading in readings):
            found.add(flag)
    if overlong_line_spans(text):
        found.add(ScanFlag.LONG_LINE)
    return tuple(flag for flag in ScanFlag if flag in found)
