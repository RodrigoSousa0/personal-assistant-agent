"""Distilling a workflow from a trace, in code and with no model (AD-35 section 3.6 rung 5, D7.6b).

The steps come from the clean prefix of the traced calls. An argument becomes an input slot when
its value came from the owner's message, a constant when it was a fixed choice, and a picked
reference when it is an alias an earlier call offered (with a generated `pick` step). The shape
hash is the trace's own, over the same calls, so a trace and its draft always agree on it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pa.action_workflows.admission import clean_prefix
from pa.action_workflows.tracing import (
    FLIGHT_SEARCH,
    OFFERS,
    SITE_READ,
    SKILL,
    is_alias_arg,
    spec_of,
)
from pa.core.action_workflows import (
    MAX_PICK_INPUTS,
    PICKABLE_TOOLS,
    READ_TOOLS,
    ActionStep,
    ActionStepKind,
    ActionTrace,
    ActionWorkflow,
    Binding,
    BindingClass,
    ConstValue,
    InputRef,
    InputSlot,
    PickedRef,
    PickSpec,
    SlotType,
    StepTool,
    StopKind,
    TracedArg,
    TracedCall,
    UseTarget,
    derive_effect_class,
    shape_hash,
    shape_of_calls,
)
from pa.core.results import ErrorCategory, PaError

LABEL_CONST = "const"
# What the slot for each argument is called when code names it; any other argument keeps its own.
SLOT_NAMES: Mapping[str, str] = {"q": "query"}


@dataclass(frozen=True, slots=True)
class DraftSpec:
    steps: tuple[ActionStep, ...]
    inputs: tuple[InputSlot, ...]
    shape_hash: str
    tools: tuple[str, ...]  # the traced tools, in order, for the names code and the namer see


@dataclass(frozen=True, slots=True)
class NeedsLabel:
    """Arguments code could not classify: `<call>.<argument>` keys, each to be labelled `input` or
    `const`. `shape_hash` is already known: a label never changes the shape."""

    keys: tuple[str, ...]
    shape_hash: str
    tools: tuple[str, ...]


def used_calls(trace: ActionTrace, prefix_end: int) -> tuple[TracedCall, ...]:
    """The prefix without the skill views, numbered from 0, and ending at a flight search."""
    calls: list[TracedCall] = []
    for call in trace.calls[:prefix_end]:
        if call.tool == SKILL:
            continue
        calls.append(call.model_copy(update={"index": len(calls)}))
        if call.tool == FLIGHT_SEARCH:
            break  # the workflow stops before this effect
    return tuple(calls)


def recorded_calls(trace: ActionTrace) -> tuple[TracedCall, ...]:
    """The calls the drafted steps are numbered on: the same prefix and filter as the draft, so
    the check and the dry run never index the raw trace."""
    return used_calls(trace, clean_prefix(trace.calls))


def shape_of_used(trace: ActionTrace, prefix_end: int) -> str:
    return shape_hash(shape_of_calls(used_calls(trace, prefix_end)))


def _bad(why: str) -> PaError:
    return PaError(ErrorCategory.INVALID_INPUT, why)


class _Builder:
    def __init__(self, labels: Mapping[str, str]) -> None:
        self.labels = labels
        self.steps: list[ActionStep] = []
        self.slots: dict[str, InputSlot] = {}
        self.call_step: dict[int, int] = {}
        self.pick_of: dict[int, int] = {}
        self.unlabelled: list[str] = []

    def slot(self, tool: str, arg: str, kind: SlotType) -> InputRef:
        base = SLOT_NAMES.get(arg, arg)
        name, n = base, 1
        while name in self.slots:
            n += 1
            name = f"{base}{n}"
        self.slots[name] = InputSlot(name=name, type=kind)
        return InputRef(name=name)

    def pick(self, source: int) -> PickedRef:
        if source not in self.pick_of:
            names = tuple(self.slots)[:MAX_PICK_INPUTS]
            spec = PickSpec(from_step=self.call_step[source], inputs=names)
            self.pick_of[source] = len(self.steps)
            self.steps.append(
                ActionStep(index=len(self.steps), kind=ActionStepKind.PICK, pick=spec)
            )
        return PickedRef(step=self.pick_of[source])

    def bind(
        self, calls: tuple[TracedCall, ...], call: TracedCall, arg: TracedArg
    ) -> Binding | None:
        kind = arg.binding_class
        spec = spec_of(call.tool, arg.name)
        slot_type = SlotType.TEXT if spec is None else spec.type
        if kind is BindingClass.UNCLASSIFIED:
            if is_alias_arg(call.tool, arg.name):
                raise _bad("an ID that no earlier call offered")  # no label can fix it: no call
            if arg.value is None:
                raise _bad("an argument with no kept value cannot be labelled")  # not asked
            label = self.labels.get(f"{call.index}.{arg.name}")
            if label is None:
                self.unlabelled.append(f"{call.index}.{arg.name}")
                return None
            kind = BindingClass.CONST if label == LABEL_CONST else BindingClass.INPUT_TEXT
        if kind is BindingClass.RESULT_ID:
            for earlier in reversed(calls[: call.index]):
                if arg.value in earlier.offered_ids and earlier.tool in PICKABLE_TOOLS:
                    return self.pick(earlier.index)
            raise _bad("an ID that no earlier call offered")
        if kind is BindingClass.CONST:
            if arg.value is None:
                raise _bad("a constant of the source run is no longer kept")
            return ConstValue(value=int(arg.value) if slot_type is SlotType.INT else arg.value)
        if kind in (
            BindingClass.INPUT_TEXT,
            BindingClass.INPUT_DATE,
            BindingClass.INPUT_DATETIME,
            BindingClass.INPUT_INT,
        ):
            return self.slot(call.tool, arg.name, slot_type)
        raise _bad("a result field is not read from a text result")


def distil(
    trace: ActionTrace, prefix_end: int, labels: Mapping[str, str] | None = None
) -> DraftSpec | NeedsLabel:
    """The draft for `trace`, or the arguments that still need a label. `PaError(invalid_input)`
    when the calls cannot make a workflow (the caller drops the draft)."""
    calls = used_calls(trace, prefix_end)
    if not calls:
        raise _bad("no call to learn")
    shape = shape_hash(shape_of_calls(calls))
    tools = tuple(c.tool for c in calls)
    b = _Builder(labels or {})
    for call in calls:
        if call.tool == FLIGHT_SEARCH:
            b.steps.append(
                ActionStep(
                    index=len(b.steps), kind=ActionStepKind.STOP_BEFORE_EFFECT, stop=StopKind.BOOK
                )
            )
            continue
        args = {a.name: b.bind(calls, call, a) for a in call.args}
        bound = {name: value for name, value in args.items() if value is not None}
        # A pick made for this call's alias argument was appended while the arguments were bound.
        index = len(b.steps)
        if call.tool == OFFERS:
            step = ActionStep(
                index=index, kind=ActionStepKind.USE, use=UseTarget.FLIGHT_OFFERS, args=bound
            )
        elif call.tool == SITE_READ:
            step = ActionStep(
                index=index, kind=ActionStepKind.USE, use=UseTarget.SITE_READ, args=bound
            )
        else:
            tool = StepTool(call.tool)
            kind = ActionStepKind.CALL if tool in READ_TOOLS else ActionStepKind.CHANGE
            step = ActionStep(index=index, kind=kind, tool=tool, args=bound)
            b.call_step[call.index] = index
        b.steps.append(step)
    if b.unlabelled:
        return NeedsLabel(tuple(b.unlabelled), shape, tools)
    return DraftSpec(tuple(b.steps), tuple(b.slots.values()), shape, tools)


def code_name(spec: DraftSpec) -> tuple[str, str]:
    """A name and a use-when line made from the tool names alone, for a namer that failed."""
    first, last = (t.replace("_", "-") for t in (spec.tools[0], spec.tools[-1]))
    suffix = spec.shape_hash.removeprefix("sha256:")[:4]
    return f"{first}-{last}-{suffix}", "Use for a request that runs " + ", ".join(spec.tools)


def draft_of(
    spec: DraftSpec,
    trace_id: str,
    *,
    name: str | None = None,
    use_when: str | None = None,
    workflow_id: str | None = None,
) -> ActionWorkflow:
    """The checked record. `ValueError` (pydantic's) when the steps break a rule of the records."""
    made_name, made_use = code_name(spec)
    return ActionWorkflow(
        workflow_id=workflow_id or "aw_" + spec.shape_hash.removeprefix("sha256:")[:16],
        version=1,
        name=name or made_name,
        use_when=use_when or made_use,
        inputs=spec.inputs,
        steps=spec.steps,
        effect_class=derive_effect_class(spec.steps),
        shape_hash=spec.shape_hash,
        source_trace_id=trace_id,
    )
