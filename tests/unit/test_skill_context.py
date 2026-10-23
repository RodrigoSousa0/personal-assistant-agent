from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from pa.core.ids import OwnerId
from pa.skills.context import PinnedSkill, SkillContext

OWNER = OwnerId("owner_synthetic")
BODY = (
    "# Prepare a task slot\nRead current context; propose a legal slot; stop if facts are missing."
)


def asset(*, name: str = "task-slot", owner: OwnerId = OWNER) -> PinnedSkill:
    return PinnedSkill(
        owner_id=owner,
        name=name,
        version="v1",
        description="Prepare a source-backed task-slot proposal",
        body=BODY,
        sha256=hashlib.sha256(BODY.encode("utf-8")).hexdigest(),
    )


def test_index_is_metadata_only_and_bounded() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    summary = library.index()[0]
    assert summary.name == "task-slot"
    assert summary.version == "v1"
    assert len(summary.description) <= 60
    assert not hasattr(summary, "body")


def test_selected_body_then_repeat_stub_and_reset_after_prune() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    first = library.load("task-slot")
    assert first.content == BODY and not first.unchanged
    library.mark_admitted(first)
    repeat = library.load("task-slot")
    assert repeat.content is None and repeat.unchanged
    assert repeat.sha256 == first.sha256
    library.reset_context()
    assert library.load("task-slot").content == BODY


def test_a_read_rejected_by_prompt_budget_is_not_prematurely_deduplicated() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    library.load("task-slot")
    # Caller did not admit it to the prompt, so it cannot be replaced by a stub.
    assert library.load("task-slot").content == BODY


def test_an_admission_receipt_must_match_the_pinned_full_body() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    view = library.load("task-slot")
    with pytest.raises(ValueError, match="admission"):
        library.mark_admitted(replace(view, content="different"))
    with pytest.raises(ValueError, match="admission"):
        library.mark_admitted(replace(view, version="v2"))
    assert library.load("task-slot").content == BODY


def test_separate_episodes_never_suppress_each_others_first_load() -> None:
    a = SkillContext(OWNER, "episode_a", [asset()])
    b = SkillContext(OWNER, "episode_b", [asset()])
    a.mark_admitted(a.load("task-slot"))
    assert b.load("task-slot").content == BODY


def test_different_skills_have_independent_loads() -> None:
    library = SkillContext(OWNER, "episode_a", [asset(), asset(name="study-slot")])
    library.mark_admitted(library.load("task-slot"))
    assert library.load("study-slot").content == BODY


def test_old_or_other_context_view_cannot_acknowledge_a_new_context() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    other = SkillContext(OWNER, "episode_a", [asset()])
    view = library.load("task-slot")
    with pytest.raises(ValueError, match="admission"):
        other.mark_admitted(view)
    library.reset_context()
    with pytest.raises(ValueError, match="admission"):
        library.mark_admitted(view)
    assert library.load("task-slot").content == BODY


def test_same_length_body_change_cannot_reuse_a_pin() -> None:
    changed = BODY.replace("legal", "valid")
    assert len(changed) == len(BODY)
    with pytest.raises(ValueError, match="digest"):
        SkillContext(OWNER, "episode_a", [replace(asset(), body=changed)])


def test_body_budget_counts_utf8_bytes() -> None:
    body = "明" * 11_000
    pin = replace(asset(), body=body, sha256=hashlib.sha256(body.encode()).hexdigest())
    with pytest.raises(ValueError, match="body"):
        SkillContext(OWNER, "episode_a", [pin])


def test_another_owners_asset_is_rejected_before_any_index_is_returned() -> None:
    with pytest.raises(ValueError, match="owner"):
        SkillContext(OWNER, "episode_a", [asset(owner=OwnerId("another_synthetic_owner"))])


def test_digest_mismatch_is_not_served() -> None:
    with pytest.raises(ValueError, match="digest"):
        SkillContext(OWNER, "episode_a", [replace(asset(), body=BODY + "changed")])


@pytest.mark.parametrize("field,value", [("name", "../escape"), ("version", ""), ("sha256", "bad")])
def test_invalid_pin_fails(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        SkillContext(OWNER, "episode_a", [replace(asset(), **{field: value})])


def test_duplicate_ids_and_empty_episode_fail() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        SkillContext(OWNER, "episode_a", [asset(), asset()])
    with pytest.raises(ValueError, match="episode"):
        SkillContext(OWNER, "", [asset()])


def test_body_and_catalog_caps_are_explicit_not_silent_truncation() -> None:
    big = "x" * 32_769
    pin = replace(asset(), body=big, sha256=hashlib.sha256(big.encode()).hexdigest())
    with pytest.raises(ValueError, match="body"):
        SkillContext(OWNER, "episode_a", [pin])
    with pytest.raises(ValueError, match="catalog"):
        SkillContext(OWNER, "episode_a", [asset(name=f"skill-{i}") for i in range(33)])


def test_long_description_uses_hermes_compact_summary() -> None:
    library = SkillContext(OWNER, "episode_a", [replace(asset(), description="x" * 100)])
    assert library.index()[0].description == "x" * 57 + "..."


def test_unknown_skill_is_not_an_implicit_discovery_or_install() -> None:
    library = SkillContext(OWNER, "episode_a", [asset()])
    with pytest.raises(KeyError):
        library.load("unknown")
