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

Confirmations. A tainted write, or a delete of an event with guests, comes back as
`ConfirmationRequest`s for the transport to show as buttons (Telegram) or a y/N prompt (CLI). The
model never sees the token.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from anyio import fail_after
from pydantic_ai import Agent, ModelRetry, RunContext, Tool, capture_run_messages
from pydantic_ai.agent import AgentRetries
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, RetryPromptPart
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from pa.agents.agent_template import AgentTemplate, john_template
from pa.agents.chat_context import fenced, local_text, strip_special
from pa.agents.chat_flights import SKILL_OF, SKILL_READ_TOOLS, SKILL_TOOL_NAMES, skill_tools
from pa.agents.chat_mcp import mcp_tools
from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import READ_TOOLS, TOOL_NAMES, ChatEnv, ToolDeps, core_tools
from pa.agents.chat_web import WEB_READ_TOOLS, WEB_SKILL_OF, WEB_TOOL_NAMES, web_tools
from pa.agents.context_budget import CHAT_BUDGET
from pa.agents.llm import is_guarded_model
from pa.agents.role_tools import ChargedChatModel, ChatBudget
from pa.agents.roles import CHAT
from pa.channel.confirmations import ConfirmationRequest
from pa.channel.fallback_text import FALLBACK, fallback
from pa.channel.owner_text import Styled, compose_blocks, markdown_to_styled
from pa.channel.skill_confirm import SkillRequest
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.ids import EventId
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import ErrorCategory, PaError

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
    skill_requests: tuple[SkillRequest, ...] = ()
    send_text: str | None = None
    private_text: str | None = None
    template: str | None = None
    state: TurnState | None = field(default=None, repr=False)
    # The compact span list of `text` (`owner_text.encode_format`) for the notice that carries it;
    # None when nothing is styled. Not used with `send_text`, which is a different text.
    format: str | None = None


MAX_LANGUAGE_CHARS = 8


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
        "language": tag if tag.isalpha() and 2 <= len(tag) <= MAX_LANGUAGE_CHARS else None,
        "tainted": state.tainted,
        "confirmation_offered": bool(state.confirmations or state.skill_requests),
        "text_call_reasks": state.text_call_reasks,
        "text_call_fallbacks": state.text_call_fallbacks,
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


# --- the agent ----------------------------------------------------------------------------------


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
    tools = [*core_tools(edits=edits), *skill_tools(edits=edits), *web_tools(), *extra_tools]
    by_name = {tool.name: tool for tool in tools}
    agent: Agent[ToolDeps, str] = Agent(
        model,
        output_type=str,
        deps_type=ToolDeps,
        instructions=template.body,
        tools=tools,
        retries=AgentRetries(tools=1, output=3),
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
        return strip_tool_markup(output)
    if state.text_call_reasks < 1:
        state.text_call_reasks += 1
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
        block = fenced(state.fence, f"result of {call.name}", [str(result)])
        raise ModelRetry(f"{block}\nNow answer the owner in plain text.")
    return strip_tool_markup(output)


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
    ) -> ChatResult:
        """Answer one owner message. Raises only for a failure before any model call (the pack
        could not be built); after a model call every failure is a result, so a turn that already
        spent the model or changed something is never asked a second time."""
        env = self._env
        state = TurnState(
            turn_id=turn_id, message_id=message_id, sent_at=sent_at, language=language
        )
        chat_budget = budget if budget is not None else ChatBudget(episode)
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
            )
        )
        state.see(pack.text)
        prompt = (
            f"{pack.text}\n\n"
            f"Message from the owner (sent {local_text(sent_at)} {OWNER_TIMEZONE}):\n"
            f"{strip_special(message)[:MAX_MESSAGE_CHARS]}"
        )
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
        model_text = ""
        captured: list[ModelMessage] = []
        tick = self._clock.monotonic()
        try:
            remaining = max(1.0, chat_budget.episode.remaining_ms / 1000)
            limits = UsageLimits(
                request_limit=max(
                    1,
                    min(
                        CHAT.request_limit,
                        chat_budget.episode.max_calls - chat_budget.episode.calls_used,
                    ),
                ),
                tool_calls_limit=CHAT.tool_calls_limit,
            )
            with capture_run_messages() as captured, fail_after(remaining):
                result = await agent.run(
                    prompt,
                    deps=deps,
                    model_settings=CHAT.settings(timeout_s=min(60.0, remaining)),
                    usage_limits=limits,
                )
            model_text = result.output
        except UsageLimitExceeded:
            outcome = ChatOutcome.BUDGET_EXHAUSTED
        except PaError as exc:
            outcome = (
                ChatOutcome.BUDGET_EXHAUSTED
                if exc.category is ErrorCategory.BUDGET_EXHAUSTED
                else ChatOutcome.UNRELIABLE
            )
        except (ModelAPIError, TimeoutError):
            outcome = ChatOutcome.MODEL_UNAVAILABLE
        except UnexpectedModelBehavior:
            outcome = ChatOutcome.UNRELIABLE  # "I could not finish that" says it; no second line
        except Exception as exc:  # a bug or a store fault
            if chat_budget.sent == 0:
                raise  # nothing was asked of the model: the caller may retry
            logger.warning("chat turn failed after a model call: %s", type(exc).__name__)
            outcome = ChatOutcome.UNRELIABLE
        spent = max(0, round((self._clock.monotonic() - tick) * 1000))
        calls = chat_budget.episode.calls_used
        styled = self._styled(outcome, model_text, state, language)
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
        send_text: str | None = None
        private_text = "\n".join(state.private) or None
        if minimal and (state.personal or state.effects or state.cited()):
            # Minimal-reply mode: a turn that supplied personal data (the owner's file, notes,
            # agenda, tasks, chat, a tool result, an effect line) sends a short pointer instead
            # of the free text. The stored text is whole, for the session to show. A one-use
            # code is not hidden: it goes to the owner as its own message.
            send_text = fallback("minimal", language)
        return ChatResult(
            text=text,
            cited=state.cited(),
            plan=plan,
            outcome=outcome,
            model_calls=calls,
            episode=final,
            confirmations=tuple(state.confirmations),
            skill_requests=tuple(state.skill_requests),
            send_text=send_text,
            private_text=private_text,
            template=state.private_template if private_text else None,
            state=state,
            format=styled.format(),
        )

    @staticmethod
    def _styled(
        outcome: ChatOutcome, model_text: str, state: TurnState, language: str | None
    ) -> Styled:
        if outcome is ChatOutcome.ANSWERED:
            return compose_styled(model_text, state.effects, fallback("empty", language))
        key = {
            ChatOutcome.BUDGET_EXHAUSTED: "budget",
            ChatOutcome.MODEL_UNAVAILABLE: "unavailable",
            ChatOutcome.UNRELIABLE: "unreliable",
        }[outcome]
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
