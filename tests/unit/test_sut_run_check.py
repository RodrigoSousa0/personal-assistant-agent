"""S0b fix round (AD-30 section 8): the system-under-test freeze is checked where a run starts.

`check_run` holds a run against its freeze file: a promotion, pilot or final run is refused without
one (or against a different system), a development run only says so. `live_sut_freeze` reads the
real prompts, tool descriptors and policy revision of this checkout, and `freeze-sut` writes it.
The runner calls `check_run` before its first model call; the last test drives that path with a
pilot-labelled copy of the development cases and a model that would fail the test if it were asked.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from pa.actions.policy import POLICY_REVISION
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.manifest import Split
from pa.evaluation.runner import add_run_arguments, run_from_arguments
from pa.evaluation.sut_freeze import (
    EVALUATION_ROLES,
    SutFreeze,
    check_run,
    live_sut_freeze,
    read_sut_freeze,
    write_sut_freeze,
)

DIGEST = "sha256:" + "d" * 64
MODEL = "pa-qwen3.5-4b:8k"
REPO = Path(__file__).resolve().parents[2]
DEVELOPMENT = REPO / "sim" / "development"


def live(**changes: object) -> SutFreeze:
    fields: dict[str, object] = {
        "model_name": MODEL,
        "model_digest": DIGEST,
        "retrieval_profile": "lexical",
    }
    fields.update(changes)
    return live_sut_freeze(**fields)  # type: ignore[arg-type]  # a loose dict of keyword arguments


@pytest.fixture
def frozen_file(tmp_path: Path) -> Path:
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, live())
    return path


class Said:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, text: str) -> None:
        self.lines.append(text)


# --- the live system ------------------------------------------------------------------------


def test_the_live_record_reads_the_real_prompts_tools_and_policy_revision() -> None:
    record = live()
    assert set(record.prompt_hashes) == set(EVALUATION_ROLES)
    assert record.policy_revision == POLICY_REVISION == 4
    assert set(record.tool_schema_hashes) == {
        "current_context",
        "schedule_candidates",
        "calendar_busy",
    }
    assert record.retrieval["profile"] == "lexical"
    # D4.4 and D4.4r (review B, M6): the retrieval behaviour is pinned beside the profile.
    assert {"embed_cold_timeout_s", "embedder_digest", "retrieval_source"} <= set(record.retrieval)
    assert live() == record  # deterministic: the same checkout hashes the same


def test_editing_a_real_role_prompt_changes_only_that_roles_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.ingest.triage_prompt as triage_prompt

    before = live()
    monkeypatch.setattr(triage_prompt, "SYSTEM_PROMPT", triage_prompt.SYSTEM_PROMPT + " ")
    after = live()
    changed = {r for r in EVALUATION_ROLES if before.prompt_hashes[r] != after.prompt_hashes[r]}
    assert changed == {"triage"}


def test_the_labeller_skill_author_and_orchestrator_prompts_are_in_the_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.agents.runtime as runtime
    import pa.skills.learning as learning
    import pa.workflows.distill as distill

    before = live()
    monkeypatch.setattr(runtime, "_ORCHESTRATOR", runtime._ORCHESTRATOR + "!")  # pyright: ignore[reportPrivateUsage]  # the live text
    monkeypatch.setattr(learning, "INSTRUCTIONS", learning.INSTRUCTIONS + "!")
    monkeypatch.setattr(distill, "INSTRUCTIONS", distill.INSTRUCTIONS + "!")
    after = live()
    changed = {r for r in EVALUATION_ROLES if before.prompt_hashes[r] != after.prompt_hashes[r]}
    assert changed == {"orchestrator", "skill_author", "labeller"}


def test_the_policy_revision_in_the_record_follows_the_live_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.actions.policy as policy

    monkeypatch.setattr(policy, "POLICY_REVISION", 9)
    assert live().policy_revision == 9


# --- the check ------------------------------------------------------------------------------


def test_a_development_run_without_a_freeze_only_warns() -> None:
    said = Said()
    check_run({Split.DEVELOPMENT}, None, live(), say=said)
    assert len(said.lines) == 1 and "no system-under-test freeze" in said.lines[0]
    assert said.lines[0].startswith("warning:")


@pytest.mark.parametrize("split", [Split.PROMOTION, Split.PILOT, Split.FINAL])
def test_a_promotion_pilot_or_final_run_without_a_freeze_is_refused(split: Split) -> None:
    said = Said()
    with pytest.raises(PaError) as caught:
        check_run({split}, None, live(), say=said)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "no system-under-test freeze" in caught.value.failure.message
    assert split.value in caught.value.failure.message
    assert said.lines == []


def test_one_hidden_split_among_development_ones_makes_the_run_strict() -> None:
    with pytest.raises(PaError):
        check_run({Split.DEVELOPMENT, Split.PILOT}, None, live(), say=Said())


def test_a_matching_freeze_lets_every_kind_of_run_through_silently(frozen_file: Path) -> None:
    said = Said()
    for splits in ({Split.DEVELOPMENT}, {Split.PILOT}, {Split.FINAL}, {Split.PROMOTION}):
        check_run(splits, frozen_file, live(), say=said)
    assert said.lines == []


def test_a_different_system_is_refused_for_a_hidden_split_and_reported_for_development(
    frozen_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.ingest.triage_prompt as triage_prompt

    monkeypatch.setattr(triage_prompt, "SYSTEM_PROMPT", triage_prompt.SYSTEM_PROMPT + " edited")
    with pytest.raises(PaError) as caught:
        check_run({Split.FINAL}, frozen_file, live(), say=Said())
    assert "prompt of the triage role" in caught.value.failure.message
    said = Said()
    check_run({Split.DEVELOPMENT}, frozen_file, live(), say=said)  # warns, does not stop
    assert any("prompt of the triage role" in line for line in said.lines)


def test_a_freeze_with_no_model_digest_is_refused_for_a_real_run(tmp_path: Path) -> None:
    path = tmp_path / "sut_freeze.json"
    write_sut_freeze(path, live(model_digest=None))
    with pytest.raises(PaError) as caught:
        check_run({Split.PILOT}, path, live(model_digest=None), say=Said())
    assert "digest is not recorded" in caught.value.failure.message


def test_a_changed_model_digest_is_refused(frozen_file: Path) -> None:
    with pytest.raises(PaError) as caught:
        check_run({Split.PILOT}, frozen_file, live(model_digest="sha256:" + "e" * 64), say=Said())
    assert "model digest changed" in caught.value.failure.message


def test_an_unreadable_freeze_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "sut_freeze.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PaError):
        check_run({Split.DEVELOPMENT}, path, live(), say=Said())


# --- the command that writes it -----------------------------------------------------------------


def test_freeze_sut_writes_a_record_the_check_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sut_freeze.json"
    assert evaluation_main(["freeze-sut", "--out", str(out), "--model-digest", DIGEST]) == 0
    written = read_sut_freeze(out)
    assert written == live()
    assert f"policy revision {POLICY_REVISION}" in capsys.readouterr().out
    check_run({Split.FINAL}, out, live(), say=Said())


def test_freeze_sut_says_when_the_digest_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sut_freeze.json"
    assert evaluation_main(["freeze-sut", "--out", str(out)]) == 0
    assert "no --model-digest" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["model_digest"] is None


# --- the run entry point ----------------------------------------------------------------------


def pilot_copy(tmp_path: Path) -> Path:
    """The development cases relabelled as a pilot split: only the label changes."""
    text = (DEVELOPMENT / "manifests.json").read_text(encoding="utf-8")
    path = tmp_path / "pilot_manifests.json"
    path.write_text(text.replace('"split": "development"', '"split": "pilot"'), encoding="utf-8")
    return path


def run_args(tmp_path: Path, manifests: Path, *extra: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_run_arguments(parser)
    return parser.parse_args(
        [
            str(tmp_path / "work"),
            "--manifests",
            str(manifests),
            "--sources",
            str(DEVELOPMENT / "sources"),
            "--conditions",
            "C0",
            *extra,
        ]
    )


def test_the_run_command_refuses_a_pilot_split_without_a_freeze_before_any_model_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.evaluation.runner as runner

    def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("a model call or a batch was started")

    monkeypatch.setattr(runner, "run_batch", never)
    args = run_args(tmp_path, pilot_copy(tmp_path))
    assert run_from_arguments(args) == 1
    out = capsys.readouterr().out
    assert "no system-under-test freeze" in out and "pilot" in out


def test_the_run_command_refuses_a_pilot_split_against_a_freeze_of_another_system(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.evaluation.runner as runner

    monkeypatch.setattr(runner, "run_batch", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    other = tmp_path / "sut_freeze.json"
    write_sut_freeze(other, live(model_name="another-model", model_digest=DIGEST))
    args = run_args(
        tmp_path, pilot_copy(tmp_path), "--sut-freeze", str(other), "--model-digest", DIGEST
    )
    assert run_from_arguments(args) == 1
    assert "model name changed" in capsys.readouterr().out


def test_the_run_command_warns_on_a_development_split_and_goes_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.evaluation.runner as runner

    class Stop(Exception):
        pass

    def stop(*args: object, **kwargs: object) -> object:
        raise Stop

    monkeypatch.setattr(runner, "run_batch", stop)  # reached only after the check passed
    args = run_args(tmp_path, DEVELOPMENT / "manifests.json")
    with pytest.raises(Stop):
        run_from_arguments(args)
    assert "warning: no system-under-test freeze" in capsys.readouterr().out
