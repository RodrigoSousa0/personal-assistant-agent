"""The plan-to-code map stays complete and points at files that exist (docs/delivery)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAP = ROOT / "docs" / "delivery" / "traceability.toml"
BACKLOG = ROOT / "docs" / "plan" / "implementation-backlog.md"
STATUSES = {"fixture_done", "partial", "not_started", "owner_gate", "later"}
_TASK_ROW = re.compile(r"^\| (D\d+\.\d+[a-z]?) \|", re.MULTILINE)


def _tasks() -> dict[str, dict[str, object]]:
    return tomllib.loads(MAP.read_text(encoding="utf-8"))["tasks"]


def test_every_backlog_task_is_mapped() -> None:
    backlog = set(_TASK_ROW.findall(BACKLOG.read_text(encoding="utf-8")))
    assert backlog, "the backlog table format changed; update _TASK_ROW"
    missing = sorted(backlog - set(_tasks()))
    assert not missing, f"backlog tasks without a traceability entry: {missing}"


def test_extra_tasks_come_from_an_adopted_decision() -> None:
    backlog = set(_TASK_ROW.findall(BACKLOG.read_text(encoding="utf-8")))
    for task_id, entry in _tasks().items():
        if task_id not in backlog:
            decision = entry.get("decision")
            assert isinstance(decision, str), f"{task_id} is not in the backlog and has no decision"
            assert (ROOT / decision).is_file(), f"{task_id}: decision {decision} does not exist"


def test_entries_are_well_formed_and_paths_exist() -> None:
    for task_id, entry in _tasks().items():
        status = entry.get("status")
        assert status in STATUSES, f"{task_id}: unknown status {status!r}"
        if status != "fixture_done":
            assert entry.get("gap"), f"{task_id}: a {status} task must say what is missing"
        if status == "fixture_done":
            assert entry.get("code") and entry.get("tests"), f"{task_id}: done needs code and tests"
        for key in ("code", "tests"):
            paths = entry.get(key, [])
            assert isinstance(paths, list)
            for path in paths:
                assert (ROOT / str(path)).is_file(), f"{task_id}: {path} does not exist"
