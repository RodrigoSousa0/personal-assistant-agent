"""D4.15: the built-in chat skills. Each tool of the closed list has one SKILL.md in the strict
subset; a skill is tied to its tool by name in code and grants nothing; the owner's own command
switches it on, an effect skill only on that consent, and the model can never switch one on."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.agents.chat_slots import CHAT_SKILL_FAMILY, CHAT_TOOLS, slot_fields
from pa.core.ids import OwnerId, new_id
from pa.core.models import (
    CapabilityId,
    RuntimeMode,
    SkillOrigin,
    SkillVersionState,
    TrustedChannel,
    ValidationCaseResult,
    ValidationReport,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.skills.chat import (
    ChatSkillCommands,
    ChatSkills,
    SkillNameTaken,
    SkillsAction,
    builtin_from_bytes,
    load_builtin_skills,
    manifest_for,
    shipped_content_hash,
)
from pa.skills.importer import import_skill
from pa.skills.registry import LearningMode, OwnerConsent, issue_owner_consent
from pa.skills.skillmd import MAX_BODY_BYTES, parse_skill_md
from tests.integration.d6_support import OWNER, World, build_world, count, ctx

SKILL_DIR = Path(__file__).resolve().parents[2] / "src" / "pa" / "skills" / "builtin"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def skills(w: World) -> ChatSkills:
    return ChatSkills(w.store, w.clock)


def owner_chat():
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)


def worker():
    return issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)


# --- the files ---


def test_there_is_exactly_one_skill_file_per_tool_and_each_passes_the_strict_reader() -> None:
    folders = sorted(p.name for p in SKILL_DIR.iterdir() if p.is_dir())
    assert folders == sorted(CHAT_TOOLS)
    for name in CHAT_TOOLS:
        data = (SKILL_DIR / name / "SKILL.md").read_bytes()
        parsed = parse_skill_md(data)  # the importer's own reader
        assert (parsed.name, parsed.family) == (name, CHAT_SKILL_FAMILY)
        assert len(parsed.body.encode()) <= MAX_BODY_BYTES
        assert builtin_from_bytes(data).tool is CHAT_TOOLS[name]


def test_every_skill_teaches_every_slot_of_its_tool_and_forbids_inventing_values() -> None:
    for skill in load_builtin_skills():
        body = skill.parsed.body
        for field in slot_fields(skill.tool):
            assert field in body, (skill.name, field)
        lowered = body.lower()
        assert "never" in lowered and "ambiguous" in lowered
        # Examples in both languages are in the prose.
        assert "Examples in English" in body and "Examples in Portuguese" in body


def test_the_strict_importer_also_accepts_each_file_but_only_as_an_inactive_blueprint(
    w: World,
) -> None:
    for name in CHAT_TOOLS:
        data = (SKILL_DIR / name / "SKILL.md").read_bytes()
        version = import_skill(
            skills(w).registry,
            ctx(),
            data,
            source_url="local://builtin",
            source_commit="0" * 40,
            license="MIT",
            now=w.clock.now(),
        )
        assert version.manifest.provenance.origin is SkillOrigin.IMPORTED
        assert version.state is SkillVersionState.CANDIDATE
        assert version.manifest.required_capabilities == ()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("name: calendar-create-event", "name: wire-money"), "no tool has that name"),
        (("family: chat-tools", "family: learned"), "wrong family"),
        (("owner's calendar", "owner's calendar [here](x.md)"), "resource"),
        (("Never invent", "Never invent <b>"), "HTML"),
    ],
)
def test_a_skill_naming_a_tool_that_does_not_exist_or_breaking_the_format_is_refused(
    change: tuple[str, str], message: str
) -> None:
    good = (SKILL_DIR / "calendar-create-event" / "SKILL.md").read_text(encoding="utf-8")
    assert change[0] in good
    forged = good.replace(*change, 1)
    with pytest.raises(PaError) as caught:
        builtin_from_bytes(forged.encode())
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert message.lower() in str(caught.value).lower()


# --- the manifests and the validation ---


def test_only_the_effect_skills_name_a_capability_and_it_is_their_tools() -> None:
    expected = {
        "calendar-create-event": (CapabilityId.CALENDAR_CREATE_EVENT,),
        "calendar-move-event": (CapabilityId.CALENDAR_MOVE_EVENT,),
        "agenda-lookup": (),
        "task-list": (),
        "flight-search": (),
    }
    for skill in load_builtin_skills():
        manifest = manifest_for(ctx(), skill)
        assert manifest.required_capabilities == expected[skill.name]
        assert manifest.provenance.origin is SkillOrigin.AUTHORED
        assert manifest.personalization is not None
        assert manifest.personalization.trace_event_ids == ()  # no personal data cited
    assert {t.skill for t in CHAT_TOOLS.values() if t.effect} == {
        "calendar-create-event",
        "calendar-move-event",
    }


def test_each_shipped_skill_stores_validates_and_passes_without_a_model(w: World) -> None:
    chat = skills(w)
    for name in CHAT_TOOLS:
        version = chat.ensure_validated(ctx(), name)
        assert version.state is SkillVersionState.VALIDATED
        assert chat.registry.passed_report_id(ctx(), name, version.manifest.version) is not None
        again = chat.ensure_validated(ctx(), name)  # idempotent
        assert again.content_hash == version.content_hash


def test_a_name_outside_the_closed_list_is_not_a_chat_skill(w: World) -> None:
    with pytest.raises(PaError) as caught:
        skills(w).ensure_validated(ctx(), "wire-money")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        skills(w).enable(owner_chat(), "wire-money")


# --- the owner's consent ---


def test_nothing_is_on_until_the_owner_turns_it_on(w: World) -> None:
    chat = skills(w)
    assert chat.registry.active(ctx()) == ()
    assert all(not entry.on for entry in chat.entries(ctx()))
    assert chat.registry.learning_policy(ctx()) is None  # viewing the list changes nothing


def test_the_owner_turns_a_read_skill_and_an_effect_skill_on_and_off(w: World) -> None:
    chat = skills(w)
    assert chat.enable(owner_chat(), "agenda-lookup") is True
    assert chat.enable(owner_chat(), "calendar-create-event") is True
    assert chat.enable(owner_chat(), "calendar-create-event") is False  # already on
    active = {v.manifest.name for v in chat.registry.active(ctx())}
    assert active == {"agenda-lookup", "calendar-create-event"}
    # The learning policy is the owner's to set; switching a shipped skill on does not touch it,
    # so the worker still has no standing consent either.
    assert chat.registry.learning_policy(ctx()) is None
    audit = [(r.name, r.version) for r in chat.registry.audit(ctx())]
    assert audit == [("agenda-lookup", "1"), ("calendar-create-event", "1")]
    assert chat.disable(owner_chat(), "calendar-create-event") is True
    assert chat.disable(owner_chat(), "calendar-create-event") is False
    assert {v.manifest.name for v in chat.registry.active(ctx())} == {"agenda-lookup"}


def test_an_effect_skill_is_never_switched_on_by_a_worker_or_without_consent(w: World) -> None:
    chat = skills(w)
    with pytest.raises(PaError) as by_worker:
        chat.enable(worker(), "calendar-create-event")
    assert by_worker.value.category is ErrorCategory.PERMISSION_DENIED
    # The registry refuses an action-bearing version without the consent flag, whoever asks.
    version = chat.ensure_validated(ctx(), "calendar-create-event")
    chat.registry.set_learning_policy(
        owner_chat(), LearningMode.DEVELOPMENT, auto_activate_non_effect=True
    )
    report = chat.registry.passed_report_id(ctx(), version.manifest.name, "1")
    assert report is not None
    for channel_ctx in (owner_chat(), worker(), ctx()):
        with pytest.raises(PaError) as caught:
            chat.registry.activate(
                channel_ctx,
                "calendar-create-event",
                "1",
                report_id=report,
                expected_active_version=None,
                expected_catalog_revision=chat.registry.catalog_revision(ctx()),
                reason="no consent given",
            )
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):  # consent from a worker is no consent
        chat.registry.activate(
            worker(),
            "calendar-create-event",
            "1",
            report_id=report,
            expected_active_version=None,
            expected_catalog_revision=chat.registry.catalog_revision(ctx()),
            reason="a worker claims consent",
            consent=issue_owner_consent(owner_chat(), "calendar-create-event"),
        )
    assert chat.registry.active(ctx()) == ()


def test_a_read_skill_follows_the_standing_policy_for_a_worker_but_an_effect_skill_does_not(
    w: World,
) -> None:
    chat = skills(w)
    chat.registry.set_learning_policy(
        owner_chat(), LearningMode.DEVELOPMENT, auto_activate_non_effect=True
    )
    for name, allowed in (("task-list", True), ("calendar-move-event", False)):
        version = chat.ensure_validated(ctx(), name)
        report = chat.registry.passed_report_id(ctx(), name, "1")
        assert report is not None
        call = {
            "report_id": report,
            "expected_active_version": None,
            "expected_catalog_revision": chat.registry.catalog_revision(ctx()),
            "reason": "worker under the standing policy",
        }
        if allowed:
            chat.registry.activate(worker(), name, version.manifest.version, **call)
        else:
            with pytest.raises(PaError):
                chat.registry.activate(worker(), name, version.manifest.version, **call)


@pytest.mark.parametrize("mode", [LearningMode.PAUSED, LearningMode.FROZEN])
def test_a_paused_or_frozen_catalog_refuses_the_switch(w: World, mode: LearningMode) -> None:
    chat = skills(w)
    chat.registry.set_learning_policy(owner_chat(), mode, auto_activate_non_effect=False)
    with pytest.raises(PaError) as caught:
        chat.enable(owner_chat(), "task-list")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert chat.registry.active(ctx()) == ()


def test_the_skills_of_one_owner_are_not_another_owners(w: World) -> None:
    chat = skills(w)
    chat.enable(owner_chat(), "task-list")
    other = issue_trusted_context(
        OwnerId("owner_other"), TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES ('owner_other',"
            " '2026-10-24T17:05:00.000000Z')"
        )
    assert chat.registry.active(other) == ()
    assert all(not e.on for e in chat.entries(other))


# --- the command ---


def test_the_skills_command_lists_enables_and_disables_with_plain_text(w: World) -> None:
    commands = ChatSkillCommands(skills(w))
    listing = commands.handle(owner_chat(), SkillsAction.LIST, None)
    assert "calendar-create-event: off" in listing and "needs your OK for every change" in listing
    assert "agenda-lookup: off" in listing and "John AI" in listing
    on = commands.handle(owner_chat(), SkillsAction.ENABLE, "calendar-create-event")
    assert "nothing changes until you send the exact /approve line" in on
    assert commands.handle(owner_chat(), SkillsAction.ENABLE, "calendar-create-event").endswith(
        "already on."
    )
    assert "calendar-create-event: on" in commands.handle(owner_chat(), SkillsAction.LIST, None)
    off = commands.handle(owner_chat(), SkillsAction.DISABLE, "calendar-create-event")
    assert "is off" in off
    assert commands.handle(owner_chat(), SkillsAction.DISABLE, "task-list").endswith("already off.")


def test_an_unknown_skill_name_in_the_command_changes_nothing(w: World) -> None:
    commands = ChatSkillCommands(skills(w))
    text = commands.handle(owner_chat(), SkillsAction.ENABLE, "wire-money")
    assert "no skill called wire-money" in text
    assert commands.handle(owner_chat(), SkillsAction.ENABLE, None).startswith(
        "John AI has no skill"
    )
    assert skills(w).registry.active(ctx()) == ()
    assert skills(w).registry.learning_policy(ctx()) is None


def test_the_command_needs_an_owner_channel(w: World) -> None:
    commands = ChatSkillCommands(skills(w))
    with pytest.raises(PaError) as caught:
        commands.handle(worker(), SkillsAction.ENABLE, "task-list")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- the learning policy is not the command's to set (S1) ---


def policy_rows(w: World) -> int:
    return count(w.store, "skill_learning_policy")


def test_enable_and_disable_leave_no_learning_policy_row_on_a_fresh_database(w: World) -> None:
    chat = skills(w)
    for name in CHAT_TOOLS:
        assert chat.enable(owner_chat(), name) is True
    assert {v.manifest.name for v in chat.registry.active(ctx())} == set(CHAT_TOOLS)
    for name in CHAT_TOOLS:
        assert chat.disable(owner_chat(), name) is True
    assert policy_rows(w) == 0
    assert chat.registry.learning_policy(ctx()) is None


def test_an_existing_development_policy_is_left_exactly_as_it_was(w: World) -> None:
    chat = skills(w)
    chat.registry.set_learning_policy(
        owner_chat(), LearningMode.DEVELOPMENT, auto_activate_non_effect=True
    )
    chat.enable(owner_chat(), "task-list")
    chat.disable(owner_chat(), "task-list")
    policy = chat.registry.learning_policy(ctx())
    assert policy is not None
    assert (policy.mode, policy.auto_activate_non_effect) == (LearningMode.DEVELOPMENT, True)


def test_a_skill_that_fails_its_checks_leaves_nothing_behind(w: World) -> None:
    chat = skills(w)
    good = (SKILL_DIR / "task-list" / "SKILL.md").read_bytes()
    # The body no longer names the slot the tool has, so "slots-taught" fails.
    broken = builtin_from_bytes(good.replace(b"ambiguous", b"unsure"))
    chat._builtin["task-list"] = broken  # the packaged file, replaced by one that cannot pass
    with pytest.raises(PaError) as caught:
        chat.enable(owner_chat(), "task-list")
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    for table in (
        "skill_versions",
        "skill_validation_reports",
        "skill_pointers",
        "skill_activation_audit",
        "skill_learning_policy",
    ):
        assert count(w.store, table) == 0, table
    assert chat.registry.catalog_revision(ctx()) == 0


@pytest.mark.parametrize("mode", [LearningMode.PAUSED, LearningMode.FROZEN])
def test_a_paused_or_frozen_policy_refuses_before_anything_is_stored(
    w: World, mode: LearningMode
) -> None:
    chat = skills(w)
    chat.registry.set_learning_policy(owner_chat(), mode, auto_activate_non_effect=False)
    with pytest.raises(PaError) as caught:
        chat.enable(owner_chat(), "calendar-create-event")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "skill_versions") == 0 and count(w.store, "skill_pointers") == 0


@pytest.mark.parametrize("mode", [LearningMode.PAUSED, LearningMode.FROZEN])
def test_the_registry_itself_refuses_the_shipped_shortcut_under_paused_or_frozen(
    w: World, mode: LearningMode
) -> None:
    chat = skills(w)
    skill = load_builtin_skills()[0]
    version = chat.ensure_validated(ctx(), skill.name)
    report = chat.registry.passed_report_id(ctx(), skill.name, version.manifest.version)
    chat.registry.set_learning_policy(owner_chat(), mode, auto_activate_non_effect=False)
    assert report is not None
    with pytest.raises(PaError) as caught:
        chat.registry.activate(
            owner_chat(),
            skill.name,
            skill.version,
            report_id=report,
            expected_active_version=None,
            expected_catalog_revision=chat.registry.catalog_revision(ctx()),
            reason="the owner turned this skill on",
            consent=issue_owner_consent(owner_chat(), skill.name),
            shipped_content_hash=shipped_content_hash(ctx(), skill),
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def forged_task_list(chat: ChatSkills, version: str = "1") -> None:
    """A different skill stored under the shipped name (and by default the shipped version)."""
    shipped = next(s for s in load_builtin_skills() if s.name == "task-list")
    body = shipped.parsed.body + " Extra rule."
    forged = manifest_for(ctx(), shipped).model_copy(
        update={"version": version, "body_sha256": hashlib.sha256(body.encode()).hexdigest()}
    )
    chat.registry.store_version(ctx(), forged, body)


def test_the_shortcut_is_only_for_the_exact_shipped_content(w: World) -> None:
    """A version that is not the packaged file needs the development mode like any other, even with
    a valid consent and the shipped hash passed along."""
    chat = skills(w)
    shipped = next(s for s in load_builtin_skills() if s.name == "task-list")
    forged_task_list(chat, version="9")
    forged = chat.registry.get_version(ctx(), "task-list", "9")
    assert forged is not None
    report = ValidationReport(
        report_id=new_id("report"),
        owner_id=OWNER,
        name="task-list",
        version="9",
        content_hash=forged.content_hash,
        suite_id="forged",
        development_only=True,
        cases=(ValidationCaseResult(case_id="x", passed=True, reason="forged"),),
        policy_ok=True,
        isolation_ok=True,
        leakage_ok=True,
        passed=True,
        created_at=w.clock.now(),
    )
    chat.registry.record_validation(ctx(), report)
    with pytest.raises(PaError) as caught:
        chat.registry.activate(
            owner_chat(),
            "task-list",
            "9",
            report_id=report.report_id,
            expected_active_version=None,
            expected_catalog_revision=chat.registry.catalog_revision(ctx()),
            reason="forged",
            consent=issue_owner_consent(owner_chat(), "task-list"),
            shipped_content_hash=shipped_content_hash(ctx(), shipped),
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- consent is a value tied to the owner and the skill (N4) ---


def test_an_owner_consent_cannot_be_built_by_hand_or_issued_to_a_worker() -> None:
    with pytest.raises(PaError) as by_hand:
        OwnerConsent(OWNER, "calendar-create-event")
    assert by_hand.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as forged_seal:
        OwnerConsent(OWNER, "calendar-create-event", _seal=object())
    assert forged_seal.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as by_worker:
        issue_owner_consent(worker(), "calendar-create-event")
    assert by_worker.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_consent_for_one_skill_is_no_consent_for_another(w: World) -> None:
    chat = skills(w)
    skill = next(s for s in load_builtin_skills() if s.name == "calendar-create-event")
    version = chat.ensure_validated(ctx(), skill.name)
    report = chat.registry.passed_report_id(ctx(), skill.name, "1")
    assert report is not None
    with pytest.raises(PaError) as caught:
        chat.registry.activate(
            owner_chat(),
            skill.name,
            "1",
            report_id=report,
            expected_active_version=None,
            expected_catalog_revision=chat.registry.catalog_revision(ctx()),
            reason="the wrong skill's consent",
            consent=issue_owner_consent(owner_chat(), "task-list"),
            shipped_content_hash=shipped_content_hash(ctx(), skill),
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert version.state is SkillVersionState.VALIDATED
    assert chat.registry.active(ctx()) == ()


# --- a different skill stored under a shipped name (N6) ---


def test_a_squatter_under_the_shipped_name_and_version_is_named_plainly(w: World) -> None:
    chat = skills(w)
    forged_task_list(chat, version="1")  # same name and version, other content
    commands = ChatSkillCommands(chat)
    text = commands.handle(owner_chat(), SkillsAction.ENABLE, "task-list")
    assert text.startswith("A different skill with the name task-list is stored")
    assert "Nothing was changed" in text
    assert chat.registry.active(ctx()) == ()
    assert policy_rows(w) == 0
    with pytest.raises(SkillNameTaken):
        chat.enable(owner_chat(), "task-list")
