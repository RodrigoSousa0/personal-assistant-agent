"""Text helpers of the chat path: cleaning, quoting, fences and folding.

Everything here is deterministic code; no model reads or writes it. Nothing here decides what the
owner meant: the small-talk tables, the language detector, the action hints and the fixed-reply
catalog of the old ask role are gone (D4.17c, AD-30 section 2).

Adapted from Hermes (MIT, Copyright (c) 2025 Nous Research), NousResearch/hermes-agent at
5938f04aacee521c07e6e896f68b9e33f33a3697:
- `agent/memory_context.py` (`sanitize_context`, `build_memory_context_block`): recalled text is
  wrapped in a labelled fence with a system note that it is data, and the fence tags are stripped
  from anything that is put inside or comes back out;
- `agent/message_sanitization.py` (`_sanitize_surrogates`): lone surrogates become U+FFFD.
Changes: tags are removed case-insensitively and repeatedly after the invisible characters are
gone, control and invisible characters are removed, and every quoted value is JSON-escaped.
See docs/upstream-reuse.md and licenses/Hermes-MIT.txt.
"""

from __future__ import annotations

import json
import unicodedata

_REPLACEMENT = "\ufffd"
_MEMORY_TAG = "memory-context"
_DATA_SUFFIX = "-data"


def _is_word(char: str) -> bool:
    return char.isalnum() or char == "_"


def _is_ascii_letter(char: str) -> bool:
    return char.isascii() and char.isalpha()


def _fence_tag_end(text: str, start: int) -> int | None:
    """Where a fence tag that opens at `text[start]` (a `<`) ends, or None when it is no tag.

    A tag is `<`, optional white space, an optional `/`, optional white space, a name that is
    `memory-context` or ends in `-data`, then anything but angle brackets up to `>`. White space
    after the bracket or attributes before the closing one do not stop it being a tag to a model,
    so they do not stop it being removed. Text is NFKC-folded first (fullwidth brackets,
    ligatures). Written as a scan of the characters, never as a pattern over wording."""
    size = len(text)
    i = start + 1
    while i < size and text[i].isspace():
        i += 1
    if i < size and text[i] == "/":
        i += 1
        while i < size and text[i].isspace():
            i += 1
    j = i
    while j < size and (_is_ascii_letter(text[j]) or text[j] == "-"):
        j += 1
    name = text[i:j].lower()
    if not name or not _is_ascii_letter(name[0]):
        return None
    after = text[j] if j < size else ""

    def ends_a_word(at: int) -> bool:  # the boundary after the name's first `at` characters
        following = name[at] if at < len(name) else after
        return not following or not _is_word(following)

    named = name.startswith(_MEMORY_TAG) and ends_a_word(len(_MEMORY_TAG))
    mark = name.find(_DATA_SUFFIX, 1)
    while not named and mark != -1:
        named = ends_a_word(mark + len(_DATA_SUFFIX))
        mark = name.find(_DATA_SUFFIX, mark + 1)
    if not named:
        return None
    close = text.find(">", j)
    opening = text.find("<", j)
    if close == -1 or (opening != -1 and opening < close):
        return None
    return close + 1


def _without_fence_tags(text: str) -> str:
    parts: list[str] = []
    pos = 0
    while True:
        opening = text.find("<", pos)
        if opening == -1:
            parts.append(text[pos:])
            return "".join(parts)
        end = _fence_tag_end(text, opening)
        if end is None:
            parts.append(text[pos : opening + 1])
            pos = opening + 1
        else:
            parts.append(text[pos:opening])
            pos = end


def _without_surrogates(text: str) -> str:
    return "".join(_REPLACEMENT if "\ud800" <= char <= "\udfff" else char for char in text)


def clean_text(text: str, limit: int) -> str:
    """One line of printable text: surrogates, control, bidi and zero-width characters removed,
    fence tags removed, white space collapsed, clipped to `limit` characters.

    Tags are removed after the invisible characters, and repeatedly, so a tag split by a
    zero-width character, or one that appears only once another is cut out, cannot survive."""
    text = _without_surrogates(unicodedata.normalize("NFKC", text))
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    cleaned = "".join(kept)
    while True:
        stripped = _without_fence_tags(cleaned)
        if stripped == cleaned:
            break
        cleaned = stripped
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def quote(text: str, limit: int) -> str:
    """Untrusted text as one JSON string literal: its quotes and escapes cannot end the quote."""
    return json.dumps(clean_text(text, limit), ensure_ascii=False)


def fence(name: str, note: str, lines: list[str]) -> str:
    """A labelled fence around data, after Hermes's `build_memory_context_block`."""
    body = "\n".join(lines) if lines else "(none)"
    return f"<{name}-data>\n[Note: {note}]\n{body}\n</{name}-data>"


def fold(text: str) -> str:
    """Lower case, without accents or punctuation, white space collapsed: what the rules match."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))
    spaced = "".join(ch if ch.isalnum() or ch == "_" or ch.isspace() else " " for ch in plain)
    return " ".join(spaced.split())


__all__ = ["clean_text", "fence", "fold", "quote"]
