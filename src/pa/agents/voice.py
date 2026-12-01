"""John AI's voice (D4.18): a notice code wrote is said to the owner in the model's own words.

Code decides what is true and renders it as a plain notice (a command reply, a new-task notice, a
reminder). The owner asked that no message they read be a fixed sentence, so a tool-free model
call rewrites the notice from `voice.agent.md`, and code checks the draft by structure before it
is used: every handle, ID, command, code span, time, date, number and link of the notice must be
in the draft, and the draft may hold none of those kinds that the notice does not. Words are never
judged. A draft that fails is written again with the differences named; after the last try the
caller decides (the Telegram channel sends the notice as code wrote it, a counted last resort).

Exempt by design, and decided by the caller: the chat agent's own answers, approval and
confirmation requests (their codes are the security record) and the code result lines.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from anyio import fail_after
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.agents.agent_template import load_template
from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.llm import is_real_model
from pa.agents.roles import VOICE
from pa.agents.tokens import estimate_tokens
from pa.core.control_text import strip_special
from pa.core.results import ErrorCategory, PaError
from pa.memory.note_refs import entry_texts

_LOG = logging.getLogger(__name__)

VOICE_TEMPLATE_FILE = "voice.agent.md"
MAX_DRAFTS = 3  # model calls for one notice: the first draft and two rewrites
CALL_TIMEOUT_S = 30.0
UNAVAILABLE_RETRY_S = 1.5  # one more try after a refused or dropped call: most are momentary
MAX_OUTPUT_CHARS = 3900  # under Telegram's message limit
INTRO_MAX_CHARS = 200  # the one sentence that introduces a list

# What a faithful draft repeats exactly, by kind. Each pattern is tried in this order and what it
# matched is masked, so a time inside a date or a number inside an ID is counted once.
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("code", re.compile(r"`[^`\n]+`")),
    ("link", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+|\bwww\.\S+|[\w.+-]+@[\w-]+\.[\w.]+")),
    ("hash", re.compile(r"\bsha256:[0-9a-f]{64}\b")),
    ("id", re.compile(r"\b(?:obl|act|evt|job|run|win|note|conn|skill)_[0-9A-Za-z_]+")),
    # A command with what belongs to it: its #handles, and one word that closes a clause
    # ("/forget chat."), so a draft cannot drop the argument and keep the command.
    (
        "command",
        re.compile(
            r"(?<![\w/])/[A-Za-z][\w-]*"
            r"(?: #[0-9A-Za-z]{2,}| [a-z][a-z-]*(?=[,.;:)!?]|\s*$))*"
        ),
    ),
    ("handle", re.compile(r"#[0-9A-Za-z]{2,}")),
    ("date", re.compile(r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?")),
    ("time", re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?![\d:])")),
    ("number", re.compile(r"\d+(?:[.,]\d+)?")),
)
_TRAILING = ".,;:!?)]}'\""


def facts(text: str) -> dict[str, frozenset[str]]:
    """The exact pieces of `text` by kind: what a rewrite must keep and may not add to."""
    found: dict[str, frozenset[str]] = {}
    rest = text
    for kind, pattern in _KINDS:
        pieces: set[str] = set()

        def take(match: re.Match[str], pieces: set[str] = pieces, kind: str = kind) -> str:
            piece = match.group(0)
            if kind == "link":
                piece = piece.rstrip(_TRAILING)
            pieces.add(piece)
            return " "

        rest = pattern.sub(take, rest)
        found[kind] = frozenset(pieces)
    return found


def _unquoted(text: str) -> str:
    """The text with code quotes taken off, so `/tasks` and /tasks are the same piece."""
    return text.replace("`", "")


def differences(notice: str, draft: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """`(missing, added)`: pieces of the notice the draft lost, and pieces it made up. A code span
    counts by its content and a command by its text: the draft must hold each of the notice's
    (quoted or not, whatever word follows it), and may name only those."""
    plain_notice, plain_draft = _unquoted(notice), _unquoted(draft)
    want, have = facts(plain_notice), facts(plain_draft)
    missing = sorted(p for kind in want if kind != "command" for p in want[kind] - have[kind])
    added = sorted(p for kind in have if kind != "command" for p in have[kind] - want[kind])
    missing += sorted(c for c in want["command"] if not _stands_in(c, plain_draft))
    added += sorted(
        c
        for c in have["command"]
        if not any(n == c or n.startswith(c + " ") for n in want["command"])
    )
    missing += sorted(span for span in facts(notice)["code"] if _unquoted(span) not in plain_draft)
    added += sorted(span for span in facts(draft)["code"] if _unquoted(span) not in plain_notice)
    return tuple(missing), tuple(added)


def _stands_in(command: str, text: str) -> bool:
    """True when `command` appears in `text` as itself, not as the start of a longer name."""
    return re.search(re.escape(command) + r"(?![\w-])", text) is not None


def kept_pieces(notice: str) -> tuple[str, ...]:
    """Every exact piece of the notice, in the order it appears: what the request names."""
    pieces = {piece for kind in facts(notice).values() for piece in kind}
    return tuple(sorted(pieces, key=lambda piece: (notice.find(piece), piece)))


def clean(text: str) -> str:
    """Printable text with line breaks kept: control and format characters other than newline are
    dropped, so a model cannot hide anything in the message."""
    kept = [
        char
        for char in text.replace("\r", "")
        if char == "\n" or unicodedata.category(char)[0] != "C"
    ]
    return "\n".join(line.rstrip() for line in "".join(kept).strip().split("\n"))


def _letters(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalnum())


def copied(notice: str, draft: str) -> bool:
    """True when the draft is the notice again: the same letters and digits in the same order,
    whatever happened to spaces, symbols and line breaks. The owner asked for the model's own
    words, and a copy is code's sentence."""
    return _letters(notice) == _letters(draft)


# Code's own wording in the request. A draft that repeats any of it is echoing the request, not
# speaking: the check would otherwise pass a draft that pasted the list of pieces at its end.
_REQUEST_WORDS = ("keep exactly", "earlier draft", "last draft", "notice:", "kind:", "language:")
_SEPARATOR = re.compile(r"[\s,;:.\u00b7()\[\]-]*")


def _piece_runs(text: str) -> int:
    """How many runs of three or more exact pieces of at least two kinds stand side by side with
    only punctuation between them: a pasted list of everything to keep, not a list of commands."""
    plain = _unquoted(text)
    spans = sorted(
        (match.start(), match.end(), kind)
        for kind, pattern in _KINDS
        for match in pattern.finditer(plain)
    )
    runs = 0
    run_kinds: set[str] = set()
    length = 0
    counted = False
    last_end: int | None = None
    for start, end, kind in spans:
        if last_end is not None and start < last_end:
            continue  # inside a piece already counted (a time inside a date)
        joined = last_end is not None and _SEPARATOR.fullmatch(plain[last_end:start]) is not None
        if joined:
            length += 1
            run_kinds.add(kind)
        else:
            length, run_kinds, counted = 1, {kind}, False
        if length >= 3 and len(run_kinds) >= 2 and not counted:
            runs += 1
            counted = True
        last_end = end
    return runs


WORD_SHARE = 0.6  # of the notice's letters outside its exact pieces that a draft must have


def _word_letters(text: str) -> int:
    """Letters outside the exact pieces: how much the text says around its handles and dates."""
    rest = _unquoted(text)
    for _, pattern in _KINDS:
        rest = pattern.sub(" ", rest)
    return sum(1 for char in rest if char.isalpha())


def too_thin(notice: str, draft: str) -> bool:
    """True when the draft keeps the exact pieces but drops most of what the notice says around
    them (a list of handles without their titles). A count of letters, never a judgement of
    which words."""
    return _word_letters(draft) < WORD_SHARE * _word_letters(notice)


def echoes_request(notice: str, draft: str) -> bool:
    """True when the draft repeats the request's own wording, or lists the pieces to keep more
    often than the notice itself does. Code's own strings and positions, never the owner's."""
    folded = draft.casefold()
    if any(word in folded and word not in notice.casefold() for word in _REQUEST_WORDS):
        return True
    return _piece_runs(draft) > _piece_runs(notice)


def _spaced(text: str) -> str:
    return " ".join(text.split())


def reworded(texts: tuple[str, ...], draft: str) -> tuple[str, ...]:
    """The `texts` the draft does not hold word for word (spacing aside)."""
    held = _spaced(draft)
    return tuple(t for t in texts if _spaced(t) not in held)


def usable(notice: str, draft: str, verbatim: tuple[str, ...] = ()) -> str | None:
    """The cleaned draft when it keeps every exact piece of the notice, adds none and stays
    about its size, and holds each of `verbatim` (the memory view's note texts) unchanged; else
    None."""
    text = clean(draft)
    if reworded(verbatim, text):
        return None
    if not text or len(text) > min(MAX_OUTPUT_CHARS, max(2 * len(notice), len(notice) + 240)):
        return None
    if text.count("\n") > 2 * notice.count("\n") + 4:
        return None
    if copied(notice, text) or echoes_request(notice, text) or too_thin(notice, text):
        return None
    missing, added = differences(notice, text)
    return None if missing or added else text


LIST_LINES = 3  # a notice with this many lines or more is said as a list


def shape(notice: str) -> str:
    """`list` for a notice of several lines, else `short`: named in the request, so the model
    knows the form of its answer (a small model follows a named form better than a rule)."""
    lines = [line for line in notice.splitlines() if line.strip()]
    return "list" if len(lines) >= LIST_LINES else "short"


def request(notice: str, kind: str, language: str | None, *, form: str | None = None) -> str:
    notice = strip_special(notice)  # once: the kept pieces and the notice line read clean text
    lines = [f"Kind: {kind}", f"Shape: {form or shape(notice)}"]
    if language:
        lines.append(f"Language: {language}")
    pieces = kept_pieces(notice)
    if pieces:
        # Named up front: a small model keeps a short list better than a rule.
        lines.append("Keep exactly: " + "  ".join(pieces))
    lines.extend(["Notice:", notice])
    return "\n".join(lines)


def _rewrite_note(missing: tuple[str, ...], added: tuple[str, ...]) -> str:
    """What the last draft got wrong, as data the next draft can act on. Exact pieces only."""
    parts = [
        "An earlier draft of this message was not used; the owner never saw it, "
        "so never mention it."
    ]
    if missing:
        parts.append("It left out: " + " ".join(missing[:20]) + ". Copy each exactly.")
    if added:
        parts.append("It added: " + " ".join(added[:20]) + ". Remove them.")
    if not missing and not added:
        parts.append("It was empty or far longer than the notice. Stay about as long.")
    return " ".join(parts)


_VERBATIM_NOTE = (
    "An earlier draft of this message was not used; the owner never saw it, so never mention "
    "it. It changed the words of an entry. Copy the text of every entry word for word."
)
_COPIED_NOTE = (
    "An earlier draft of this message repeated the notice word for word and was not used; the "
    "owner never saw it, so never mention it. Say it as yourself, in a sentence of your own, and "
    "keep only the exact pieces unchanged."
)


@dataclass(frozen=True, slots=True)
class VoiceResult:
    text: str | None  # the checked draft, or None when there is none to use
    unavailable: bool = False  # the model could not be reached: nothing was written
    reason: str = ""  # a fixed word for logs and tests, never text from a notice
    calls: int = 0


class VoiceWriter:
    """Rewrites one notice. Tool-free, thinking off, at most `MAX_DRAFTS` calls; holds no lock and
    opens no database, so the caller owns the model lock and the threads."""

    def __init__(
        self, model: Model, *, sleep: Callable[[float], Awaitable[None]] | None = None
    ) -> None:
        if not is_real_model(model):
            # A test model scripts its answers; the voice would take them for itself.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the voice requires a real guarded model"
            )
        self.model = model
        self._template = load_template(VOICE_TEMPLATE_FILE)
        self._sleep = sleep

    async def write(self, notice: str, kind: str, language: str | None = None) -> VoiceResult:
        prompt = request(notice, kind, language)
        # The memory view's note texts are the owner's own record: a draft keeps each one as it
        # is, read from the code-written listing by its structure.
        verbatim = entry_texts(notice) if kind == "memory" else ()
        # Counted before the call: Ollama truncates silently above the context.
        if estimate_tokens(self._template.body + prompt) > TRIAGE_BUDGET.input_limit - 256:
            return VoiceResult(None, reason="too_large")
        # The note about a rejected draft goes into the instructions, never into the notice the
        # model says: in the message it was said to the owner, who never saw that draft.
        note: str | None = None
        calls = 0
        retried_unavailable = False
        while calls < MAX_DRAFTS:
            calls += 1
            instructions = (
                self._template.body
                if note is None
                else (f"{self._template.body}\n\n## Before you write\n\n{note}")
            )
            agent: Agent[None, str] = Agent(
                self.model, output_type=str, instructions=instructions, retries=0
            )
            try:
                with fail_after(CALL_TIMEOUT_S):
                    result = await agent.run(
                        prompt,
                        model_settings=VOICE.settings(timeout_s=CALL_TIMEOUT_S),
                        usage_limits=VOICE.usage_limits(),
                        usage=RunUsage(),
                    )
            except (ModelAPIError, PaError, TimeoutError) as exc:
                _LOG.info("voice: the model did not answer (%s)", type(exc).__name__)
                if retried_unavailable or self._sleep is None:
                    return VoiceResult(None, unavailable=True, reason="unavailable", calls=calls)
                retried_unavailable = True
                calls -= 1  # a call that never answered is not a draft
                await self._sleep(UNAVAILABLE_RETRY_S)
                continue
            except (UnexpectedModelBehavior, ValidationError) as exc:
                _LOG.info("voice: unusable model output (%s)", type(exc).__name__)
                note = _rewrite_note((), ())
                continue
            text = usable(notice, result.output, verbatim)
            if text is not None:
                return VoiceResult(text, reason="written", calls=calls)
            if copied(notice, clean(result.output)):
                note = _COPIED_NOTE
                continue
            missing, added = differences(notice, clean(result.output))
            if not missing and not added and reworded(verbatim, clean(result.output)):
                note = _VERBATIM_NOTE
                continue
            note = _rewrite_note(missing, added)
        if shape(notice) == "list":
            # Every full rewrite of a list failed the check: the model writes one sentence that
            # introduces it and the notice's lines follow as code wrote them. The owner still hears
            # John first, and no handle or date can be lost on the way.
            intro = await self._introduce(notice, kind, language)
            calls += 1
            if intro is not None:
                return VoiceResult(f"{intro}\n{notice}", reason="introduced", calls=calls)
        return VoiceResult(None, reason="unfaithful", calls=calls)

    async def _introduce(self, notice: str, kind: str, language: str | None) -> str | None:
        """One sentence that introduces `notice`, holding none of its exact pieces and nothing
        of those kinds of its own; None when the model gives none."""
        agent: Agent[None, str] = Agent(
            self.model, output_type=str, instructions=self._template.body, retries=0
        )
        try:
            with fail_after(CALL_TIMEOUT_S):
                result = await agent.run(
                    request(notice, kind, language, form="intro"),
                    model_settings=VOICE.settings(timeout_s=CALL_TIMEOUT_S),
                    usage_limits=VOICE.usage_limits(),
                    usage=RunUsage(),
                )
        except (ModelAPIError, PaError, TimeoutError, UnexpectedModelBehavior, ValidationError):
            return None
        text = clean(result.output)
        if not text or "\n" in text or len(text) > INTRO_MAX_CHARS:
            return None
        if any(facts(text).values()) or echoes_request(notice, text):
            return None
        return text


__all__ = [
    "MAX_DRAFTS",
    "VOICE_TEMPLATE_FILE",
    "VoiceResult",
    "VoiceWriter",
    "clean",
    "copied",
    "differences",
    "echoes_request",
    "facts",
    "kept_pieces",
    "request",
    "shape",
    "too_thin",
    "usable",
]
