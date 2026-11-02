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

- `replay` checks a finished candidate against the same stored regions in code, before it is
  stored: a step whose fingerprint does not match its region, or whose accessibility rungs the
  region confirms none of, fails it, and a candidate that fails is not proposed.

Healing reaches fill, select, click and visible `wait_for` steps: for the last three the labeller
chooses a control among the named elements of the changed lines (`LabelKind.CONTROL`), with the
same offered-ID rule. `extract_list` stays out on purpose: its region is result data (prices and
times, not a target) and its field bindings are chosen from DOM analysis (`trace.py`), which an
accessibility snapshot cannot give; `assert` stays out because relaxing a safety check is not
something to re-label automatically.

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

from pydantic import BaseModel

from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.workflows.distill import save_next_version
from pa.workflows.locators import named_digest, structural_digest
from pa.workflows.model import (
    ROLES,
    ClickStep,
    ExtractListStep,
    FillStep,
    FingerprintState,
    Locator,
    LocatorKind,
    PostconditionKind,
    SelectStep,
    StepOutcome,
    UseStep,
    WaitForStep,
    Workflow,
    WorkflowState,
    parse_workflow,
)
from pa.workflows.store import StoredRegion, StoredRun, StoredWorkflow, WorkflowStore
from pa.workflows.trace import ElementOffer, LabelKind, Labeller, is_linkish, sanitize_sample

MAX_REGION_CHARS = 20_000
MAX_REGION_LINES = 300
MAX_OFFERS = 12  # the labeller's prompt is small; more offers than this is a page, not a form
MAX_HEALED_STEPS = 3  # the labeller session allows three calls in all
MAX_SIGNAL_RUNS = 20
_LINE = re.compile(r'^\s*- ([a-z]+)(?: "((?:[^"\\]|\\.)*)")?')
_FORM_ROLES = frozenset({"textbox", "combobox"})
_CLICK_ROLES = frozenset({"button", "link", "checkbox", "radio"})
_SELECT_ROLES = frozenset({"combobox"})
_HONED = (FillStep, SelectStep, ClickStep, WaitForStep, ExtractListStep)
_STRUCTURAL = (ExtractListStep, WaitForStep)  # regions of data or of a postcondition: no names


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
    replay_failed: tuple[int, ...] = ()  # steps whose stored region the candidate does not fit


def _digest(step: object, text: str) -> str:
    return structural_digest(text) if isinstance(step, _STRUCTURAL) else named_digest(text)


def _ladder_of(step: object) -> tuple[Locator, ...]:
    if isinstance(step, ExtractListStep):
        return step.container_locators
    if isinstance(step, WaitForStep):
        return step.postcondition.locators
    if isinstance(step, FillStep | SelectStep | ClickStep):
        return step.locators
    raise PaError(ErrorCategory.INVALID_INPUT, "this step has no locator ladder")


def _relocated(step: object, ladder: tuple[Locator, ...], fingerprint: str | None) -> object:
    """The step with another ladder (and fingerprint); nothing else about it changes."""
    if isinstance(step, ExtractListStep):
        return step.model_copy(update={"container_locators": ladder, "fingerprint": fingerprint})
    if isinstance(step, WaitForStep):
        condition = step.postcondition.model_copy(update={"locators": ladder})
        return step.model_copy(update={"postcondition": condition, "fingerprint": fingerprint})
    if isinstance(step, FillStep | SelectStep | ClickStep):
        return step.model_copy(update={"locators": ladder, "fingerprint": fingerprint})
    raise PaError(ErrorCategory.INVALID_INPUT, "this step has no locator ladder")


def direct_steps(workflow: Workflow) -> int:
    """How many leading steps run at their own position. A `use` step expands to the fragment's
    steps, so positions recorded by a run only equal workflow positions before the first one."""
    return next(
        (i for i, step in enumerate(workflow.steps) if isinstance(step, UseStep)),
        len(workflow.steps),
    )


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
    fingerprint = step.fingerprint if step.fingerprint is not None else _digest(step, region)
    ladder = _ladder_of(step)
    lines = _lines(region)
    ordered = tuple(
        sorted(ladder, key=lambda spec: 0 if _confirms(spec, lines) else 1)
    )  # sorted() is stable
    if ordered == ladder and fingerprint == step.fingerprint:
        return step
    return _relocated(step, ordered, fingerprint)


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


def offers_from(
    changed: Iterable[str],
    roles: frozenset[str] = _FORM_ROLES,
    *,
    labelled: bool = True,
) -> tuple[tuple[ElementOffer, ...], int]:
    """Named elements of the given roles in the changed lines, as offers with invented IDs.
    Returns the offers and how many names were refused. A ladder is built by code from the role
    and name (plus a label rung for a form field, `labelled`); no page text becomes anything
    else."""
    offers: list[ElementOffer] = []
    flagged = 0
    for role, name in _lines("\n".join(changed)):
        if role not in roles or role not in ROLES or not name:
            continue
        if is_linkish(name):
            flagged += 1
            continue
        try:
            ladder = (Locator(kind=LocatorKind.ROLE, value=role, name=name),)
            if labelled:
                ladder += (Locator(kind=LocatorKind.LABEL, value=name),)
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
                    sample=sanitize_sample(name),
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
        _without_ladders(a, skip) == _without_ladders(b, skip)
        for a, b in zip(old.steps, new.steps, strict=True)
    )


def _without_ladders(step: BaseModel, skip: set[str]) -> dict[str, object]:
    dumped: dict[str, object] = step.model_dump(exclude=skip)
    condition = dumped.get("postcondition")
    if isinstance(condition, dict):  # a wait_for keeps its kind and count, not its ladder
        dumped["postcondition"] = {k: v for k, v in condition.items() if k != "locators"}
    return dumped


@dataclass(frozen=True, slots=True)
class _Target:
    """What a drifted step can be re-labelled for: the offers' roles, the slot the labeller
    fills, whether a label rung is built, and the kind of labelling."""

    kind: LabelKind
    slot: str
    roles: frozenset[str]
    labelled: bool


def _target_of(step: object) -> _Target | None:
    if isinstance(step, FillStep):
        return _Target(LabelKind.FORM, step.input_field, _FORM_ROLES, True)
    if isinstance(step, SelectStep):
        return _Target(LabelKind.CONTROL, "select", _SELECT_ROLES, True)
    if isinstance(step, ClickStep):
        return _Target(LabelKind.CONTROL, "click", _CLICK_ROLES, False)
    if isinstance(step, WaitForStep) and step.postcondition.kind is PostconditionKind.VISIBLE:
        return _Target(LabelKind.CONTROL, "wait_for", ROLES, False)
    return None  # a count postcondition needs more than one match; extract and assert stay out


def replay(workflow: Workflow, snapshots: Iterable[StepSnapshot]) -> tuple[int, ...]:
    """The steps whose stored region the workflow does not fit; empty when it replays cleanly.

    Code only, on the regions an earlier run kept: a step's fingerprint must equal the digest of
    its region, and when the ladder has an accessibility rung (role or label) the region must
    confirm at least one. A ladder of CSS and test ID rungs cannot be shown by a snapshot and
    passes. This is not a live run; it is the cheapest proof that the candidate is about the page
    that was seen, and it keeps a candidate that fits no region from being proposed."""
    failed: list[int] = []
    for snap in snapshots:
        if snap.step_index >= len(workflow.steps):
            continue
        step = workflow.steps[snap.step_index]
        if not isinstance(step, _HONED):
            continue
        if step.fingerprint is not None and step.fingerprint != _digest(step, snap.region):
            failed.append(snap.step_index)
            continue
        ladder = _ladder_of(step)
        lines = _lines(snap.region)
        visible = [spec for spec in ladder if spec.kind in (LocatorKind.ROLE, LocatorKind.LABEL)]
        if visible and not any(_confirms(spec, lines) for spec in visible):
            failed.append(snap.step_index)
    return tuple(sorted(failed))


async def heal(
    workflow: Workflow,
    plan: HonePlan,
    snapshots: Iterable[StepSnapshot],
    labeller: Labeller,
) -> HoneOutcome:
    """Turn a plan into a candidate: tightening plus a re-labelled ladder for each drifted step
    that can be (fill, select, click, visible wait_for). All or nothing: one step that cannot be
    healed, or a candidate that does not replay on the stored regions, leaves no candidate."""
    snaps = tuple(snapshots)
    by_index = {snap.step_index: snap for snap in snaps}
    steps = list(plan.steps)
    healed: list[int] = []
    unhealed: list[int] = []
    flagged = 0
    failure: ErrorCategory | None = None
    for case in plan.drifted:
        step = steps[case.step_index]
        target = _target_of(step)
        offers, refused = (
            offers_from(case.changed, target.roles, labelled=target.labelled)
            if target is not None
            else ((), 0)
        )
        flagged += refused
        if target is None or not offers or len(healed) >= MAX_HEALED_STEPS:
            unhealed.append(case.step_index)  # no region the labeller can read for this step
            continue
        try:
            chosen = await labeller.label(target.kind, [target.slot], offers)
        except PaError as exc:
            failure = exc.category
            unhealed.append(case.step_index)
            break
        offer = next((o for o in offers if o.element_id == chosen.get(target.slot)), None)
        if offer is None:  # the labeller checks this; code does not trust that it did
            failure = ErrorCategory.VERIFIER_FAILED
            unhealed.append(case.step_index)
            break
        region = by_index[case.step_index].region
        steps[case.step_index] = _relocated(step, offer.ladder, _digest(step, region))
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
    misfit = replay(candidate, snaps)
    if misfit:
        return HoneOutcome(
            plan.verdicts,
            None,
            tuple(healed),
            (),
            ErrorCategory.VERIFIER_FAILED,
            calls,
            flagged,
            misfit,
        )
    return HoneOutcome(plan.verdicts, candidate, tuple(healed), (), None, calls, flagged)


def snapshots_of(workflow: Workflow, regions: Iterable[StoredRegion]) -> tuple[StepSnapshot, ...]:
    """One `StepSnapshot` per step: its newest stored region, and, if the newest one drifted,
    the newest region that matched the fingerprint as the baseline (so only what changed is
    offered). Regions of steps after a `use` step are left out: a run's positions are the
    flattened plan's and no longer equal the workflow's."""
    limit = direct_steps(workflow)
    newest: dict[int, StoredRegion] = {}
    matched: dict[int, StoredRegion] = {}
    for region in regions:  # oldest first
        if region.step_index >= limit:
            continue
        newest[region.step_index] = region
        if region.fingerprint_state is FingerprintState.MATCH:
            matched[region.step_index] = region
    out: list[StepSnapshot] = []
    for index, latest in sorted(newest.items()):
        base = matched.get(index)
        baseline = None if base is None or base is latest else base.region
        try:
            out.append(StepSnapshot(index, latest.region, baseline))
        except PaError:
            continue  # over the size caps: this step is simply not honed
    return tuple(out)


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
    stored, existing = save_next_version(workflows, ctx, outcome.candidate)
    if not existing:
        workflows.record_origin(
            ctx, stored.workflow.workflow_id, stored.workflow.version, outcome.healed
        )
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
            if outcome.via is not None or outcome.index >= direct_steps(workflow):
                continue  # a fragment's step, or a position shifted by one, is not this step's
            if outcome.fingerprint is FingerprintState.DRIFT:
                reasons.setdefault(outcome.index, set()).add("drift")
            if outcome.rung:
                reasons.setdefault(outcome.index, set()).add("fallback_locator")
            if not outcome.ok:
                kind = outcome.category.value if outcome.category else "failed"
                reasons.setdefault(outcome.index, set()).add(kind)
    return HoneSignals(frozenset(reasons), reasons)
