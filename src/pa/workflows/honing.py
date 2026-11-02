"""Honing and drift healing on stored snapshots (D5.6c; AD-25 item 6, AD-26 items 6 and 7).

Everything here works on accessibility-snapshot text that an earlier replay stored; there is no
browser, no page and no URL. Three steps, each ending in a *candidate* that only the existing
owner approval (`WorkflowStore.approve`, by payload hash) can activate:

- `hone` replays a workflow against its stored snapshots in code. A step whose fingerprint still
  matches may get its locator ladder reordered so the rungs the snapshot confirms come first; a
  step with no fingerprint yet gets the one its snapshot gives. A step whose fingerprint no
  longer matches is *drift* and is left alone.
- `heal` re-labels only the changed region of a drifted fill step. Code lists the form fields
  that appeared in the changed lines as offers with invented IDs; the quarantined labeller
  (`Labeller`, implemented by `distill.LabelSession`) returns one offered ID per slot and nothing
  else. The new ladder is built from the offer, so no text of the page or the model becomes a
  step, a host or a template. A healed workflow must have exactly the old workflow's shape.
- `propose` stores the result as the next version, if the version it was honed from is still the
  approved one.

Honing is all-or-nothing: if any drifted step cannot be healed, or the labeller is refused or
over budget, no candidate is produced and the approved version keeps running (AD-26 item 6).
Page text is data: a name that looks like a link, or does not fit a locator, is dropped before
the labeller sees it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.workflows.distill import save_next_version
from pa.workflows.locators import named_digest, structural_digest
from pa.workflows.model import (
    ClickStep,
    ExtractListStep,
    FillStep,
    FingerprintState,
    Locator,
    LocatorKind,
    SelectStep,
    StepOutcome,
    Workflow,
    WorkflowState,
    parse_workflow,
)
from pa.workflows.store import StoredRun, StoredWorkflow, WorkflowStore
from pa.workflows.trace import ElementOffer, LabelKind, Labeller, is_linkish

MAX_REGION_CHARS = 20_000
MAX_REGION_LINES = 300
MAX_OFFERS = 12  # the labeller's prompt is small; more offers than this is a page, not a form
MAX_HEALED_STEPS = 3  # the labeller session allows three calls in all
MAX_SIGNAL_RUNS = 20
_LINE = re.compile(r'^\s*- ([a-z]+)(?: "((?:[^"\\]|\\.)*)")?')
_FORM_ROLES = frozenset({"textbox", "combobox"})
_HONED = (FillStep, SelectStep, ClickStep, ExtractListStep)


class StepVerdict(StrEnum):
    MATCH = "match"
    TIGHTENED = "tightened"  # ladder reordered and/or fingerprint recorded
    DRIFT = "drift"
    NO_SNAPSHOT = "no_snapshot"
    SKIPPED = "skipped"  # not signalled, or a step that has no fingerprint of its own


@dataclass(frozen=True, slots=True)
class StepSnapshot:
    """The region one step acted on, as an earlier replay stored it, and optionally the same
    region as it was when the version was approved (`baseline`), so only the change is offered."""

    step_index: int
    region: str
    baseline: str | None = None

    def __post_init__(self) -> None:
        for text in (self.region, self.baseline or ""):
            if len(text) > MAX_REGION_CHARS or text.count("\n") >= MAX_REGION_LINES:
                raise PaError(ErrorCategory.INVALID_INPUT, "a stored snapshot is too large")
        if self.step_index < 0:
            raise PaError(ErrorCategory.INVALID_INPUT, "a snapshot belongs to a step")


@dataclass(frozen=True, slots=True)
class DriftCase:
    step_index: int
    changed: tuple[str, ...]  # only the lines that were not in the baseline


@dataclass(frozen=True, slots=True)
class HonePlan:
    verdicts: tuple[StepVerdict, ...]
    steps: tuple[object, ...]  # the steps with tightening applied; drifted steps unchanged
    drifted: tuple[DriftCase, ...]

    @property
    def tightened(self) -> bool:
        return StepVerdict.TIGHTENED in self.verdicts


@dataclass(frozen=True, slots=True)
class HoneOutcome:
    """The result of honing: a candidate, or why there is none. `unhealed` and `failure` mean the
    approved version stays as it is."""

    verdicts: tuple[StepVerdict, ...]
    candidate: Workflow | None = None
    healed: tuple[int, ...] = ()
    unhealed: tuple[int, ...] = ()
    failure: ErrorCategory | None = None
    labeller_calls: int = 0
    flagged: int = 0  # page names refused because they looked like a link or did not fit


def _digest(step: object, text: str) -> str:
    return structural_digest(text) if isinstance(step, ExtractListStep) else named_digest(text)


def _lines(text: str) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = []
    for raw in text.splitlines():
        match = _LINE.match(raw)
        if match is not None:
            name = match.group(2)
            out.append((match.group(1), None if name is None else name.replace('\\"', '"')))
    return out


def _confirms(spec: Locator, lines: Sequence[tuple[str, str | None]]) -> bool:
    """Whether the snapshot shows what an accessibility-based rung looks for. Rungs that a
    snapshot cannot show (CSS, test ID, text) are never confirmed and never dropped."""
    if spec.kind is LocatorKind.ROLE:
        return (spec.value, spec.name) in lines
    if spec.kind is LocatorKind.LABEL:
        return any(role in _FORM_ROLES and name == spec.value for role, name in lines)
    return False


def _tightened(step: object, region: str) -> object:
    """The step with confirmed rungs first (stable) and a fingerprint if it had none."""
    if not isinstance(step, _HONED):
        return step
    updates: dict[str, object] = {}
    if step.fingerprint is None:
        updates["fingerprint"] = _digest(step, region)
    ladder = step.container_locators if isinstance(step, ExtractListStep) else step.locators
    lines = _lines(region)
    ordered = tuple(
        sorted(ladder, key=lambda spec: 0 if _confirms(spec, lines) else 1)
    )  # sorted() is stable
    if ordered != ladder:
        updates["container_locators" if isinstance(step, ExtractListStep) else "locators"] = ordered
    return step.model_copy(update=updates) if updates else step


def changed_lines(snapshot: StepSnapshot) -> tuple[str, ...]:
    before = set(snapshot.baseline.splitlines()) if snapshot.baseline else set()
    return tuple(
        line for line in snapshot.region.splitlines() if line not in before and line.strip()
    )


def hone(
    workflow: Workflow,
    snapshots: Iterable[StepSnapshot],
    *,
    only: frozenset[int] | None = None,
) -> HonePlan:
    """Check each step against its stored snapshot. `only` limits the work to signalled steps."""
    by_index = {snap.step_index: snap for snap in snapshots}
    if any(index >= len(workflow.steps) for index in by_index):
        raise PaError(ErrorCategory.INVALID_INPUT, "a snapshot names a step the workflow lacks")
    verdicts: list[StepVerdict] = []
    steps: list[object] = []
    drifted: list[DriftCase] = []
    for index, step in enumerate(workflow.steps):
        snap = by_index.get(index)
        if not isinstance(step, _HONED) or (only is not None and index not in only):
            verdicts.append(StepVerdict.SKIPPED)
            steps.append(step)
        elif snap is None:
            verdicts.append(StepVerdict.NO_SNAPSHOT)
            steps.append(step)
        elif step.fingerprint is not None and step.fingerprint != _digest(step, snap.region):
            verdicts.append(StepVerdict.DRIFT)
            steps.append(step)
            drifted.append(DriftCase(index, changed_lines(snap)))
        else:
            better = _tightened(step, snap.region)
            verdicts.append(StepVerdict.MATCH if better == step else StepVerdict.TIGHTENED)
            steps.append(better)
    return HonePlan(tuple(verdicts), tuple(steps), tuple(drifted))


# --- Drift healing ------------------------------------------------------------------------------


def offers_from(changed: Iterable[str]) -> tuple[tuple[ElementOffer, ...], int]:
    """Form fields in the changed lines, as offers with invented IDs. Returns the offers and how
    many names were refused. A ladder is built by code from the role and name."""
    offers: list[ElementOffer] = []
    flagged = 0
    for role, name in _lines("\n".join(changed)):
        if role not in _FORM_ROLES or not name:
            continue
        if is_linkish(name):
            flagged += 1
            continue
        try:
            ladder = (
                Locator(kind=LocatorKind.ROLE, value=role, name=name),
                Locator(kind=LocatorKind.LABEL, value=name),
            )
        except ValueError:  # control characters, too long: not a name a locator can carry
            flagged += 1
            continue
        if len(offers) < MAX_OFFERS:
            offers.append(
                ElementOffer(
                    element_id=f"i{len(offers) + 1}",
                    tag=role,
                    classes=(),
                    testid=None,
                    parent=None,
                    source="text",
                    attribute=None,
                    sample=name[:60],
                    ladder=ladder,
                )
            )
    return tuple(offers), flagged


def same_shape(old: Workflow, new: Workflow) -> bool:
    """A healed workflow differs from its parent in locators and fingerprints only: the same
    operations, hosts, templates, fields and values. Anything else is refused."""
    if len(old.steps) != len(new.steps):
        return False
    base = {"version", "parent_version", "steps"}
    if old.model_dump(exclude=base) != new.model_dump(exclude=base):
        return False
    skip = {"locators", "fingerprint", "container_locators"}
    return all(
        a.model_dump(exclude=skip) == b.model_dump(exclude=skip)
        for a, b in zip(old.steps, new.steps, strict=True)
    )


async def heal(
    workflow: Workflow,
    plan: HonePlan,
    snapshots: Iterable[StepSnapshot],
    labeller: Labeller,
) -> HoneOutcome:
    """Turn a plan into a candidate: tightening plus a re-labelled ladder for each drifted fill
    step. All or nothing: one step that cannot be healed leaves no candidate."""
    by_index = {snap.step_index: snap for snap in snapshots}
    steps = list(plan.steps)
    healed: list[int] = []
    unhealed: list[int] = []
    flagged = 0
    failure: ErrorCategory | None = None
    for case in plan.drifted:
        step = steps[case.step_index]
        offers, refused = offers_from(case.changed)
        flagged += refused
        if not isinstance(step, FillStep) or not offers or len(healed) >= MAX_HEALED_STEPS:
            unhealed.append(case.step_index)  # only a fill step has a region the labeller can read
            continue
        try:
            chosen = await labeller.label(LabelKind.FORM, [step.input_field], offers)
        except PaError as exc:
            failure = exc.category
            unhealed.append(case.step_index)
            break
        offer = next((o for o in offers if o.element_id == chosen.get(step.input_field)), None)
        if offer is None:  # the labeller checks this; code does not trust that it did
            failure = ErrorCategory.VERIFIER_FAILED
            unhealed.append(case.step_index)
            break
        region = by_index[case.step_index].region
        steps[case.step_index] = step.model_copy(
            update={"locators": offer.ladder, "fingerprint": named_digest(region)}
        )
        healed.append(case.step_index)
    calls = labeller.usage.calls
    if unhealed or failure is not None:
        return HoneOutcome(
            plan.verdicts, None, tuple(healed), tuple(unhealed), failure, calls, flagged
        )
    if not healed and not plan.tightened:
        return HoneOutcome(plan.verdicts, None, (), (), None, calls, flagged)
    try:
        candidate = parse_workflow(
            workflow.model_copy(
                update={
                    "version": workflow.version + 1,
                    "parent_version": workflow.version,
                    "steps": tuple(steps),
                }
            ).model_dump(mode="json")
        )
    except PaError:
        return HoneOutcome(
            plan.verdicts, None, tuple(healed), (), ErrorCategory.VERIFIER_FAILED, calls, flagged
        )
    if not same_shape(workflow, candidate):
        return HoneOutcome(
            plan.verdicts, None, tuple(healed), (), ErrorCategory.VERIFIER_FAILED, calls, flagged
        )
    return HoneOutcome(plan.verdicts, candidate, tuple(healed), (), None, calls, flagged)


def propose(
    workflows: WorkflowStore,
    ctx: TrustedContext,
    parent: StoredWorkflow,
    outcome: HoneOutcome,
) -> StoredWorkflow | None:
    """Store the candidate as the next version. Nothing is activated: the owner approves it by
    its payload hash through the usual path. A candidate honed from a version that is no longer
    the approved one is stale and is refused."""
    if outcome.candidate is None:
        return None
    current = [
        v
        for v in workflows.versions(ctx, parent.workflow.workflow_id)
        if v.state is WorkflowState.APPROVED
    ]
    if not current or current[0].workflow.version != parent.workflow.version:
        raise PaError(ErrorCategory.STALE_REVISION, "the version that was honed is no longer live")
    stored, _existing = save_next_version(workflows, ctx, outcome.candidate)
    return stored


# --- Signals ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HoneSignals:
    steps: frozenset[int] = frozenset()
    reasons: dict[int, set[str]] = field(default_factory=dict[int, set[str]])


def signals_from_runs(
    workflow: Workflow, runs: Iterable[StoredRun], *, limit: int = MAX_SIGNAL_RUNS
) -> HoneSignals:
    """Which steps to hone, from what recent runs of this exact version already recorded: a
    fingerprint drift, a fallback locator (rung above zero) or a failed step. Run rows hold no
    page text, only these closed values."""
    reasons: dict[int, set[str]] = {}
    recent = [run for run in runs if run.version == workflow.version][-limit:]
    for run in recent:
        try:
            raw = json.loads(run.step_outcomes_json)
            outcomes = [StepOutcome.model_validate(item) for item in raw]
        except (ValueError, TypeError):
            continue
        for outcome in outcomes:
            if outcome.via is not None or outcome.index >= len(workflow.steps):
                continue  # a fragment's step is not this workflow's step
            if outcome.fingerprint is FingerprintState.DRIFT:
                reasons.setdefault(outcome.index, set()).add("drift")
            if outcome.rung:
                reasons.setdefault(outcome.index, set()).add("fallback_locator")
            if not outcome.ok:
                kind = outcome.category.value if outcome.category else "failed"
                reasons.setdefault(outcome.index, set()).add(kind)
    return HoneSignals(frozenset(reasons), reasons)
