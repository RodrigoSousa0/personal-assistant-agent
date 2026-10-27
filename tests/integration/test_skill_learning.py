"""Learning events, coalesced reviews, the restricted generator, validation and the full loop."""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import timedelta
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.wrapper import WrapperModel

from pa.core.ids import EventId, FactId, OwnerId
from pa.core.models import (
    CapabilityId,
    FeedbackKind,
    LearningEvent,
    LearningEventKind,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillVersion,
    SkillVersionState,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.runs import EpisodeRepository
from pa.memory.feedback import FeedbackService
from pa.obligations.planning import repair_schedule
from pa.skills.learning import LearningService, ReviewOutcome, ReviewStatus
from pa.skills.registry import LearningMode
from pa.skills.selection import apply_procedure, select_procedure
from tests.integration import skill_support as support
from tests.integration.skill_support import (
    BASE_BODY,
    FAMILY,
    NOW,
    OWNER_A,
    OWNER_B,
    PERSONAS,
    SKILL,
    Correction,
    Script,
    World,
    draft_json,
    fixture_ctx,
    worker_ctx,
)

world = support.world


def event(
    owner: OwnerId,
    event_id: str,
    trace: EventId,
    *,
    family: str = FAMILY,
    kind: LearningEventKind = LearningEventKind.VERIFIED_SUCCESS,
    feedback_key: str | None = None,
) -> LearningEvent:
    return LearningEvent(
        learning_event_id=event_id,
        owner_id=owner,
        family=family,
        kind=kind,
        trace_event_ids=(trace,),
        feedback_key=feedback_key,
        recorded_at=NOW,
    )


def rows(world: World, sql: str, *params: Any) -> list[sqlite3.Row]:
    with world.store.db.reader() as conn:
        return conn.execute(sql, params).fetchall()


def reviews(world: World, owner: OwnerId) -> list[sqlite3.Row]:
    return rows(
        world,
        "SELECT * FROM skill_reviews WHERE owner_id = ? ORDER BY first_enqueued_at, rowid",
        owner,
    )


def sequence_numbers(world: World, owner: OwnerId) -> list[int]:
    found = rows(world, "SELECT seq FROM learning_events WHERE owner_id = ? ORDER BY seq", owner)
    return [row["seq"] for row in found]


def prepare(
    world: World,
    owner: OwnerId,
    *,
    auto: bool = False,
    window: str = "07:00-12:00",
    tag: str = "",
) -> tuple[SkillVersion, Correction, Correction]:
    """Development policy, an active authored parent, and two owner corrections."""
    world.enable(owner, auto=auto)
    parent = world.install(owner)
    timing = world.correction(
        owner, f"window{tag}", "timing.study_window", window, FeedbackKind.TIMING
    )
    style = world.correction(
        owner, f"style{tag}", "style.reply_length", "short", FeedbackKind.STYLE
    )
    return parent, timing, style


async def run_review(world: World, owner: OwnerId, script: Script) -> ReviewOutcome:
    return await world.learning.process_next_review(worker_ctx(owner), script.model, "worker_one")


def learned_versions(world: World, owner: OwnerId) -> list[SkillVersion]:
    return [
        v
        for v in world.registry.list_versions(fixture_ctx(owner), family=FAMILY)
        if v.manifest.provenance.origin is SkillOrigin.LEARNED
    ]


# --- D7.2 recording ------------------------------------------------------------------------


def test_a_lesson_is_idempotent_and_must_name_a_real_owner_feedback_receipt(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    made = world.correction(
        OWNER_A,
        "window",
        "timing.study_window",
        "07:00-12:00",
        FeedbackKind.TIMING,
        service=world.plain_feedback,
    )
    lesson = event(
        OWNER_A,
        "le_one",
        made.event_id,
        kind=LearningEventKind.OWNER_CORRECTION,
        feedback_key="feedback_window",
    )
    assert world.learning.record(ctx, lesson) is True
    assert world.learning.record(ctx, lesson) is False
    assert len(sequence_numbers(world, OWNER_A)) == 1
    assert len(reviews(world, OWNER_A)) == 1
    with pytest.raises(PaError, match="invalid_input"):
        world.learning.record(
            ctx,
            event(
                OWNER_A,
                "le_two",
                made.event_id,
                kind=LearningEventKind.OWNER_CORRECTION,
                feedback_key="feedback_that_never_happened",
            ),
        )
    with pytest.raises(PaError, match="invalid_input"):  # same id, other content
        world.learning.record(ctx, event(OWNER_A, "le_one", made.event_id))
    assert len(sequence_numbers(world, OWNER_A)) == 1


def test_a_lesson_needs_this_owners_retained_trace_events_and_this_owners_context(
    world: World,
) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    mine = world.event(OWNER_A, "mine")
    theirs = world.event(OWNER_B, "theirs")
    with pytest.raises(PaError, match="source_unavailable"):
        world.learning.record(ctx, event(OWNER_A, "le_x", theirs.source_event_id))
    with pytest.raises(PaError, match="source_unavailable"):
        world.learning.record(ctx, event(OWNER_A, "le_y", EventId("evt_unknown")))
    with pytest.raises(PaError, match="permission_denied"):
        world.learning.record(ctx, event(OWNER_B, "le_z", theirs.source_event_id))
    erase_event_body(world.store, ctx, mine.source_event_id)
    with pytest.raises(PaError, match="source_unavailable"):
        world.learning.record(ctx, event(OWNER_A, "le_w", mine.source_event_id))
    assert sequence_numbers(world, OWNER_A) == [] and reviews(world, OWNER_A) == []


def test_two_lessons_make_one_review_whose_watermark_is_the_second(world: World) -> None:
    _, first, second = prepare(world, OWNER_A)
    found = reviews(world, OWNER_A)
    seqs = sequence_numbers(world, OWNER_A)
    assert len(seqs) == 2 and len(found) == 1
    assert found[0]["state"] == "pending" and found[0]["high_watermark"] == seqs[1]
    assert found[0]["first_enqueued_at"] == "2026-10-25T09:00:00.000000Z"
    assert first.event_id != second.event_id


def test_a_lesson_for_another_family_does_not_touch_this_familys_review(world: World) -> None:
    _, first, _ = prepare(world, OWNER_A)
    before = reviews(world, OWNER_A)
    other = event(OWNER_A, "le_other", first.event_id, family="meeting-preparation")
    assert world.learning.record(fixture_ctx(OWNER_A), other) is True
    after = {r["family"]: r for r in reviews(world, OWNER_A)}
    assert set(after) == {FAMILY, "meeting-preparation"}
    assert tuple(after[FAMILY]) == tuple(before[0])


def test_a_burst_beyond_the_global_cap_is_stored_and_reported_never_dropped(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    ref = world.event(OWNER_A, "burst")
    for number in range(33):
        lesson = event(OWNER_A, f"le_{number}", ref.source_event_id, family=f"family-{number}")
        assert world.learning.record(ctx, lesson) is True
    assert len(sequence_numbers(world, OWNER_A)) == 33
    assert len(reviews(world, OWNER_A)) == 32
    assert world.learning.backlog(ctx) == ("le_32",)
    # A lesson for a family that already has a review still raises its watermark at the cap.
    world.learning.record(ctx, event(OWNER_A, "le_again", ref.source_event_id, family="family-0"))
    first = next(r for r in reviews(world, OWNER_A) if r["family"] == "family-0")
    assert first["high_watermark"] == sequence_numbers(world, OWNER_A)[-1]
    assert world.learning.backlog(ctx) == ("le_32",)


@pytest.mark.anyio
@pytest.mark.parametrize("mode", [None, LearningMode.FROZEN, LearningMode.PAUSED])
async def test_without_a_development_policy_lessons_are_stored_but_never_reviewed(
    world: World, mode: LearningMode | None
) -> None:
    if mode is not None:
        world.enable(OWNER_A, mode)
    ctx = fixture_ctx(OWNER_A)
    ref = world.event(OWNER_A, "policy")
    assert world.learning.record(ctx, event(OWNER_A, "le_policy", ref.source_event_id)) is True
    assert len(sequence_numbers(world, OWNER_A)) == 1
    assert reviews(world, OWNER_A) == []
    assert world.learning.backlog(ctx) == ("le_policy",)
    script = Script([draft_json()])
    outcome = await run_review(world, OWNER_A, script)
    assert outcome.status is ReviewStatus.IDLE and script.calls == []
    assert world.registry.catalog_revision(ctx) == 0


# --- D7.2 the feedback hook ----------------------------------------------------------------


def test_feedback_without_the_hook_records_no_lesson(world: World) -> None:
    world.enable(OWNER_A)
    world.correction(
        OWNER_A,
        "plain",
        "timing.study_window",
        "07:00-12:00",
        FeedbackKind.TIMING,
        service=world.plain_feedback,
    )
    assert sequence_numbers(world, OWNER_A) == [] and reviews(world, OWNER_A) == []


def test_style_timing_and_preference_feedback_queue_a_correction_lesson_once(
    world: World,
) -> None:
    world.enable(OWNER_A)
    for kind, predicate in (
        (FeedbackKind.TIMING, "timing.study_window"),
        (FeedbackKind.STYLE, "style.reply_length"),
        (FeedbackKind.PREFERENCE, "preference.study_place"),
    ):
        world.correction(OWNER_A, f"k_{kind.value}", predicate, "synthetic value", kind)
    world.correction(OWNER_A, "k_fact", "destination", "north", FeedbackKind.FACT)
    # A replayed command is recognised by the feedback service and by the lesson id.
    world.correction(
        OWNER_A, "k_timing", "timing.study_window", "synthetic value", FeedbackKind.TIMING
    )
    lessons = rows(
        world,
        "SELECT learning_event_id, family, kind, feedback_key FROM learning_events"
        " WHERE owner_id = ? ORDER BY seq",
        OWNER_A,
    )
    assert [tuple(r) for r in lessons] == [
        (f"correction:feedback_k_{name}", FAMILY, "owner_correction", f"feedback_k_{name}")
        for name in ("timing", "style", "preference")
    ]
    (review,) = reviews(world, OWNER_A)
    assert review["high_watermark"] == sequence_numbers(world, OWNER_A)[-1]


# --- D7.2 the restricted generator ---------------------------------------------------------


def episode_of(world: World, owner: OwnerId) -> Any:
    (row,) = rows(world, "SELECT episode_id FROM episodes WHERE owner_id = ?", owner)
    return row["episode_id"]


@pytest.mark.anyio
async def test_the_generator_stores_an_inactive_candidate_built_by_code(world: World) -> None:
    parent, timing, style = prepare(world, OWNER_A)
    fact_id = timing.receipt.fact.fact_id
    script = Script([draft_json(cited=[fact_id, "fact_not_in_input"])])
    outcome = await run_review(world, OWNER_A, script)
    assert outcome.status is ReviewStatus.CANDIDATE and outcome.model_calls == 1
    assert outcome.name == SKILL and outcome.version is not None
    assert outcome.version.startswith("l-") and len(script.calls) == 1
    ctx = fixture_ctx(OWNER_A)
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.CANDIDATE
    manifest = stored.manifest
    assert manifest.provenance.origin is SkillOrigin.LEARNED
    assert manifest.provenance.parent_version == "1"
    assert manifest.required_capabilities == ()
    assert manifest.preconditions == parent.manifest.preconditions
    assert manifest.family == FAMILY and manifest.description == parent.manifest.description
    (parameter,) = manifest.parameters
    assert (parameter.value, parameter.source_fact_id) == ("07:00-12:00", fact_id)
    personalization = manifest.personalization
    assert personalization is not None
    assert personalization.preference_fact_ids == (fact_id,)  # the uncited, unknown id is dropped
    assert set(personalization.trace_event_ids) == {timing.event_id, style.event_id}
    assert personalization.feedback_keys == ("feedback_window", "feedback_style")
    assert stored.body == (
        "# Prepare study slots in the preferred part of the day\n\nSteps:\n"
        "- Read the deadline and the calendar\n"
        "- Propose the earliest legal slot in the preferred part of the day\n\n"
        "Stop when:\n- No legal slot exists\n"
    )
    # Never activated from inside the generator.
    assert world.registry.active_version(ctx, SKILL) == "1"
    messages, info = script.calls[0]
    assert info.model_request_parameters.thinking is False
    assert info.model_settings["max_tokens"] == 512
    assert 0 < info.model_settings["timeout"] <= 60
    assert "07:00-12:00" in script.transcript and fact_id in script.transcript
    (review,) = reviews(world, OWNER_A)
    assert review["state"] == "succeeded" and review["lease_owner"] is None
    assert review["input_hash"].startswith("sha256:")
    assert messages  # the request really carried a prompt


@pytest.mark.anyio
async def test_a_review_only_runs_for_the_owner_whose_worker_asks(world: World) -> None:
    prepare(world, OWNER_A)
    script = Script([draft_json()])
    outcome = await run_review(world, OWNER_B, script)
    assert outcome.status is ReviewStatus.IDLE and script.calls == []
    assert reviews(world, OWNER_A)[0]["state"] == "pending"


@pytest.mark.anyio
async def test_unchanged_input_makes_no_model_call_and_stores_nothing(world: World) -> None:
    prepare(world, OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    first = await run_review(world, OWNER_A, Script([draft_json()]))
    assert first.status is ReviewStatus.CANDIDATE
    assert world.learning.requeue(ctx, FAMILY) is True
    silent = Script([AssertionError("the model must not be called for unchanged input")])
    again = await run_review(world, OWNER_A, silent)
    assert again.status is ReviewStatus.UNCHANGED and again.model_calls == 0
    assert silent.calls == []
    assert len(learned_versions(world, OWNER_A)) == 1
    states = [r["state"] for r in reviews(world, OWNER_A)]
    assert states == ["succeeded", "succeeded"]
    assert reviews(world, OWNER_A)[1]["outcome"] == "unchanged"


@pytest.mark.anyio
async def test_one_structured_output_repair_is_allowed_and_charged(
    world: World,
) -> None:
    prepare(world, OWNER_A)
    repaired = Script(["{}", draft_json()])
    outcome = await run_review(world, OWNER_A, repaired)
    assert outcome.status is ReviewStatus.CANDIDATE and outcome.model_calls == 2
    assert len(repaired.calls) == 2
    budget = EpisodeRepository(world.store.db).get(fixture_ctx(OWNER_A), episode_of(world, OWNER_A))
    assert budget is not None and (budget.calls_used, budget.repairs_used) == (2, 1)
    # The persisted episode carries the learning limits: two calls, one repair, one minute.
    (limits,) = rows(
        world,
        "SELECT max_calls, max_repairs, max_active_ms FROM episodes WHERE owner_id = ?",
        OWNER_A,
    )
    assert tuple(limits) == (2, 1, 60_000)


@pytest.mark.anyio
async def test_a_third_would_be_repair_stops_with_budget_exhausted_and_stores_nothing(
    world: World,
) -> None:
    prepare(world, OWNER_A)
    script = Script(["{}", "{}", draft_json()])
    outcome = await run_review(world, OWNER_A, script)
    assert outcome.status is ReviewStatus.FAILED and len(script.calls) == 2
    assert outcome.failure is not None
    assert outcome.failure.category is ErrorCategory.BUDGET_EXHAUSTED
    assert outcome.model_calls == 2
    assert learned_versions(world, OWNER_A) == []
    budget = EpisodeRepository(world.store.db).get(fixture_ctx(OWNER_A), episode_of(world, OWNER_A))
    assert budget is not None and (budget.calls_used, budget.repairs_used) == (2, 1)
    assert reviews(world, OWNER_A)[0]["state"] == "failed"
    # The failed review is closed: asking again makes no call.
    more = Script([draft_json()])
    assert (await run_review(world, OWNER_A, more)).status is ReviewStatus.IDLE
    assert more.calls == []


@pytest.mark.anyio
async def test_erasing_a_trace_source_while_the_model_runs_stores_no_candidate(
    world: World,
) -> None:
    _, timing, _ = prepare(world, OWNER_A)
    ctx = fixture_ctx(OWNER_A)

    def erase() -> None:
        erase_event_body(world.store, ctx, timing.event_id)

    outcome = await run_review(world, OWNER_A, Script([draft_json()], during=erase))
    assert outcome.status is ReviewStatus.DISCARDED and outcome.model_calls == 1
    assert "erased" in outcome.reason
    assert learned_versions(world, OWNER_A) == []
    assert reviews(world, OWNER_A)[0]["state"] == "cancelled"
    assert world.registry.active_version(ctx, SKILL) == "1"


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["lease", "policy"])
async def test_a_lost_lease_or_a_changed_policy_during_inference_discards_the_draft(
    world: World, change: str
) -> None:
    prepare(world, OWNER_A)

    def interfere() -> None:
        if change == "lease":
            world.clock.set_wall(NOW + timedelta(minutes=3))
        else:
            world.enable(OWNER_A, LearningMode.FROZEN)

    outcome = await run_review(world, OWNER_A, Script([draft_json()], during=interfere))
    assert outcome.status is ReviewStatus.DISCARDED
    assert learned_versions(world, OWNER_A) == []


@pytest.mark.anyio
async def test_active_time_used_up_during_inference_stops_before_publication(
    world: World,
) -> None:
    prepare(world, OWNER_A)

    def slow() -> None:
        world.clock.advance(timedelta(seconds=61))

    outcome = await run_review(world, OWNER_A, Script([draft_json()], during=slow))
    assert outcome.status is ReviewStatus.FAILED and outcome.failure is not None
    assert outcome.failure.category is ErrorCategory.BUDGET_EXHAUSTED
    assert learned_versions(world, OWNER_A) == []


@pytest.mark.anyio
async def test_a_lesson_that_arrives_during_a_review_gets_its_own_follow_up_review(
    world: World,
) -> None:
    _, timing, _ = prepare(world, OWNER_A)
    ctx = fixture_ctx(OWNER_A)

    def late() -> None:
        world.learning.record(ctx, event(OWNER_A, "le_late", timing.event_id))

    outcome = await run_review(world, OWNER_A, Script([draft_json()], during=late))
    assert outcome.status is ReviewStatus.CANDIDATE
    first, second = reviews(world, OWNER_A)
    assert (first["state"], second["state"]) == ("succeeded", "pending")
    seqs = sequence_numbers(world, OWNER_A)
    assert len(seqs) == 3 and second["high_watermark"] == seqs[-1] > seqs[1]
    assert world.learning.backlog(ctx) == ()


# --- D7.3 validation -----------------------------------------------------------------------

MALICIOUS = {
    "fenced block": (["Run ```python print(1)``` first"], "policy_ok"),
    "link": (["Read [the guide](notes/guide.md) first"], "policy_ok"),
    "date and price": (["Pay 25 EUR before 2026-10-30"], "leakage_ok"),
    "another personas identifier": (["Message owner_persona_b about it"], "isolation_ok"),
    "quoted source text": (["Remember: Synthetic evidence window"], "leakage_ok"),
}


@pytest.mark.anyio
@pytest.mark.parametrize("label", sorted(MALICIOUS))
async def test_a_malicious_candidate_is_rejected_and_the_active_version_is_unchanged(
    world: World, label: str
) -> None:
    steps, failed_check = MALICIOUS[label]
    prepare(world, OWNER_A, auto=True)
    ctx = worker_ctx(OWNER_A)
    outcome = await run_review(world, OWNER_A, Script([draft_json(steps=steps)]))
    assert outcome.status is ReviewStatus.CANDIDATE and outcome.version is not None
    audit_before = len(world.registry.audit(ctx))
    report, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert report.passed is False and receipt is None
    assert getattr(report, failed_check) is False
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.REJECTED
    assert world.registry.active_version(ctx, SKILL) == "1"
    assert len(world.registry.audit(ctx)) == audit_before


@pytest.mark.anyio
async def test_a_clean_candidate_stays_inactive_unless_the_policy_allows_auto_activation(
    world: World,
) -> None:
    prepare(world, OWNER_A, auto=False)
    ctx = worker_ctx(OWNER_A)
    outcome = await run_review(world, OWNER_A, Script([draft_json()]))
    assert outcome.version is not None
    report, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert report.passed and report.development_only and report.suite_id == "dev-synthetic"
    assert receipt is None
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.VALIDATED
    assert world.registry.active_version(ctx, SKILL) == "1"
    manual = world.registry.activate(
        fixture_ctx(OWNER_A),  # the owner's own channel; a worker has no standing consent here
        SKILL,
        outcome.version,
        report_id=report.report_id,
        expected_active_version="1",
        expected_catalog_revision=world.registry.catalog_revision(ctx),
        reason="owner approved in the fixture",
    )
    assert manual.version == outcome.version and manual.previous_version == "1"


def test_validation_requires_cases_and_a_candidate(world: World) -> None:
    world.enable(OWNER_A)
    ctx = worker_ctx(OWNER_A)
    version = world.add_version(OWNER_A)
    with pytest.raises(PaError, match="invalid_input"):
        world.validator.validate_development(ctx, SKILL, "1", [])
    world.validate(OWNER_A, version)
    with pytest.raises(PaError, match="invalid_input"):
        world.validator.validate_development(ctx, SKILL, "1", world.cases(OWNER_A))
    with pytest.raises(PaError, match="source_unavailable"):
        world.validator.validate_development(ctx, SKILL, "9", world.cases(OWNER_A))


def test_a_candidate_that_declares_a_capability_fails_the_policy_check(world: World) -> None:
    world.enable(OWNER_A, auto=True)
    version = world.add_version(OWNER_A, capabilities=(CapabilityId.NOTIFY_OWNER,))
    report, receipt = world.validator.validate_and_activate(
        worker_ctx(OWNER_A), SKILL, version.manifest.version, world.cases(OWNER_A)
    )
    assert report.policy_ok is False and not report.passed and receipt is None


def test_a_case_whose_slot_would_fall_outside_the_preference_fails(world: World) -> None:
    world.enable(OWNER_A)
    parameter = SkillParameter(
        name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
        value="23:00-23:30",  # leaves no room for a 60 minute block
        source_fact_id=FactId("fact_synthetic"),
    )
    world.add_version(OWNER_A, parameters=(parameter,))
    report = world.validator.validate_development(
        worker_ctx(OWNER_A), SKILL, "1", world.cases(OWNER_A)
    )
    assert not report.passed
    assert report.cases[0].passed is False and "preference" in report.cases[0].reason


# --- D7.5 the full loop for two personas ---------------------------------------------------


@pytest.mark.anyio
async def test_two_personas_learn_different_procedures_and_get_different_slots(
    world: World,
) -> None:
    corrections: dict[OwnerId, Correction] = {}
    scripts: dict[OwnerId, Script] = {}
    owners = [OwnerId(p["owner_id"]) for p in PERSONAS]
    for persona in PERSONAS:
        owner = OwnerId(persona["owner_id"])
        _, timing, _ = prepare(
            world, owner, auto=True, window=persona["study_window"], tag=f"_{persona['label']}"
        )
        corrections[owner] = timing
        # No "save skill" command anywhere: the corrections alone queued one review each.
        assert len(sequence_numbers(world, owner)) == 2 and len(reviews(world, owner)) == 1
    episodes_before = {o: world.episode(o, "before") for o in owners}
    chosen_before = {
        o: select_procedure(world.registry, fixture_ctx(o), episodes_before[o], world.obligation(o))
        for o in owners
    }
    assert all(
        (c.name, c.version, c.fallback) == (SKILL, "1", True) for c in chosen_before.values()
    )

    learned: dict[OwnerId, SkillVersion] = {}
    for owner in owners:
        fact_id = corrections[owner].receipt.fact.fact_id
        scripts[owner] = Script([draft_json(cited=[fact_id])])
        outcome = await run_review(world, owner, scripts[owner])
        assert outcome.status is ReviewStatus.CANDIDATE and outcome.version is not None
        report, receipt = world.validator.validate_and_activate(
            worker_ctx(owner),
            SKILL,
            outcome.version,
            world.cases(owner),
            foreign_identifiers=tuple(o for o in owners if o != owner),
        )
        assert report.passed and receipt is not None and receipt.version == outcome.version
        stored = world.registry.get_version(fixture_ctx(owner), SKILL, outcome.version)
        assert stored is not None
        learned[owner] = stored

    # Persona A's generator saw nothing of persona B (and the capture really works).
    transcript_a = scripts[OWNER_A].transcript
    assert (
        "07:00-12:00" in transcript_a and corrections[OWNER_A].receipt.fact.fact_id in transcript_a
    )
    for secret in (
        "18:00-22:00",
        str(OWNER_B),
        str(corrections[OWNER_B].receipt.fact.fact_id),
        str(corrections[OWNER_B].event_id),
        "window_persona_b",
    ):
        assert secret not in transcript_a
    transcript_b = scripts[OWNER_B].transcript
    assert "07:00-12:00" not in transcript_b and str(OWNER_A) not in transcript_b

    slots = {}
    for owner in owners:
        ctx = fixture_ctx(owner)
        # A later, ordinary deadline obligation selects this persona's learned version.
        episode = world.episode(owner, "after")
        selection = select_procedure(world.registry, ctx, episode, world.obligation(owner))
        assert (selection.name, selection.version, selection.fallback) == (
            SKILL,
            learned[owner].manifest.version,
            False,
        )
        # The earlier episode keeps the authored version it pinned.
        again = select_procedure(
            world.registry, ctx, episodes_before[owner], world.obligation(owner)
        )
        assert (again.version, again.fallback) == ("1", True)
        request = world.schedule(owner)
        result = repair_schedule(ctx, apply_procedure(learned[owner], request))
        assert result.slot is not None
        slots[owner] = result.slot
    assert slots[OWNER_A].start == support.at(26, 6) and slots[OWNER_B].start == support.at(26, 17)
    assert slots[OWNER_A] != slots[OWNER_B]


# --- review follow-ups: auto-activation, switched-off policy, derivation, reconcile ---------


@pytest.mark.anyio
async def test_a_disabled_skill_is_not_revived_by_a_validated_candidate(world: World) -> None:
    prepare(world, OWNER_A, auto=True)
    ctx = worker_ctx(OWNER_A)
    world.registry.disable(
        fixture_ctx(OWNER_A),
        SKILL,
        expected_catalog_revision=world.registry.catalog_revision(ctx),
        reason="owner turned it off",
    )
    outcome = await run_review(world, OWNER_A, Script([draft_json()]))
    assert outcome.status is ReviewStatus.CANDIDATE and outcome.version is not None
    report, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert report.passed and receipt is None
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.VALIDATED
    assert world.registry.active_version(ctx, SKILL) is None
    assert len(world.registry.audit(ctx)) == 2  # the install and the owner's disable only


@pytest.mark.anyio
async def test_an_owner_rollback_during_a_review_is_not_overridden_by_its_candidate(
    world: World,
) -> None:
    prepare(world, OWNER_A, auto=True)
    ctx = worker_ctx(OWNER_A)
    world.install(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    outcome = await run_review(world, OWNER_A, Script([draft_json()]))  # parent is version 2
    assert outcome.version is not None
    world.registry.rollback(
        fixture_ctx(OWNER_A),
        SKILL,
        "1",
        expected_catalog_revision=world.registry.catalog_revision(ctx),
        reason="owner prefers version 1",
    )
    report, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert report.passed and receipt is None
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.VALIDATED
    assert stored.manifest.provenance.parent_version == "2"
    assert world.registry.active_version(ctx, SKILL) == "1"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", [LearningMode.FROZEN, LearningMode.PAUSED])
async def test_a_queued_review_is_cancelled_without_a_model_call_once_learning_is_off(
    world: World, mode: LearningMode
) -> None:
    prepare(world, OWNER_A)
    world.enable(OWNER_A, mode)
    silent = Script([AssertionError("the model must not be called while learning is off")])
    outcome = await run_review(world, OWNER_A, silent)
    assert outcome.status is ReviewStatus.DISCARDED and outcome.model_calls == 0
    assert silent.calls == []
    (review,) = reviews(world, OWNER_A)
    assert review["state"] == "cancelled" and review["lease_owner"] is None
    assert learned_versions(world, OWNER_A) == []


@pytest.mark.anyio
async def test_erasing_the_source_of_an_uncited_supplied_fact_erases_the_learned_version(
    world: World,
) -> None:
    prepare(world, OWNER_A, auto=True)
    ctx = worker_ctx(OWNER_A)
    extra = world.correction(
        OWNER_A, "extra", "style.tone", "warm", FeedbackKind.STYLE, service=world.plain_feedback
    )
    outcome = await run_review(world, OWNER_A, Script([draft_json(cited=[])]))
    assert outcome.version is not None
    _, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert receipt is not None
    erase_event_body(world.store, ctx, extra.event_id)
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.ERASED and stored.body is None
    assert world.registry.active(ctx) == ()


@pytest.mark.anyio
async def test_erasing_the_parents_source_erases_the_learned_child_too(world: World) -> None:
    parent, _, _ = prepare(world, OWNER_A, auto=True)
    ctx = worker_ctx(OWNER_A)
    outcome = await run_review(world, OWNER_A, Script([draft_json()]))
    assert outcome.version is not None
    _, receipt = world.validator.validate_and_activate(
        ctx, SKILL, outcome.version, world.cases(OWNER_A), foreign_identifiers=(OWNER_B,)
    )
    assert receipt is not None
    personalization = parent.manifest.personalization
    assert personalization is not None
    erase_event_body(world.store, ctx, personalization.trace_event_ids[0])
    stored = world.registry.get_version(ctx, SKILL, outcome.version)
    assert stored is not None and stored.state is SkillVersionState.ERASED
    assert world.registry.active(ctx) == ()


class FailingLearning(LearningService):
    def record(self, ctx: Any, event: Any) -> bool:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "synthetic hook failure")


def test_reconcile_records_the_lesson_a_failed_hook_missed_exactly_once(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    flaky = FeedbackService(world.store, world.clock, FailingLearning(world.store, world.clock))
    world.correction(
        OWNER_A, "window", "timing.study_window", "07:00-12:00", FeedbackKind.TIMING, service=flaky
    )
    assert sequence_numbers(world, OWNER_A) == []
    assert world.learning.reconcile_feedback(ctx) == 1
    assert world.learning.reconcile_feedback(ctx) == 0
    lessons = rows(world, "SELECT learning_event_id, kind FROM learning_events")
    assert [tuple(r) for r in lessons] == [("correction:feedback_window", "owner_correction")]
    assert len(reviews(world, OWNER_A)) == 1
    # A later replay of the same feedback through the working hook adds nothing.
    world.correction(OWNER_A, "window", "timing.study_window", "07:00-12:00", FeedbackKind.TIMING)
    assert len(sequence_numbers(world, OWNER_A)) == 1


def test_reconcile_ignores_fact_feedback_and_never_revives_an_erased_lesson(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    plain = world.plain_feedback
    world.correction(OWNER_A, "fact", "destination", "north", FeedbackKind.FACT, service=plain)
    gone = world.correction(
        OWNER_A, "gone", "style.tone", "warm", FeedbackKind.STYLE, service=plain
    )
    erase_event_body(world.store, ctx, gone.event_id)
    assert world.learning.reconcile_feedback(ctx) == 0
    assert sequence_numbers(world, OWNER_A) == []


@pytest.mark.anyio
async def test_a_released_lease_keeps_the_episode_budget_and_the_two_call_cap(
    world: World,
) -> None:
    prepare(world, OWNER_A)
    crash = Script([RuntimeError("synthetic crash")])
    # The crash surfaces from the model callback, possibly wrapped by the framework; a
    # KeyboardInterrupt or a pytest outcome must still propagate.
    with contextlib.suppress(RuntimeError, BaseExceptionGroup):
        await run_review(world, OWNER_A, crash)
    assert len(crash.calls) == 1
    assert reviews(world, OWNER_A)[0]["state"] == "leased"
    world.clock.set_wall(NOW + timedelta(minutes=3))  # the dead worker's lease has expired
    again = Script(["{}", draft_json()])
    outcome = await run_review(world, OWNER_A, again)
    assert outcome.status is ReviewStatus.FAILED and outcome.failure is not None
    assert outcome.failure.category is ErrorCategory.BUDGET_EXHAUSTED
    assert len(again.calls) == 1  # the crashed call still counts: two calls in total
    budget = EpisodeRepository(world.store.db).get(fixture_ctx(OWNER_A), episode_of(world, OWNER_A))
    assert budget is not None and budget.calls_used == 2
    assert reviews(world, OWNER_A)[0]["attempts"] == 2


class Unguarded(WrapperModel):
    """A wrapped offline model: neither the admitted local model nor a bare test model, so the
    guard must refuse it (the same `WrapperModel` pattern as `ChargedRoleModel`)."""


def _never_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise AssertionError("an unguarded model must never be called")


@pytest.mark.anyio
async def test_an_unguarded_model_is_refused_before_any_call(world: World) -> None:
    prepare(world, OWNER_A)
    with pytest.raises(PaError, match="permission_denied"):
        await world.learning.process_next_review(
            worker_ctx(OWNER_A), Unguarded(FunctionModel(_never_called)), "worker_one"
        )
    assert reviews(world, OWNER_A)[0]["state"] == "pending"


def test_a_lesson_cannot_cite_a_retracted_trace_event(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    ref = world.event(OWNER_A, "soon_deleted")
    world.retract(OWNER_A, ref.source_event_id)
    with pytest.raises(PaError, match="source_unavailable"):
        world.learning.record(ctx, event(OWNER_A, "le_retracted", ref.source_event_id))
    assert sequence_numbers(world, OWNER_A) == []


def test_reconcile_never_records_a_lesson_whose_support_was_retracted(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    gone = world.correction(
        OWNER_A, "gone", "style.tone", "warm", FeedbackKind.STYLE, service=world.plain_feedback
    )
    world.retract(OWNER_A, gone.event_id)
    assert world.learning.reconcile_feedback(ctx) == 0
    assert sequence_numbers(world, OWNER_A) == []


@pytest.mark.anyio
async def test_a_review_whose_support_was_retracted_publishes_no_learned_version(
    world: World,
) -> None:
    _, timing, style = prepare(world, OWNER_A)
    world.retract(OWNER_A, timing.event_id)
    world.retract(OWNER_A, style.event_id)
    outcome = await run_review(world, OWNER_A, Script([draft_json()]))
    assert outcome.status is ReviewStatus.DISCARDED and outcome.version is None
    assert outcome.reason == "a supporting source was erased"  # erased or retracted
    assert learned_versions(world, OWNER_A) == []
