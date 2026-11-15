"""Token estimates for requests to the local model, and their calibration (AD-30 section 4).

The text rules (the byte bound, the measured safe list, the weights) live in the pure
`pa.core.tokens`, which this module re-exports. Here are the parts that need more: counting a whole
chat request (messages, tool calls, tool and output schemas, template overhead), the comparison
with the provider's own prompt count after each call, and the per-class factors that comparison
raises.

Each request pays a fixed overhead for the chat template (role tags, the generation prompt) and
for the tool preamble when tools are sent. Tool and output schemas count as prompt tokens, the
conservative choice until the laptop probe (`pa probe tokens`) shows whether Ollama's grammar for
a native schema stays out of the prompt.

**Calibration.** An estimate that was too low raises the factor of the safe-list class that
carries it, up to 2.0 and never past that class's byte count. A raise holds in memory at once for
this process; it is written to the data folder only after three consistent observations (or when
the owner adopts a probe report), so one hostile message cannot lower every later request's
capacity for good. `john doctor` shows the factors and can reset them.

Triage and the specialist pre-check keep their older byte rule on purpose, see
`tests/unit/test_token_meter_policy.py`.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
import tempfile
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pa.core.results import ErrorCategory, PaError
from pa.core.token_words import COMMON_WORDS
from pa.core.tokens import (
    LONG_RUN,
    MAX_WORD_LETTERS,
    RUN_WEIGHTS,
    SCALABLE,
    WORD_BASE,
    WORD_SLOPE,
    Script,
    TextCost,
    class_cost,
    measure_text,
    script_units,
)

if TYPE_CHECKING:  # the models stay unimported at start-up: `john --help` must not load them
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.tools import ToolDefinition

logger = logging.getLogger("pa.tokens")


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
MAX_FACTOR = 2.0
MAX_FRAMING_FACTOR = 1.5
# Only classes that make up at least this share of a request's estimated text carry its shortfall.
_MIN_SHARE = 0.2
_SCALE_MARGIN = 1.0 + 1e-7
# A raise is written to disk only when this many observations in a row asked for it.
PERSIST_AFTER = 3
CALIBRATION_FILE = "token_calibration.json"
# The hosted provider counts in its own tokens, so its factors live apart (AD-34 section 4.5).
HOSTED_CALIBRATION_FILE = "token_calibration_hosted.json"
_CALIBRATION_VERSION = 1
MAX_FILE_BYTES = 4096


def _read_factors(path: Path) -> tuple[dict[Script, float], str | None]:
    """The factors a calibration file holds, and why it was ignored if it was.

    Hostile or damaged input never raises: the file is small, regular, parsed with every error
    caught, and each value converted inside its own try."""
    try:
        status = path.lstat()
    except FileNotFoundError:
        return {}, None
    except OSError:
        return {}, "unreadable"
    if not stat.S_ISREG(status.st_mode):
        return {}, "not_a_regular_file"
    if status.st_size > MAX_FILE_BYTES:
        return {}, "too_large"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
        try:
            raw = os.read(descriptor, MAX_FILE_BYTES + 1)
        finally:
            os.close(descriptor)
    except OSError:
        return {}, "unreadable"
    if len(raw) > MAX_FILE_BYTES:
        return {}, "too_large"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError, OverflowError, MemoryError):
        return {}, "not_json"
    stored = data.get("factors") if isinstance(data, dict) else None
    if not isinstance(stored, dict):
        return {}, "no_factors"
    found: dict[Script, float] = {}
    bad = False
    for script in Script:
        if script is Script.BYTES or script.value not in stored:
            continue
        try:
            value = float(stored[script.value])
        except (TypeError, ValueError, OverflowError):
            bad = True
            continue
        limit = MAX_FRAMING_FACTOR if script is Script.FRAMING else MAX_FACTOR
        if not math.isfinite(value) or value > limit:
            bad = True
            continue
        found[script] = max(1.0, value)
    return found, ("some_values_invalid" if bad else None)


@dataclass(frozen=True, slots=True)
class TokenEstimate:
    """One request's estimate and what it is made of, so a provider count can be attributed.

    `units` are the unscaled costs per class (BYTES and FRAMING are at face value), `caps` the
    byte count a scalable class can never exceed, and `factors` what the total was made with."""

    total: int
    units: Mapping[Script, float]
    caps: Mapping[Script, float]
    factors: Mapping[Script, float]


@dataclass(frozen=True, slots=True)
class Observation:
    """What comparing a provider count with an estimate did. Counts and ratios only."""

    estimated: int
    actual: int
    ratio: float
    raised: bool
    capped: bool = False
    persisted: bool = False


def _limit(script: Script) -> float:
    return MAX_FRAMING_FACTOR if script is Script.FRAMING else MAX_FACTOR


def _total(estimate: TokenEstimate) -> int:
    weighted = sum(
        class_cost(estimate.units, estimate.caps, estimate.factors, script) for script in Script
    )
    return math.ceil(round(weighted, 6))


class Calibration:
    """Per-class factors, never below 1.0 and never above 2.0, optionally persisted.

    The in-memory factors protect this process at once. The file is written only when three
    observations in a row asked for a raise of the same class (or `adopt` is called by the owner),
    and what is written is the smallest of the three, so one odd message cannot move it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._factors: dict[Script, float] = {script: 1.0 for script in Script}
        self._stored: dict[Script, float] = {script: 1.0 for script in Script}
        self._pending: dict[Script, deque[float]] = {
            script: deque(maxlen=PERSIST_AFTER) for script in Script
        }
        self._path: Path | None = None
        self.underestimates = 0
        self.max_ratio = 0.0
        self.suspected_cuts = 0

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

    def stored_snapshot(self) -> dict[str, float]:
        """What the file holds (or would): the part of the factors that outlives this process."""
        with self._lock:
            return {script.value: factor for script, factor in self._stored.items()}

    def reset(self) -> None:
        """Back to the defaults and no file, in memory only. Tests and `john doctor`."""
        with self._lock:
            self._factors = {script: 1.0 for script in Script}
            self._stored = {script: 1.0 for script in Script}
            for pending in self._pending.values():
                pending.clear()
            self._path = None
            self.underestimates = 0
            self.max_ratio = 0.0
            self.suspected_cuts = 0

    def bind(self, path: Path) -> None:
        """Persist to `path` and adopt what it holds. A missing, damaged, oversized or non-regular
        file is the defaults (with a counts-only warning); a stored value below the default is
        raised to it, so the file can only tighten."""
        loaded, problem = _read_factors(path)
        if problem is not None:
            logger.warning(
                "token calibration file ignored: reason=%s usable=%d", problem, len(loaded)
            )
        with self._lock:
            self._path = path
            for script, value in loaded.items():
                self._factors[script] = max(self._factors[script], value)
                self._stored[script] = max(self._stored[script], value)

    def observe(
        self, estimate: TokenEstimate, actual: int, *, lower_bound: bool = False
    ) -> Observation:
        """Compare the provider's prompt count with the estimate made for the same request.

        Above the estimate, raise (in memory, at once) the factors of the classes that carry it so
        the same text would now be estimated at least at `actual`, within the caps. At or below
        it, change nothing: Ollama reports only newly evaluated tokens, so a cache hit
        legitimately reports fewer.

        Whether a raise outlives this process is judged separately, against what the file holds:
        the request must also have been short of its estimate at the *stored* factors, and the
        same class must have been short in `PERSIST_AFTER` observations in a row. Then the
        smallest of those proposals is written. `lower_bound` says `actual` is the least the
        request can have cost (a cut prompt). Logs the two counts and their ratio, never text."""
        total = max(estimate.total, 1)
        ratio = actual / total
        capped = False
        raised = False
        persisted = False
        with self._lock:
            if actual > estimate.total:
                self.underestimates += 1
                self.max_ratio = max(self.max_ratio, ratio)
                for script, value in self._wanted(estimate, actual).items():
                    if value > _limit(script):
                        capped = True
                    value = min(value, _limit(script))
                    if value > self._factors[script]:
                        self._factors[script] = value
                        raised = True
            persisted = self._track_for_file(estimate, actual)
        if actual > estimate.total:
            logger.info(
                "token estimate was low: estimated=%d actual=%d ratio=%.3f capped=%s"
                " persisted=%s lower_bound=%s",
                estimate.total,
                actual,
                ratio,
                capped,
                persisted,
                lower_bound,
            )
        else:
            logger.debug(
                "token estimate held: estimated=%d actual=%d ratio=%.3f", total, actual, ratio
            )
        return Observation(
            estimate.total, actual, ratio, raised=raised, capped=capped, persisted=persisted
        )

    def adopt(self, factors: Mapping[str, object]) -> dict[str, float]:
        """Take factors the owner chose (from a `pa probe tokens` report) and keep them.

        Values are clamped to [1, cap]; unknown names are ignored. Returns what was adopted."""
        taken: dict[str, float] = {}
        with self._lock:
            for script in (*SCALABLE, Script.FRAMING):
                try:
                    value = float(factors[script.value])  # pyright: ignore[reportArgumentType] - any JSON value; the except below covers a bad one
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(value):
                    continue
                limit = MAX_FRAMING_FACTOR if script is Script.FRAMING else MAX_FACTOR
                value = max(1.0, min(value, limit))
                self._factors[script] = max(self._factors[script], value)
                self._stored[script] = max(self._stored[script], value)
                taken[script.value] = value
            if self._path is not None and taken:
                _write(self._path, self._document())
        return taken

    def forget_stored(self) -> bool:
        """Delete the file and drop to the defaults (`john doctor --reset-calibration`)."""
        path = self._path
        removed = False
        if path is not None:
            try:
                status = path.lstat()
                if stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode):
                    path.unlink()
                    removed = True
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("token calibration file could not be removed")
        with self._lock:
            self._factors = {script: 1.0 for script in Script}
            self._stored = {script: 1.0 for script in Script}
            for pending in self._pending.values():
                pending.clear()
        return removed

    # -- internals, called with the lock held ------------------------------------------------

    def _track_for_file(self, estimate: TokenEstimate, actual: int) -> bool:
        """Count this observation towards a persisted raise; write the file when it is due."""
        base = replace(estimate, factors=dict(self._stored))
        if actual <= _total(base):
            self._rest_held(estimate)
            return False
        due = False
        wanted = self._wanted(base, actual)
        for script, value in wanted.items():
            pending = self._pending[script]
            pending.append(min(value, _limit(script)))
            if len(pending) == PERSIST_AFTER:
                consistent = min(pending)
                if consistent > self._stored[script]:
                    self._stored[script] = consistent
                    due = True
        for script in (*SCALABLE, Script.FRAMING):  # a class this request did not blame
            if script not in wanted and estimate.units.get(script, 0.0) > 0:
                self._pending[script].clear()
        if due and self._path is not None:
            _write(self._path, self._document())  # inside the lock: two writers never interleave
        return due

    def _document(self) -> dict[str, Any]:
        return {
            "version": _CALIBRATION_VERSION,
            "factors": {s.value: f for s, f in self._stored.items()},
        }

    def _rest_held(self, estimate: TokenEstimate) -> None:
        """An estimate that held ends the run of consistent shortfalls for the classes it had."""
        for script in (*SCALABLE, Script.FRAMING):
            if estimate.units.get(script, 0.0) > 0:
                self._pending[script].clear()

    def _wanted(self, estimate: TokenEstimate, actual: int) -> dict[Script, float]:
        """The factors that would make the estimate reach `actual`: the classes carrying at least
        a fifth of the estimated text share the shortfall in proportion, within their byte caps;
        what they cannot take goes to the template framing, which has its own lower cap, and the
        caller marks the observation capped when even that is not enough."""
        used = estimate.factors
        current = {s: class_cost(estimate.units, estimate.caps, used, s) for s in Script}
        shortfall = actual - sum(current.values())
        if shortfall <= 0:
            return {}
        text = {s: current[s] for s in SCALABLE if current[s] > 0}
        mass = sum(text.values())
        chosen = [s for s, c in text.items() if c / mass >= _MIN_SHARE] if mass else []
        wanted: dict[Script, float] = {}
        left = shortfall * _SCALE_MARGIN
        room = {
            s: min(estimate.units[s] * MAX_FACTOR, estimate.caps.get(s, 0.0)) - current[s]
            for s in chosen
        }
        share_total = sum(current[s] for s in chosen)
        for script in chosen:
            give = min(left * current[script] / share_total, max(room[script], 0.0))
            if give > 0:
                wanted[script] = (current[script] + give) / estimate.units[script]
        left -= sum(wanted[s] * estimate.units[s] - current[s] for s in wanted)
        if left > 1e-6:
            fixed = estimate.units.get(Script.FRAMING, 0.0) * used[Script.FRAMING]
            if fixed > 0:
                wanted[Script.FRAMING] = (fixed + left) / estimate.units[Script.FRAMING]
        return wanted


def _write(path: Path, document: dict[str, Any]) -> None:
    """Replace the file atomically and durably: write a temporary file next to it, flush and
    fsync, then rename; the temporary file never outlives the call. A failure is logged, not
    raised: the in-memory factors still protect this process."""
    name: str | None = None
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            logger.warning("token calibration file is not a regular file; not written")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False, suffix=".tmp"
        ) as handle:
            name = handle.name
            handle.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        Path(name).replace(path)
        name = None
    except OSError:
        logger.warning("token calibration could not be saved")
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def calibration_file(data_dir: Path) -> Path:
    return data_dir / CALIBRATION_FILE


def hosted_calibration_file(data_dir: Path) -> Path:
    return data_dir / HOSTED_CALIBRATION_FILE


# The process-wide instance every estimate uses unless a test passes its own.
calibration = Calibration()
_DEFAULT = calibration  # the functions below take a `calibration` argument that shadows the name
# The starting weights, never observed: for callers whose output must not depend on what this
# machine has learned (the prompt compiler's packing).
BASELINE = Calibration()
# The hosted provider's own factors. Replies from the Claude API are observed here and never in
# `calibration`, so a count measured on one tokenizer cannot loosen or tighten the other's guard.
hosted_calibration = Calibration()


class _Tally:
    """Unscaled cost per class while a request is walked."""

    def __init__(self) -> None:
        self.units: dict[Script, float] = {}
        self.caps: dict[Script, float] = {}

    def text(self, value: str) -> None:
        measured = measure_text(value)
        for script, units in measured.units.items():
            self.units[script] = self.units.get(script, 0.0) + units
            self.caps[script] = self.caps.get(script, 0.0) + measured.caps[script]
        if measured.byte_cost:
            self.bytes(measured.byte_cost)

    def bytes(self, count: float) -> None:
        self.units[Script.BYTES] = self.units.get(Script.BYTES, 0.0) + count

    def framing(self, tokens: float) -> None:
        self.units[Script.FRAMING] = self.units.get(Script.FRAMING, 0.0) + tokens

    def weighted(self, factors: Mapping[Script, float]) -> float:
        return sum(class_cost(self.units, self.caps, factors, script) for script in self.units)

    def estimate(self, factors: Mapping[Script, float]) -> TokenEstimate:
        # Rounding first stops 100.00000000000001 from becoming 101.
        total = math.ceil(round(self.weighted(factors), 6))
        return TokenEstimate(total, dict(self.units), dict(self.caps), dict(factors))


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
    return tally.weighted((calibration or _DEFAULT).factors())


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
            tally.bytes(2)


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
            tally.bytes(len(_compact({key: value}).encode("utf-8", "surrogatepass")))
    return tally.estimate((calibration or _DEFAULT).factors())


def _messages_blocks(content: Any, tally: _Tally) -> None:
    """Count the content of one Messages-API message or system value: a string or typed blocks.

    A `tool_use` input is counted as its JSON text, keys included, because the local chat mapping
    sends the same call as a JSON `arguments` string and the two estimates must stay comparable."""
    if isinstance(content, str):
        tally.text(content)
        return
    if not isinstance(content, list):
        _strings(content, tally)
        return
    for block in content:
        if not isinstance(block, Mapping):
            _strings(block, tally)
            continue
        kind = block.get("type")
        if kind == "tool_use":
            tally.framing(TOOL_CALL_OVERHEAD)
        for key, value in block.items():
            if kind == "tool_result" and key == "content" and isinstance(value, list):
                _messages_blocks(value, tally)  # nested blocks are counted as blocks
            elif isinstance(value, Mapping | list | tuple):
                # Compact JSON text, so object keys cost what they weigh: a nested object with
                # long keys and tiny values is not free (the tool input, a citation, any field).
                tally.text(_compact(value))
            else:
                # Every string counts, whatever its field: a signature or a field this code has
                # never seen is text the provider reads.
                _strings(value, tally)


def estimate_messages_wire(
    body: Mapping[str, Any], *, calibration: Calibration | None = None
) -> TokenEstimate:
    """The input tokens of an Anthropic Messages request body, decoded (not the escaped JSON).

    The same rule as `estimate_wire`, for the other body shape: `system` (a string or blocks) is
    one framed message, every message block is counted by its kind, `tools` and the output
    `format` as JSON text. Controls (`max_tokens`, `stream`, `thinking`, `tool_choice`) are not
    prompt. The default calibration is the hosted provider's, never the local one."""
    tally = _Tally()
    tally.framing(REQUEST_OVERHEAD)
    system = body.get("system")
    if system:
        tally.framing(MESSAGE_OVERHEAD)
        _messages_blocks(system, tally)
    messages = body.get("messages")
    for message in messages if isinstance(messages, list) else []:
        tally.framing(MESSAGE_OVERHEAD)
        if isinstance(message, Mapping):
            _messages_blocks(message.get("content"), tally)
    tools = body.get("tools")
    if tools:
        tally.framing(TOOLS_OVERHEAD)
        tally.text(_compact(tools))
    output_config = body.get("output_config")
    if isinstance(output_config, Mapping) and output_config.get("format"):
        tally.text(_compact(output_config["format"]))
    return tally.estimate((calibration or hosted_calibration).factors())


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


__all__ = [
    "BASELINE",
    "CALIBRATION_FILE",
    "COMMON_WORDS",
    "HOSTED_CALIBRATION_FILE",
    "LONG_RUN",
    "MAX_FACTOR",
    "MAX_FILE_BYTES",
    "MAX_FRAMING_FACTOR",
    "MAX_WORD_LETTERS",
    "MESSAGE_OVERHEAD",
    "PERSIST_AFTER",
    "REQUEST_OVERHEAD",
    "RUN_WEIGHTS",
    "SCALABLE",
    "TOOLS_OVERHEAD",
    "TOOL_CALL_OVERHEAD",
    "WORD_BASE",
    "WORD_SLOPE",
    "Calibration",
    "Observation",
    "Script",
    "TextCost",
    "TokenEstimate",
    "calibration",
    "calibration_file",
    "class_cost",
    "estimate_chat_request",
    "estimate_messages_wire",
    "estimate_request",
    "estimate_text",
    "estimate_tokens",
    "estimate_wire",
    "hosted_calibration",
    "hosted_calibration_file",
    "measure_text",
    "script_units",
    "weighted_tokens",
]
