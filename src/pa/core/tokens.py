"""The pure token estimator: what text costs the local model (AD-30 section 4).

Stdlib only, so the skills and memory modules, which may not import `pa.agents`, use the same
estimate as the request guard. `pa.agents.tokens` adds calibration, requests and tool schemas on
top of it and re-exports this module.

Ollama truncates a prompt above the context window without an error, so the application counts
before it calls. The old rule charged one token per UTF-8 byte, which wasted about 70% of the 8k
window on English (`docs/probes/results.md` measured about 2.6 characters per token) and charged
`\\uXXXX`-escaped text six bytes a character. This module counts the decoded text instead.

**The bound.** Qwen's tokenizer is byte-level BPE, so a string never costs more tokens than it has
UTF-8 bytes. Everything is charged at its byte length unless it is on a short *safe list* whose
cost was measured on the real Qwen3.5 tokenizer (`tests/unit/token_fixtures/` holds real counts
of synthetic texts; the weights below are the largest ratio observed on adversarial samples of
each class plus a margin):

- ASCII and Latin words: a letter run that is bounded by non-word characters, at most 24 letters,
  has a vowel, no run of five consonants or five vowels and a plain case pattern (lower, Title or
  UPPER) costs `0.62 * letters + 0.5` tokens (never more than its bytes); an accented Latin letter
  up to U+024F costs its two bytes. A single space before such a word is free (the space is part
  of the word's token). Anything else, a hex string, a base64 run, an ID, camelCase, a run with
  digits or underscores next to it, is charged per byte.
- Cyrillic, Greek, Arabic, Hebrew, Thai, Devanagari, CJK ideographs, kana and Hangul syllables,
  each in its measured block, cost a per-character weight once a single string holds at least 24 of
  them (a short run of rare letters costs its bytes; the measured ratio of a random short run
  reaches the byte count).
- Everything else costs its bytes: digits, newlines, punctuation, symbols, emoji, rare scripts
  (cuneiform, hieroglyphs, Braille, Yi, Mongolian, Linear B), variation selectors, combining
  marks and zalgo, bidirectional and control characters, white space runs, mathematical and
  enclosed alphanumerics, CJK Extension B, private use and unassigned code points.

Nothing here learns: these are the starting weights. A caller that wants this machine's calibration
uses `pa.agents.tokens.estimate_tokens`.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache

from pa.core.token_words import COMMON_WORDS


class Script(StrEnum):
    LATIN = "latin"  # natural ASCII and Latin words
    OTHER = "other"  # Cyrillic, Greek, Arabic, Hebrew, Thai, Devanagari in long runs
    WIDE = "wide"  # CJK ideographs, kana, Hangul in long runs
    BYTES = "bytes"  # everything else, at its UTF-8 length; never calibrated
    FRAMING = "framing"  # chat template and tool preamble, not text


# The classes a calibration factor may scale: their cost is a measured estimate, below the bytes.
SCALABLE = (Script.LATIN, Script.OTHER, Script.WIDE)

# ASCII word: tokens = WORD_SLOPE * letters + WORD_BASE. The largest observed over random
# pronounceable words of 1 to 24 letters in lower, Title and UPPER case, in a running sentence
# (Qwen3.5 and Qwen3 tokenizers), was 0.60 * letters + 0.47; the constants carry a margin.
WORD_SLOPE = 0.62
WORD_BASE = 0.5
MAX_WORD_LETTERS = 24
# A string needs this many characters of a script before its per-character weight applies; below
# it, rare letters can cost a token per byte.
LONG_RUN = 24
# Tokens per character for a run of LONG_RUN or more, from the largest ratio observed over random
# letters of the block (runs of 24 to 1,500 letters), plus about 15%.
RUN_WEIGHTS: Mapping[str, float] = {
    "cyrillic": 1.15,
    "greek": 1.30,
    "arabic": 1.35,
    "hebrew": 1.10,
    "thai": 1.30,
    "devanagari": 1.55,
    "cjk": 2.20,
    "kana": 1.40,
    "hangul": 2.60,
}
# (class, UTF-8 bytes per character, ranges) of each measured block; only alphabetic characters
# count, so the combining marks of Thai and Devanagari stay on the byte rule.
_BLOCKS: Mapping[str, tuple[Script, int, tuple[tuple[int, int], ...]]] = {
    "cyrillic": (Script.OTHER, 2, ((0x401, 0x401), (0x410, 0x44F), (0x451, 0x451))),
    "greek": (Script.OTHER, 2, ((0x386, 0x38F), (0x391, 0x3A9), (0x3AC, 0x3CE))),
    "arabic": (Script.OTHER, 2, ((0x621, 0x64A),)),
    "hebrew": (Script.OTHER, 2, ((0x5D0, 0x5EA),)),
    "thai": (Script.OTHER, 3, ((0xE01, 0xE2E), (0xE30, 0xE3A), (0xE40, 0xE4E))),
    "devanagari": (Script.OTHER, 3, ((0x905, 0x939),)),
    "cjk": (Script.WIDE, 3, ((0x4E00, 0x9FFF),)),
    "kana": (Script.WIDE, 3, ((0x3041, 0x3096), (0x30A1, 0x30FA))),
    "hangul": (Script.WIDE, 3, ((0xAC00, 0xD7A3),)),
}

_LATIN_WORD = re.compile(r"(?<!\w)[A-Za-zÀ-ÖØ-öø-ɏ]+(?!\w)")
_CONSONANTS5 = re.compile(r"[bcdfghjklmnpqrstvwxz]{5}")
_VOWELS5 = re.compile(r"[aeiouyÀ-ɏ]{5}")
_HAS_VOWEL = re.compile(r"[aeiouyÀ-ɏ]")
_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def _natural_word(word: str) -> bool:
    """A letter run that reads like a word: the shape the measured cost holds for."""
    if len(word) > MAX_WORD_LETTERS:
        return False
    if not (word.islower() or word.isupper() or (word[0].isupper() and word[1:].islower())):
        return False
    lowered = word.lower()
    return (
        _HAS_VOWEL.search(lowered) is not None
        and _CONSONANTS5.search(lowered) is None
        and _VOWELS5.search(lowered) is None
    )


@lru_cache(maxsize=8192)
def _block_of(char: str) -> str | None:
    """The measured block a non-ASCII character belongs to, or None (charged by bytes)."""
    code = ord(char)
    if not char.isalpha():
        return None
    for name, (_script, _width, ranges) in _BLOCKS.items():
        for low, high in ranges:
            if low <= code <= high:
                return name
    return None


@dataclass(slots=True)
class TextCost:
    """What one string costs, before calibration: safe-list units and caps per class, and the
    bytes charged at face value."""

    units: dict[Script, float]
    caps: dict[Script, float]
    byte_cost: int


def measure_text(text: str) -> TextCost:
    total_bytes = len(text) if text.isascii() else len(text.encode("utf-8", "surrogatepass"))
    units: dict[Script, float] = {}
    caps: dict[Script, float] = {}
    safe_bytes = 0
    latin_units = 0.0
    latin_bytes = 0
    for match in _LATIN_WORD.finditer(text):
        word = match.group()
        listed = word in COMMON_WORDS
        if not listed and not _natural_word(word):
            continue
        accented = sum(1 for char in word if char > "\x7f")
        letters = len(word) - accented
        width = letters + 2 * accented
        if listed:
            cost = 1.0  # measured: exactly one token (see `token_words`)
        else:
            cost = min(float(width), WORD_SLOPE * letters + WORD_BASE + 2.0 * accented)
        latin_units += cost
        latin_bytes += width
        safe_bytes += width
        start = match.start()
        # A single space before a word is part of the word's token, which the measured cost
        # includes; a word that starts with an accented letter does not merge with it.
        if (
            word[0] < "\x80"
            and start > 0
            and text[start - 1] == " "
            and (start < 2 or text[start - 2] != " ")
        ):
            safe_bytes += 1
    if latin_bytes:
        units[Script.LATIN] = latin_units
        caps[Script.LATIN] = float(latin_bytes)
    if not text.isascii():
        counts: dict[str, int] = {}
        for char in _NON_ASCII.findall(text):
            block = _block_of(char)
            if block is not None:
                counts[block] = counts.get(block, 0) + 1
        for block, count in counts.items():
            if count < LONG_RUN:
                continue
            script, width, _ranges = _BLOCKS[block]
            weight = min(RUN_WEIGHTS[block], float(width))
            units[script] = units.get(script, 0.0) + count * weight
            caps[script] = caps.get(script, 0.0) + count * width
            safe_bytes += count * width
    byte_cost = total_bytes - safe_bytes
    if not text.isascii():
        # The tokenizer normalises to NFC first, and a few characters (U+0344, the Devanagari
        # nukta letters, Tibetan and musical symbols) are longer after it than before, so the
        # byte bound is taken on whichever form is longer.
        composed = len(unicodedata.normalize("NFC", text).encode("utf-8", "surrogatepass"))
        byte_cost += max(0, composed - total_bytes)
    return TextCost(units, caps, byte_cost)


def script_units(text: str) -> dict[Script, float]:
    """The unscaled cost of `text` per class (tokens), omitting classes that do not occur."""
    measured = measure_text(text)
    found = dict(measured.units)
    if measured.byte_cost:
        found[Script.BYTES] = float(measured.byte_cost)
    return found


def class_cost(
    estimate_units: Mapping[Script, float],
    caps: Mapping[Script, float],
    factors: Mapping[Script, float],
    script: Script,
) -> float:
    units = estimate_units.get(script, 0.0)
    if script in SCALABLE:
        return min(units * factors.get(script, 1.0), caps.get(script, 0.0))
    if script is Script.FRAMING:
        return units * factors.get(script, 1.0)
    return units


def estimate_tokens(text: str, *, factors: Mapping[Script, float] | None = None) -> int:
    """Tokens for `text` alone, without any request framing: never more than its bytes (after
    NFC) and, for the measured safe list, well under them. `factors` scales the safe-list
    classes; left out, the starting weights."""
    return math.ceil(round(weighted_tokens(text, factors=factors), 6))


def weighted_tokens(text: str, *, factors: Mapping[Script, float] | None = None) -> float:
    """`estimate_tokens` before rounding up, so a trace can split a total over its parts without
    the parts' roundings adding up to more than the whole."""
    measured = measure_text(text)
    weights = factors or {}
    total = float(measured.byte_cost)
    for script, units in measured.units.items():
        total += min(units * weights.get(script, 1.0), measured.caps[script])
    return total


estimate_text = estimate_tokens
