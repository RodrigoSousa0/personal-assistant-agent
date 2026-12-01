"""S0b (AD-30 section 8): the system-under-test freeze. The record round-trips, a changed prompt,
tool schema, retrieval setting, model or policy revision refuses the run, and it never holds the
text it hashes. Prompt texts here are placeholders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pa.actions.policy import POLICY_REVISION
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.freeze import (
    EVALUATION_ROLES,
    SutFreeze,
    build_sut_freeze,
    read_sut_freeze,
    require_sut_freeze,
    sut_freeze_bytes,
    sut_problems,
    write_sut_freeze,
)
from pa.evaluation.sut_freeze import (
    SUT_FREEZE_SCHEMA,
    _seal_sut,  # pyright: ignore[reportPrivateUsage]  # re-seal a hand-made record
)

SENTINEL = "placeholder-prompt-text-do-not-echo"
DIGEST = "sha256:" + "d" * 64


def prompts(**changes: str) -> dict[str, str]:
    base = {role: f"{SENTINEL} for {role}" for role in EVALUATION_ROLES}
    base.update(changes)
    return base


TOOLS: dict[str, object] = {
    "read_calendar": {"type": "object", "properties": {"day": {"type": "string"}}},
    "read_messages": {"type": "object", "properties": {"query": {"type": "string"}}},
}
RETRIEVAL: dict[str, Any] = {"top_k": 8, "fusion": "rrf", "dense": True, "min_score": "0.35"}


def build(**changes: Any) -> SutFreeze:
    fields: dict[str, Any] = {
        "prompts": prompts(),
        "tool_schemas": TOOLS,
        "retrieval": RETRIEVAL,
        "model_name": "pa-qwen3.5-4b:8k",
        "model_digest": DIGEST,
        "policy_revision": POLICY_REVISION,
    }
    fields.update(changes)
    return build_sut_freeze(**fields)


def refused(frozen: SutFreeze, live: SutFreeze, *, digest: bool = True) -> str:
    with pytest.raises(PaError) as caught:
        require_sut_freeze(frozen, live, require_model_digest=digest)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    return caught.value.failure.message


def test_the_record_round_trips_through_its_file(tmp_path: Path) -> None:
    frozen = build()
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, frozen)
    assert read_sut_freeze(path) == frozen
    assert sut_freeze_bytes(read_sut_freeze(path)) == path.read_bytes()
    assert frozen.policy_revision == POLICY_REVISION == 4
    require_sut_freeze(read_sut_freeze(path), build())  # the same system is accepted


def test_the_record_holds_hashes_and_never_the_prompt_text(tmp_path: Path) -> None:
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, build())
    text = path.read_text(encoding="utf-8")
    assert SENTINEL not in text
    data = json.loads(text)
    assert set(data["prompt_hashes"]) == set(EVALUATION_ROLES)
    assert all(v.startswith("sha256:") for v in data["prompt_hashes"].values())


@pytest.mark.parametrize("role", EVALUATION_ROLES)
def test_a_changed_prompt_hash_refuses_the_run_and_names_the_role(role: str) -> None:
    live = build(prompts=prompts(**{role: f"{SENTINEL} for {role}!"}))
    assert build().prompt_hashes[role] != live.prompt_hashes[role]
    message = refused(build(), live)
    assert f"prompt of the {role} role" in message
    assert SENTINEL not in message
    others = [r for r in EVALUATION_ROLES if r != role]
    assert all(f"the {r} role" not in message for r in others)


def test_a_one_character_edit_of_whitespace_changes_the_hash() -> None:
    plain = build(prompts=prompts(triage="Extract tasks."))
    spaced = build(prompts=prompts(triage="Extract tasks. "))
    crlf = build(prompts=prompts(triage="Extract tasks.\r\n"))
    assert (
        len(
            {
                plain.prompt_hashes["triage"],
                spaced.prompt_hashes["triage"],
                crlf.prompt_hashes["triage"],
            }
        )
        == 3
    )


def test_a_changed_removed_or_added_tool_schema_refuses_the_run() -> None:
    changed = dict(
        TOOLS, read_calendar={"type": "object", "properties": {"days": {"type": "string"}}}
    )
    assert "tool schema 'read_calendar' changed" in refused(build(), build(tool_schemas=changed))
    removed = {k: v for k, v in TOOLS.items() if k != "read_messages"}
    assert "'read_messages' is frozen but missing" in refused(build(), build(tool_schemas=removed))
    added = dict(TOOLS, web_search={"type": "object"})
    assert "'web_search' is not in the freeze" in refused(build(), build(tool_schemas=added))


def test_the_order_of_keys_in_a_schema_does_not_matter() -> None:
    reordered: dict[str, object] = {
        "read_messages": {"properties": {"query": {"type": "string"}}, "type": "object"},
        "read_calendar": {"properties": {"day": {"type": "string"}}, "type": "object"},
    }
    require_sut_freeze(build(), build(tool_schemas=reordered))


def test_a_changed_retrieval_setting_refuses_the_run() -> None:
    assert "retrieval setting 'top_k' changed" in refused(
        build(), build(retrieval=dict(RETRIEVAL, top_k=9))
    )
    assert "'dense' changed" in refused(build(), build(retrieval=dict(RETRIEVAL, dense=False)))
    assert "'extra' is not in the freeze" in refused(
        build(), build(retrieval=dict(RETRIEVAL, extra=1))
    )


def test_a_float_setting_is_refused_because_it_has_no_canonical_form() -> None:
    with pytest.raises(PaError) as caught:
        build(retrieval=dict(RETRIEVAL, min_score=0.35))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_model_name_digest_and_policy_revision_are_part_of_the_record() -> None:
    assert "model name changed" in refused(build(), build(model_name="another-model"))
    assert "model digest changed" in refused(build(), build(model_digest="sha256:" + "e" * 64))
    assert "model digest changed" in refused(build(), build(model_digest=None))
    newer = POLICY_REVISION + 1
    assert f"policy revision is {newer}, frozen at {POLICY_REVISION}" in refused(
        build(), build(policy_revision=newer)
    )


def test_a_record_with_no_model_digest_is_refused_for_a_real_run_but_can_be_checked_without() -> (
    None
):
    unfilled = build(model_digest=None)
    assert "digest is not recorded" in refused(unfilled, build(model_digest=None))
    require_sut_freeze(unfilled, build(model_digest=None), require_model_digest=False)


def test_the_file_cannot_be_edited_without_the_check_noticing(tmp_path: Path) -> None:
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, build())
    data = json.loads(path.read_text(encoding="utf-8"))
    data["prompt_hashes"]["triage"] = "sha256:" + "0" * 64  # edited, not re-sealed
    path.write_text(json.dumps(data), encoding="utf-8")
    edited = read_sut_freeze(path)
    assert any("was edited" in p for p in sut_problems(edited, edited))
    refused(edited, edited)


@pytest.mark.parametrize("roles", [("triage",), (*EVALUATION_ROLES, "ask"), ()])
def test_only_the_four_evaluation_roles_are_in_the_record(roles: tuple[str, ...]) -> None:
    with pytest.raises(PaError) as caught:
        build(prompts={role: "text" for role in roles})
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_four_roles_are_the_evaluated_ones_without_chat_planner_or_orchestrator() -> None:
    assert EVALUATION_ROLES == ("triage", "specialist", "labeller", "skill_author")
    assert "orchestrator" not in EVALUATION_ROLES and "planner" not in EVALUATION_ROLES
    assert SUT_FREEZE_SCHEMA == 2


def test_a_schema_1_freeze_that_names_the_orchestrator_is_refused_on_read(tmp_path: Path) -> None:
    """AD-37: the orchestrator is gone, so a freeze written before names a role that no longer
    exists. The file is refused outright; it cannot be read as a freeze of today's system."""
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, build())
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = 1
    data["prompt_hashes"]["orchestrator"] = "sha256:" + "2" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        read_sut_freeze(path)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_record_of_schema_1_is_refused_against_the_live_schema_2() -> None:
    old = build().model_copy(update={"schema_version": 1})
    # Re-seal so the only difference the check can find is the version itself.
    sealed = SutFreeze.model_validate(
        {
            **old.model_dump(mode="python"),
            "content_hash": _seal_sut(old.model_dump(mode="python")),
        }
    )
    assert "another schema version" in refused(sealed, build())


def test_a_hand_written_record_with_a_chat_role_is_refused_on_read(tmp_path: Path) -> None:
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, build())
    data = json.loads(path.read_text(encoding="utf-8"))
    data["prompt_hashes"]["chat"] = "sha256:" + "1" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PaError):
        read_sut_freeze(path)
