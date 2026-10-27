"""The CI shard split must run every integration file exactly once, whatever the timings say."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_script", ROOT / "scripts" / "ci.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci = _load()
FILES = sorted(
    p.relative_to(ROOT).as_posix() for p in (ROOT / "tests/integration").glob("test_*.py")
)


@pytest.mark.parametrize("total", [1, 2, 3, 4])
def test_every_file_lands_in_exactly_one_shard(total: int) -> None:
    shards = [ci.shard("tests/integration", k, total) for k in range(1, total + 1)]
    flat = [name for files in shards for name in files]
    assert sorted(flat) == FILES and len(flat) == len(set(flat))
    assert all(shards), "no shard may be empty"


def test_the_split_is_deterministic() -> None:
    assert ci.shard("tests/integration", 2, 3) == ci.shard("tests/integration", 2, 3)


def test_recorded_times_balance_the_shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    durations = tmp_path / "durations.json"
    # One very slow file must sit alone; the rest fill the other shard.
    times = {name: 1.0 for name in FILES} | {FILES[0]: 1000.0}
    durations.write_text(json.dumps(times), encoding="utf-8")
    monkeypatch.setattr(ci, "DURATIONS", durations)
    assert ci.shard("tests/integration", 1, 2) == [FILES[0]]


def test_a_shard_outside_the_range_is_refused() -> None:
    with pytest.raises(SystemExit):
        ci.shard("tests/integration", 3, 2)


def test_junit_class_names_map_back_to_their_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "junit.xml"
    module = FILES[0].removesuffix(".py").replace("/", ".")
    report.write_text(
        "<testsuites><testsuite>"
        f'<testcase classname="{module}" name="test_a" time="1.5"/>'
        f'<testcase classname="{module}.TestGroup" name="test_b" time="2.0">'
        "<failure message='boom'/></testcase>"
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    durations = tmp_path / "durations.json"
    monkeypatch.setattr(ci, "DURATIONS", durations)
    ci.record_durations([str(report)])
    assert json.loads(durations.read_text(encoding="utf-8")) == {FILES[0]: 3.5}

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    ci.summary(str(report), "title")
    text = summary.read_text(encoding="utf-8")
    assert "passed 1 · failed 1 · skipped 0" in text
    assert f"`{FILES[0]}::test_b`" in text


def test_a_missing_report_is_stated_not_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    ci.summary(str(tmp_path / "absent.xml"), "title")
    assert "No test report was written" in summary.read_text(encoding="utf-8")
