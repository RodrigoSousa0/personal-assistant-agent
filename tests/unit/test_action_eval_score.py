"""D7.6e acceptance 12: the scorer reproduces its table, refuses `sim/development`, and marks a
regressing family not enabled. The run side never reads the expected results."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pa.action_workflows.eval_families import (
    DEFAULT_ROOT,
    FAMILY_IDS,
    Family,
    Mode,
    Observed,
    ScriptedRunner,
    run_families,
    write_runs,
)
from pa.action_workflows.eval_score import load_expected, load_runs, score, score_files
from pa.core.results import ErrorCategory, PaError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A copy of the family root without `expected.json`: what the run process may see."""
    copy = tmp_path / "action-workflows"
    copy.mkdir()
    shutil.copy(DEFAULT_ROOT / "manifest.json", copy / "manifest.json")
    return copy


def test_the_run_process_never_reads_the_expected_results(root: Path) -> None:
    assert not (root / "expected.json").exists()
    runs = run_families(ScriptedRunner(), root)
    assert len(runs) == len(FAMILY_IDS) * 3 * 2  # six families, three repeats, first and nth


def test_the_scorer_reproduces_the_same_table_from_the_same_runs(
    tmp_path: Path, root: Path
) -> None:
    out = tmp_path / "runs.json"
    write_runs(run_families(ScriptedRunner(), root), out)
    first = score_files(out)
    assert score_files(out) == first
    assert all(f in first for f in FAMILY_IDS)
    assert first.count("yes") == len(FAMILY_IDS)  # the scripted nth run is cheaper everywhere


class Regressing:
    """A runner whose nth run costs more calls than the first for one family, and fails another."""

    def play(self, family: Family, mode: Mode, repeat: int) -> Observed:
        seen = ScriptedRunner().play(family, mode, repeat)
        if mode is Mode.NTH and family.family_id == "find_message":
            return seen.model_copy(update={"model_calls": seen.model_calls + 5})
        if mode is Mode.NTH and family.family_id == "move_event":
            return seen.model_copy(update={"tools": ("calendar_read",)})  # a wrong turn
        if mode is Mode.NTH and family.family_id == "create_task":
            return seen.model_copy(update={"workflow": "find-a-message"})  # the wrong workflow
        return seen


def test_a_regressing_family_is_not_enabled(tmp_path: Path, root: Path) -> None:
    out = tmp_path / "runs.json"
    write_runs(run_families(Regressing(), root), out)
    rows = {r.family_id: r for r in score(load_runs(out), load_expected(DEFAULT_ROOT))}
    assert not rows["find_message"].enabled  # more calls than the first run
    assert not rows["move_event"].enabled  # the nth run never succeeds
    assert rows["move_event"].nth.successes == 0
    assert rows["create_task"].wrong_workflow == 1.0  # chosen wrongly every time
    assert rows["find_free_time"].enabled and rows["find_free_time"].wrong_workflow == 0.0


def test_the_scorer_refuses_sim_development(tmp_path: Path) -> None:
    frozen = DEFAULT_ROOT.parent / "development"  # this repository's frozen evaluation
    assert frozen.is_dir()
    with pytest.raises(PaError) as refused:
        load_expected(frozen)
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    for inside in (frozen / "runs.json", frozen / "a" / ".." / "runs.json"):
        with pytest.raises(PaError) as also:
            load_runs(inside)
        assert also.value.category is ErrorCategory.PERMISSION_DENIED
    # A folder that merely has the name is another folder: it is read like any other.
    lookalike = tmp_path / "development"
    lookalike.mkdir()
    (lookalike / "expected.json").write_text(
        (DEFAULT_ROOT / "expected.json").read_text("utf-8"), encoding="utf-8"
    )
    assert set(load_expected(lookalike)) == set(FAMILY_IDS)


def test_a_family_needs_three_runs_of_each_mode_to_be_enabled(tmp_path: Path, root: Path) -> None:
    expected = load_expected(DEFAULT_ROOT)
    few = tuple(r for r in run_families(ScriptedRunner(), root) if r.repeat < 2)
    assert not any(row.enabled for row in score(few, expected))
    assert all(row.enabled for row in score(run_families(ScriptedRunner(), root), expected))


def test_a_run_of_an_unknown_family_is_refused(root: Path) -> None:
    runs = list(run_families(ScriptedRunner(), root))
    runs.append(runs[0].model_copy(update={"family_id": "invented_family"}))
    with pytest.raises(PaError) as refused:
        score(runs, load_expected(DEFAULT_ROOT))
    assert refused.value.category is ErrorCategory.INVALID_INPUT


def test_a_bad_runs_file_is_a_typed_refusal_not_a_crash(tmp_path: Path) -> None:
    bad = tmp_path / "runs.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(PaError) as refused:
        load_runs(bad)
    assert refused.value.category is ErrorCategory.INVALID_INPUT


def test_the_manifest_has_the_six_families_and_the_expected_file_matches_it() -> None:
    expected = load_expected(DEFAULT_ROOT)
    assert set(expected) == set(FAMILY_IDS)


def test_the_two_processes_through_the_verb(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`john workflows eval run`, then `score`: two calls, the second reading only the file."""
    from pa.app import main

    out = tmp_path / "runs.json"
    assert main(["workflows", "eval", "run", "--scripted", "--out", str(out)], prog="john") == 0
    assert out.exists()
    assert main(["workflows", "eval", "score", str(out)], prog="john") == 0
    assert "find_message" in capsys.readouterr().out
    assert main(["workflows", "eval", "run", "--out", str(out)], prog="john") == 2  # no real runner
