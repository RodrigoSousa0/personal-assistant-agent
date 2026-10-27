"""Helpers for the GitHub Actions workflows (stdlib only, so they run before any install).

Commands:

- ``shard <dir> <k> <n>`` prints the test files of shard k of n, balanced by recorded time.
  Hosted Windows runners spend most of the suite in ``tests/integration``; splitting by file keeps
  the suite free of pytest-xdist and keeps each file's fixtures in one process.
- ``durations <junit.xml>...`` merges per-file times into ``tests/ci_durations.json``. A file
  without a recorded time weighs the median, so a new file never unbalances the shards badly.
- ``summary <junit.xml> <title>`` writes counts and failing tests to the job summary.
"""

from __future__ import annotations

import json
import os
import statistics
import sys

# The reports parsed here are pytest's own JUnit output from the same job, never outside input.
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DURATIONS = ROOT / "tests" / "ci_durations.json"


def _durations() -> dict[str, float]:
    if not DURATIONS.is_file():
        return {}
    data = json.loads(DURATIONS.read_text(encoding="utf-8"))
    return {str(name): float(seconds) for name, seconds in data.items()}


def shard(directory: str, index: int, total: int) -> list[str]:
    if not 1 <= index <= total:
        raise SystemExit(f"shard {index} is outside 1..{total}")
    files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / directory).glob("test_*.py"))
    known = _durations()
    default = statistics.median(known.values()) if known else 1.0
    weights = {name: known.get(name, default) for name in files}
    # Longest-first greedy packing: deterministic, and within 4/3 of the best split.
    loads = [0.0] * total
    chosen: list[list[str]] = [[] for _ in range(total)]
    for name in sorted(files, key=lambda n: (-weights[n], n)):
        slot = loads.index(min(loads))
        loads[slot] += weights[name]
        chosen[slot].append(name)
    return sorted(chosen[index - 1])


def _file_of(case: ET.Element) -> str:
    # pytest writes "tests.integration.test_x" or "tests.integration.test_x.TestClass".
    parts = case.get("classname", "").split(".")
    while len(parts) > 1 and not (ROOT / ("/".join(parts) + ".py")).is_file():
        parts.pop()
    return "/".join(parts) + ".py"


def record_durations(reports: list[str]) -> None:
    times: dict[str, float] = defaultdict(float)
    for report in reports:
        # Own pytest output from the same job (see the import note), not outside input.
        for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314
            times[_file_of(case)] += float(case.get("time") or 0)
    merged = _durations() | {name: round(seconds, 1) for name, seconds in times.items()}
    DURATIONS.write_text(
        json.dumps(dict(sorted(merged.items())), indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    sys.stdout.write(f"recorded {len(times)} files in {DURATIONS}\n")


def summary(report: str, title: str) -> None:
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    failures: list[str] = []
    slowest: dict[str, float] = defaultdict(float)
    if Path(report).is_file():
        for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 (own report)
            slowest[_file_of(case)] += float(case.get("time") or 0)
            if case.find("failure") is not None or case.find("error") is not None:
                counts["failed"] += 1
                failures.append(f"{_file_of(case)}::{case.get('name')}")
            elif case.find("skipped") is not None:
                counts["skipped"] += 1
            else:
                counts["passed"] += 1
    lines = [f"### {title}", ""]
    if not slowest:
        lines.append("No test report was written (the run stopped before pytest finished).")
    else:
        lines.append(" · ".join(f"{name} {count}" for name, count in counts.items()))
        if failures:
            lines += ["", "Failing tests:", *(f"- `{name}`" for name in failures[:50])]
        top = sorted(slowest.items(), key=lambda item: -item[1])[:5]
        lines += ["", "Slowest files:", *(f"- `{name}` {seconds:.0f} s" for name, seconds in top)]
    text = "\n".join(lines) + "\n"
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(text)
    sys.stdout.write(text)


def main(argv: list[str]) -> None:
    command, args = (argv[0], argv[1:]) if argv else ("", [])
    if command == "shard" and len(args) == 3:
        sys.stdout.write(" ".join(shard(args[0], int(args[1]), int(args[2]))) + "\n")
    elif command == "durations" and args:
        record_durations(args)
    elif command == "summary" and len(args) == 2:
        summary(args[0], args[1])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
