"""What the desk shows for the two held items of an action workflow (AD-35 section 11.1).

The words of the workflow are the model's (its name and use-when line, and the literals of its
steps), so each is a `quoted` part with the `model` origin; every other word is a fixed label or
a name from the closed tool vocabulary. The owner reads every step before a `changes` workflow can
be switched on, and nothing is cut.
"""

from __future__ import annotations

from pa.channel.card_parts import (
    Part,
    ValueSource,
    fixed_part,
    origin_of,
    quoted_part,
)
from pa.core.action_workflows import (
    ActionStep,
    ConstValue,
    InputRef,
    PickedRef,
    StepField,
    StoredActionWorkflow,
)

_ORIGIN = origin_of(ValueSource.LEARNED_WORKFLOW)


def awf_undo_parts(name: str) -> list[Part]:
    return [fixed_part("Undo workflow: "), quoted_part(name, _ORIGIN)]


def _step_parts(step: ActionStep) -> list[Part]:
    what = step.tool.value if step.tool else step.use.value if step.use else ""
    if step.pick is not None:
        what = f"pick from step {step.pick.from_step}"
    if step.stop is not None:
        what = f"stop before {step.stop.value}"
    parts = [fixed_part(f"{step.index} {step.kind.value} {what}".rstrip())]
    for name, binding in step.args.items():
        if isinstance(binding, ConstValue):
            parts += [fixed_part(f" {name}="), quoted_part(str(binding.value), _ORIGIN)]
        elif isinstance(binding, InputRef):
            parts.append(fixed_part(f" {name}=<{binding.name}>"))
        elif isinstance(binding, PickedRef):
            parts.append(fixed_part(f" {name}=item picked at step {binding.step}"))
        elif isinstance(binding, StepField):
            parts.append(fixed_part(f" {name}={binding.field.value} of step {binding.step}"))
    return parts


def awf_on_parts(stored: StoredActionWorkflow) -> list[Part]:
    wf = stored.workflow
    parts = [
        fixed_part("Switch on workflow "),
        quoted_part(wf.name, _ORIGIN),
        fixed_part(f" (version {wf.version}, {wf.effect_class.value}), goal: "),
        quoted_part(wf.use_when, _ORIGIN),
        fixed_part(", steps: "),
    ]
    for step in wf.steps:
        if step.index:
            parts.append(fixed_part("; "))
        parts += _step_parts(step)
    return parts
