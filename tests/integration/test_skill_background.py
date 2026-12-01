"""D7.3 (AD-33 part 2): John drafts a workflow and tests it alone; the owner's tap switches it on.

The idle pass records the owner's corrections as lessons, runs one review, validates the stored
candidate with the development validator and stops there. Synthetic data, a scripted model, no
network. Nothing in these tests activates a version except where a test says the owner did.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.actions.notice_buttons import ButtonKind
from pa.channel.skill_confirm import SkillUndos
from pa.channel.telegram import BUTTON_LABELS
from pa.channel.workflow_switch import pending_versions
from pa.core.ids import EventId, OwnerId
from pa.core.models import (
    CapabilityId,
    FeedbackKind,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillVersion,
    SkillVersionState,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.ops.runtime import database_path
from pa.skills.background import (
    REVIEW_SPACING,
    REVIEWS_PER_DAY,
    VALIDATION_SPACING,
    BackgroundState,
    review_allowed,
    run_background_pass,
    validate_next,
)
from pa.skills.learning import ReviewStatus
from pa.skills.registry import LearningMode
from pa.skills.validation import DevelopmentValidator, development_cases
from tests.integration import skill_support as support
from tests.integration.skill_support import (
    FAMILY,
    NOW,
    OWNER_A,
    OWNER_B,
    SKILL,
    Script,
    World,
    draft_json,
    fixture_ctx,
    worker_ctx,
)
from tests.integration.test_ask_john import OWNER as E2E
from tests.integration.test_ask_john import (
    Prepared,
    prepared,  # noqa: F401  (a fixture)
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_compose import chat_world
from tests.integration.test_chat_confirmations import keyboard

pytestmark = pytest.mark.anyio

world = support.world


class Unlocked(contextlib.AbstractAsyncContextManager[None]):
    """The model lock of a test that runs one pass at a time, counting how often it was taken."""

    def __init__(self) -> None:
        self.taken = 0
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> None:
        await self._lock.acquire()
        self.taken += 1

    async def __aexit__(self, *exc: object) -> None:
        self._lock.release()


async def inline(fn: Any) -> Any:
    return fn()


def prepare(w: World, owner: OwnerId = OWNER_A, window: str = "07:00-12:00") -> str:
    """Development policy, a validated parent that is not active, and two owner corrections that
    were recorded without a lesson (the live wiring: nothing but the pass turns them into one).
    Returns the timing fact id."""
    w.enable(owner)
    parent = w.add_version(owner)
    w.validate(owner, parent)
    timing = w.correction(
        owner,
        "window",
        "timing.study_window",
        window,
        FeedbackKind.TIMING,
        service=w.plain_feedback,
    )
    w.correction(
        owner,
        "style",
        "style.reply_length",
        "short",
        FeedbackKind.STYLE,
        service=w.plain_feedback,
    )
    return str(timing.receipt.fact.fact_id)


async def one_pass(
    w: World, script: Script, state: BackgroundState, owner: OwnerId = OWNER_A, lock: Any = None
) -> Any:
    return await run_background_pass(
        worker_ctx(owner),
        model=script.model,
        store=w.store,
        clock=w.clock,
        blocking=inline,
        state=state,
        lock=lock if lock is not None else Unlocked(),
    )


def learned(w: World, owner: OwnerId = OWNER_A) -> list[SkillVersion]:
    return [
        v
        for v in w.registry.list_versions(fixture_ctx(owner), family=FAMILY)
        if v.manifest.provenance.origin is SkillOrigin.LEARNED
    ]


def add_learned(w: World, version: str, **changes: Any) -> SkillVersion:
    if w.registry.get_version(worker_ctx(OWNER_A), SKILL, "1") is None:
        w.validate(OWNER_A, w.add_version(OWNER_A))  # the parent a learned version names
    return w.add_version(
        OWNER_A, version=version, origin=SkillOrigin.LEARNED, parent="1", **changes
    )


# --- the whole loop ---------------------------------------------------------------------------


async def test_a_lesson_leads_to_one_review_a_candidate_and_a_passed_report_and_nothing_is_active(
    world: World,
) -> None:
    fact_id = prepare(world)
    script = Script([draft_json(cited=[fact_id])])
    lock = Unlocked()
    result = await one_pass(world, script, BackgroundState(), lock=lock)
    assert result.review is not None and result.review.status is ReviewStatus.CANDIDATE
    assert result.model_calls == 1 and len(script.calls) == 1 and lock.taken == 1
    (candidate,) = learned(world)
    assert candidate.state is SkillVersionState.VALIDATED
    assert result.report is not None and result.report.passed and result.report.development_only
    assert result.report.suite_id == "dev-synthetic"
    ctx = worker_ctx(OWNER_A)
    assert world.registry.passed_report_id(ctx, SKILL, candidate.manifest.version) is not None
    # The candidate is what the Switch-on step offers; telling the owner is a separate step.
    assert [v.manifest.version for v in pending_versions(ctx, world.registry)] == [
        candidate.manifest.version
    ]
    # Nothing is active, and no activation was ever audited: only the owner's tap does that.
    assert world.registry.active_version(ctx, SKILL) is None
    assert world.registry.audit(ctx) == ()
    # The preferred window came from the owner's own fact, so the slot check had something to hold.
    window = candidate.manifest.parameters[0]
    assert window.value == "07:00-12:00" and str(window.source_fact_id) == fact_id


async def test_the_owners_corrections_are_the_only_lessons_and_each_is_recorded_once(
    world: World,
) -> None:
    prepare(world)
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM learning_events").fetchone()[0] == 0
    state = BackgroundState()
    await one_pass(world, Script([draft_json()]), state)
    with world.store.db.reader() as conn:
        kinds = [r[0] for r in conn.execute("SELECT kind FROM learning_events")]
    assert kinds == ["owner_correction", "owner_correction"]
    world.clock.advance(REVIEW_SPACING + timedelta(minutes=1))
    await one_pass(world, Script([draft_json()]), state)
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM learning_events").fetchone()[0] == 2


# --- a candidate that fails a check gets a failed report and no notice -----------------------

BAD = {
    "fenced block": (["Run ```python print(1)``` first"], "policy_ok"),
    "link": (["Read [the guide](notes/guide.md) first"], "policy_ok"),
    "date and price": (["Pay 25 EUR before 2026-10-30"], "leakage_ok"),
    "an identifier": (["Message owner_persona_b about it"], "leakage_ok"),
    "quoted source text": (["Remember: Synthetic evidence window"], "leakage_ok"),
}


@pytest.mark.parametrize("label", sorted(BAD))
async def test_a_candidate_that_fails_a_check_is_rejected_with_a_failed_report_and_no_offer(
    world: World, label: str
) -> None:
    steps, failed_check = BAD[label]
    prepare(world)
    result = await one_pass(world, Script([draft_json(steps=steps)]), BackgroundState())
    assert result.report is not None and result.report.passed is False
    assert getattr(result.report, failed_check) is False
    (candidate,) = learned(world)
    assert candidate.state is SkillVersionState.REJECTED
    ctx = worker_ctx(OWNER_A)
    assert world.registry.passed_report_id(ctx, SKILL, candidate.manifest.version) is None
    # Only the authored parent (validated by hand in the fixture) is on offer, never the draft.
    assert [v.manifest.version for v in pending_versions(ctx, world.registry)] == ["1"]
    assert world.registry.active_version(ctx, SKILL) is None


def test_a_candidate_that_declares_a_capability_fails_the_policy_check(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2", capabilities=(CapabilityId.NOTIFY_OWNER,))
    report = DevelopmentValidator(world.registry).validate_development(
        worker_ctx(OWNER_A), SKILL, "2", development_cases(OWNER_A)
    )
    assert report.policy_ok is False and not report.passed
    stored = world.registry.get_version(worker_ctx(OWNER_A), SKILL, "2")
    assert stored is not None and stored.state is SkillVersionState.REJECTED


def test_a_candidate_that_carries_another_owners_identifier_fails_isolation(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2", body="# Plan\n\nSteps:\n- Ask owner_persona_b\n\nStop when:\n- Done\n")
    report = DevelopmentValidator(world.registry).validate_development(
        worker_ctx(OWNER_A), SKILL, "2", development_cases(OWNER_A), foreign_identifiers=("owner",)
    )
    assert report.isolation_ok is False and not report.passed


def test_a_candidate_resting_on_another_owners_evidence_fails_isolation(world: World) -> None:
    """The manifest names a fact this owner does not have (here: owner B's own fact)."""
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    fact = world.correction(
        OWNER_B, "window_b", "timing.study_window", "18:00-22:00", FeedbackKind.TIMING
    )
    foreign = SkillParameter(
        name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
        value="18:00-22:00",
        source_fact_id=fact.receipt.fact.fact_id,
    )
    add_learned(world, "2", parameters=(foreign,))
    report = DevelopmentValidator(world.registry).validate_development(
        worker_ctx(OWNER_A), SKILL, "2", development_cases(OWNER_A)
    )
    assert report.isolation_ok is False and not report.passed


async def test_a_slot_outside_the_owners_preferred_window_fails_the_case(world: World) -> None:
    prepare(world, window="23:00-23:30")  # leaves no room for a 60 minute block
    result = await one_pass(world, Script([draft_json()]), BackgroundState())
    assert result.report is not None and not result.report.passed
    assert result.report.cases[0].passed is False and "preference" in result.report.cases[0].reason
    assert result.report.policy_ok and result.report.isolation_ok and result.report.leakage_ok
    offered = pending_versions(worker_ctx(OWNER_A), world.registry)
    assert [v.manifest.version for v in offered] == ["1"]  # the parent, never the draft


# --- budget and spacing ----------------------------------------------------------------------


async def test_one_review_per_thirty_minutes_and_the_next_waits(world: World) -> None:
    prepare(world)
    script = Script([draft_json()])
    state = BackgroundState()
    first = await one_pass(world, script, state)
    assert first.review is not None and len(script.calls) == 1
    # A new correction queues a follow-up review, but the spacing holds it back.
    world.correction(
        OWNER_A, "more", "style.tone", "warm", FeedbackKind.STYLE, service=world.plain_feedback
    )
    world.clock.advance(REVIEW_SPACING - timedelta(minutes=1))
    held = await one_pass(world, script, state)
    assert held.review is None and held.reason == "spacing" and len(script.calls) == 1
    world.clock.advance(timedelta(minutes=2))
    second = await one_pass(world, script, state)
    assert second.review is not None and second.review.status is not ReviewStatus.IDLE
    assert len(script.calls) == 2


async def test_spacing_survives_a_restart_because_it_is_read_from_the_reviews(
    world: World,
) -> None:
    prepare(world)
    script = Script([draft_json()])
    await one_pass(world, script, BackgroundState())
    world.correction(
        OWNER_A, "more", "style.tone", "warm", FeedbackKind.STYLE, service=world.plain_feedback
    )
    restarted = await one_pass(world, script, BackgroundState())  # a fresh process state
    assert restarted.review is None and restarted.reason == "spacing" and len(script.calls) == 1


def test_the_day_count_caps_reviews_whatever_the_spacing(world: World) -> None:
    world.enable(OWNER_A)
    ctx = worker_ctx(OWNER_A)
    assert review_allowed(world.store, ctx, NOW) is None
    with world.store.writer.transaction() as conn:
        for index in range(REVIEWS_PER_DAY):
            stamp = to_text(NOW - REVIEW_SPACING * (index + 1))
            conn.execute(
                "INSERT INTO skill_reviews (review_id, owner_id, family, state, high_watermark,"
                " first_enqueued_at, attempts, updated_at) VALUES (?, ?, ?, 'succeeded', 1, ?, 1,"
                " ?)",
                (f"review_cap_{index}", OWNER_A, FAMILY, stamp, stamp),
            )
    assert review_allowed(world.store, ctx, NOW) == "capped"
    assert review_allowed(world.store, ctx, NOW + timedelta(days=1)) is None  # the day rolls over


async def test_a_review_stays_inside_its_two_call_budget(world: World) -> None:
    prepare(world)
    script = Script(["not json", "still not json", draft_json()])
    result = await one_pass(world, script, BackgroundState())
    assert len(script.calls) <= 2 and result.model_calls <= 2
    assert result.review is not None and result.review.status is ReviewStatus.FAILED
    assert learned(world) == []


def test_one_validation_per_five_minutes_and_none_is_retried(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2")
    add_learned(world, "3", body="# Plan\n\nSteps:\n- Read the dates\n\nStop when:\n- Done\n")
    ctx = worker_ctx(OWNER_A)
    state = BackgroundState()
    first = validate_next(world.registry, ctx, world.clock, state)
    assert first is not None and first.version == "2"
    assert validate_next(world.registry, ctx, world.clock, state) is None  # spacing
    world.clock.advance(VALIDATION_SPACING + timedelta(seconds=1))
    second = validate_next(world.registry, ctx, world.clock, state)
    assert second is not None and second.version == "3"
    world.clock.advance(VALIDATION_SPACING * 3)
    assert validate_next(world.registry, ctx, world.clock, state) is None  # nothing left


def test_a_failed_validation_is_recorded_once_and_not_retried(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2", capabilities=(CapabilityId.NOTIFY_OWNER,))
    ctx = worker_ctx(OWNER_A)
    state = BackgroundState()
    report = validate_next(world.registry, ctx, world.clock, state)
    assert report is not None and not report.passed
    for _ in range(3):
        world.clock.advance(VALIDATION_SPACING + timedelta(seconds=1))
        assert validate_next(world.registry, ctx, world.clock, state) is None
    with world.store.db.reader() as conn:
        count = conn.execute(
            "SELECT count(*) FROM skill_validation_reports WHERE version = '2'"
        ).fetchone()[0]
    assert count == 1


def test_a_validation_that_cannot_run_records_a_failure_and_stops(world: World) -> None:
    world.enable(OWNER_A)
    version = add_learned(world, "2")
    ctx = worker_ctx(OWNER_A)

    class Broken(DevelopmentValidator):
        def validate_development(self, *args: Any, **kwargs: Any) -> Any:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "synthetic")

    import pa.skills.background as background

    original = background.DevelopmentValidator
    background.DevelopmentValidator = Broken  # type: ignore[misc]  # a test seam on the module
    try:
        report = validate_next(world.registry, ctx, world.clock, BackgroundState())
    finally:
        background.DevelopmentValidator = original  # type: ignore[misc]
    assert report is not None and report.passed is False
    assert report.cases[0].case_id == "validation-error"
    stored = world.registry.get_version(ctx, SKILL, version.manifest.version)
    assert stored is not None and stored.state is SkillVersionState.REJECTED


async def test_validation_makes_no_model_call(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2")
    script = Script([draft_json()])
    result = await one_pass(world, script, BackgroundState())
    assert result.report is not None and result.report.passed
    assert script.calls == [] and result.model_calls == 0 and result.review is None


# --- modes ------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [LearningMode.FROZEN, LearningMode.PAUSED])
async def test_a_frozen_or_paused_policy_runs_no_review_and_no_validation(
    world: World, mode: LearningMode
) -> None:
    prepare(world)
    candidate = add_learned(world, "2")
    world.enable(OWNER_A, mode)
    script = Script([draft_json()])
    lock = Unlocked()
    result = await one_pass(world, script, BackgroundState(), lock=lock)
    assert result.review is None and result.report is None and result.reason == "learning_off"
    assert script.calls == [] and lock.taken == 0
    stored = world.registry.get_version(worker_ctx(OWNER_A), SKILL, candidate.manifest.version)
    assert stored is not None and stored.state is SkillVersionState.CANDIDATE


async def test_without_a_learning_policy_nothing_runs(world: World) -> None:
    add_learned(world, "2")
    script = Script([draft_json()])
    result = await one_pass(world, script, BackgroundState())
    assert result.worked is False and script.calls == []


# --- the whole supervisor ---------------------------------------------------------------------


class Both:
    """One scripted model for both roles: a chat reply, and the review's one draft."""

    def __init__(self, cited: Sequence[str]) -> None:
        self.cited = list(cited)
        self.review_calls = 0
        self.chat_calls = 0

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if "adapt one short personal procedure" in (info.instructions or ""):
                self.review_calls += 1
                return ModelResponse(parts=[TextPart(draft_json(cited=self.cited))])
            self.chat_calls += 1
            return ModelResponse(parts=[TextPart("Noted.")])

        return FunctionModel(
            respond,
            model_name="synthetic-both",
            profile={"supports_json_schema_output": True, "supports_thinking": True},
        )


async def test_the_supervisor_drafts_tests_and_offers_once_and_activates_nothing(
    prepared: Prepared,  # noqa: F811
) -> None:
    both = Both(())
    world = chat_world(prepared, both)  # type: ignore[arg-type]  # duck-typed: has `.model`
    ask = world.parts.ask
    assert ask is not None

    def with_undos(store):  # type: ignore[no-untyped-def]
        deps = ask(store)
        return None if deps is None else replace(deps, skill_undos=SkillUndos(world.vt.clock))

    world.parts.ask = with_undos
    with open_store(database_path(world.settings)) as seed:
        sw = World(seed, world.vt.clock)
        sw.add_owner(E2E)
        prepare(sw, E2E)
    async with running(world.supervisor):
        await say_and_wait(world, "hello")
        await settle(world, lambda: any("I learned a procedure" in r for r in world.replies()))
        await settle(world, lambda: False, seconds=7200)  # more idle time: still one of each
    # The authored parent (validated by hand in the fixture) is offered on its own merits; the
    # draft is offered exactly once.
    notices = [r for r in world.replies() if "I learned a procedure" in r]
    drafted = [r for r in notices if f"{SKILL} vl-" in r]
    assert len(notices) == 2 and len(drafted) == 1
    index = next(i for i, m in enumerate(world.fake.sent) if str(m["text"]) == drafted[0])
    assert [b["text"] for b in keyboard(world, index)] == [
        BUTTON_LABELS[ButtonKind.WF_ON],
        BUTTON_LABELS[ButtonKind.WF_NO],
    ]
    assert both.review_calls == 1
    assert world.query("SELECT 1 FROM skill_pointers WHERE active_version IS NOT NULL") == []
    assert world.query("SELECT 1 FROM skill_activation_audit") == []
    (state, passed) = world.query(
        "SELECT v.state, r.passed FROM skill_versions v JOIN skill_validation_reports r"
        " ON r.name = v.name AND r.version = v.version"
        " WHERE json_extract(v.manifest_json, '$.provenance.origin') = 'learned'"
    )[0]
    assert (state, passed) == ("validated", 1)
    await world.close()


async def test_without_the_switch_the_supervisor_drafts_nothing(
    prepared: Prepared,  # noqa: F811
) -> None:
    both = Both(())
    world = chat_world(prepared, both)  # type: ignore[arg-type]
    with open_store(database_path(world.settings)) as seed:
        sw = World(seed, world.vt.clock)
        sw.add_owner(E2E)
        prepare(sw, E2E)
    async with running(world.supervisor):
        await settle(world, lambda: False, seconds=3600)
    assert both.review_calls == 0
    assert world.query("SELECT 1 FROM skill_versions WHERE version LIKE 'l-%'") == []
    await world.close()


# --- security review fixes --------------------------------------------------------------------


def test_a_retracted_source_blocks_validation_the_offer_and_the_tap(world: World) -> None:
    from pa.skills.listing import SkillListing

    prepare(world)
    ctx = worker_ctx(OWNER_A)
    candidate = add_learned(world, "2")
    # The draft was written; then the provider deleted the message the correction came from.
    world.retract(OWNER_A, EventId(f"evt_{OWNER_A}_trace_{SKILL}_2"))
    report = DevelopmentValidator(world.registry).validate_development(
        ctx, SKILL, "2", development_cases(OWNER_A)
    )
    assert report.isolation_ok is False and not report.passed
    # A version validated before the retraction is no longer offered, and the tap refuses it.
    other = add_learned(
        world, "3", body="# Plan\n\nSteps:\n- Read the dates\n\nStop when:\n- Done\n"
    )
    world.validate(OWNER_A, other)
    assert [v.manifest.version for v in pending_versions(ctx, world.registry)] == ["3"]
    world.retract(OWNER_A, EventId(f"evt_{OWNER_A}_trace_{SKILL}_3"))
    # Only the authored parent (its own evidence intact) is still on offer, not the draft.
    assert [v.manifest.version for v in pending_versions(ctx, world.registry)] == ["1"]
    reply = SkillListing(world.store, world.clock).switch_on_offered(
        fixture_ctx(OWNER_A), SKILL, "3", other.content_hash
    )
    assert reply.refused and world.registry.active_version(ctx, SKILL) is None
    assert candidate.manifest.version == "2"


def test_the_leak_check_sees_fact_values_and_unicode_variants(world: World) -> None:
    from pa.skills.validation import leakage_problems

    fact_value = "always study right after the morning coffee"
    assert leakage_problems(f"Remember: {fact_value}.", [fact_value])
    # Fullwidth letters and a decomposed accent are the same text after NFKC.
    fullwidth = "".join(chr(ord(c) + 0xFEE0) if "a" <= c <= "z" else c for c in fact_value)
    assert leakage_problems(fullwidth, [fact_value])
    spaced = "  ".join(fact_value.split())
    assert leakage_problems(spaced.upper(), [fact_value])
    assert not leakage_problems("a plain sentence about nothing in particular", [fact_value])


def test_a_body_copying_an_owner_fact_value_fails_leakage(world: World) -> None:
    prepare(world, window="07:00-12:00")
    world.correction(
        OWNER_A,
        "habit",
        "style.habit",
        "keep every answer short and friendly",
        FeedbackKind.STYLE,
        service=world.plain_feedback,
    )
    add_learned(
        world,
        "2",
        body="# Plan\n\nSteps:\n- Keep every answer short and friendly\n\nStop when:\n- Done\n",
    )
    report = DevelopmentValidator(world.registry).validate_development(
        worker_ctx(OWNER_A), SKILL, "2", development_cases(OWNER_A)
    )
    assert report.leakage_ok is False


async def test_the_pass_names_other_owners_ids_as_foreign_identifiers(world: World) -> None:
    world.enable(OWNER_A)
    add_learned(world, "2", body=f"# Plan\n\nSteps:\n- Ask {OWNER_B}\n\nStop when:\n- Done\n")
    result = await one_pass(world, Script([draft_json()]), BackgroundState())
    assert result.report is not None and result.report.isolation_ok is False


def test_learning_is_switched_on_once_when_no_policy_exists_and_an_off_stays_off(
    world: World,
) -> None:
    from pa.skills.background import ensure_learning_policy

    owner = fixture_ctx(OWNER_A)
    assert world.registry.learning_policy(owner) is None
    assert ensure_learning_policy(world.registry, owner) is True
    policy = world.registry.learning_policy(owner)
    assert policy is not None and policy.mode is LearningMode.DEVELOPMENT
    assert policy.auto_activate_non_effect is False
    world.registry.set_learning_policy(owner, LearningMode.PAUSED, auto_activate_non_effect=False)
    assert ensure_learning_policy(world.registry, owner) is False
    paused = world.registry.learning_policy(owner)
    assert paused is not None and paused.mode is LearningMode.PAUSED


def test_the_owner_toggle_is_owner_channel_only_and_never_thaws_a_freeze(world: World) -> None:
    from pa.skills.listing import SkillListing

    listing = SkillListing(world.store, world.clock)
    owner = fixture_ctx(OWNER_A)
    assert listing.handle(owner, "learning", "on").refused is False
    policy = world.registry.learning_policy(owner)
    assert policy is not None and policy.mode is LearningMode.DEVELOPMENT
    assert listing.handle(owner, "learning", "off").refused is False
    paused = world.registry.learning_policy(owner)
    assert paused is not None and paused.mode is LearningMode.PAUSED
    with pytest.raises(PaError, match="permission_denied"):
        listing.handle(worker_ctx(OWNER_A), "learning", "on")
    world.enable(OWNER_A, LearningMode.FROZEN)
    assert listing.handle(owner, "learning", "on").refused is True
    frozen = world.registry.learning_policy(owner)
    assert frozen is not None and frozen.mode is LearningMode.FROZEN


def test_the_router_knows_the_learning_toggle_and_keeps_a_skill_named_learning_out() -> None:
    from pa.channel.owner_router import _SKILLS_GRAMMAR, SkillsAction

    def action(text: str) -> tuple[SkillsAction, str] | None:
        for kind, pattern in _SKILLS_GRAMMAR:
            if (m := pattern.fullmatch(text)) is not None:
                return kind, m.groupdict().get("argument") or ""
        return None

    assert action("/skills learning on") == (SkillsAction.LEARNING, "on")
    assert action("/skills learning off") == (SkillsAction.LEARNING, "off")
    assert action("/skills learning maybe") is None
    assert action("/skills learning") is None


async def test_the_review_prompt_fences_the_parent_text_and_the_fact_values(world: World) -> None:
    prepare(world)
    script = Script([draft_json()])
    await one_pass(world, script, BackgroundState())
    prompt = script.transcript
    assert "<data-" in prompt and " procedure>" in prompt and " preferences>" in prompt
    assert "07:00-12:00" in prompt  # the value is still shown, inside the fence
