"""H6-c: the runtime reads the published development numbers without any path to gold.

`john status` and the app's status route read one committed report through `pa.cli.evidence`.
That module, and the two views that use it, must not import (or load) a gold, verifier, split,
scoring or report module: the report file is the whole interface (plan 15.1, H-17).
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"
READERS = (SRC / "cli" / "evidence.py",)
# Evaluation modules a runtime reader must never reach: gold custody, scoring and what feeds it.
FORBIDDEN_LEAVES = {
    "gold",
    "verifiers",
    "splits",
    "freeze",
    "manifest",
    "metrics",
    "analysis",
    "report",
    "score",
    "runner",
    "harness",
}
PROBE = """
import sys
import pa.cli.evidence, pa.cli.views, pa.appserver.views
from pa.cli.evidence import load_evidence
load_evidence()
bad = sorted(m for m in sys.modules if m.startswith("pa.evaluation.") and
    m.split(".")[2] in {forbidden})
print(bad)
raise SystemExit(1 if bad else 0)
"""


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def test_c2_the_evidence_reader_imports_nothing_from_the_evaluation_package() -> None:
    for path in READERS:
        bad = sorted(m for m in _imported_modules(path) if m.split(".")[:2] == ["pa", "evaluation"])
        assert not bad, f"{path.name} imports {bad}"


def test_c2_loading_the_readers_and_reading_a_report_loads_no_gold_or_scoring_module() -> None:
    code = PROBE.replace("{forbidden}", repr(set(FORBIDDEN_LEAVES)))
    done = subprocess.run(  # noqa: S603  # fixed arguments, this interpreter
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_c2_the_report_is_read_through_importlib_resources_not_a_repository_path() -> None:
    text = (SRC / "cli" / "evidence.py").read_text(encoding="utf-8")
    assert "resources.files" in text
    assert "find_repository_root" not in text and "__file__" not in text
