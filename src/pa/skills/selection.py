"""Deterministic procedure selection, prompt loading and typed behaviour (D7.4; plan 3.6).

Selection runs during ordinary intake with no model call: the pinned versions' structured
preconditions are matched against public observations of the obligation only. Loading goes
through R1's `SkillContext`, and a body is marked admitted only after the caller's prompt budget
accepted it. `apply_procedure` is where a personal version changes a real decision: it narrows
the working windows of a schedule repair to the owner's preferred wall-clock window and never
widens them or touches fixed appointments.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import (
    Obligation,
    PreconditionField,
    RepairState,
    ScheduleRepairRequest,
    ScheduleRepairResult,
    ScheduleWindow,
    SkillManifest,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillVersion,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.obligations.planning import repair_schedule
from pa.skills.context import SkillContext, SkillView
from pa.skills.registry import SkillRegistry

# Window arithmetic is on the owner's Brussels wall clock; zoneinfo (with tzdata on Windows)
# resolves the 25 hour day on 25 Oct 2026 correctly.
BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
MAX_WORKING_WINDOWS = 16


@dataclass(frozen=True, slots=True)
class Selection:
    """The procedure chosen for one obligation, or an abstention (`name is None`)."""

    name: str | None
    version: str | None
    fallback: bool
    reason: str


def observations(obligation: Obligation) -> dict[PreconditionField, str]:
    """The only facts a precondition may read; never hidden evaluator tags."""
    due = obligation.due
    if due.start is not None or due.end is not None:
        precision = "instant"
    elif due.start_day is not None or due.end_day is not None:
        precision = "date"
    else:
        precision = "unknown"
    return {
        PreconditionField.OBLIGATION_KIND: obligation.kind.value,
        PreconditionField.OBLIGATION_STATE: obligation.state.value,
        PreconditionField.DUE_PRECISION: precision,
        PreconditionField.TENTATIVE: "true" if obligation.tentative else "false",
    }


def matches(manifest: SkillManifest, seen: dict[PreconditionField, str]) -> bool:
    return all(seen[p.field] in p.allowed for p in manifest.preconditions)


def select_procedure(
    registry: SkillRegistry, ctx: TrustedContext, episode_id: str, obligation: Obligation
) -> Selection:
    """Choose among this episode's pinned versions only: learned, then authored, then by name.

    Another owner's skill is never visible here because the pins are this owner's, and an
    unpinned version (for instance one activated after the episode began) is never considered.
    """
    if obligation.owner_id != ctx.owner_id:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "obligation belongs to another owner")
    seen = observations(obligation)
    candidates = [
        item
        for item in registry.episode_skills(ctx, episode_id).versions
        if item.manifest.provenance.origin in (SkillOrigin.LEARNED, SkillOrigin.AUTHORED)
        and matches(item.manifest, seen)
    ]
    if not candidates:
        return Selection(None, None, False, "no pinned procedure matches this obligation")
    candidates.sort(
        key=lambda item: (
            item.manifest.provenance.origin is not SkillOrigin.LEARNED,
            item.manifest.name,
        )
    )
    chosen = candidates[0].manifest
    learned = chosen.provenance.origin is SkillOrigin.LEARNED
    return Selection(
        chosen.name,
        chosen.version,
        not learned,
        "matching learned version" if learned else "matching authored version (fallback)",
    )


def load_for_prompt(
    skill_context: SkillContext, name: str, admit: Callable[[str], bool]
) -> SkillView:
    """Read a body and acknowledge it only if the prompt builder admitted the full text.

    A rejected admission leaves the body loadable in full next time; a repeat after an
    acknowledged load is a stub until `reset_context()` (prune or rebuild) clears the memory.
    """
    view = skill_context.load(name)
    if view.content is not None and admit(view.content):
        skill_context.mark_admitted(view)
    return view


def preferred_window(manifest: SkillManifest) -> SkillParameter | None:
    for parameter in manifest.parameters:
        if parameter.name is SkillParameterName.PREFERRED_LOCAL_WINDOW:
            return parameter
    return None


def _local(day: date, clock_text: str) -> datetime:
    hour, minute = clock_text.split(":")
    return datetime.combine(day, time(int(hour), int(minute)), tzinfo=BRUSSELS).astimezone(UTC)


def preferred_windows_within(value: str, window: ScheduleWindow) -> tuple[ScheduleWindow, ...]:
    """`HH:MM-HH:MM` on each Brussels day the window touches, clipped to the window."""
    start_text, end_text = value.split("-")
    first = window.start.astimezone(BRUSSELS).date()
    last = window.end.astimezone(BRUSSELS).date()
    found: list[ScheduleWindow] = []
    day = first
    while day <= last:
        start = max(window.start, _local(day, start_text))
        end = min(window.end, _local(day, end_text))
        if start < end:
            found.append(ScheduleWindow(start=start, end=end, source_zone=window.source_zone))
        day += timedelta(days=1)
    return tuple(found)


def apply_procedure(version: SkillVersion, request: ScheduleRepairRequest) -> ScheduleRepairRequest:
    """Narrow the repair's working windows to the version's preferred window.

    Never widens, never changes `fixed`. With no parameter, or when the preference leaves no
    legal time, the very same request comes back (an empty intersection must not drop legality);
    the caller can detect that with `is`. A caller that repairs the schedule should use
    `repair_with_procedure`, which also keeps a narrowed-but-booked window from blocking.
    """
    parameter = preferred_window(version.manifest)
    if parameter is None:
        return request
    narrowed = sorted(
        (
            part
            for window in request.working_windows
            for part in preferred_windows_within(parameter.value, window)
        ),
        key=lambda part: (part.start, part.end),
    )
    if not narrowed:
        return request
    return request.model_copy(update={"working_windows": tuple(narrowed[:MAX_WORKING_WINDOWS])})


@dataclass(frozen=True, slots=True)
class ProcedureRepair:
    """A repair under a procedure. `preference_not_met` means the owner's preferred window could
    not be honoured and `result` is the repair of the original, unnarrowed request."""

    result: ScheduleRepairResult
    preference_not_met: bool


def repair_with_procedure(
    ctx: TrustedContext, version: SkillVersion, request: ScheduleRepairRequest
) -> ProcedureRepair:
    """Repair the schedule preferring the version's window, never blocking because of it.

    A preference is soft: when the narrowed windows are empty or leave no legal slot, the
    original request is repaired instead (so a legal slot that exists without the procedure is
    not lost) and the outcome says the preference was not met.
    """
    has_preference = preferred_window(version.manifest) is not None
    narrowed = apply_procedure(version, request)
    if narrowed is request:
        return ProcedureRepair(repair_schedule(ctx, request), preference_not_met=has_preference)
    result = repair_schedule(ctx, narrowed)
    if result.state is RepairState.BLOCKED:
        return ProcedureRepair(repair_schedule(ctx, request), preference_not_met=True)
    return ProcedureRepair(result, preference_not_met=False)
