"""The live `ToolInvoker`: a workflow step calls the same tool body the chat agent's direct call
would, in the same turn (AD-35 sections 3.1, 11.2; D7.6c).

Because each step goes through `guarded` with the turn's own `ToolDeps`, everything the direct call
has applies unchanged: the per-turn and per-day limits, taint, the block after an `unknown`
receipt, the hold of a change after third-party text, "unavailable here" for a `lan` or terminal
turn. This module adds no check of its own; it only reads what the call left in `TurnState` and
turns it into a typed `ToolOutcome`, so a failed or held step is data and never an exception.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime, timedelta

from pydantic_ai import RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.runner import FieldValue, HeldRef, OfferedItem, Receipt, ToolOutcome
from pa.action_workflows.store import ActionWorkflowStore
from pa.agents.chat_flights import offers
from pa.agents.chat_state import TurnLimits, TurnState
from pa.agents.chat_tools import (
    TOOL_FUNCTIONS,
    UNAVAILABLE_HERE,
    ChatEnv,
    ToolDeps,
    _open_tasks,
    parse_day,
    parse_when,
)
from pa.agents.chat_web import web_search
from pa.channel.confirmations import clean_preview
from pa.core.action_workflows import (
    ActionWorkflow,
    DateTimeValue,
    InputValue,
    ReceiptOutcome,
    ResultField,
    SlotType,
    StepTool,
    UseTarget,
    coerce_datetime,
    coerce_input,
)
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.agenda import AgendaReader
from pa.memory.calendar_projection import local_day_start

MAX_LINE_CHARS = 120
READ_ONLY_TOOLS = frozenset({"calendar_read", "search"})

BODIES: Mapping[StepTool | UseTarget, Callable[..., Awaitable[str]]] = {
    **{tool: TOOL_FUNCTIONS[tool.value] for tool in StepTool if tool.value in TOOL_FUNCTIONS},
    StepTool.WEB_SEARCH: web_search,
    UseTarget.FLIGHT_OFFERS: offers,
}
_CALENDAR_WRITES = frozenset(
    {StepTool.CALENDAR_CREATE, StepTool.CALENDAR_MOVE, StepTool.CALENDAR_DELETE}
)


def typed_inputs(
    workflow: ActionWorkflow, raw: Mapping[str, object], sent_at: datetime
) -> dict[str, InputValue]:
    """The typed inputs of a run, or `invalid_input`, checked the way the direct tools check them:
    a day by `parse_day`, a time by `parse_when` against the message's own time (the repeated
    hour of 25 Oct 2026 is `ambiguous` unless an offset says which), a number and a line of text
    by range. Dates are range-checked before any arithmetic, with a backstop behind it."""
    slots = {slot.name: slot for slot in workflow.inputs}
    if set(raw) - set(slots):
        raise PaError(ErrorCategory.INVALID_INPUT, "an input the workflow does not take")
    typed: dict[str, InputValue] = {}
    for name, slot in slots.items():
        value = raw.get(name)
        if value is None or value == "":
            if slot.required:
                raise PaError(ErrorCategory.INVALID_INPUT, f"the input {name} is required")
            continue
        try:
            if slot.type is SlotType.DATE and isinstance(value, str):
                typed[name] = parse_day(value, name)
            elif slot.type is SlotType.DATETIME and isinstance(value, str):
                typed[name] = (
                    coerce_datetime(value)  # the tracer's own `<instant>Z@<zone>` text
                    if "Z@" in value
                    else DateTimeValue(
                        utc=parse_when(value, label=name, sent_at=sent_at), zone=OWNER_TIMEZONE
                    )
                )
            elif slot.type in (SlotType.INT, SlotType.TEXT):
                typed[name] = coerce_input(slot.type, value)
            else:
                raise PaError(ErrorCategory.INVALID_INPUT, f"the input {name} has the wrong type")
        except (OverflowError, ValueError) as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, f"the input {name} is not valid") from exc
    return typed


def tool_value(value: InputValue) -> str | int:
    """A typed value in the form the tool's own parameter takes. A time keeps its instant and its
    offset, so the repeated hour of 25 Oct 2026 is the one that was meant."""
    if isinstance(value, DateTimeValue):
        return value.local().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


class LiveInvoker:
    """Runs one step's tool through `ctx` (the chat turn's real `RunContext`)."""

    def __init__(self, ctx: RunContext[ToolDeps]) -> None:
        self._ctx = ctx
        self.deps = ctx.deps
        self.texts: list[str] = []  # each step's own result, for the model to answer from

    async def invoke(
        self, tool: StepTool | UseTarget, args: Mapping[str, InputValue]
    ) -> ToolOutcome:
        deps = self._ctx.deps
        state = deps.state
        body = BODIES[tool]
        # A non-PaError skips `TurnState.trace`, so a stale value would read as this call's.
        state.last_tool = state.last_category = None
        before = _Before(state)
        # `use(flight_offers)` needs the skill the turn itself loaded: code never grants it, so a
        # turn that did not read it gets the tool's own typed `permission_denied` (a failed step).
        result = await body(self._ctx, **{k: tool_value(v) for k, v in args.items()})
        category = _category(state, result)
        if category is None:
            self.texts.append(result)
        held = (
            *(HeldRef(c.action_id, "calendar", -1) for c in state.confirmations[before.confirms :]),
            *(HeldRef(e.digest(), "edit", -1) for e in state.edits[before.edits :]),
        )
        items, fields = ((), {}) if category else await self._offered(tool, args)
        return ToolOutcome(
            items=items,
            fields=fields,
            receipt=_receipt(tool, category, result, bool(held)),
            held=held,
            tainted=state.tainted and not before.tainted,
            category=category,
            lines=tuple(line for line in state.effects if line not in before.effects),
        )

    async def _offered(
        self, tool: StepTool | UseTarget, args: Mapping[str, InputValue]
    ) -> tuple[tuple[OfferedItem, ...], dict[ResultField, FieldValue]]:
        """What a read gave a later step to pick from: the events of the window the model was
        shown, or the tasks the search returned. Each is an ID and one cleaned line."""
        state = self._ctx.deps.state
        if tool is StepTool.CALENDAR_READ:
            found = await self._events(args)
            items = tuple(
                self._item(alias, found.get(entry.ref))
                for alias, entry in state.aliases.items()
                if entry.ref in found and entry.ref in state.supplied
            )
        elif tool is StepTool.SEARCH and args.get("scope") == "tasks":
            # Exactly the tasks this call's own result lists (the same read the tool made), shown
            # to the model: a task only the pack showed, or one the search did not return, is not
            # offered, so a later step cannot change one the search never matched.
            deps = self._ctx.deps
            rows, _ = await deps.env.blocking(lambda: _open_tasks(deps))
            listed = {ref for _, refs in rows for ref in refs}
            items = tuple(
                self._item(alias, None)
                for alias, entry in state.aliases.items()
                if entry.ref in listed and entry.ref in state.supplied
            )
        else:
            items = ()
        return items, {ResultField.ITEM_COUNT: len(items)} if items else {}

    def _item(self, alias: str, span: tuple[datetime, datetime, str] | None) -> OfferedItem:
        state = self._ctx.deps.state
        fields: dict[ResultField, FieldValue] = {}
        if span is not None:
            start, end, zone = span
            fields = {
                ResultField.EVENT_START: DateTimeValue(utc=start, zone=zone),
                ResultField.EVENT_END: DateTimeValue(utc=end, zone=zone),
            }
        return OfferedItem(alias, clean_preview(state.label_of(alias))[:MAX_LINE_CHARS], fields)

    async def _events(
        self, args: Mapping[str, InputValue]
    ) -> dict[str, tuple[datetime, datetime, str]]:
        deps = self._ctx.deps
        first = parse_day(str(tool_value(args["day"])), "day")
        days = args.get("days", 7)
        last = first + timedelta(days=days if isinstance(days, int) else 7)
        report = await deps.env.blocking(
            lambda: AgendaReader(deps.env.store.db).events(
                deps.ctx, local_day_start(first), local_day_start(last)
            )
        )
        return {
            f"event:{e.event_id}": (e.start, e.end, e.zone or OWNER_TIMEZONE) for e in report.events
        }


class _Before:
    """What the turn held before the call, to see what the call added."""

    def __init__(self, state: TurnState) -> None:
        self.confirms = len(state.confirmations)
        self.edits = len(state.edits)
        self.tainted = state.tainted
        self.effects = tuple(state.effects)


def _category(state: TurnState, result: str) -> ErrorCategory | None:
    """The typed failure of the call just made. `blocked` and `unavailable_here` are the guard's
    own words, not `ErrorCategory` values: both mean the direct call would not run either."""
    raw = state.last_category
    if state.last_tool is None:
        return ErrorCategory.VERIFIER_FAILED  # never an empty success when nothing was traced
    if raw is None:
        return ErrorCategory.PERMISSION_DENIED if result == UNAVAILABLE_HERE else None
    try:
        return ErrorCategory(raw)
    except ValueError:
        return ErrorCategory.PERMISSION_DENIED


def _receipt(
    tool: StepTool | UseTarget, category: ErrorCategory | None, result: str, held: bool
) -> Receipt | None:
    if tool not in _CALENDAR_WRITES:
        return None
    if category is ErrorCategory.UNKNOWN_AFTER_DISPATCH:
        return Receipt(ReceiptOutcome.UNKNOWN)
    if category is ErrorCategory.KNOWN_NOT_SENT:
        return Receipt(ReceiptOutcome.KNOWN_NOT_SENT)
    if (
        category is None
        and not held
        and result.startswith("ok:")
        and tool is not StepTool.CALENDAR_READ
    ):
        return Receipt(ReceiptOutcome.CONFIRMED)
    return None


def read_only_invoker(
    env: ChatEnv, ctx: TrustedContext, *, sent_at: datetime, model: Model
) -> LiveInvoker:
    """For the check pass: the same read bodies over a fresh, code-made turn that cannot write and
    shows no confirmation. Only `calendar_read` and `search` are open in it."""
    state = TurnState(
        turn_id="check",
        message_id="check",
        sent_at=sent_at,
        limits=TurnLimits(writes=False, confirm=False),
        allowed_tools=READ_ONLY_TOOLS,
    )
    deps = ToolDeps(env=env, ctx=ctx, state=state, message="", message_event=None)
    return LiveInvoker(RunContext(deps=deps, model=model, usage=RunUsage()))


__all__ = ["CheckingIndex", "LiveInvoker", "read_only_invoker", "tool_value", "typed_inputs"]


class CheckingIndex(AwfIndex):
    """The index object the idle step gets: the `awf:` index that also holds the chat environment
    the check pass reads through (`check.CheckReads`)."""

    def __init__(
        self,
        store: Store,
        workflows: ActionWorkflowStore,
        clock: Clock,
        env: ChatEnv,
        model: Model,
    ) -> None:
        super().__init__(store, workflows, clock)
        self._env = env
        self._model = model

    def reader(self, ctx: TrustedContext, sent_at: datetime) -> LiveInvoker:
        return read_only_invoker(self._env, ctx, sent_at=sent_at, model=self._model)
