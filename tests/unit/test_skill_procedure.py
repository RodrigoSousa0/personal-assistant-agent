"""Typed behaviour, display qualifiers and prompt loading of personal procedures (no database)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from pa.core.canonical import payload_hash
from pa.core.ids import EventId, FactId, ObligationId, OwnerId
from pa.core.models import (
    EvidenceRef,
    FixedAppointment,
    PreconditionField,
    RepairState,
    RuntimeMode,
    ScheduleRepairRequest,
    ScheduleWindow,
    SkillManifest,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillPersonalization,
    SkillPrecondition,
    SkillProvenance,
    SkillVersion,
    SkillVersionState,
    TrustedChannel,
    issue_trusted_context,
)
from pa.obligations.planning import repair_schedule
from pa.skills.context import PinnedSkill, SkillContext
from pa.skills.registry import render_catalog_line
from pa.skills.selection import apply_procedure, load_for_prompt

OWNER = OwnerId("owner_procedure")
NOW = datetime(2026, 10, 25, 9, tzinfo=UTC)
BODY = "# Prepare\n\nSteps:\n- Read the deadline\n"


def utc(day: int, hour: int, minute: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def window(start: datetime, end: datetime) -> ScheduleWindow:
    return ScheduleWindow(start=start, end=end)


def version(
    window_value: str | None = "07:00-12:00",
    *,
    description: str = "Prepare a study slot before a deadline.",
    preconditions: tuple[SkillPrecondition, ...] | None = None,
) -> SkillVersion:
    parameters = (
        ()
        if window_value is None
        else (
            SkillParameter(
                name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
                value=window_value,
                source_fact_id=FactId("fact_synthetic"),
            ),
        )
    )
    manifest = SkillManifest(
        owner_id=OWNER,
        name="slot-prep",
        version="2",
        family="task-slot-preparation",
        description=description,
        preconditions=preconditions
        or (SkillPrecondition(field=PreconditionField.OBLIGATION_KIND, allowed=("deadline",)),),
        stop_conditions=("no legal slot",),
        parameters=parameters,
        body_sha256=hashlib.sha256(BODY.encode()).hexdigest(),
        personalization=SkillPersonalization(goal="study slots", rationale="owner correction"),
        provenance=SkillProvenance(origin=SkillOrigin.LEARNED, parent_version="1"),
    )
    return SkillVersion(
        manifest=manifest,
        body=BODY,
        state=SkillVersionState.VALIDATED,
        content_hash=payload_hash(manifest),
        created_at=NOW,
    )


def request(**changes: Any) -> ScheduleRepairRequest:
    fields: dict[str, Any] = dict(
        owner_id=OWNER,
        owner_epoch=1,
        block_id="block_study",
        obligation_id=ObligationId("obl_study"),
        obligation_revision=1,
        calendar_id="synthetic_calendar",
        provider_event_id="synthetic_block",
        expected_provider_revision="etag_fixture",
        current=window(utc(26, 12), utc(26, 13)),
        duration_minutes=60,
        # Monday 26 Oct 2026 is CET (UTC+1): 05:00Z-22:00Z is 06:00-23:00 local.
        working_windows=(window(utc(26, 5), utc(26, 22)),),
        not_before=utc(26, 5),
        due_at=utc(28, 17),
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_synthetic"),
                provider_id="synthetic",
                revision="1",
                span_start=0,
                span_end=9,
                observed_at=NOW,
            ),
        ),
    )
    fields.update(changes)
    return ScheduleRepairRequest(**fields)


def test_preferred_window_narrows_working_windows_to_the_intersection() -> None:
    narrowed = apply_procedure(version("07:00-12:00"), request())
    assert narrowed.working_windows == (window(utc(26, 6), utc(26, 11)),)
    other = apply_procedure(version("18:00-22:00"), request())
    assert other.working_windows == (window(utc(26, 17), utc(26, 21)),)


def test_a_preference_never_widens_a_smaller_working_window() -> None:
    # 09:00-10:30 local sits inside 07:00-12:00; the result is the working window, not the
    # preferred one.
    small = request(working_windows=(window(utc(26, 8), utc(26, 9, 30)),))
    assert apply_procedure(version("07:00-12:00"), small).working_windows == small.working_windows
    # A window straddling the preferred end is clipped, never extended.
    straddle = request(working_windows=(window(utc(26, 9), utc(26, 15)),))
    assert apply_procedure(version("07:00-12:00"), straddle).working_windows == (
        window(utc(26, 9), utc(26, 11)),
    )


def test_fixed_appointments_and_every_other_field_are_untouched() -> None:
    appointment = FixedAppointment(
        appointment_id="fixed_one",
        revision="r1",
        window=window(utc(26, 6), utc(26, 7)),
        evidence=request().evidence,
    )
    original = request(fixed=(appointment,))
    narrowed = apply_procedure(version(), original)
    assert narrowed.fixed == (appointment,)
    assert narrowed.model_copy(update={"working_windows": original.working_windows}) == original


def test_without_a_parameter_the_same_request_comes_back() -> None:
    original = request()
    assert apply_procedure(version(None), original) is original


def test_an_empty_intersection_keeps_the_request_so_legality_is_not_dropped() -> None:
    evening_only = request(working_windows=(window(utc(26, 16), utc(26, 20)),))
    assert apply_procedure(version("07:00-12:00"), evening_only) is evening_only


def test_windows_are_computed_on_the_brussels_wall_clock_across_the_autumn_change() -> None:
    # Sunday 25 Oct 2026 has 25 hours: 00:00 CEST (22:00Z the day before) to 24:00 CET (23:00Z).
    day = window(utc(24, 22), utc(25, 23))
    original = request(working_windows=(day,), not_before=day.start, due_at=day.end)
    evening = apply_procedure(version("18:00-22:00"), original)
    assert evening.working_windows == (window(utc(25, 17), utc(25, 21)),)
    morning = apply_procedure(version("07:00-12:00"), original)
    assert morning.working_windows == (window(utc(25, 6), utc(25, 11)),)
    # 00:00-04:00 local spans the repeated hour: five elapsed hours, not four.
    night = apply_procedure(version("00:00-04:00"), original)
    assert night.working_windows == (window(utc(24, 22), utc(25, 3)),)


def test_the_same_deadline_request_gets_different_repaired_slots_per_preference() -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    original = request()
    plain = repair_schedule(ctx, apply_procedure(version(None), original))
    assert plain.state is RepairState.PRESERVED  # 13:00 local is legal without a preference
    morning = repair_schedule(ctx, apply_procedure(version("07:00-12:00"), original))
    evening = repair_schedule(ctx, apply_procedure(version("18:00-22:00"), original))
    assert morning.slot == window(utc(26, 6), utc(26, 7))
    assert evening.slot == window(utc(26, 17), utc(26, 18))


def test_a_qualifier_after_character_sixty_survives_in_the_rendered_catalog_line() -> None:
    description = (
        "Prepare a study slot for the owner from the calendar and the notes, "
        "only when the deadline has an exact date"
    )
    assert description.index("only when") > 60
    skill = version(
        description=description,
        preconditions=(
            SkillPrecondition(field=PreconditionField.DUE_PRECISION, allowed=("date",)),
            SkillPrecondition(field=PreconditionField.TENTATIVE, allowed=("false",)),
        ),
    )
    pin = PinnedSkill(
        owner_id=OWNER,
        name="slot-prep",
        version="2",
        description=description,
        body=BODY,
        sha256=skill.manifest.body_sha256,
    )
    compact = SkillContext(OWNER, "episode_a", [pin]).index()[0].description
    assert compact.endswith("...") and "exact date" not in compact
    line = render_catalog_line(compact, skill)
    assert line == f"slot-prep@2: {compact} [when due_precision=date; tentative=false]"


def pinned_context() -> SkillContext:
    pin = PinnedSkill(
        owner_id=OWNER,
        name="slot-prep",
        version="2",
        description="Prepare a study slot",
        body=BODY,
        sha256=hashlib.sha256(BODY.encode()).hexdigest(),
    )
    return SkillContext(OWNER, "episode_a", [pin])


def test_a_rejected_admission_stays_loadable_in_full() -> None:
    context = pinned_context()
    offered: list[str] = []

    def too_big(content: str) -> bool:
        offered.append(content)
        return False

    first = load_for_prompt(context, "slot-prep", too_big)
    assert first.content == BODY and offered == [BODY]
    again = load_for_prompt(context, "slot-prep", lambda content: True)
    assert again.content == BODY and not again.unchanged


def test_an_acknowledged_load_is_a_stub_until_the_context_is_reset() -> None:
    context = pinned_context()
    assert load_for_prompt(context, "slot-prep", lambda content: True).content == BODY
    asked: list[str] = []

    def never(content: str) -> bool:
        asked.append(content)
        return True

    repeat = load_for_prompt(context, "slot-prep", never)
    assert repeat.content is None and repeat.unchanged
    assert asked == []  # a stub is never offered for admission


def test_after_a_context_reset_the_full_body_is_returned_again() -> None:
    context = pinned_context()
    load_for_prompt(context, "slot-prep", lambda content: True)
    context.reset_context()
    reloaded = load_for_prompt(context, "slot-prep", lambda content: True)
    assert reloaded.content == BODY and not reloaded.unchanged


def test_loading_an_unpinned_name_is_an_error_not_a_discovery() -> None:
    with pytest.raises(KeyError):
        load_for_prompt(pinned_context(), "other-skill", lambda content: True)
