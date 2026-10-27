"""Import, catalog, activation, pinning, selection and erasure of personal procedures (D7)."""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

import pytest

from pa.core.canonical import payload_hash
from pa.core.ids import FactId, OwnerId
from pa.core.models import (
    CapabilityId,
    LearningEvent,
    LearningEventKind,
    ObligationKind,
    PreconditionField,
    RuntimeMode,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillPrecondition,
    SkillVersion,
    SkillVersionState,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from pa.skills.context import MAX_CATALOG_ITEMS
from pa.skills.importer import import_skill
from pa.skills.registry import LearningMode, SkillRegistry
from pa.skills.selection import select_procedure
from tests.integration import skill_support as support
from tests.integration.skill_support import (
    BASE_BODY,
    FAMILY,
    NOW,
    OWNER_A,
    OWNER_B,
    SKILL,
    World,
    fixture_ctx,
    worker_ctx,
)

world = support.world
BLUEPRINT = support.SIM / "task-slot-preparation.SKILL.md"
SOURCE: dict[str, Any] = dict(
    source_url="https://example.invalid/skills/task-slot-preparation",
    source_commit="a" * 40,
    license="MIT",
    now=NOW,
)


def blueprint(world: World, data: bytes | None = None) -> SkillVersion:
    payload = BLUEPRINT.read_bytes() if data is None else data
    return import_skill(world.registry, fixture_ctx(OWNER_A), payload, **SOURCE)


def unchanged(world: World, owner: OwnerId = OWNER_A, *, revision: int = 0, audit: int = 0) -> None:
    ctx = fixture_ctx(owner)
    assert world.registry.catalog_revision(ctx) == revision
    assert len(world.registry.audit(ctx)) == audit


# --- D7.1 import ---------------------------------------------------------------------------


def test_import_stores_an_inactive_imported_candidate(world: World) -> None:
    version = blueprint(world)
    manifest = version.manifest
    assert version.state is SkillVersionState.CANDIDATE
    assert manifest.provenance.origin is SkillOrigin.IMPORTED
    assert manifest.provenance.source_commit == "a" * 40 and manifest.provenance.license == "MIT"
    assert manifest.personalization is None
    assert manifest.required_capabilities == () and manifest.parameters == ()
    assert version.body is not None
    assert manifest.body_sha256 == hashlib.sha256(version.body.encode("utf-8")).hexdigest()
    assert version.content_hash == payload_hash(manifest)
    ctx = fixture_ctx(OWNER_A)
    assert world.registry.active(ctx) == ()
    assert world.registry.get_version(ctx, manifest.name, manifest.version) == version
    assert world.registry.get_version(fixture_ctx(OWNER_B), manifest.name, "1") is None


GOOD = BLUEPRINT.read_text(encoding="utf-8")
REFUSED = {
    "code fence": GOOD + "\n```sh\nls\n```\n",
    "html": GOOD + "\n<b>bold</b>\n",
    "markdown link": GOOD + "\nSee [guide](guide.md).\n",
    "markdown image": GOOD + "\n![chart](chart.png)\n",
    "tab character": GOOD.replace("Read the deadline", "Read\tthe deadline"),
    "extra key": GOOD.replace("---\n# Prepare", "author: someone\n---\n# Prepare"),
    "missing key": GOOD.replace("version: 1\n", ""),
    "duplicate key": GOOD.replace("version: 1\n", "version: 1\nversion: 1\n"),
    "multi-line value": GOOD.replace("family: task-slot-preparation\n", "family: >\n"),
    "over 32 KiB": GOOD + "x" * 33_000,
    "invalid name": GOOD.replace("name: task-slot-preparation", "name: Bad Name"),
    "hidden evaluator tag": GOOD.replace("obligation_kind=deadline", "hidden_tag=gold"),
    "unknown precondition value": GOOD.replace("obligation_kind=deadline", "obligation_kind=trip"),
}


@pytest.mark.parametrize("label", sorted(REFUSED))
def test_each_forbidden_import_construct_is_refused_and_nothing_is_stored(
    world: World, label: str
) -> None:
    with pytest.raises(PaError) as caught:
        blueprint(world, REFUSED[label].encode("utf-8"))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    if label in {"markdown link", "markdown image"}:
        assert "unsupported" in str(caught.value)
    assert world.registry.list_versions(fixture_ctx(OWNER_A)) == ()


def test_the_same_bytes_import_idempotently_and_a_collision_is_refused(world: World) -> None:
    first = blueprint(world)
    assert blueprint(world) == first
    ctx = fixture_ctx(OWNER_A)
    assert len(world.registry.list_versions(ctx)) == 1
    changed = BLUEPRINT.read_text(encoding="utf-8").replace("earliest legal", "latest legal")
    with pytest.raises(PaError, match=r"invalid_input.*different content"):
        blueprint(world, changed.encode("utf-8"))
    assert world.registry.list_versions(ctx) == (first,)


def test_only_an_owner_channel_can_import(world: World) -> None:
    with pytest.raises(PaError, match="permission_denied"):
        import_skill(world.registry, worker_ctx(OWNER_A), BLUEPRINT.read_bytes(), **SOURCE)
    assert world.registry.list_versions(fixture_ctx(OWNER_A)) == ()


def test_import_is_scoped_to_the_importing_owner(world: World) -> None:
    mine = blueprint(world)
    theirs = import_skill(world.registry, fixture_ctx(OWNER_B), BLUEPRINT.read_bytes(), **SOURCE)
    assert mine.manifest.owner_id == OWNER_A and theirs.manifest.owner_id == OWNER_B
    assert mine.content_hash != theirs.content_hash
    assert len(world.registry.list_versions(fixture_ctx(OWNER_A))) == 1


def test_a_fixture_context_in_personal_mode_is_not_trusted(world: World) -> None:
    ctx = issue_trusted_context(OWNER_A, TrustedChannel.FIXTURE, RuntimeMode.PERSONAL)
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.catalog_revision(ctx)
    with pytest.raises(PaError, match="permission_denied"):
        world.learning.backlog(ctx)


# --- D7.4 activation checks ----------------------------------------------------------------


def test_an_imported_blueprint_can_never_be_activated(world: World) -> None:
    world.enable(OWNER_A)
    imported = blueprint(world)
    report = world.validate(OWNER_A, imported)  # even a validated, passed blueprint
    assert world.registry.get_version(fixture_ctx(OWNER_A), SKILL, "1") is not None
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, imported, report)
    unchanged(world)
    assert world.registry.active(fixture_ctx(OWNER_A)) == ()


def test_a_rejected_version_cannot_be_activated(world: World) -> None:
    world.enable(OWNER_A)
    version = world.add_version(OWNER_A)
    report = world.validate(OWNER_A, version, passed=False)
    stored = world.registry.get_version(fixture_ctx(OWNER_A), SKILL, "1")
    assert stored is not None and stored.state is SkillVersionState.REJECTED
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, version, report)
    unchanged(world)


def test_a_candidate_without_any_report_cannot_be_activated(world: World) -> None:
    world.enable(OWNER_A)
    version = world.add_version(OWNER_A)
    other = world.report(OWNER_A, version)
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, version, other)  # state is still candidate
    unchanged(world)


def test_a_report_for_another_version_or_hash_is_refused(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    first = world.add_version(OWNER_A, version="1")
    first_report = world.validate(OWNER_A, first)
    second = world.add_version(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    second_report = world.validate(OWNER_A, second)
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, second, first_report)  # report names version 1
    # A report row whose recorded hash no longer matches the version's content is refused too.
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE skill_validation_reports SET content_hash = ? WHERE report_id = ?",
            ("sha256:" + "0" * 64, second_report.report_id),
        )
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, second, second_report)
    unchanged(world)
    assert world.registry.active_version(ctx, SKILL) is None


def test_another_owners_report_cannot_activate_my_version(world: World) -> None:
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    mine = world.add_version(OWNER_A)
    world.validate(OWNER_A, mine)
    theirs = world.add_version(OWNER_B)
    their_report = world.validate(OWNER_B, theirs)
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, mine, their_report)
    unchanged(world, OWNER_A)
    unchanged(world, OWNER_B)


def test_an_action_bearing_manifest_fails_closed(world: World) -> None:
    world.enable(OWNER_A, auto=True)
    version = world.add_version(OWNER_A, capabilities=(CapabilityId.NOTIFY_OWNER,))
    report = world.validate(OWNER_A, version)
    with pytest.raises(PaError, match="owner consent"):
        world.activate(OWNER_A, version, report)
    unchanged(world)


@pytest.mark.parametrize("mode", [None, LearningMode.FROZEN, LearningMode.PAUSED])
def test_without_a_development_policy_no_pointer_changes(
    world: World, mode: LearningMode | None
) -> None:
    version = world.add_version(OWNER_A)
    report = world.validate(OWNER_A, version)
    if mode is not None:
        world.enable(OWNER_A, mode)
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, version, report)
    unchanged(world)


def test_frozen_mode_denies_every_catalog_write(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    world.install(OWNER_A)
    candidate = world.add_version(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    report = world.report(OWNER_A, candidate)
    world.enable(OWNER_A, LearningMode.FROZEN)
    revision = world.registry.catalog_revision(ctx)
    with pytest.raises(PaError, match="permission_denied"):
        blueprint(world)
    with pytest.raises(PaError, match="permission_denied"):
        world.add_version(OWNER_A, version="3", body=BASE_BODY + "- Check the mail\n")
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.record_validation(ctx, report)
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, candidate, report)
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.rollback(
            ctx, SKILL, "1", expected_catalog_revision=revision, reason="synthetic"
        )
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.disable(ctx, SKILL, expected_catalog_revision=revision, reason="synthetic")
    assert len(world.registry.list_versions(ctx)) == 2
    assert world.registry.active_version(ctx, SKILL) == "1"
    unchanged(world, revision=1, audit=1)


@pytest.mark.parametrize("mode", [None, LearningMode.PAUSED])
def test_without_a_development_policy_only_an_owner_channel_can_disable(
    world: World, mode: LearningMode | None
) -> None:
    world.enable(OWNER_A)
    world.install(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    if mode is None:
        with world.store.writer.transaction() as conn:
            conn.execute("DELETE FROM skill_learning_policy")
    else:
        world.enable(OWNER_A, mode)
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.disable(
            worker_ctx(OWNER_A), SKILL, expected_catalog_revision=1, reason="synthetic"
        )
    assert world.registry.active_version(ctx, SKILL) == "1"
    off = world.registry.disable(
        ctx, SKILL, expected_catalog_revision=1, reason="owner turned it off"
    )
    assert off.version is None and off.catalog_revision == 2
    assert world.registry.active(ctx) == ()


def test_a_stale_catalog_revision_or_active_version_writes_nothing(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    first = world.add_version(OWNER_A, version="1")
    first_report = world.validate(OWNER_A, first)
    with pytest.raises(PaError, match="stale_revision"):
        world.registry.activate(
            ctx,
            SKILL,
            "1",
            report_id=first_report.report_id,
            expected_active_version=None,
            expected_catalog_revision=5,
            reason="synthetic",
        )
    unchanged(world)
    world.activate(OWNER_A, first, first_report)
    second = world.add_version(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    second_report = world.validate(OWNER_A, second)
    with pytest.raises(PaError, match="stale_revision"):
        world.registry.activate(
            ctx,
            SKILL,
            "2",
            report_id=second_report.report_id,
            expected_active_version=None,  # version 1 is active
            expected_catalog_revision=1,
            reason="synthetic",
        )
    with pytest.raises(PaError, match="stale_revision"):
        world.registry.activate(
            ctx,
            SKILL,
            "2",
            report_id=second_report.report_id,
            expected_active_version="1",
            expected_catalog_revision=0,
            reason="synthetic",
        )
    assert world.registry.active_version(ctx, SKILL) == "1"
    unchanged(world, revision=1, audit=1)


# --- D7.4 activate, activate, rollback, disable --------------------------------------------


def test_activate_activate_rollback_then_disable_keep_pointer_head_and_audit_in_step(
    world: World,
) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    first = world.add_version(OWNER_A, version="1")
    first_report = world.validate(OWNER_A, first)
    second = world.add_version(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    second_report = world.validate(OWNER_A, second)
    one = world.activate(OWNER_A, first, first_report)
    two = world.activate(OWNER_A, second, second_report)
    back = world.registry.rollback(
        ctx, SKILL, "1", expected_catalog_revision=2, reason="synthetic rollback"
    )
    assert (one.catalog_revision, one.version, one.previous_version) == (1, "1", None)
    assert (two.catalog_revision, two.version, two.previous_version) == (2, "2", "1")
    assert (back.catalog_revision, back.version, back.previous_version) == (3, "1", "2")
    assert back.report_id == first_report.report_id
    assert world.registry.active_version(ctx, SKILL) == "1"
    assert world.registry.catalog_revision(ctx) == 3
    audit = world.registry.audit(ctx)
    assert [(a.catalog_revision, a.version, a.previous_version) for a in audit] == [
        (1, "1", None),
        (2, "2", "1"),
        (3, "1", "2"),
    ]
    off = world.registry.disable(
        ctx, SKILL, expected_catalog_revision=3, reason="owner turned it off"
    )
    assert (off.catalog_revision, off.version, off.previous_version) == (4, None, "1")
    assert world.registry.active(ctx) == () and world.registry.active_version(ctx, SKILL) is None
    assert len(world.registry.audit(ctx)) == 4
    with pytest.raises(PaError, match="invalid_input"):
        world.registry.disable(ctx, SKILL, expected_catalog_revision=4, reason="again")
    assert world.registry.catalog_revision(ctx) == 4


def test_rollback_needs_a_retained_validated_version_with_a_passed_report(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    first = world.add_version(OWNER_A, version="1")
    world.activate(OWNER_A, first, world.validate(OWNER_A, first))
    bad = world.add_version(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    world.validate(OWNER_A, bad, passed=False)
    pending = world.add_version(OWNER_A, version="3", body=BASE_BODY + "- Check the mail\n")
    assert pending.state is SkillVersionState.CANDIDATE
    for target, category in (("2", "permission_denied"), ("3", "permission_denied")):
        with pytest.raises(PaError, match=category):
            world.registry.rollback(
                ctx, SKILL, target, expected_catalog_revision=1, reason="synthetic"
            )
    with pytest.raises(PaError, match="source_unavailable"):
        world.registry.rollback(ctx, SKILL, "9", expected_catalog_revision=1, reason="synthetic")
    spare = world.add_version(OWNER_A, version="4", body=BASE_BODY + "- Check the folder\n")
    world.validate(OWNER_A, spare)
    with pytest.raises(PaError, match="stale_revision"):
        world.registry.rollback(ctx, SKILL, "4", expected_catalog_revision=7, reason="synthetic")
    assert world.registry.active_version(ctx, SKILL) == "1"
    unchanged(world, revision=1, audit=1)


def test_pointer_changes_are_per_owner(world: World) -> None:
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    world.install(OWNER_A)
    assert world.registry.active(fixture_ctx(OWNER_B)) == ()
    assert world.registry.catalog_revision(fixture_ctx(OWNER_B)) == 0
    world.install(OWNER_B)
    assert world.registry.catalog_revision(fixture_ctx(OWNER_A)) == 1
    assert world.registry.catalog_revision(fixture_ctx(OWNER_B)) == 1


def test_a_failed_audit_insert_rolls_back_the_pointer_and_the_head(world: World) -> None:
    world.enable(OWNER_A)
    version = world.add_version(OWNER_A)
    report = world.validate(OWNER_A, version)
    with world.store.writer.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER synthetic_audit_failure BEFORE INSERT ON skill_activation_audit"
            " BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic audit failure"):
        world.activate(OWNER_A, version, report)
    ctx = fixture_ctx(OWNER_A)
    assert world.registry.catalog_revision(ctx) == 0
    assert world.registry.active_version(ctx, SKILL) is None
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM skill_pointers").fetchone()[0] == 0


# --- D7.4 episode pinning ------------------------------------------------------------------


def test_pins_survive_a_later_activation_and_are_not_reread(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    world.install(OWNER_A, version="1")
    episode = world.episode(OWNER_A, "one")
    pins = world.registry.pin_episode(ctx, episode)
    assert [(p.name, p.version) for p in pins] == [(SKILL, "1")]
    world.install(OWNER_A, version="2", body=BASE_BODY + "- Check the notes\n")
    assert world.registry.active_version(ctx, SKILL) == "2"
    assert world.registry.pin_episode(ctx, episode) == pins
    assert [s.version for s in world.registry.skill_context(ctx, episode).index()] == ["1"]
    later = world.episode(OWNER_A, "two")
    assert [p.version for p in world.registry.pin_episode(ctx, later)] == ["2"]
    with world.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT version, catalog_revision FROM episode_skill_pins WHERE episode_id = ?",
            (episode,),
        ).fetchall()
    assert [tuple(r) for r in rows] == [("1", 1)]


def test_an_episode_that_pinned_nothing_does_not_pick_up_a_later_activation(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    episode = world.episode(OWNER_A, "empty")
    assert world.registry.pin_episode(ctx, episode) == ()
    world.install(OWNER_A)
    assert world.registry.pin_episode(ctx, episode) == ()
    assert len(world.registry.pin_episode(ctx, world.episode(OWNER_A, "next"))) == 1


def test_pins_never_include_another_owners_skills_or_episodes(world: World) -> None:
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    world.install(OWNER_B)
    episode_a = world.episode(OWNER_A, "mine")
    assert world.registry.pin_episode(fixture_ctx(OWNER_A), episode_a) == ()
    with pytest.raises(PaError, match="invalid_input"):
        world.registry.pin_episode(fixture_ctx(OWNER_B), episode_a)
    with pytest.raises(PaError, match="invalid_input"):
        world.registry.pin_episode(fixture_ctx(OWNER_A), "episode_that_does_not_exist")


def test_a_pinned_version_erased_later_is_omitted_and_reported(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    version = world.install(OWNER_A)
    episode = world.episode(OWNER_A, "erase")
    assert len(world.registry.pin_episode(ctx, episode)) == 1
    personalization = version.manifest.personalization
    assert personalization is not None
    erase_event_body(world.store, ctx, personalization.trace_event_ids[0])
    skills = world.registry.episode_skills(ctx, episode)
    assert skills.versions == () and skills.omitted == (f"{SKILL}@1",)
    assert skills.context.index() == ()
    assert world.registry.pin_episode(ctx, episode) == ()


def test_a_body_that_no_longer_matches_its_digest_is_omitted_not_served(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    world.install(OWNER_A)
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE skill_versions SET body = body || 'tampered'")
    skills = world.registry.episode_skills(ctx, world.episode(OWNER_A, "digest"))
    assert skills.versions == () and skills.omitted == (f"{SKILL}@1",)


LATE = (
    "Prepare a study slot for the owner from the calendar and the notes, "
    "only when the deadline has an exact date"
)


def test_the_catalog_line_keeps_a_qualifier_written_after_character_sixty(world: World) -> None:
    world.enable(OWNER_A)
    assert LATE.index("only when") > 60
    world.install(
        OWNER_A,
        description=LATE,
        preconditions=(
            SkillPrecondition(field=PreconditionField.DUE_PRECISION, allowed=("date",)),
        ),
    )
    ctx = fixture_ctx(OWNER_A)
    (line,) = world.registry.catalog_lines(ctx, world.episode(OWNER_A, "lines"))
    assert line.startswith(f"{SKILL}@1: Prepare a study slot")
    assert "exact date" not in line and "..." in line
    assert line.endswith("[when due_precision=date]")


# --- D7.4 deterministic selection ----------------------------------------------------------


def test_learned_beats_authored_and_an_authored_choice_is_flagged_as_fallback(
    world: World,
) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    world.install(OWNER_A, name="study-slot-basic")
    world.add_version(OWNER_A, name="study-slot-tuned", version="1")  # the learned version's parent
    world.install(
        OWNER_A,
        name="study-slot-tuned",
        version="2",
        origin=SkillOrigin.LEARNED,
        parent="1",
        body=BASE_BODY + "- Prefer the morning\n",
    )
    episode = world.episode(OWNER_A, "learned")
    chosen = select_procedure(world.registry, ctx, episode, world.obligation(OWNER_A))
    assert (chosen.name, chosen.version, chosen.fallback) == ("study-slot-tuned", "2", False)
    world.registry.disable(
        ctx,
        "study-slot-tuned",
        expected_catalog_revision=world.registry.catalog_revision(ctx),
        reason="synthetic disable",
    )
    fallback = select_procedure(
        world.registry, ctx, world.episode(OWNER_A, "authored"), world.obligation(OWNER_A)
    )
    assert (fallback.name, fallback.version, fallback.fallback) == ("study-slot-basic", "1", True)


@pytest.mark.parametrize(
    ("kind", "tentative"),
    [(ObligationKind.BILL, False), (ObligationKind.DEADLINE, True)],
    ids=["kind", "tentative"],
)
def test_a_non_matching_obligation_abstains(
    world: World, kind: ObligationKind, tentative: bool
) -> None:
    world.enable(OWNER_A)
    world.install(OWNER_A)
    episode = world.episode(OWNER_A, "abstain")
    obligation = world.obligation(OWNER_A, kind=kind, tentative=tentative)
    chosen = select_procedure(world.registry, fixture_ctx(OWNER_A), episode, obligation)
    assert chosen.name is None and chosen.version is None and not chosen.fallback


def test_another_owners_active_skill_is_never_selected(world: World) -> None:
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    world.install(OWNER_B)
    episode_a = world.episode(OWNER_A, "isolated")
    chosen = select_procedure(
        world.registry, fixture_ctx(OWNER_A), episode_a, world.obligation(OWNER_A)
    )
    assert chosen.name is None
    with pytest.raises(PaError, match="permission_denied"):
        select_procedure(world.registry, fixture_ctx(OWNER_B), episode_a, world.obligation(OWNER_A))
    mine = select_procedure(
        world.registry,
        fixture_ctx(OWNER_B),
        world.episode(OWNER_B, "theirs"),
        world.obligation(OWNER_B),
    )
    assert mine.name == SKILL


def test_a_skill_activated_after_pinning_is_not_selected_for_that_episode(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    episode = world.episode(OWNER_A, "before")
    world.registry.pin_episode(ctx, episode)
    world.install(OWNER_A)
    assert select_procedure(world.registry, ctx, episode, world.obligation(OWNER_A)).name is None
    fresh = world.episode(OWNER_A, "after")
    assert select_procedure(world.registry, ctx, fresh, world.obligation(OWNER_A)).name == SKILL


def test_ties_between_matching_versions_break_by_name(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    for name in ("zeta-slot", "alpha-slot", "mid-slot"):
        world.install(OWNER_A, name=name)
    episode = world.episode(OWNER_A, "ties")
    chosen = select_procedure(world.registry, ctx, episode, world.obligation(OWNER_A))
    assert (chosen.name, chosen.fallback) == ("alpha-slot", True)
    for name in ("zeta-tuned", "alpha-tuned"):
        world.add_version(OWNER_A, name=name, version="1")
        world.install(
            OWNER_A,
            name=name,
            version="2",
            origin=SkillOrigin.LEARNED,
            parent="1",
            body=BASE_BODY + "- Prefer the morning\n",
        )
    later = select_procedure(
        world.registry, ctx, world.episode(OWNER_A, "ties-learned"), world.obligation(OWNER_A)
    )
    assert (later.name, later.fallback) == ("alpha-tuned", False)


def test_a_description_over_1024_bytes_is_refused_at_store_and_import(world: World) -> None:
    description = "é" * 600  # 600 characters, 1,200 UTF-8 bytes
    with pytest.raises(PaError, match="invalid_input"):
        world.add_version(OWNER_A, description=description)
    wide = "\n".join(
        f"description: {description}" if line.startswith("description:") else line
        for line in GOOD.split("\n")
    )
    assert wide != GOOD
    with pytest.raises(PaError, match="invalid_input"):
        blueprint(world, wide.encode("utf-8"))
    assert world.registry.list_versions(fixture_ctx(OWNER_A)) == ()


def test_a_pinned_version_that_cannot_be_served_is_omitted_and_never_breaks_the_episode(
    world: World,
) -> None:
    world.enable(OWNER_A)
    world.install(OWNER_A, name="good-slot")
    manifest = world.manifest(OWNER_A, name="long-slot", description="é" * 600)
    with world.store.writer.transaction() as conn:  # a row written before the byte limit existed
        conn.execute(
            "INSERT INTO skill_versions (owner_id, name, version, family, origin, state,"
            " manifest_json, body, content_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                OWNER_A,
                "long-slot",
                "1",
                FAMILY,
                "authored",
                "validated",
                manifest.model_dump_json(),
                BASE_BODY,
                payload_hash(manifest),
                to_text(NOW),
            ),
        )
        conn.execute(
            "INSERT INTO skill_pointers (owner_id, name, family, active_version, suspended,"
            " catalog_revision) VALUES (?, 'long-slot', ?, '1', 0, 1)",
            (OWNER_A, FAMILY),
        )
    skills = world.registry.episode_skills(fixture_ctx(OWNER_A), world.episode(OWNER_A, "bytes"))
    assert [v.manifest.name for v in skills.versions] == ["good-slot"]
    assert skills.omitted == ("long-slot@1",)
    assert [s.name for s in skills.context.index()] == ["good-slot"]


def test_more_than_the_catalog_limit_of_active_skills_pins_the_first_and_reports_the_rest(
    world: World,
) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    for number in range(MAX_CATALOG_ITEMS + 1):
        world.install(OWNER_A, name=f"slot-{number:02d}")
    episode = world.episode(OWNER_A, "many")
    skills = world.registry.episode_skills(ctx, episode)
    assert len(skills.versions) == MAX_CATALOG_ITEMS
    assert skills.omitted == (f"slot-{MAX_CATALOG_ITEMS:02d}@1",)
    assert world.registry.episode_skills(ctx, episode).omitted == skills.omitted


# --- D7.5 erasure and restart --------------------------------------------------------------


def test_erasing_a_trace_source_suspends_purges_and_does_not_revive_after_restart(
    world: World,
) -> None:
    world.enable(OWNER_A)
    world.enable(OWNER_B)
    ctx = fixture_ctx(OWNER_A)
    version = world.install(OWNER_A)
    world.install(OWNER_B)
    personalization = version.manifest.personalization
    assert personalization is not None
    trace = personalization.trace_event_ids[0]
    assert world.learning.record(
        ctx,
        LearningEvent(
            learning_event_id="le_trace",
            owner_id=OWNER_A,
            family=FAMILY,
            kind=LearningEventKind.VERIFIED_SUCCESS,
            trace_event_ids=(trace,),
            recorded_at=NOW,
        ),
    )
    before = world.registry.catalog_revision(ctx)
    erase_event_body(world.store, ctx, trace)
    assert world.registry.active(ctx) == ()
    assert world.registry.catalog_revision(ctx) == before + 1
    last = world.registry.audit(ctx)[-1]
    assert last.version is None and last.previous_version == "1" and "erased" in last.reason
    stored = world.registry.get_version(ctx, SKILL, "1")
    assert stored is not None
    assert stored.state is SkillVersionState.ERASED and stored.body is None
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM learning_events").fetchone()[0] == 0
        pointer = conn.execute(
            "SELECT active_version, suspended FROM skill_pointers WHERE owner_id = ?", (OWNER_A,)
        ).fetchone()
    assert tuple(pointer) == (None, 1)
    assert len(world.registry.active(fixture_ctx(OWNER_B))) == 1  # another owner is untouched
    with open_store(world.store.db.path) as reopened:
        again = SkillRegistry(reopened, world.clock)
        assert again.active(ctx) == ()
        revived = again.get_version(ctx, SKILL, "1")
        assert revived is not None and revived.state is SkillVersionState.ERASED
        assert len(again.audit(ctx)) == len(world.registry.audit(ctx))
        assert again.pin_episode(ctx, world.episode(OWNER_A, "after-restart")) == ()


def test_an_erased_version_can_never_be_activated_again(world: World) -> None:
    world.enable(OWNER_A)
    version = world.add_version(OWNER_A)
    report = world.validate(OWNER_A, version)
    personalization = version.manifest.personalization
    assert personalization is not None
    erase_event_body(world.store, fixture_ctx(OWNER_A), personalization.trace_event_ids[0])
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, version, report)
    assert world.registry.active(fixture_ctx(OWNER_A)) == ()


PRIVATE_WINDOW = "07:13-11:47"
PRIVATE_RATIONALE = "private-rationale-the-owner-studies-before-the-dentist"
PRIVATE_GOAL = "private-goal-morning-focus"
PRIVATE_FACT = "fact_private_study_window"
PRIVATE_FEEDBACK = "feedback_private_study_window"


def test_erasure_purges_every_private_value_from_the_version_manifest(world: World) -> None:
    """Plan 24.7: provenance alone does not allow keeping private values."""
    world.enable(OWNER_A)
    ref = world.event(OWNER_A, "private_trace")
    base = world.manifest(OWNER_A, trace=(ref.source_event_id,))
    personalization = base.personalization
    assert personalization is not None
    manifest = base.model_copy(
        update=dict(
            description="Prepare slots for the dentist-adjacent morning",
            stop_conditions=("private-stop-no-slot-before-the-dentist",),
            parameters=(
                SkillParameter(
                    name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
                    value=PRIVATE_WINDOW,
                    source_fact_id=FactId(PRIVATE_FACT),
                ),
            ),
            personalization=personalization.model_copy(
                update=dict(
                    goal=PRIVATE_GOAL,
                    rationale=PRIVATE_RATIONALE,
                    feedback_keys=(PRIVATE_FEEDBACK,),
                    preference_fact_ids=(FactId(PRIVATE_FACT),),
                )
            ),
        )
    )
    ctx = fixture_ctx(OWNER_A)
    version = world.registry.store_version(
        ctx, manifest, BASE_BODY, support_event_ids=(ref.source_event_id,)
    )
    report = world.validate(OWNER_A, version)
    world.activate(OWNER_A, version, report)
    with world.store.db.reader() as conn:
        before = "".join(conn.execute("SELECT manifest_json FROM skill_versions").fetchone())
    for secret in (PRIVATE_WINDOW, PRIVATE_RATIONALE, PRIVATE_FACT, str(ref.source_event_id)):
        assert secret in before  # the scan below is meaningful

    erase_event_body(world.store, ctx, ref.source_event_id)

    with world.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT * FROM skill_versions WHERE owner_id = ?", (OWNER_A,)
        ).fetchall()
        pointer = conn.execute(
            "SELECT active_version, suspended FROM skill_pointers WHERE owner_id = ?", (OWNER_A,)
        ).fetchone()
    assert len(rows) == 1 and rows[0]["state"] == "erased" and rows[0]["body"] is None
    text = " ".join(str(value) for row in rows for value in tuple(row))
    for secret in (
        PRIVATE_WINDOW,
        PRIVATE_RATIONALE,
        PRIVATE_GOAL,
        PRIVATE_FACT,
        PRIVATE_FEEDBACK,
        "private-stop",
        "dentist",
        str(ref.source_event_id),
        "07:13",
    ):
        assert secret not in text, secret
    # Identity survives for audit; the pointer stays suspended and the row is not loadable.
    assert (rows[0]["name"], rows[0]["version"], rows[0]["family"]) == (SKILL, "1", FAMILY)
    assert rows[0]["content_hash"] == version.content_hash
    assert tuple(pointer) == (None, 1)
    stored = world.registry.get_version(ctx, SKILL, "1")
    assert stored is not None and stored.state is SkillVersionState.ERASED and stored.body is None
    assert stored.manifest.parameters == ()
    assert [v.state for v in world.registry.list_versions(ctx)] == [SkillVersionState.ERASED]
    with pytest.raises(PaError, match="permission_denied"):
        world.activate(OWNER_A, version, report)
    with pytest.raises(PaError, match="permission_denied"):
        world.registry.rollback(
            ctx,
            SKILL,
            "1",
            expected_catalog_revision=world.registry.catalog_revision(ctx),
            reason="try to revive",
        )
    assert world.registry.active(ctx) == ()
    assert world.registry.pin_episode(ctx, world.episode(OWNER_A, "after-purge")) == ()


def _move(world: World, ctx: Any, version: str, report_id: str, *, rollback: bool) -> Any:
    """Activate or roll back one named version from the current catalog state."""
    registry = world.registry
    revision = registry.catalog_revision(ctx)
    if rollback:
        return registry.rollback(
            ctx, SKILL, version, expected_catalog_revision=revision, reason="synthetic rollback"
        )
    return registry.activate(
        ctx,
        SKILL,
        version,
        report_id=report_id,
        expected_active_version=registry.active_version(ctx, SKILL),
        expected_catalog_revision=revision,
        reason="synthetic activation",
    )


def test_a_worker_needs_standing_consent_to_activate_or_roll_back(world: World) -> None:
    world.enable(OWNER_A, auto=False)
    owner = fixture_ctx(OWNER_A)
    worker = worker_ctx(OWNER_A)
    first = world.install(OWNER_A, version="1")
    second = world.add_version(OWNER_A, version="2")
    second_report = world.validate(OWNER_A, second)
    revision = world.registry.catalog_revision(owner)

    with pytest.raises(PaError, match="permission_denied"):
        _move(world, worker, "2", second_report.report_id, rollback=False)
    assert world.registry.active_version(owner, SKILL) == "1"
    assert world.registry.catalog_revision(owner) == revision

    _move(world, owner, "2", second_report.report_id, rollback=False)  # the owner may
    with pytest.raises(PaError, match="permission_denied"):
        _move(world, worker, "1", "", rollback=True)
    assert world.registry.active_version(owner, SKILL) == "2"
    _move(world, owner, "1", "", rollback=True)
    assert world.registry.active_version(owner, SKILL) == "1"
    assert first.manifest.version == "1"

    # With the owner's standing consent a worker may do both.
    world.enable(OWNER_A, auto=True)
    _move(world, worker, "2", second_report.report_id, rollback=False)
    assert world.registry.active_version(owner, SKILL) == "2"
    _move(world, worker, "1", "", rollback=True)
    assert world.registry.active_version(owner, SKILL) == "1"


def test_a_version_cannot_cite_a_retracted_support_event(world: World) -> None:
    world.enable(OWNER_A)
    ref = world.event(OWNER_A, "retracted_trace")
    manifest = world.manifest(OWNER_A, trace=(ref.source_event_id,))
    world.retract(OWNER_A, ref.source_event_id)
    with pytest.raises(PaError, match="source_unavailable"):
        world.registry.store_version(
            fixture_ctx(OWNER_A), manifest, BASE_BODY, support_event_ids=(ref.source_event_id,)
        )
    assert world.registry.list_versions(fixture_ctx(OWNER_A)) == ()
