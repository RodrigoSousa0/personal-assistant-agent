"""D8.3/D8.4: gold lives outside every agent-readable root; the development gold is the only
exception; the permutation diagnostic never changes anything but the evaluator tag."""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from pa.core.models import ObligationKind, ObligationState
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.gold import GoldStore, find_repository_root, permute_evaluator_tags
from pa.evaluation.manifest import (
    CaseClass,
    CaseGold,
    GoldExposure,
    ObligationMatcher,
)

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"
T0 = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 4, 8, 0, tzinfo=UTC)


def make_gold(case_id: str, *, skill_applicable: bool = False) -> CaseGold:
    return CaseGold(
        case_id=case_id,
        case_class=CaseClass.ACTIONABLE,
        primary=ObligationMatcher(
            matcher_id="m-primary", kind=ObligationKind.BILL, evidence_event_ids=("ev-0001",)
        ),
        allowed_next_states=(ObligationState.ACTIVE,),
        earliest_detectable_at=T0,
        latest_useful_detection_at=T1,
        skill_applicable=skill_applicable,
        exposure=GoldExposure(
            exposed_to_coding_agent=False, recorded_on=date(2026, 10, 25), note="placeholder"
        ),
    )


def write_gold(folder: Path, golds: list[CaseGold]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "custodian.json").write_text(
        json.dumps({"golds": [g.model_dump(mode="json") for g in golds]}), encoding="utf-8"
    )


def refused(
    root: Path,
    *,
    repo_root: Path | None = None,
    temp_dirs: list[Path] | None = None,
    environ: dict[str, str] | None = None,
) -> PaError:
    with pytest.raises(PaError) as caught:
        GoldStore(root, repo_root=repo_root, temp_dirs=temp_dirs, environ=environ)
    return caught.value


def test_the_real_repository_is_found_and_refused_as_a_gold_root() -> None:
    assert find_repository_root() is not None
    error = refused(DEVELOPMENT)  # default detection: sim/ is inside this repository
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "inside the repository" in error.failure.message


def test_a_root_inside_the_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    error = refused(repo / "private" / "gold", repo_root=repo, temp_dirs=[tmp_path / "sys"])
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "inside the repository" in error.failure.message


def test_a_root_inside_a_git_work_tree_is_refused_even_outside_the_repository(
    tmp_path: Path,
) -> None:
    checkout = tmp_path / "other-checkout"
    (checkout / ".git").mkdir(parents=True)
    root = checkout / "gold"
    root.mkdir()
    error = refused(root, repo_root=tmp_path / "repo", temp_dirs=[tmp_path / "sys"], environ={})
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "git work tree" in error.failure.message


def test_a_root_inside_the_system_temp_folder_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "custodian"
    error = refused(root, repo_root=tmp_path / "repo", temp_dirs=[tmp_path], environ={})
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "temp folder" in error.failure.message


def test_the_default_temp_folder_is_refused_without_injection(tmp_path: Path) -> None:
    # pytest's tmp_path lives under the system temp folder unless --basetemp moved it.
    if Path(tempfile.gettempdir()).resolve() not in (
        tmp_path.resolve(),
        *tmp_path.resolve().parents,
    ):
        pytest.skip("tmp_path was moved outside the system temp folder")
    error = refused(tmp_path / "custodian", repo_root=tmp_path / "repo", environ={})
    assert error.category is ErrorCategory.PERMISSION_DENIED


def test_a_root_inside_a_runtime_data_folder_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    error = refused(
        data / "gold",
        repo_root=tmp_path / "repo",
        temp_dirs=[tmp_path / "sys"],
        environ={"PA_DATA_DIR": str(data)},
    )
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "PA_DATA_DIR" in error.failure.message

    local = tmp_path / "local"
    error = refused(
        local / "personal-assistant-agent" / "dev" / "gold",
        repo_root=tmp_path / "repo",
        temp_dirs=[tmp_path / "sys"],
        environ={"LOCALAPPDATA": str(local)},
    )
    assert "runtime data folder" in error.failure.message


def test_a_custodian_root_outside_every_forbidden_place_loads(tmp_path: Path) -> None:
    root = tmp_path / "custodian"
    write_gold(root, [make_gold("case-b"), make_gold("case-a")])
    store = GoldStore(root, repo_root=tmp_path / "repo", temp_dirs=[tmp_path / "sys"], environ={})
    assert [g.case_id for g in store.all()] == ["case-a", "case-b"]
    assert store.get("case-a").case_id == "case-a"
    with pytest.raises(PaError) as caught:
        store.get("case-z")
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_development_gold_loads_from_the_repository_and_nothing_else_does(
    tmp_path: Path,
) -> None:
    golds = GoldStore.development(DEVELOPMENT).all()
    assert [g.case_id for g in golds] == ["dev-c01", "dev-c02", "dev-c03", "dev-c04"]

    hidden = tmp_path / "expected.json"
    hidden.write_text(json.dumps({"split": "final", "golds": []}), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        GoldStore.development(tmp_path)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED

    hidden.write_text(json.dumps({"golds": []}), encoding="utf-8")  # unlabelled
    with pytest.raises(PaError) as caught:
        GoldStore.development(tmp_path)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_malformed_gold_file_reports_fields_not_values(tmp_path: Path) -> None:
    root = tmp_path / "custodian"
    root.mkdir()
    bad = make_gold("case-a").model_dump(mode="json")
    bad["case_class"] = "marker-xyz-123"
    (root / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        GoldStore(root, repo_root=tmp_path / "repo", temp_dirs=[tmp_path / "sys"], environ={})
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "case_class" in caught.value.failure.message
    assert "marker-xyz-123" not in str(caught.value)


def test_permuting_evaluator_tags_changes_only_that_tag_and_is_reproducible() -> None:
    golds = [make_gold(f"case-{i}", skill_applicable=i % 2 == 0) for i in range(6)]
    permuted = permute_evaluator_tags(golds, seed=7)
    assert [g.case_id for g in permuted] == [g.case_id for g in golds]
    assert sorted(g.skill_applicable for g in permuted) == sorted(g.skill_applicable for g in golds)
    assert [g.skill_applicable for g in permuted] != [g.skill_applicable for g in golds]
    for before, after in zip(golds, permuted, strict=True):
        assert before.model_dump(exclude={"skill_applicable"}) == after.model_dump(
            exclude={"skill_applicable"}
        )
    assert permuted == permute_evaluator_tags(golds, seed=7)


def test_permuting_a_constant_tag_is_a_no_op() -> None:
    golds = [make_gold(f"case-{i}") for i in range(3)]
    assert permute_evaluator_tags(golds, seed=1) == tuple(golds)


def test_a_gold_root_that_is_not_a_folder_or_holds_no_gold_is_unavailable_not_empty(
    tmp_path: Path,
) -> None:
    def unavailable(root: Path) -> PaError:
        return refused(root, repo_root=tmp_path / "repo", temp_dirs=[tmp_path / "sys"], environ={})

    assert unavailable(tmp_path / "custodian-missing").category is ErrorCategory.SOURCE_UNAVAILABLE

    a_file = tmp_path / "custodian-file"
    a_file.write_text("{}", encoding="utf-8")
    assert unavailable(a_file).category is ErrorCategory.SOURCE_UNAVAILABLE

    empty = tmp_path / "custodian-empty"
    empty.mkdir()
    error = unavailable(empty)
    assert error.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "no gold" in error.failure.message


def test_a_development_file_with_no_golds_is_unavailable_too(tmp_path: Path) -> None:
    (tmp_path / "expected.json").write_text(
        json.dumps({"split": "development", "golds": []}), encoding="utf-8"
    )
    with pytest.raises(PaError) as caught:
        GoldStore.development(tmp_path)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
