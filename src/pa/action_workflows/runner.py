"""The runner's types (AD-35 sections 3.1, 3.5; D7.6a), and a stub the body of D7.6c replaces.

A run executes the steps of one stored workflow in order. Code owns every step: a read step calls
the tool the chat agent already has, a `pick` asks the quarantined chooser to choose one of the IDs
the previous step offered, a `change` step takes exactly the path of the same direct call in this
turn and interface (so it may be held, and then the run stops there), a `use` step calls the
existing flight-offers path and a stop step ends the run with a handoff line. The runner never
dispatches an effect itself and never retries an `unknown` receipt.

`ToolInvoker` and `Chooser` are the two seams. The invoker returns a `ToolOutcome` for every result
including a typed failure (`category`), so a failed step is data and never an exception the runner
could mistake for a bug. The chooser sees only offered IDs with the code-rendered line of each.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import Field, StrictInt

from pa.core.action_workflows import (
    TOOL_ARGS,
    USE_ARGS,
    ActionStep,
    ActionStepKind,
    ActionTrace,
    ArgSpec,
    ConstValue,
    DateTimeValue,
    InputRef,
    InputValue,
    PickedRef,
    ReceiptOutcome,
    ResultField,
    SlotType,
    StepTool,
    StoredActionWorkflow,
    TracedCall,
    UseTarget,
    coerce_date,
    coerce_datetime,
    coerce_input,
)
from pa.core.canonical import payload_hash
from pa.core.clock import UtcDatetime
from pa.core.models import Record, TrustedContext
from pa.core.results import ErrorCategory, PaError

FieldValue = int | DateTimeValue


class RunMode(StrEnum):
    LIVE = "live"
    DRY_RUN = "dry_run"  # the check pass: reads run, changes are rendered and never dispatched


class RunStatus(StrEnum):
    """How a run ended. A finished run is not a finished obligation (AGENTS.md): this is the run's
    own outcome, kept apart from the receipts of its steps."""

    COMPLETED = "completed"
    STOPPED_BEFORE_EFFECT = "stopped_before_effect"
    HELD = "held"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    UNKNOWN_RECEIPT = "unknown_receipt"
    MISMATCH = "mismatch"  # a dry run that differs from the recorded run


class StepOutcome(StrEnum):
    OK = "ok"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    NONE_CHOSEN = "none_chosen"
    HELD = "held"
    STOPPED = "stopped"
    UNKNOWN = "unknown"
    MISMATCH = "mismatch"


class ChoiceKind(StrEnum):
    PICKED = "picked"
    NONE = "none"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class OfferedItem:
    """One item a step returned: its alias and a short line code wrote for it. `fields` holds the
    typed values a later step may bind (`event_start`), never text."""

    id: str
    line: str
    fields: Mapping[ResultField, FieldValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Receipt:
    outcome: ReceiptOutcome
    action_id: str | None = None


@dataclass(frozen=True, slots=True)
class HeldRef:
    """A change the owner has to decide: the desk's item ID and its kind, and the step that made
    it. The run returns it and goes no further."""

    item_id: str
    kind: str
    step: int


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    items: tuple[OfferedItem, ...] = ()
    fields: Mapping[ResultField, FieldValue] = field(default_factory=dict)
    receipt: Receipt | None = None
    held: tuple[HeldRef, ...] = ()
    tainted: bool = False  # third-party text entered the turn through this call
    category: ErrorCategory | None = None  # set when the call failed in a typed way
    lines: tuple[str, ...] = ()  # code-written record lines for the reply


@dataclass(frozen=True, slots=True)
class Choice:
    kind: ChoiceKind
    id: str | None = None

    def __post_init__(self) -> None:
        if (self.kind is ChoiceKind.PICKED) != (self.id is not None):
            raise ValueError("a picked choice names one offered ID, and no other choice does")

    @classmethod
    def picked(cls, offered_id: str) -> Choice:
        return cls(ChoiceKind.PICKED, offered_id)

    @classmethod
    def none(cls) -> Choice:
        return cls(ChoiceKind.NONE)

    @classmethod
    def ambiguous(cls) -> Choice:
        return cls(ChoiceKind.AMBIGUOUS)


@dataclass(frozen=True, slots=True)
class ChoiceContext:
    step: int
    inputs: Mapping[str, InputValue]  # the (at most three) inputs the pick names


class ToolInvoker(Protocol):
    """Runs one tool the way the chat agent's direct call would, in this turn."""

    async def invoke(
        self, tool: StepTool | UseTarget, args: Mapping[str, InputValue]
    ) -> ToolOutcome: ...


class Chooser(Protocol):
    """The quarantined chooser (role `action_chooser`): thinking off, no tools, one repair. It
    returns one of the offered IDs, `none` or `ambiguous`; code rejects any other answer."""

    async def choose(self, items: Sequence[OfferedItem], context: ChoiceContext) -> Choice: ...


@dataclass(frozen=True, slots=True)
class RunRequest:
    ctx: TrustedContext
    workflow: StoredActionWorkflow
    inputs: Mapping[str, InputValue]
    mode: RunMode
    invoker: ToolInvoker
    chooser: Chooser
    recorded: ActionTrace | None = None  # the source run a dry run is compared with


@dataclass(frozen=True, slots=True)
class StepResult:
    index: int
    kind: ActionStepKind
    outcome: StepOutcome
    category: ErrorCategory | None = None
    chosen_id: str | None = None
    item_count: int | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    status: RunStatus
    category: ErrorCategory | None = None
    steps: tuple[StepResult, ...] = ()
    held: tuple[HeldRef, ...] = ()
    lines: tuple[str, ...] = ()  # code-written, language-neutral
    model_calls: int = 0


class RunRecord(Record):
    """One row of `action_workflow_runs`: what ran, never what it said."""

    run_id: str = Field(min_length=1, max_length=128)
    workflow_id: str
    version: StrictInt = Field(ge=1)
    turn_id: str = Field(min_length=1, max_length=128)
    at: UtcDatetime
    status: RunStatus
    category: ErrorCategory | None = None
    model_calls: StrictInt = Field(default=0, ge=0)
    mode: RunMode = RunMode.LIVE


class ActionRunner(Protocol):
    async def run(self, request: RunRequest) -> RunResult: ...


class UnbuiltRunner:
    """Until D7.6c: a run is refused with a typed category, never an empty success."""

    async def run(self, request: RunRequest) -> RunResult:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the workflow runner is not built yet")


# --- the runner (D7.6c) --------------------------------------------------------------------------


@runtime_checkable
class CountsCalls(Protocol):
    """A chooser that counts its model calls, so a run can report them (the episode budget)."""

    @property
    def calls(self) -> int: ...


def _normal(kind: SlotType, value: object) -> str:
    """One argument in the form two runs are compared by: the instant of a time, the ISO day, the
    number, the stripped text. A recorded value that cannot be read this way is a mismatch."""
    if isinstance(value, DateTimeValue):
        return value.utc.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if kind is SlotType.DATETIME:
        try:
            return coerce_datetime(text).utc.isoformat()
        except PaError:
            # The owner's wall time without an offset: the tool's own parser decides (a lazy
            # import, because the chat tools import this package).
            from pa.agents.chat_tools import parse_when

            return parse_when(text).isoformat()
    if kind is SlotType.DATE:
        return coerce_date(text).isoformat()
    if kind is SlotType.INT:
        return str(int(text))
    return text


def args_digest(specs: Mapping[str, ArgSpec], args: Mapping[str, object]) -> str:
    """The canonical digest of arguments in normal form (AD-35 3.3, amended 30 Nov: the arguments
    the live tool would use, never the payload hash with its live event data and etag)."""
    return payload_hash({n: _normal(specs[n].type, args[n]) for n in sorted(args)})


def _specs_of(step: ActionStep) -> Mapping[str, ArgSpec]:
    if step.tool is not None:
        return TOOL_ARGS[step.tool]
    if step.use is not None:
        return USE_ARGS[step.use]
    raise ValueError("a call, change or use step names a tool")


# The name the chat trace gives the call a `use` step stands for.
_TRACED_USE_NAMES: Mapping[UseTarget | None, set[str]] = {
    UseTarget.FLIGHT_OFFERS: {"offers", "flight_offers"}
}


def unrecorded_args(step: ActionStep, recorded: TracedCall) -> list[str]:
    """The non-ID arguments of a recorded call whose value was not kept. An ID is compared through
    the pick; any other argument that cannot be compared leaves the step unverifiable."""
    specs = _specs_of(step)
    return [
        a.name
        for a in recorded.args
        if a.value is None and (a.name not in specs or specs[a.name].type is not SlotType.ALIAS)
    ]


def _recorded_matches(
    step: ActionStep, rendered: Mapping[str, InputValue], recorded: TracedCall | None
) -> bool:
    """Fails closed: a step with an argument whose recorded value is missing never matches, so an
    empty digest can never be compared with an empty digest."""
    names = {step.tool.value} if step.tool is not None else _TRACED_USE_NAMES.get(step.use, set())
    if recorded is None or recorded.tool not in names:
        return False
    if set(rendered) != {a.name for a in recorded.args} or unrecorded_args(step, recorded):
        return False
    known = {a.name: a.value for a in recorded.args if a.value is not None}
    specs = _specs_of(step)
    if not known and any(s.type is not SlotType.ALIAS for n, s in specs.items() if n in rendered):
        return False
    try:
        return args_digest(specs, {n: rendered[n] for n in known}) == args_digest(specs, known)
    except (PaError, ValueError, OverflowError):
        return False


def call_of(
    steps: Sequence[ActionStep], index: int, recorded: Sequence[TracedCall]
) -> TracedCall | None:
    """The recorded call that corresponds to step `index`: calls, changes and uses are the
    recorded calls in order; picks and stops are not calls."""
    skip = (ActionStepKind.PICK, ActionStepKind.STOP_BEFORE_EFFECT)
    position = sum(1 for s in steps[:index] if s.kind not in skip)
    return recorded[position] if position < len(recorded) else None


def _pick_matches(source: TracedCall | None, offered: Sequence[str], chosen: str) -> bool:
    """The dry run chose the recorded ID, from the recorded set."""
    if source is None or source.chosen_id != chosen or chosen not in offered:
        return False
    return set(offered) == set(source.offered_ids)


def _render(
    step: ActionStep,
    inputs: Mapping[str, InputValue],
    results: Mapping[int, ToolOutcome],
    picks: Mapping[int, OfferedItem],
) -> dict[str, InputValue]:
    """The arguments the live tool takes, from typed bindings only (an ID comes from a pick)."""
    specs = _specs_of(step)
    out: dict[str, InputValue] = {}
    for name, binding in step.args.items():
        value: InputValue | None
        if isinstance(binding, InputRef):
            value = inputs[binding.name]
        elif isinstance(binding, ConstValue):
            value = None if binding.value is None else coerce_input(specs[name].type, binding.value)
        elif isinstance(binding, PickedRef):
            value = picks[binding.step].id
        else:
            chosen = picks.get(binding.step)
            value = (chosen.fields if chosen is not None else results[binding.step].fields)[
                binding.field
            ]
        if value is not None:
            out[name] = value
    return out


class StepRunner:
    """Runs the steps of one workflow in order; the first step that is not `ok` ends the run. It
    persists nothing (the chat tool records the run and its signals) and dispatches nothing: a
    `change` step is the direct tool call, which decides whether to hold it."""

    async def run(self, request: RunRequest) -> RunResult:
        steps = request.workflow.workflow.steps
        counter = request.chooser if isinstance(request.chooser, CountsCalls) else None
        calls_before = counter.calls if counter else 0
        done: list[StepResult] = []
        results: dict[int, ToolOutcome] = {}
        picks: dict[int, OfferedItem] = {}
        lines: list[str] = []
        recorded = list(request.recorded.calls) if request.recorded else []
        dry = request.mode is RunMode.DRY_RUN

        def end(
            status: RunStatus,
            category: ErrorCategory | None = None,
            held: tuple[HeldRef, ...] = (),
        ) -> RunResult:
            used = (counter.calls if counter else 0) - calls_before
            return RunResult(status, category, tuple(done), held, tuple(lines), used)

        for step in steps:
            kind = step.kind
            if kind is ActionStepKind.STOP_BEFORE_EFFECT:
                done.append(StepResult(step.index, kind, StepOutcome.STOPPED))
                lines.append(f"stopped_before_effect:{step.stop.value if step.stop else ''}")
                return end(RunStatus.STOPPED_BEFORE_EFFECT)
            if kind is ActionStepKind.PICK and step.pick is not None:
                offered = results[step.pick.from_step].items[: step.pick.max_items]
                try:
                    choice = (
                        await request.chooser.choose(
                            offered,
                            ChoiceContext(
                                step.index, {n: request.inputs[n] for n in step.pick.inputs}
                            ),
                        )
                        if offered
                        else Choice.none()
                    )
                except PaError as exc:  # a chooser that failed typed (budget, guard, model)
                    done.append(StepResult(step.index, kind, StepOutcome.FAILED, exc.category))
                    return end(RunStatus.FAILED, exc.category)
                by_id = {item.id: item for item in offered}
                if choice.kind is ChoiceKind.PICKED and choice.id not in by_id:
                    choice = Choice.ambiguous()  # an ID that was not offered is never accepted
                if choice.kind is ChoiceKind.NONE:
                    done.append(StepResult(step.index, kind, StepOutcome.NONE_CHOSEN))
                    return end(RunStatus.FAILED, ErrorCategory.INVALID_INPUT)
                if choice.kind is ChoiceKind.AMBIGUOUS or choice.id is None:
                    done.append(StepResult(step.index, kind, StepOutcome.AMBIGUOUS))
                    lines.extend(f"? {item.id} {item.line}" for item in offered)
                    return end(RunStatus.AMBIGUOUS, ErrorCategory.AMBIGUOUS)
                if dry and not _pick_matches(
                    call_of(steps, step.pick.from_step, recorded),
                    [i.id for i in results[step.pick.from_step].items],
                    choice.id,
                ):
                    mismatch = StepResult(
                        step.index, kind, StepOutcome.MISMATCH, chosen_id=choice.id
                    )
                    done.append(mismatch)
                    return end(RunStatus.MISMATCH)
                picks[step.index] = by_id[choice.id]
                done.append(StepResult(step.index, kind, StepOutcome.OK, chosen_id=choice.id))
                continue
            # call, change or use
            tool = step.tool if step.tool is not None else step.use
            if tool is None:
                raise ValueError("a call, change or use step names a tool")
            record = call_of(steps, step.index, recorded)
            try:
                args = _render(step, request.inputs, results, picks)
            except (PaError, KeyError, ValueError, OverflowError) as exc:
                category = exc.category if isinstance(exc, PaError) else ErrorCategory.INVALID_INPUT
                done.append(StepResult(step.index, kind, StepOutcome.FAILED, category))
                return end(RunStatus.FAILED, category)
            # A dry run reads (calendar, search) but never runs a change, a web search or a use
            # step: those are compared with their recorded call and nothing is executed.
            if dry and (
                kind in (ActionStepKind.CHANGE, ActionStepKind.USE) or tool is StepTool.WEB_SEARCH
            ):
                matched = _recorded_matches(step, args, record)
                outcome_kind = StepOutcome.OK if matched else StepOutcome.MISMATCH
                done.append(StepResult(step.index, kind, outcome_kind))
                if not matched:
                    return end(RunStatus.MISMATCH)
                results[step.index] = ToolOutcome()
                continue
            outcome = await request.invoker.invoke(tool, args)
            results[step.index] = outcome
            lines.extend(outcome.lines)
            if outcome.held:
                held = tuple(dataclasses.replace(h, step=step.index) for h in outcome.held)
                done.append(StepResult(step.index, kind, StepOutcome.HELD))
                return end(RunStatus.HELD, held=held)
            receipt = outcome.receipt
            if (
                receipt is not None and receipt.outcome is ReceiptOutcome.UNKNOWN
            ) or outcome.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH:
                unknown = ErrorCategory.UNKNOWN_AFTER_DISPATCH
                done.append(StepResult(step.index, kind, StepOutcome.UNKNOWN, unknown))
                return end(RunStatus.UNKNOWN_RECEIPT, unknown)  # never retried
            if outcome.category is not None:
                done.append(StepResult(step.index, kind, StepOutcome.FAILED, outcome.category))
                return end(RunStatus.FAILED, outcome.category)
            done.append(StepResult(step.index, kind, StepOutcome.OK, item_count=len(outcome.items)))
        return end(RunStatus.COMPLETED)
