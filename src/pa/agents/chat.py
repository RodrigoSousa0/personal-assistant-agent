"""The John AI chat agent: one Pydantic AI agent per owner turn (AD-30, D4.17b).

Every free-text turn of the owner, from Telegram or the `john` session, reaches
`ChatAgent.run` through the one compose path (`pa.ops.ask_compose`). The agent is an LLM with
tools, not a router: the model reads the context pack and decides, by itself, whether to answer,
to read something or to change something. No regex, keyword list or phrase list looks at what the
owner or the model wrote; code checks structure only (argument types and ranges, the provenance of
IDs, the per-turn and per-day limits, the token budget).

- **Guidance** is the shipped template `templates/john.agent.md` (`pa.agents.agent_template`), not
  Python strings. Its content hash is its prompt version, pinned against the `CHAT` role card.
- **Output** is free text. The turn ends when the model replies with text. The reply that is sent
  is the model's text followed by the code-rendered result lines of this turn (`Added: ...`,
  `Not done: ...`), which come from the turn state and survive a failed or budget-exhausted turn.
  The model is told never to claim an action: the lines are the record.
- **Settings** come from the `CHAT` role card: thinking off, `parallel_tool_calls` off,
  `UsageLimits(request_limit, tool_calls_limit)` inside the episode budget (8 calls, 120 s).
  `UsageLimitExceeded` is `budget_exhausted`. The model is wrapped in `ChargedChatModel`, which
  counts every request with the token meter before it is sent.
- **Robustness for a 4B model** (Hermes Agent and OpenClaw, MIT, docs/upstream-reuse.md):
  a tool call that arrives as text gets one re-ask and is never executed; if the re-ask fails, a
  validated Qwen `<tool_call>` parser serves a *read* tool only; three identical tool errors block
  the tool; truncated or invalid arguments are never executed; tool errors are tool results.
- **Failure.** A turn that fails after a model call is a result (`unreliable`, `budget_exhausted`,
  `model_unavailable`) with the lines of whatever was done; it is never run a second time. An
  exception before any model call propagates, and the caller may retry it.

Confirmations. A tainted calendar write, or a delete of an event with guests, comes back as
`ConfirmationRequest`s for the transport to show as buttons (Telegram) or a y/N prompt (CLI). A
task or note change of a tainted turn comes back as a `HeldEdit` the transport holds under a
one-use code and shows the same way (D4.20). The model never sees the token or the code.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from anyio import fail_after
from pydantic_ai import Agent, ModelRetry, RunContext, Tool, capture_run_messages
from pydantic_ai.agent import AgentRetries
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse, RetryPromptPart
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from pa.action_workflows import hooks as action_hooks
from pa.agents.agent_template import AgentTemplate, john_template
from pa.agents.chat_context import (
    CORE_SCHEMA_TOKENS,
    MIN_TOOL_RESULT_ROOM,
    fenced,
    local_text,
    strip_special,
)
from pa.agents.chat_flights import SKILL_OF, SKILL_READ_TOOLS, SKILL_TOOL_NAMES, skill_tools
from pa.agents.chat_mcp import mcp_tools
from pa.agents.chat_state import TurnLimits, TurnState, same_words
from pa.agents.chat_tools import (
    READ_TOOLS,
    TOOL_NAMES,
    ChatEnv,
    ToolDeps,
    core_tools,
    site_tools,
    touch_notes,
)
from pa.agents.chat_web import WEB_READ_TOOLS, WEB_SKILL_OF, WEB_TOOL_NAMES, web_tools
from pa.agents.context_budget import CHAT_BUDGET
from pa.agents.hosted_wait import FALLBACK_KEY, HostedWait
from pa.agents.llm import is_guarded_model
from pa.agents.role_tools import ChargedChatModel, ChatBudget, TurnStopped
from pa.agents.roles import CHAT
from pa.agents.tokens import estimate_tokens
from pa.channel.confirmations import ConfirmationRequest
from pa.channel.edit_confirm import HeldEdit
from pa.channel.fallback_text import FALLBACK, fallback
from pa.channel.owner_text import (
    Marker,
    RecordLine,
    Styled,
    StyledBuilder,
    compose_blocks,
    label,
    markdown_to_styled,
    reason,
)
from pa.channel.result_lines import object_line, start_line
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import EventId
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.memory.conversation import CITED_TRUNCATED
from pa.ops.logging import log_activity

logger = logging.getLogger(__name__)

MAX_REPLY_CHARS = 4096  # Telegram's message limit, and the conversation log's turn cap
MAX_MESSAGE_CHARS = 2000  # an owner message longer than this is clipped before it is rendered
TEXT_CALL_OPEN = "<tool_call>"
TEXT_CALL_CLOSE = "</tool_call>"
# Markers a model uses when it writes a tool call as text. A fixed vocabulary of the model's own
# markup (structure, not the owner's language); finding one means "this is a tool call, not an
# answer".
TEXT_CALL_MARKERS = (TEXT_CALL_OPEN, "<function=", "<tool_response>")


class ChatOutcome(StrEnum):
    ANSWERED = "answered"
    BUDGET_EXHAUSTED = "budget_exhausted"
    UNRELIABLE = "unreliable"
    MODEL_UNAVAILABLE = "model_unavailable"
    STOPPED = "stopped"  # the owner sent /stop (AD-38 H3)


# --- a tool call that arrives as text (Hermes Agent tool_call_parsers, MIT) ----------


@dataclass(frozen=True, slots=True)
class TextCall:
    name: str
    arguments: dict[str, Any]


def has_tool_markup(text: str) -> bool:
    return any(marker in text for marker in TEXT_CALL_MARKERS)


def parse_text_calls(text: str) -> list[TextCall]:
    """The `<tool_call>{"name": ..., "arguments": {...}}</tool_call>` blocks of a text that holds
    them, closed or cut off at the end (after Hermes' `HermesToolCallParser`, which Qwen shares).
    Only a block whose JSON is complete and whose name is one of the closed list is returned; the
    arguments are validated against the tool's own schema before anything runs."""
    calls: list[TextCall] = []
    position = 0
    while True:
        start = text.find(TEXT_CALL_OPEN, position)
        if start < 0:
            break
        body_start = start + len(TEXT_CALL_OPEN)
        stop = text.find(TEXT_CALL_CLOSE, body_start)
        raw = text[body_start:] if stop < 0 else text[body_start:stop]
        position = len(text) if stop < 0 else stop + len(TEXT_CALL_CLOSE)
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue  # cut off or malformed: never repaired into something that runs
        if not isinstance(data, dict):
            continue
        name, arguments = data.get("name"), data.get("arguments", {})
        known = name in TOOL_NAMES or name in SKILL_TOOL_NAMES or name in WEB_TOOL_NAMES
        if isinstance(name, str) and known and isinstance(arguments, dict):
            calls.append(TextCall(name, arguments))
    return calls


def strip_tool_markup(text: str) -> str:
    """The model's text without tool-call blocks and thinking blocks, and without the model's
    control tokens. A block that is cut off removes the rest of the text."""
    out = text
    for opener, closer in (
        (TEXT_CALL_OPEN, TEXT_CALL_CLOSE),
        ("<function=", "</function>"),
        ("<tool_response>", "</tool_response>"),
        ("<think>", "</think>"),
    ):
        while (start := out.find(opener)) >= 0:
            stop = out.find(closer, start)
            tail = "" if stop < 0 else out[stop + len(closer) :]
            out = out[:start] + " " + tail
    return strip_special(out).strip()


# --- the result --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChatResult:
    """What one owner turn produced.

    `text` is what the conversation keeps and replays: the model's text and the result lines.
    `send_text` is what is sent instead when it differs (the minimal-reply pointer).
    `private_text` is a message of its own for the owner alone (a one-use code), sent with
    `template`; it is never in the log, the plan or the model's context, and minimal mode does
    not hide it. `confirmations` are for the transport to show; the model never saw them."""

    text: str
    cited: tuple[str, ...]
    plan: dict[str, object]
    outcome: ChatOutcome
    model_calls: int
    episode: EpisodeBudget
    confirmations: tuple[ConfirmationRequest, ...] = ()
    # Task and note changes of a tainted turn, for the transport to hold and show (D4.20).
    edits: tuple[HeldEdit, ...] = ()
    send_text: str | None = None
    private_text: str | None = None
    template: str | None = None
    state: TurnState | None = field(default=None, repr=False)
    # The compact span list of `text` (`owner_text.encode_format`) for the notice that carries it;
    # None when nothing is styled. Not used with `send_text`, which is a different text.
    format: str | None = None


MAX_LANGUAGE_CHARS = 8


@dataclass(frozen=True, slots=True)
class FailureReason:
    """Which code path ended a turn as `unreliable` or `model_unavailable` (D4.17k). Nothing in
    it is text: `code` is one of a fixed set, `detail` an exception class name or an error
    category, so the stored plan and the activity line can say why without a word of content. The
    laptop once had a first turn end `unreliable` after one call and no tool, and nothing said
    which path it was."""

    code: str
    detail: str | None = None

    def plan(self) -> dict[str, object]:
        return {"reason": self.code, "reason_detail": self.detail}

    def log(self) -> None:
        log_activity("chat", self.code)


def classify_unexpected(
    exc: UnexpectedModelBehavior, state: TurnState, messages: list[ModelMessage]
) -> FailureReason:
    """The path of an `UnexpectedModelBehavior`, from structure: an answer check that sent the
    answer back, a model reply with nothing in it, or the output retries used up."""
    if state.last_reject is not None:
        return FailureReason(state.last_reject, type(exc).__name__)
    responses = [m for m in messages if isinstance(m, ModelResponse)]
    if responses and not responses[-1].parts:
        return FailureReason("empty_output", type(exc).__name__)
    if any(isinstance(p, RetryPromptPart) for m in messages for p in m.parts):
        return FailureReason("output_validation", type(exc).__name__)
    return FailureReason("unexpected_model", type(exc).__name__)


MAX_REPEAT_REASKS = 1  # an exact repeat of the previous reply gets one re-ask


def diagnostics(
    state: TurnState, messages: list[ModelMessage], language: str | None
) -> dict[str, object]:
    """What the stored plan says about how a turn went, for the owner and for the developer who
    reads a "Not done" line (E7). Content-free by construction: tool names, error categories,
    counts, flags and the transport's language code. No argument, result or text is read here.

    `repairs` counts the tool calls the framework sent back because their arguments did not
    validate; `text_call_reasks` and `text_call_fallbacks` count a call written as text."""
    tag = (language or "").lower().split("-")[0]
    return {
        "tool_trace": [[tool, category] for tool, category in state.tool_trace],
        "forgot": state.forgot,
        "memory_written": state.memory_touched,
        "language": tag if tag.isalpha() and 2 <= len(tag) <= MAX_LANGUAGE_CHARS else None,
        "tainted": state.tainted,
        "tainted_direct": state.tainted_direct,
        "confirmation_offered": bool(state.confirmations or state.edits),
        "text_call_reasks": state.text_call_reasks,
        "text_call_fallbacks": state.text_call_fallbacks,
        "repeat_reask": state.repeat_reasks,
        "repairs": sum(
            1
            for message in messages
            for part in message.parts
            if isinstance(part, RetryPromptPart) and part.tool_name is not None
        ),
    }


def render_lines(effects: list[str]) -> str:
    return "\n".join(effects)


def _clip_styled(styled: Styled, room: int) -> Styled:
    """`styled` within `room` characters, cut with an ellipsis; a span the cut crosses is dropped
    (half a bold word is worse than none)."""
    if len(styled.text) <= room:
        return styled
    kept = styled.text[: max(0, room - 1)].rstrip()
    spans = tuple(span for span in styled.spans if span.end <= len(kept))
    return Styled(kept + "\u2026", spans)


def compose_styled(model_text: str, effects: list[str], empty: str) -> Styled:
    """The model's text styled from its Markdown, then the result lines inside the record block,
    within the 4,096-character limit. The lines are the record, so they are kept whole and the
    model's text is shortened to make room."""
    lines = render_lines(effects)
    text = model_text.strip()
    if not lines:
        return _clip_styled(markdown_to_styled(text), MAX_REPLY_CHARS) if text else Styled(empty)
    room = MAX_REPLY_CHARS - len(lines) - 2
    if room <= 0:
        return Styled(lines[:MAX_REPLY_CHARS])
    return compose_blocks(_clip_styled(markdown_to_styled(text), room), effects)


def compose_text(
    model_text: str, effects: list[str], empty: str, *, ascii_markers: bool = False
) -> str:
    """The same reply as plain text: the conversation log, the terminal and the model's context
    keep this. `ascii_markers` is for a terminal that cannot draw the marker emoji."""
    return compose_styled(model_text, effects, empty).plain(ascii_markers=ascii_markers)


# --- what the background pass kept (D4.19c) ------------------------------------------------------

MAX_SAVED_LINES = 3  # `Saved` lines under one reply; the rest are a count
FACTS_REPORTED_SEQ = "facts_reported_seq"  # the plan keys of the reply that last reported
FACTS_REPORTED_AT = "facts_reported_at"
_FACTS_TURN = "facts\\_%"  # LIKE pattern (escape backslash): the turn IDs the pass writes under
_NO_LIMIT = 1 << 62


@dataclass(frozen=True, slots=True)
class FactsReport:
    """What the owner-facts pass did since the last reply that reported: the code lines, the
    note references the shown lines rest on (so forgetting a note erases the stored reply that
    quotes it), and the new position for the plan."""

    lines: tuple[RecordLine, ...]
    notes: tuple[str, ...]
    seq: int
    at: str


def read_facts_report(
    env: ChatEnv, ctx: TrustedContext, before_seq: int | None, language: str | None
) -> FactsReport:
    """Saved and updated notes of the pass (`facts_` turn IDs of this owner only, with text still
    present and the note still live) and the marks of reads that kept less than they were given,
    both newer than the position the owner's latest earlier reply stored. Without such a reply
    nothing is reported: only the position is set, so an old store is not dumped on one reply.

    The position is a history sequence for saves and a time for marks (a mark carries no history
    row). It lives in the reply's plan, so a delivery repeated before the reply is stored reads
    the same position and the one stored reply is the one report. Reads only."""
    now = to_text(ensure_utc(env.clock.now()))
    with env.store.db.reader() as conn:
        previous = conn.execute(
            "SELECT json_extract(plan_json, ?) AS seq, json_extract(plan_json, ?) AS at"
            " FROM conversation_turns WHERE owner_id = ? AND role = 'assistant'"
            " AND reply_to_seq < ? AND json_extract(plan_json, ?) IS NOT NULL"
            " ORDER BY seq DESC LIMIT 1",
            (
                f"$.{FACTS_REPORTED_SEQ}",
                f"$.{FACTS_REPORTED_AT}",
                ctx.owner_id,
                before_seq if before_seq is not None else _NO_LIMIT,
                f"$.{FACTS_REPORTED_SEQ}",
            ),
        ).fetchone()
        rows = conn.execute(
            "SELECT h.seq, h.note_id, h.after_text FROM owner_note_history h"
            " WHERE h.owner_id = ? AND h.turn_id LIKE ? ESCAPE '\\' AND h.seq > ?"
            " ORDER BY h.seq",
            (ctx.owner_id, _FACTS_TURN, previous["seq"] if previous else _NO_LIMIT),
        ).fetchall()
        marks = (
            []
            if previous is None or not previous["at"]
            else conn.execute(
                "SELECT json_extract(plan_json, '$.owner_facts.state') AS state,"
                " json_extract(plan_json, '$.owner_facts.skipped') AS skipped,"
                " json_extract(plan_json, '$.owner_facts.reason') AS reason"
                " FROM conversation_turns WHERE owner_id = ? AND role = 'assistant'"
                " AND json_extract(plan_json, '$.owner_facts.at') > ?"
                " AND json_extract(plan_json, '$.owner_facts.at') <= ?",
                (ctx.owner_id, previous["at"], now),
            ).fetchall()
        )
        # The text is the live row's, not the pass's history row: the owner may have edited the
        # note since, and the line cites the note.
        live = {
            r["note_id"]: r["text"]
            for r in conn.execute(
                "SELECT note_id, text FROM owner_notes WHERE owner_id = ?", (ctx.owner_id,)
            )
        }
        top = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM owner_note_history WHERE owner_id = ?"
            " AND turn_id LIKE ? ESCAPE '\\'",
            (ctx.owner_id, _FACTS_TURN),
        ).fetchone()[0]
    if previous is None:
        return FactsReport((), (), int(top), now)
    seq = max([int(previous["seq"])] + [int(r["seq"]) for r in rows])
    # One line per note, in the order the notes were first written. A note whose history text is
    # NULL (erased source, forgotten note) or that is no longer live says nothing; the words
    # shown are the live note's.
    latest: dict[str, str | None] = {}
    for row in rows:
        latest[row["note_id"]] = row["after_text"]
    shown = [(nid, live[nid]) for nid, text in latest.items() if text is not None and nid in live]
    lines = [object_line("saved", text, language) for _, text in shown[:MAX_SAVED_LINES]]
    if len(shown) > MAX_SAVED_LINES:
        more = label("more_saved", language).format(n=len(shown) - MAX_SAVED_LINES)
        lines.append(StyledBuilder().add(more).record())
    counts: dict[str, int] = {}
    for mark in marks:
        if mark["state"] == "failed" or (mark["state"] == "done" and (mark["skipped"] or 0) > 0):
            key = f"facts_{mark['reason'] or 'invalid'}"
            counts[key] = counts.get(key, 0) + max(1, int(mark["skipped"] or 0))
    for key, count in counts.items():
        lines.append(
            start_line(
                Marker.FAILED, f"{label('not_kept', language)}: {count} ({reason(key, language)})"
            ).record()
        )
    return FactsReport(
        tuple(lines), tuple(f"note:{nid}" for nid, _ in shown[:MAX_SAVED_LINES]), seq, now
    )


# --- the agent ----------------------------------------------------------------------------------


# The tools a read-only (`lan`) turn may run: the local reads and the view-only `skill` tool. Web
# and program tools send data out or write a call record, and every other tool writes, so a tool
# added later is closed here until someone puts it in this set (deny by default, AD-38 R3).
LAN_READ_TOOLS: frozenset[str] = frozenset({"calendar_read", "search", "skill"})


# AGENTS.md (local model): at most two output repairs per turn, shared by the tool-call-as-text
# re-ask, its read fallback and the repeat re-ask; a third failure ends the turn typed.
MAX_OUTPUT_REPAIRS = 2


def build_agent(
    model: Model,
    template: AgentTemplate,
    *,
    edits: bool = True,
    extra_tools: Sequence[Tool[ToolDeps]] = (),
) -> Agent[ToolDeps, str]:
    """One agent: free text out, the template as instructions, the closed list of core tools.
    Effect and edit tools are not retried on invalid arguments (`retries=0`); read tools once."""
    # The core tools, and the tools of the shipped skills: those are hidden from the request
    # until the model has read their skill in the turn (`pa.agents.chat_flights.skill_gate`).
    tools = [
        *core_tools(edits=edits),
        *skill_tools(edits=edits),
        *web_tools(),
        *action_hooks.workflow_tools(edits=edits),
        *site_tools(),
        *extra_tools,
    ]
    by_name = {tool.name: tool for tool in tools}
    agent: Agent[ToolDeps, str] = Agent(
        model,
        output_type=str,
        deps_type=ToolDeps,
        instructions=template.body,
        tools=tools,
        retries=AgentRetries(tools=1, output=MAX_OUTPUT_REPAIRS),
        end_strategy="early",
    )

    @agent.output_validator
    async def answer(ctx: RunContext[ToolDeps], output: str) -> str:  # pyright: ignore[reportUnusedFunction]
        return await check_answer(ctx, output, by_name)

    return agent


async def check_answer(
    ctx: RunContext[ToolDeps], output: str, tools: dict[str, Tool[ToolDeps]]
) -> str:
    """A final text that is really a tool call as text. First: one re-ask, nothing runs. Then, for
    a *read* tool only and only when its JSON is complete and valid for the tool, the call is run
    and its result is handed back for the answer. An effect or edit call as text is never run."""
    state = ctx.deps.state
    if not has_tool_markup(output):
        return repeat_check(ctx, strip_tool_markup(output))
    if state.text_call_reasks < 1:
        state.text_call_reasks += 1
        state.last_reject = "tool_call_as_text"
        raise ModelRetry(
            "That was a tool call written as text, so it was not run. Call the tool through the"
            " tool interface, or answer the owner in plain text."
        )
    for call in parse_text_calls(output)[:1]:
        tool = tools.get(call.name)
        if tool is None or call.name not in READ_TOOLS | SKILL_READ_TOOLS | WEB_READ_TOOLS:
            break
        skill = SKILL_OF.get(call.name) or WEB_SKILL_OF.get(call.name)
        if skill is not None and skill not in state.loaded_skills:
            break  # its skill was not read in this turn: the tool is not offered
        try:
            validated = tool.function_schema.validator.validate_python(call.arguments)
        except Exception:  # invalid arguments are never run
            break
        result = await tool.function_schema.call(validated, ctx)
        state.text_call_reasks += 1
        state.text_call_fallbacks += 1
        state.last_reject = "tool_call_as_text"
        block = fenced(state.fence, f"result of {call.name}", [str(result)])
        raise ModelRetry(f"{block}\nNow answer the owner in plain text.")
    state.last_reject = "tool_call_as_text"
    return strip_tool_markup(output)


REPEAT_NOTE = (
    "Your reply repeats your previous one word for word; answer this message."  # code-written
)


def repeat_check(ctx: RunContext[ToolDeps], answer: str) -> str:
    """An answer that equals John's previous reply (whitespace and case aside) is sent back once
    with a code-written note. Structure only: the two texts are compared, never read. The re-ask
    is one more model call of the episode, so it is made only while the run has a request left;
    a second repeat, or no room, sends the answer as it is (D4.17k)."""
    state = ctx.deps.state
    previous = state.previous_reply
    if previous is None or state.repeat_reasks >= MAX_REPEAT_REASKS:
        return answer
    if same_words(markdown_to_styled(answer).plain()) != previous:
        return answer
    if state.request_cap is not None and ctx.usage.requests >= state.request_cap:
        return answer
    state.repeat_reasks += 1
    raise ModelRetry(REPEAT_NOTE)


class ChatAgent:
    """Runs owner turns. Built once per process over the guarded model and the tool environment."""

    def __init__(
        self,
        model: Model,
        clock: Clock,
        env: ChatEnv,
        *,
        template: AgentTemplate | None = None,
        input_limit: int = CHAT_BUDGET.input_limit,
    ) -> None:
        if not is_guarded_model(model):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "chatting requires the guarded model")
        self._model = model
        self._clock = clock
        self._env = env
        self._template = template or john_template()
        self._input_limit = input_limit

    @property
    def env(self) -> ChatEnv:
        return self._env

    @property
    def template(self) -> AgentTemplate:
        return self._template

    async def _touch_rendered_notes(self, ctx: TrustedContext, state: TurnState) -> None:
        """Mark the notes the final pack shows as used, so eviction drops the least recently
        used line and not the oldest written one (D4.19a). Its own short write, after the pack
        and before the model call, never inside a transaction or a model call. Only where edits
        are on: promotion and evaluation runs write nothing. A held edit still reads the notes it
        rendered, so a turn that only proposes one touches them too. A failure is logged by class
        name and the turn goes on; the cost is one stale timestamp."""
        ids = [ref.removeprefix("note:") for ref in state.supplied if ref.startswith("note:")]
        await touch_notes(self._env, ctx, state, ids)

    async def _report_facts(
        self, ctx: TrustedContext, state: TurnState, before_seq: int | None, language: str | None
    ) -> dict[str, object]:
        """Add what the background pass kept, or could not, as record lines of this reply (D4.19c)
        and return the position to store in its plan. Where edits are off (promotion and
        evaluation runs) nothing is read or reported. A store fault is logged by class name; the
        turn goes on without the lines and without moving the position, so they come next time."""
        env = self._env
        if not env.edits_enabled:
            return {}
        try:
            report = await env.blocking(lambda: read_facts_report(env, ctx, before_seq, language))
        except Exception as exc:
            logger.warning("facts report failed: %s", type(exc).__name__)
            return {}
        for ref in report.notes:
            state.supply(ref)
        for line in report.lines:
            state.add_effect(line)
        return {FACTS_REPORTED_SEQ: report.seq, FACTS_REPORTED_AT: report.at}

    async def run(
        self,
        ctx: TrustedContext,
        message: str,
        *,
        sent_at: datetime,
        message_id: str,
        turn_id: str,
        session_id: str | None,
        before_seq: int | None,
        message_event: EventId | None,
        episode: EpisodeBudget,
        language: str | None = None,
        minimal: bool = False,
        budget: ChatBudget | None = None,
        on_activity: Callable[[str, str | None], None] | None = None,
        limits: TurnLimits | None = None,
    ) -> ChatResult:
        """Answer one owner message. Raises only for a failure before any model call (the pack
        could not be built); after a model call every failure is a result, so a turn that already
        spent the model or changed something is never asked a second time."""
        env = self._env
        state = TurnState(
            turn_id=turn_id,
            message_id=message_id,
            sent_at=sent_at,
            language=language,
            on_activity=on_activity,
        )
        if limits is not None:
            state.limits = limits
            if not limits.writes:
                state.allowed_tools = LAN_READ_TOOLS
        chat_budget = budget if budget is not None else ChatBudget(episode)
        action_hooks.attach_chooser(state, self._model, chat_budget)
        tail = (
            f"Message from the owner (sent {local_text(sent_at)} {OWNER_TIMEZONE}):\n"
            f"{strip_special(message)[:MAX_MESSAGE_CHARS]}"
        )
        # The pack gives way to a long message, never the other way round: what the template, the
        # core schemas and the message take is not the pack's to spend.
        fixed = estimate_tokens(self._template.body) + CORE_SCHEMA_TOKENS + estimate_tokens(tail)
        pack_room = max(0, self._input_limit - fixed - MIN_TOOL_RESULT_ROOM)
        pack = await env.blocking(
            lambda: env.context.build(
                ctx,
                state,
                message,
                session_id=session_id,
                before_seq=before_seq,
                exclude_events=() if message_event is None else (message_event,),
                message_event=message_event,
                language=language,
                budget=pack_room,
            )
        )
        state.result_room = self._input_limit - fixed - pack.tokens
        state.see(pack.text)
        state.pack_tainted = state.tainted
        await self._touch_rendered_notes(ctx, state)
        prompt = f"{pack.text}\n\n{tail}"
        # The tools of the programs the owner added: hidden from the request until `skill view`.
        mcp = env.mcp
        extra = (
            []
            if mcp is None
            else await env.blocking(lambda: mcp_tools(mcp, ctx, edits=env.edits_enabled))
        )
        agent = build_agent(
            ChargedChatModel(self._model, self._clock, chat_budget, input_limit=self._input_limit),
            self._template,
            edits=env.edits_enabled,
            extra_tools=extra,
        )
        deps = ToolDeps(env, ctx, state, message, message_event)
        outcome = ChatOutcome.ANSWERED
        reason: FailureReason | None = None
        wait_key: str | None = None
        model_text = ""
        captured: list[ModelMessage] = []
        tick = self._clock.monotonic()
        try:
            remaining = max(1.0, chat_budget.episode.remaining_ms / 1000)
            usage = UsageLimits(
                request_limit=max(
                    1,
                    min(
                        CHAT.request_limit,
                        chat_budget.episode.max_calls - chat_budget.episode.calls_used,
                    ),
                ),
                tool_calls_limit=CHAT.tool_calls_limit,
            )
            state.request_cap = usage.request_limit
            with capture_run_messages() as captured, fail_after(remaining):
                result = await agent.run(
                    prompt,
                    deps=deps,
                    model_settings=CHAT.settings(timeout_s=min(60.0, remaining)),
                    usage_limits=usage,
                )
            model_text = result.output
        except TurnStopped:
            outcome = ChatOutcome.STOPPED
        except UsageLimitExceeded:
            outcome = ChatOutcome.BUDGET_EXHAUSTED
        except PaError as exc:
            if exc.category is ErrorCategory.BUDGET_EXHAUSTED:
                outcome = ChatOutcome.BUDGET_EXHAUSTED
            else:
                outcome = ChatOutcome.UNRELIABLE
                reason = FailureReason("pa_error", exc.category.value)
        except TimeoutError:
            outcome = ChatOutcome.MODEL_UNAVAILABLE
            reason = FailureReason("timeout")
        except HostedWait as exc:
            # The hosted model is not taking calls and nothing was generated: one sentence for
            # the reason, never "that took too long" (D1.7e). The reason is a fixed code.
            outcome = ChatOutcome.MODEL_UNAVAILABLE
            reason = FailureReason("model_waiting", exc.reason.value)
            wait_key = FALLBACK_KEY[exc.reason]
        except ModelAPIError as exc:
            outcome = ChatOutcome.MODEL_UNAVAILABLE
            reason = FailureReason("model_error", type(exc).__name__)
        except UnexpectedModelBehavior as exc:
            outcome = ChatOutcome.UNRELIABLE  # "I could not finish that" says it; no second line
            reason = classify_unexpected(exc, state, captured)
        except Exception as exc:  # a bug or a store fault
            if chat_budget.sent == 0:
                raise  # nothing was asked of the model: the caller may retry
            logger.warning("chat turn failed after a model call: %s", type(exc).__name__)
            outcome = ChatOutcome.UNRELIABLE
            reason = FailureReason("turn_failed", type(exc).__name__)
        spent = max(0, round((self._clock.monotonic() - tick) * 1000))
        calls = chat_budget.episode.calls_used
        facts_position = await self._report_facts(ctx, state, before_seq, language)
        styled = self._styled(
            outcome, state.with_task_handles(model_text), state, language, wait_key
        )
        text = styled.plain()
        final = chat_budget.episode
        plan: dict[str, object] = {
            "outcome": outcome.value,
            "model_calls": calls,
            "active_ms": spent,
            "tools": state.tool_calls,
            "pack_tokens": pack.tokens,
            "dropped": list(pack.dropped),
            "aliases": state.alias_plan(),
            # How many lines at the end of the reply are the code's record, so a replay can clip
            # the model's text and keep the record whole (A8).
            "record_lines": len(render_lines(state.effects).split("\n")) if state.effects else 0,
        }
        plan.update(diagnostics(state, captured, language))
        action_hooks.after_turn(env, ctx, state, outcome, limits)
        plan.update(facts_position)
        if not state.cited_complete():
            plan[CITED_TRUNCATED] = True
        if reason is not None:
            plan.update(reason.plan())
            reason.log()
        send_text: str | None = None
        private_text = "\n".join(state.private) or None
        if minimal and (state.personal or state.effects or state.cited()):
            # Minimal-reply mode: a turn that supplied personal data (the owner's file, notes,
            # agenda, tasks, chat, a tool result, an effect line) sends a short pointer instead
            # of the free text. The stored text is whole, for the session to show. A one-use
            # code is not hidden: it goes to the owner as its own message.
            # Sent as plain text (no `format`), so the catalogue's backticks would show as
            # characters in Telegram: the Markdown reader drops them.
            send_text = markdown_to_styled(fallback("minimal", language)).text
        return ChatResult(
            text=text,
            cited=state.cited(),
            plan=plan,
            outcome=outcome,
            model_calls=calls,
            episode=final,
            confirmations=tuple(state.confirmations),
            edits=tuple(state.edits),
            send_text=send_text,
            private_text=private_text,
            template=state.private_template if private_text else None,
            state=state,
            format=styled.format(),
        )

    @staticmethod
    def _styled(
        outcome: ChatOutcome,
        model_text: str,
        state: TurnState,
        language: str | None,
        wait_key: str | None = None,
    ) -> Styled:
        if outcome is ChatOutcome.ANSWERED:
            return compose_styled(model_text, state.effects, fallback("empty", language))
        key = (
            wait_key
            or {
                ChatOutcome.BUDGET_EXHAUSTED: "budget",
                ChatOutcome.MODEL_UNAVAILABLE: "unavailable",
                ChatOutcome.UNRELIABLE: "unreliable",
                ChatOutcome.STOPPED: "stopped",
            }[outcome]
        )
        return compose_styled(fallback(key, language), state.effects, fallback(key, language))


__all__ = [
    "FALLBACK",
    "ChatAgent",
    "ChatOutcome",
    "ChatResult",
    "ConfirmationRequest",
    "TextCall",
    "build_agent",
    "check_answer",
    "compose_styled",
    "compose_text",
    "diagnostics",
    "fallback",
    "has_tool_markup",
    "parse_text_calls",
    "strip_tool_markup",
]
