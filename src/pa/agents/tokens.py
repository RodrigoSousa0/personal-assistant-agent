"""One conservative token estimator for every request to the local model (AD-30 section 4).

Ollama truncates a prompt above the context window without an error, so the application counts
before it calls. The old rule charged one token per UTF-8 byte, which wasted about 70% of the 8k
window on English (`docs/probes/results.md` measured about 2.6 characters per token) and charged
`\\uXXXX`-escaped text six bytes a character. This module counts the decoded text instead, by
script, with a deliberate margin:

- ASCII and Latin letters (and white space): 1 token per 2.4 characters;
- digits, punctuation and symbols: 1 per 1.5;
- CJK, kana and Hangul: 1 per character;
- other scripts (Cyrillic, Greek, Arabic, Hebrew, Devanagari, Thai ...): 1 per 1.6;
- combining marks and joiners: 1 each;
- emoji: 2 each.

Each request also pays a fixed overhead for the chat template (role tags, the generation prompt)
and for the tool preamble when tools are sent. Tool and output schemas count as prompt tokens,
the conservative choice until the laptop probe (`pa probe tokens`) shows whether Ollama's grammar
for a native schema stays out of the prompt.

The weights are a starting point. After each call the provider's own prompt count is compared
with the estimate (`Calibration.observe`); an estimate that was too low raises a per-script factor
that is persisted and never goes below 1.0, so the application learns on this machine and cannot
learn to be less careful. Triage and the specialist pre-check keep their older byte rule on
purpose, see `tests/unit/test_token_meter_policy.py`.

Pure and fast: the common case is ASCII, which is counted with C-level string operations.
"""

from __future__ import annotations

import json
import logging
import math
import re
import string
import tempfile
import threading
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pa.core.results import ErrorCategory, PaError

if TYPE_CHECKING:  # the models stay unimported at start-up: `john --help` must not load them
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.tools import ToolDefinition

logger = logging.getLogger("pa.tokens")


class Script(StrEnum):
    LATIN = "latin"  # ASCII and Latin letters, and white space
    SYMBOL = "symbol"  # digits, punctuation, symbols, control characters
    WIDE = "wide"  # CJK, kana, Hangul, full-width forms
    OTHER = "other"  # every other alphabet
    MARK = "mark"  # combining marks and joiners
    EMOJI = "emoji"  # emoji and anything unassigned
    FRAMING = "framing"  # chat template and tool preamble, not text


# Tokens per character, before calibration. FRAMING is counted in tokens directly.
TOKENS_PER_CHAR: Mapping[Script, float] = {
    Script.LATIN: 1 / 2.4,
    Script.SYMBOL: 1 / 1.5,
    Script.WIDE: 1.0,
    Script.OTHER: 1 / 1.6,
    Script.MARK: 1.0,
    Script.EMOJI: 2.0,
    Script.FRAMING: 1.0,
}

# `<|im_start|>role\n ... <|im_end|>\n` is about 5 tokens; the margin covers the tool-response
# wrapper of a `tool` message.
MESSAGE_OVERHEAD = 8
# The generation prompt, the empty thinking block and the template's own start.
REQUEST_OVERHEAD = 48
# Qwen's template adds a tool preamble (the instructions for the call format) when tools are sent.
TOOLS_OVERHEAD = 160
# `<tool_call>{"name": ..., "arguments": ...}</tool_call>` around each call the model made.
TOOL_CALL_OVERHEAD = 12
# A factor above this is a defect to look at, not a calibration, and must not wedge every request.
MAX_FACTOR = 8.0
# Only scripts that make up at least this share of a request's text carry its shortfall, so a
# Russian message does not raise the factor for the spaces and digits in it.
_MIN_SHARE = 0.2
_SCALE_MARGIN = 1.0 + 1e-7
CALIBRATION_FILE = "token_calibration.json"
_CALIBRATION_VERSION = 1

_ASCII_TEXT_DROP = str.maketrans("", "", string.ascii_letters + " \t\n\r\x0b\x0c")
_NON_ASCII = re.compile(r"[^\x00-\x7f]")

_WIDE_RANGES = (
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x2E80, 0x2FDF),  # CJK radicals
    (0x3000, 0x303F),  # CJK punctuation
    (0x3040, 0x30FF),  # Hiragana, Katakana
    (0x3100, 0x318F),  # Bopomofo, Hangul compatibility Jamo
    (0x31A0, 0x33FF),  # more Bopomofo, CJK strokes, enclosed and compatibility forms
    (0x3400, 0x4DBF),  # CJK extension A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0xA960, 0xA97F),  # Hangul Jamo extended A
    (0xAC00, 0xD7FF),  # Hangul syllables
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0xFE30, 0xFE4F),  # CJK compatibility forms
    (0xFF00, 0xFFEF),  # half- and full-width forms
    (0x20000, 0x3FFFF),  # CJK extensions B and beyond
)
_EMOJI_RANGES = (
    (0x2300, 0x23FF),  # misc technical (watch, hourglass, keyboard)
    (0x2600, 0x27BF),  # misc symbols, dingbats
    (0x2B00, 0x2BFF),  # arrows and stars
    (0x1F000, 0x1FAFF),  # emoticons, pictographs, flags, skin tones
    (0xE0020, 0xE007F),  # tag characters of flag sequences
)
_EMOJI_SINGLES = frozenset({0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D})


def _in(ranges: tuple[tuple[int, int], ...], code: int) -> bool:
    return any(low <= code <= high for low, high in ranges)


@lru_cache(maxsize=8192)
def _classify(char: str) -> Script:
    """The script class of one non-ASCII character."""
    code = ord(char)
    if code in _EMOJI_SINGLES or _in(_EMOJI_RANGES, code):
        return Script.EMOJI
    if _in(_WIDE_RANGES, code):
        return Script.WIDE
    category = unicodedata.category(char)
    if category[0] == "M" or category == "Cf":  # marks, zero-width joiners, direction marks
        return Script.MARK
    if category[0] == "L":
        # Latin-1 Supplement to Latin Extended-B. Latin Extended Additional (Vietnamese) is left
        # to OTHER on purpose: its letters carry stacked accents and split into more tokens.
        return Script.LATIN if code <= 0x024F else Script.OTHER
    if category[0] in "NPS":
        return Script.SYMBOL
    if category[0] == "Z":  # non-breaking and other spaces
        return Script.LATIN
    return Script.EMOJI  # control, private use, unassigned, lone surrogates: the dearest class


def script_counts(text: str) -> dict[Script, int]:
    """Characters of `text` per script, omitting scripts that do not occur."""
    counts: dict[Script, int] = {}
    if text.isascii():
        ascii_part = text
    else:
        ascii_part = _NON_ASCII.sub("", text)
        for char in _NON_ASCII.findall(text):
            script = _classify(char)
            counts[script] = counts.get(script, 0) + 1
    if ascii_part:
        symbols = len(ascii_part.translate(_ASCII_TEXT_DROP))
        letters = len(ascii_part) - symbols
        if letters:
            counts[Script.LATIN] = counts.get(Script.LATIN, 0) + letters
        if symbols:
            counts[Script.SYMBOL] = counts.get(Script.SYMBOL, 0) + symbols
    return counts


def _clamp(value: object) -> float | None:
    """A stored factor made safe: finite, at least the default, at most the cap; else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value > MAX_FACTOR:
        return None
    return max(1.0, float(value))


@dataclass(frozen=True, slots=True)
class TokenEstimate:
    """One request's estimate and what it is made of, so a provider count can be attributed.

    `units` are weighted tokens per script before any calibration factor; `factors` are the
    factors the total was computed with."""

    total: int
    units: Mapping[Script, float]
    factors: Mapping[Script, float]


@dataclass(frozen=True, slots=True)
class Observation:
    """What comparing a provider count with an estimate did. Counts and ratios only."""

    estimated: int
    actual: int
    ratio: float
    raised: bool
    capped: bool = False


class Calibration:
    """Per-script factors, never below 1.0, optionally persisted as a small JSON file."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._factors: dict[Script, float] = {script: 1.0 for script in Script}
        self._path: Path | None = None
        self.underestimates = 0
        self.max_ratio = 0.0

    @property
    def path(self) -> Path | None:
        return self._path

    def factor(self, script: Script) -> float:
        return self._factors[script]

    def factors(self) -> dict[Script, float]:
        with self._lock:
            return dict(self._factors)

    def snapshot(self) -> dict[str, float]:
        """The factors as plain data, for health output and the probe report."""
        return {script.value: factor for script, factor in self.factors().items()}

    def reset(self) -> None:
        """Back to the defaults and no file. Tests; production never lowers a factor."""
        with self._lock:
            self._factors = {script: 1.0 for script in Script}
            self._path = None
            self.underestimates = 0
            self.max_ratio = 0.0

    def bind(self, path: Path) -> None:
        """Persist to `path` and adopt what it holds. A missing or damaged file is the defaults;
        a stored value below the default is raised to it, so the file can only tighten."""
        loaded: dict[Script, float] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            stored = data.get("factors") if isinstance(data, dict) else None
            if isinstance(stored, dict):
                for script in Script:
                    value = _clamp(stored.get(script.value))
                    if value is not None:
                        loaded[script] = value
        except (OSError, ValueError):
            loaded = {}
        with self._lock:
            self._path = path
            for script, value in loaded.items():
                self._factors[script] = max(self._factors[script], value)

    def observe(self, estimate: TokenEstimate, actual: int) -> Observation:
        """Compare the provider's prompt count with the estimate made for the same request.

        Above the estimate, raise the factors of the scripts that dominate the request so the same
        text would now be estimated at least at `actual`. At or below it, change nothing: Ollama
        reports only newly evaluated tokens, so a cache hit legitimately reports fewer.
        Logs the two counts and their ratio, never the text."""
        total = max(estimate.total, 1)
        ratio = actual / total
        if actual <= estimate.total:
            logger.debug(
                "token estimate held: estimated=%d actual=%d ratio=%.3f", total, actual, ratio
            )
            return Observation(estimate.total, actual, ratio, raised=False)
        capped = False
        with self._lock:
            self.underestimates += 1
            self.max_ratio = max(self.max_ratio, ratio)
            used = estimate.factors
            content = {s: u for s, u in estimate.units.items() if s is not Script.FRAMING and u > 0}
            mass = sum(content.values())
            chosen = [s for s, u in content.items() if u / mass >= _MIN_SHARE] if mass else []
            if chosen:
                other = sum(u * used[s] for s, u in estimate.units.items() if s not in chosen)
                share = sum(content[s] * used[s] for s in chosen)
                scale = max((actual - other) / share, 1.0) * _SCALE_MARGIN
            else:  # no text to blame: the framing was dearer than assumed
                chosen = [Script.FRAMING]
                fixed = estimate.units.get(Script.FRAMING, 0.0) * used[Script.FRAMING]
                scale = (actual / fixed if fixed else MAX_FACTOR) * _SCALE_MARGIN
            for script in chosen:
                wanted = used[script] * scale
                if wanted > MAX_FACTOR:
                    capped = True
                self._factors[script] = max(self._factors[script], min(wanted, MAX_FACTOR))
            document = {"version": _CALIBRATION_VERSION, "factors": self._snapshot_unlocked()}
            path = self._path
        logger.info(
            "token estimate was low: estimated=%d actual=%d ratio=%.3f capped=%s",
            estimate.total,
            actual,
            ratio,
            capped,
        )
        if path is not None:
            _write(path, document)
        return Observation(estimate.total, actual, ratio, raised=True, capped=capped)

    def _snapshot_unlocked(self) -> dict[str, float]:
        return {script.value: factor for script, factor in self._factors.items()}


def _write(path: Path, document: dict[str, Any]) -> None:
    """Atomic replace, so a crash never leaves half a file. A failure is logged, not raised: the
    in-memory factors still protect this process."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False, suffix=".tmp"
        ) as handle:
            handle.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
            name = handle.name
        Path(name).replace(path)
    except OSError:
        logger.warning("token calibration could not be saved")


def calibration_file(data_dir: Path) -> Path:
    return data_dir / CALIBRATION_FILE


# The process-wide instance every estimate uses unless a test passes its own.
calibration = Calibration()
_DEFAULT = calibration  # the functions below take a `calibration` argument that shadows the name


class _Tally:
    """Weighted token units per script while a request is walked."""

    def __init__(self) -> None:
        self.units: dict[Script, float] = {}

    def text(self, value: str) -> None:
        for script, count in script_counts(value).items():
            self.units[script] = self.units.get(script, 0.0) + count * TOKENS_PER_CHAR[script]

    def framing(self, tokens: float) -> None:
        self.units[Script.FRAMING] = self.units.get(Script.FRAMING, 0.0) + tokens

    def estimate(self, factors: Mapping[Script, float]) -> TokenEstimate:
        weighted = sum(units * factors[script] for script, units in self.units.items())
        # Rounding first stops 100.00000000000001 from becoming 101.
        return TokenEstimate(math.ceil(round(weighted, 6)), dict(self.units), dict(factors))


def estimate_tokens(text: str, *, calibration: Calibration | None = None) -> int:
    """Tokens for `text` alone, without framing: for budgets of text that is not yet a request."""
    tally = _Tally()
    tally.text(text)
    return tally.estimate((calibration or _DEFAULT).factors()).total


estimate_text = estimate_tokens


def weighted_tokens(text: str, *, calibration: Calibration | None = None) -> float:
    """`estimate_tokens` before rounding up, so a trace can split a total over its parts without
    the parts' roundings adding up to more than the whole."""
    tally = _Tally()
    tally.text(text)
    factors = (calibration or _DEFAULT).factors()
    return sum(units * factors[script] for script, units in tally.units.items())


def _strings(value: Any, tally: _Tally) -> None:
    """Count every string in a message-shaped value, iteratively (no recursion limit to hit).

    Keys are not charged; a number or boolean costs a token or two, so a field the template
    renders as a value is never free."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            tally.text(item)
        elif isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, list | tuple):
            stack.extend(item)
        elif item is not None:
            tally.framing(2)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


# Top-level fields of a chat request that the estimate accounts for (the prompt fields) or that are
# small controls the SDK sends; anything else is charged by its size.
_WIRE_FIELDS = frozenset(
    {
        "model",
        "messages",
        "tools",
        "response_format",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "stream_options",
        "reasoning_effort",
        "temperature",
        "top_p",
        "seed",
        "stop",
        "frequency_penalty",
        "presence_penalty",
        "tool_choice",
        "parallel_tool_calls",
        "n",
    }
)


def estimate_wire(
    body: Mapping[str, Any], *, calibration: Calibration | None = None
) -> TokenEstimate:
    """The input tokens of an OpenAI-style chat request body, decoded (not the escaped JSON).

    Counts the content, name and tool calls of each message, the tool definitions and a native
    output schema, plus framing for the template. The controls (`max_tokens`, `stream`, ...) are
    not part of the prompt and are not counted."""
    tally = _Tally()
    tally.framing(REQUEST_OVERHEAD)
    messages = body.get("messages")
    for message in messages if isinstance(messages, list) else []:
        tally.framing(MESSAGE_OVERHEAD)
        if not isinstance(message, Mapping):
            continue
        for key, value in message.items():
            if key == "role":
                continue
            if key == "tool_calls" and isinstance(value, list):
                tally.framing(TOOL_CALL_OVERHEAD * len(value))
            _strings(value, tally)
    tools = body.get("tools")
    if tools:
        tally.framing(TOOLS_OVERHEAD)
        tally.text(_compact(tools))
    response_format = body.get("response_format")
    if response_format:
        tally.text(_compact(response_format))
    for key, value in body.items():
        if key not in _WIRE_FIELDS:
            # Not a field the SDK sends and not part of the prompt, but nothing else bounds what
            # the server might read from it: charge it a token per byte, as the old rule did.
            tally.framing(len(_compact({key: value}).encode("utf-8")))
    return tally.estimate((calibration or _DEFAULT).factors())


def estimate_chat_request(
    system: str,
    user: str,
    *,
    schema: Mapping[str, Any] | None = None,
    name: str = "Answer",
    calibration: Calibration | None = None,
) -> int:
    """Input tokens of the usual structured role: one system message, one user message and a
    native JSON output schema. The one helper behind the ask, intent and slot roles."""
    body: dict[str, Any] = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
    }
    if schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        }
    return estimate_wire(body, calibration=calibration).total


def _current_instructions(messages: Sequence[ModelMessage]) -> str | None:
    """The one instructions text a request carries: the latest request's, or the one before it
    when the latest only returns tools. Mirrors Pydantic AI's fallback for a direct model call."""
    from pydantic_ai.messages import ModelRequest

    requests = [m for m in reversed(messages) if isinstance(m, ModelRequest)][:2]
    if not requests:
        return None
    if requests[0].instructions is not None:
        return requests[0].instructions
    returns_only = all(
        part.part_kind in {"tool-return", "retry-prompt"} for part in requests[0].parts
    )
    if len(requests) == 2 and returns_only:
        return requests[1].instructions
    return None


def _wire_messages(
    messages: Sequence[ModelMessage], instructions: str | None
) -> list[dict[str, Any]]:
    """The OpenAI-style messages that Pydantic AI's chat mapping sends for `messages`."""
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        SystemPromptPart,
        TextPart,
        ThinkingPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    wire: list[dict[str, Any]] = []
    current = instructions if instructions is not None else _current_instructions(messages)
    if current:
        wire.append({"role": "system", "content": current})
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, SystemPromptPart):
                    wire.append({"role": "system", "content": part.content})
                elif isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        wire.append({"role": "user", "content": part.content})
                        continue
                    if any(not isinstance(item, str) for item in part.content):
                        raise PaError(
                            ErrorCategory.INVALID_INPUT,
                            "non-text content is not supported by the local text profile",
                        )
                    wire.append(
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": item} for item in part.content],
                        }
                    )
                elif isinstance(part, ToolReturnPart):
                    wire.append(
                        {
                            "role": "tool",
                            "tool_call_id": part.tool_call_id,
                            "content": part.model_response_str(),
                        }
                    )
                elif isinstance(part, RetryPromptPart):
                    if part.tool_name is None:
                        wire.append({"role": "user", "content": part.model_response()})
                    else:
                        wire.append(
                            {
                                "role": "tool",
                                "tool_call_id": part.tool_call_id,
                                "content": part.model_response(),
                            }
                        )
        elif isinstance(message, ModelResponse):  # pyright: ignore[reportUnnecessaryIsInstance] - the union has two members; a third would be a new part kind
            texts = [
                part.content for part in message.parts if isinstance(part, TextPart | ThinkingPart)
            ]
            calls = [
                {
                    "id": part.tool_call_id,
                    "type": "function",
                    "function": {"name": part.tool_name, "arguments": part.args_as_json_str()},
                }
                for part in message.parts
                if isinstance(part, ToolCallPart)
            ]
            entry: dict[str, Any] = {"role": "assistant", "content": "".join(texts) or None}
            if calls:
                entry["tool_calls"] = calls
            wire.append(entry)
    return wire


def _wire_tools(tools: Sequence[ToolDefinition]) -> list[dict[str, Any]]:
    """The `tools` array of the same request: name, description and JSON schema of each tool."""
    from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer

    out: list[dict[str, Any]] = []
    for tool in tools:
        # The chat mapping sends the schema after the OpenAI transformer, which adds
        # `additionalProperties: false`; counting the transformed schema keeps the two equal.
        schema = OpenAIJsonSchemaTransformer(tool.parameters_json_schema, strict=tool.strict).walk()
        function: dict[str, Any] = {"name": tool.name, "parameters": schema}
        if tool.description:
            function["description"] = tool.description
        if tool.strict is not None:
            function["strict"] = tool.strict
        out.append({"type": "function", "function": function})
    return out


def estimate_request(
    messages: Sequence[ModelMessage],
    tools: Sequence[ToolDefinition],
    *,
    instructions: str | None = None,
    calibration: Calibration | None = None,
) -> int:
    """Input tokens of a request made of Pydantic AI messages and tool definitions.

    Counts the instructions (the explicit argument, else the latest request's), system prompts,
    user text, the model's earlier text and tool calls (name, id and arguments), tool returns
    and retry prompts, and each tool's name, description and JSON schema. It is not computed from
    JSON bytes: it builds the messages the chat mapping sends and counts them with
    `estimate_wire`, so the render-time count and the admission guard's wire count are one rule
    and agree (a test replays real requests through the guard to prove it). A native output
    schema is not part of `messages` or `tools`; a caller that sends one adds the schema count of
    `estimate_chat_request` itself. Non-text user content is refused: the profile is text only.
    """
    body: dict[str, Any] = {"messages": _wire_messages(messages, instructions)}
    if tools:
        body["tools"] = _wire_tools(tools)
    return estimate_wire(body, calibration=calibration).total
