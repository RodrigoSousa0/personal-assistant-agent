"""Tracing an owner turn (AD-35 sections 3.2 and 11.5, D7.6b): what `guarded` saw, as typed rows.

`record_call` runs once per tool call inside `guarded`; `turn_calls` and `build_trace` run after
the turn. Everything here is structure: binding classes come from types, from the code that
resolved the owner's words (`resolve_owner_words`, `owner_time_used`) and from string equality with
the owner's own message, never from a pattern or a word list (AD-30 section 2).

A value is kept only for a call made before third-party text entered the turn (`TracedCall`
refuses it otherwise), and the store drops every value when the trace is settled.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pa.core.action_workflows import (
    CHANGE_TOOLS,
    GUARDED_ARG_NAMES,
    MAX_CONST_CHARS,
    MAX_OFFERED_IDS,
    MAX_TRACE_ARGS,
    MAX_TRACE_CALLS,
    TOOL_ARGS,
    ActionTrace,
    ArgSpec,
    BindingClass,
    DateTimeValue,
    ReceiptOutcome,
    ResultKind,
    SlotType,
    StepTool,
    TracedArg,
    TracedCall,
    coerce_date,
)
from pa.core.clock import to_owner_local
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from pa.obligations.reminders import resolve_owner_words

if TYPE_CHECKING:
    from pa.agents.chat_state import TurnState
    from pa.agents.chat_tools import ToolDeps

# The tools of the flight skill that a workflow may contain, and the names `guarded` hashes their
# arguments under (the three owner-facing ones are in `GUARDED_ARG_NAMES`).
FLIGHT_SEARCH = "flight_search"
OFFERS = "offers"
SITE_READ = "site_read"  # a watched site read by name (AD-42): a `use` step, not a step tool
SKILL = "skill"
WORKFLOW = "workflow"
EXTRA_ARG_NAMES: Mapping[str, Mapping[str, str]] = {
    FLIGHT_SEARCH: {"d": "destination", "t": "date", "r": "return_date"},
    OFFERS: {"t": "task"},
    SITE_READ: {"name": "name"},
    SKILL: {"a": "action", "n": "name"},
}
# The arguments that take an `E#`, `T#` alias (`offers` is not a step tool).
ALIAS_ARGS = frozenset({(OFFERS, "task")})
CHANGES = frozenset({*(t.value for t in CHANGE_TOOLS), FLIGHT_SEARCH})
# A held change, as the two result lines the tools write say it (code-written, never the owner's).
HELD_PREFIX = "needs_confirmation:"
UNAVAILABLE_PREFIX = "unavailable here:"
MAX_ALIAS = 16
ALIAS_COUNT = "aw_aliases"  # `TurnState.counters` key: aliases present after the last call
_FAILED = f"error:{ErrorCategory.VERIFIER_FAILED.value}"


_OWNER_TYPED = frozenset(
    {
        BindingClass.INPUT_TEXT,
        BindingClass.INPUT_DATE,
        BindingClass.INPUT_DATETIME,
        BindingClass.INPUT_INT,
    }
)


def trace_id_for(who: str, turn_id: str) -> str:
    """The same turn is the same trace ID: a replay of the message cannot make a second one."""
    return "atr_" + hashlib.sha256(f"{who}|{turn_id}".encode()).hexdigest()[:24]


def arg_names(tool: str) -> Mapping[str, str]:
    try:
        return GUARDED_ARG_NAMES[StepTool(tool)]
    except ValueError:
        return EXTRA_ARG_NAMES.get(tool, {})


def spec_of(tool: str, name: str) -> ArgSpec | None:
    try:
        return TOOL_ARGS[StepTool(tool)].get(name)
    except ValueError:
        return None


def is_alias_arg(tool: str, name: str) -> bool:
    spec = spec_of(tool, name)
    return (spec is not None and spec.type is SlotType.ALIAS) or (tool, name) in ALIAS_ARGS


def _digit_tokens(text: str) -> set[str]:
    return set("".join(c if c.isdigit() else " " for c in text).split())


def _owner_day_and_instant(deps: ToolDeps) -> tuple[object | None, datetime | None]:
    """The day and the instant the deterministic resolver reads from the owner's own words."""
    found = resolve_owner_words(deps.message, deps.state.sent_at)
    if not found.resolved:
        return None, None
    day = found.start_day or (None if found.start is None else to_owner_local(found.start).date())
    return day, found.start


def _same_wall(when: datetime, instant: datetime | None) -> bool:
    """The model's time and the owner's words name the same wall-clock minute. The offset is not
    compared: on 25 Oct 2026 02:30 happens twice, and the owner's words alone cannot say which."""
    if instant is None:
        return False
    return to_owner_local(when).replace(tzinfo=None) == to_owner_local(instant).replace(tzinfo=None)


def _classify(
    deps: ToolDeps, tool: str, name: str, raw: object, earlier: set[str]
) -> tuple[BindingClass, str | None]:
    """The binding class of one argument and the value kept for it (text of at most 200)."""
    if is_alias_arg(tool, name):
        known = isinstance(raw, str) and raw in earlier
        return (BindingClass.RESULT_ID if known else BindingClass.UNCLASSIFIED), (
            raw if known and isinstance(raw, str) else None
        )
    if isinstance(raw, bool) or not isinstance(raw, str | int):
        return BindingClass.UNCLASSIFIED, None
    text = str(raw).strip()
    if not text or len(text) > MAX_CONST_CHARS:
        return BindingClass.UNCLASSIFIED, None
    spec = spec_of(tool, name)
    kind = SlotType.TEXT if spec is None else spec.type
    # The owner's message as the model saw it is the one text a value may be read from.
    from pa.agents.chat_context import strip_special  # a cycle if imported at the top

    message = strip_special(deps.message)
    if kind is SlotType.INT:
        number = raw if isinstance(raw, int) else None
        if number is None and text.lstrip("-").isdecimal():
            number = int(text)
        if number is None:
            return BindingClass.UNCLASSIFIED, text
        owned = str(number) in _digit_tokens(message)
        return (BindingClass.INPUT_INT if owned else BindingClass.CONST), str(number)
    if kind is SlotType.DATE:
        try:
            day = coerce_date(text[:10])
        except PaError:
            return BindingClass.UNCLASSIFIED, text
        resolved_day, _ = _owner_day_and_instant(deps)
        owned = day == resolved_day or text in message
        return (BindingClass.INPUT_DATE if owned else BindingClass.CONST), day.isoformat()
    if kind is SlotType.DATETIME:
        from pa.agents.chat_tools import parse_when  # a cycle if imported at the top

        try:
            when = parse_when(text, label=name, sent_at=deps.state.sent_at)
        except PaError:
            return BindingClass.UNCLASSIFIED, text
        value = DateTimeValue(utc=when.astimezone(UTC)).to_text()
        _, instant = _owner_day_and_instant(deps)
        # `owner_time_used` is set when the owner's own words replaced the model's value.
        owned = name in deps.state.owner_time_used or text in message or _same_wall(when, instant)
        return (BindingClass.INPUT_DATETIME if owned else BindingClass.CONST), value
    if spec is not None and spec.choices is not None and text in spec.choices:
        return BindingClass.CONST, text  # a fixed choice, never the owner's to fill in
    owned = text.casefold() in message.casefold()
    return (BindingClass.INPUT_TEXT if owned else BindingClass.CONST), text


def outcome_of(tool: str, result: str, category: str | None) -> tuple[ResultKind, str]:
    """The result kind and the outcome of one call, from the category and the code-written line."""
    if category is not None:
        if tool in CHANGES and category == ErrorCategory.KNOWN_NOT_SENT.value:
            return ResultKind.RECEIPT, ReceiptOutcome.KNOWN_NOT_SENT.value
        if tool in CHANGES and category == ErrorCategory.UNKNOWN_AFTER_DISPATCH.value:
            return ResultKind.RECEIPT, ReceiptOutcome.UNKNOWN.value
        try:
            return ResultKind.ERROR, f"error:{ErrorCategory(category).value}"
        except ValueError:
            return ResultKind.ERROR, f"error:{ErrorCategory.INVALID_INPUT.value}"
    if result.startswith(UNAVAILABLE_PREFIX):
        return ResultKind.ERROR, f"error:{ErrorCategory.PERMISSION_DENIED.value}"
    if tool in CHANGES:
        if result.startswith(HELD_PREFIX):
            return ResultKind.HELD, "ok"  # asked for the owner's tap: not a confirmed change
        return ResultKind.RECEIPT, ReceiptOutcome.CONFIRMED.value
    kind = ResultKind.ITEMS if tool in (StepTool.CALENDAR_READ, StepTool.SEARCH, OFFERS) else None
    return kind or ResultKind.TEXT, "ok"


def record_call(
    deps: ToolDeps, tool: str, args: Mapping[str, object], result: str, category: str | None
) -> None:
    state = deps.state
    if len(state.calls) >= MAX_TRACE_CALLS:
        return  # more calls than a workflow can have: the rest is not traced
    previous = state.calls[-1] if state.calls else None
    # The first call is tainted before it only if the pack was (`pack_tainted`, set by the chat
    # agent right after the pack is built); a later one, if the call before it left the turn so.
    before = previous.tainted_after if previous is not None else state.pack_tainted
    earlier = {i for c in state.calls for i in c.offered_ids}
    # `aliases` only grows, so the ones past the count after the last call are new. The pack's
    # aliases are all in it before the first call, so an alias is also offered only if this
    # call's result shows it (as a whole token): a pack alias is never credited to a call.
    shown = {w.strip(".,:;()[]\"'") for w in result.split()}
    start = state.counters.get(ALIAS_COUNT, 0)
    new_ids = [a for a in list(state.aliases)[start:] if a in shown and 1 <= len(a) <= MAX_ALIAS]
    traced: list[TracedArg] = []
    for key, name in arg_names(tool).items():
        raw = args.get(key)
        if raw in (None, "", 0) or len(traced) >= MAX_TRACE_ARGS:
            continue  # an argument the model left at its default is not one
        bound, value = _classify(deps, tool, name, raw, earlier)
        spec = spec_of(tool, name)
        fixed = spec is not None and spec.choices is not None and value in spec.choices
        owned = bound in _OWNER_TYPED
        if state.noted and not (fixed or owned or bound is BindingClass.RESULT_ID):
            # A value may be note text, and the note can be forgotten later: keep none, and leave
            # it unclassified (an alias is a code-made token and a pick needs it).
            bound, value = BindingClass.UNCLASSIFIED, None
        traced.append(TracedArg(name=name, binding_class=bound, value=None if before else value))
    kind, outcome = outcome_of(tool, result, category)
    state.calls.append(
        TracedCall(
            index=len(state.calls),
            tool=tool,
            args=tuple(traced),
            result_kind=kind,
            offered_ids=tuple(new_ids[:MAX_OFFERED_IDS]),
            outcome=outcome,
            tainted_before=before,
            tainted_after=state.tainted,
        )
    )
    state.counters[ALIAS_COUNT] = len(state.aliases)


def turn_calls(state: TurnState) -> tuple[TracedCall, ...]:
    """The turn's calls with the refused ones put back in their place. `guarded` returns before
    `record_call` for a tool this turn may not run and for a blocked tool, but it does write
    `state.tool_trace` first: a trace never leaves out a refused call, and a call that raised
    something else than a typed refusal shows as one unrecorded error."""
    recorded = list(state.calls)
    merged: list[TracedCall] = []
    taken = 0
    for tool, category in state.tool_trace:
        name = tool[:64] or "unknown"
        if category in ("unavailable_here", "blocked"):
            carried = bool(merged and merged[-1].tainted_after)
            merged.append(
                TracedCall(
                    index=len(merged),
                    tool=name,
                    result_kind=ResultKind.ERROR,
                    outcome=f"error:{ErrorCategory.PERMISSION_DENIED.value}",
                    tainted_before=carried,
                    tainted_after=carried,
                )
            )
        elif taken < len(recorded) and recorded[taken].tool == tool:
            merged.append(recorded[taken].model_copy(update={"index": len(merged)}))
            taken += 1
        else:  # it ran and `guarded` traced it, but its row could not be made
            merged.append(_marker(len(merged), name, ResultKind.ERROR, _FAILED))
    extra = [WORKFLOW] if state.workflow_run and not any(c.tool == WORKFLOW for c in merged) else []
    extra += ["unrecorded"] * max(0, state.tool_calls - len(state.tool_trace))
    for tool in extra[: MAX_TRACE_CALLS - len(merged)]:
        failed = tool != WORKFLOW
        kind, outcome = (ResultKind.ERROR, _FAILED) if failed else (ResultKind.TEXT, "ok")
        merged.append(_marker(len(merged), tool, kind, outcome))
    return _with_chosen_ids(tuple(merged[:MAX_TRACE_CALLS]))


def _with_chosen_ids(calls: tuple[TracedCall, ...]) -> tuple[TracedCall, ...]:
    """An earlier call offered an ID and a later call used it: that is the pick, so the earlier
    call records `chosen_id` (the check's dry run must choose the same one). Only a value kept
    for a call before third-party text can name an ID."""
    chosen: dict[int, str] = {}
    for call in calls:
        for arg in call.args:
            if arg.binding_class is BindingClass.RESULT_ID and arg.value is not None:
                for earlier in reversed(calls[: call.index]):
                    if arg.value in earlier.offered_ids:
                        chosen[earlier.index] = arg.value
                        break
    return tuple(
        c.model_copy(update={"chosen_id": chosen[c.index]}) if c.index in chosen else c
        for c in calls
    )


def _marker(index: int, tool: str, kind: ResultKind, outcome: str) -> TracedCall:
    return TracedCall(index=index, tool=tool, result_kind=kind, outcome=outcome)


def build_trace(
    ctx_owner: str,
    state: TurnState,
    calls: tuple[TracedCall, ...],
    *,
    message_event: str,
    interface: OwnerInterface,
    resource_id: str,
    answered: bool,
) -> ActionTrace:
    return ActionTrace(
        trace_id=trace_id_for(ctx_owner, state.turn_id),
        turn_id=state.turn_id,
        message_event=message_event,
        interface=interface,
        resource_id=resource_id,
        at=state.sent_at,
        answered=answered,
        calls=calls,
    )
