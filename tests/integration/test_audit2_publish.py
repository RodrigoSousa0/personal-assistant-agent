"""Audit2-6: a published number says what produced it and covers all of it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pa.cli.evidence import short_digest
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.runner import RunBatch
from pa.evaluation.score import check_freeze, development_root, load_batch
from tests.integration.test_h6a_harness_truth import (
    chats as chats,
)
from tests.integration.test_h6a_harness_truth import (
    manifests as manifests,
)
from tests.integration.test_h6a_harness_truth import (
    scored_runs as scored_runs,
)
from tests.integration.test_h6c_numbers_in_status import (
    COMMIT,
    DIGEST,
    MODEL,
    RUN_DATE,
    provenance_for,
    publishable_runs,
    write_batch,
)

__all__ = ["chats", "manifests", "publishable_runs", "scored_runs"]  # fixtures used by name


def _publish(
    capsys: pytest.CaptureFixture[str], runs: Path, target: Path, *extra: str
) -> tuple[int, str]:
    capsys.readouterr()
    base = ["score", str(runs), "--publish", "--publish-path", str(target)]
    code = evaluation_main([*base, "--run-date", RUN_DATE, *extra])
    return code, capsys.readouterr().out


def _publish_batch(
    batch: RunBatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, Path]:
    target = tmp_path / "development.json"
    code, printed = _publish(capsys, write_batch(batch, tmp_path / "runs.json"), target)
    return code, printed, target


def test_a_proper_batch_publishes_the_provenance_it_recorded(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "development.json"
    code, printed = _publish(capsys, publishable_runs, target)
    assert code == 0, printed  # no --commit, --model or --model-digest: all from the batch
    published = json.loads(target.read_text(encoding="utf-8"))
    assert (published["commit"], published["model"]) == (COMMIT[:7], MODEL)
    # Short forms in the committed file; the run record keeps the full digest.
    assert published["model_digest"] == short_digest(DIGEST)


@pytest.mark.parametrize(
    "flags",
    [("--commit", "bbbbbbb2222"), ("--model-digest", "sha256:other"), ("--model", "other:latest")],
)
def test_a_flag_that_differs_from_the_batch_is_refused(
    publishable_runs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, str],
) -> None:
    target = tmp_path / "development.json"
    code, printed = _publish(capsys, publishable_runs, target, *flags)
    assert code == 1 and "invalid_input" in printed and "differs" in printed
    assert not target.exists()


def test_a_batch_without_provenance_scores_but_is_not_published(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert evaluation_main(["score", str(scored_runs)]) == 0  # an old runs.json still scores
    target = tmp_path / "d.json"
    code, printed = _publish(capsys, scored_runs, target, "--commit", COMMIT)
    assert code == 1 and "lacks commit, model, model_digest, input_hashes" in printed
    assert not target.exists()


def test_a_one_case_batch_cannot_be_published(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    material = check_freeze(development_root())
    batch = load_batch(scored_runs).model_copy(update=provenance_for(material))
    code, printed, target = _publish_batch(batch, tmp_path, capsys)
    assert code == 1 and "every development case" in printed and not target.exists()


def test_a_condition_missing_one_case_cannot_be_published(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batch = load_batch(publishable_runs)
    dropped = batch.runs[-1]
    kept = tuple(r for r in batch.runs if r is not dropped)
    summaries = tuple(
        s
        for s in batch.summaries
        if (s.case_id, s.condition) != (dropped.case_id, dropped.condition)
    )
    code, printed, target = _publish_batch(
        batch.model_copy(update={"runs": kept, "summaries": summaries}), tmp_path, capsys
    )
    assert code == 1 and "every development case" in printed and not target.exists()


def test_recorded_hashes_that_differ_from_the_frozen_material_are_refused(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batch = load_batch(publishable_runs)
    assert batch.input_hashes is not None
    first = next(iter(batch.input_hashes))
    hashes = {**batch.input_hashes, first: ("sha256:" + "0" * 64, batch.input_hashes[first][1])}
    code, printed, target = _publish_batch(
        batch.model_copy(update={"input_hashes": hashes}), tmp_path, capsys
    )
    assert code == 1 and "differ from the frozen development material" in printed
    assert not target.exists()
