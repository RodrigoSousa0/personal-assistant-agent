"""P1: the commands that never use the model do not import it.

`john --version` and `john --help` used to take about 4 s because the entry imported the model
libraries (pydantic_ai, fastmcp) at the top. Each check runs in a fresh interpreter, because only
a new process shows what an import pulls in.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEAVY = ("pydantic_ai", "fastmcp", "mcp", "openai")
# Windows cannot load its socket provider (asyncio imports `_overlapped`) without these.
_SYSTEM = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}

PROBE = """
import json, sys
from pa import app
try:
    app.main({argv!r}, prog="john")
except SystemExit:
    pass
print(json.dumps({{name: name in sys.modules for name in {heavy!r}}}))
"""


def imported_after(argv: list[str], env: dict[str, str] | None = None) -> dict[str, bool]:
    result = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script, no outside input
        [sys.executable, "-I", "-c", PROBE.format(argv=argv, heavy=HEAVY)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env={
            **_SYSTEM,
            "PYTHONPATH": str(ROOT / "src"),
            "PA_DATA_DIR": str(ROOT / "nowhere"),
            **(env or {}),
        },
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-800:]
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("argv", [["--version"], ["--help"], ["tsks"], ["approve"]])
def test_version_help_and_usage_errors_never_import_the_model_libraries(argv: list[str]) -> None:
    assert imported_after(argv) == {name: False for name in HEAVY}


def test_the_not_set_up_card_does_not_import_the_model_libraries(tmp_path: Path) -> None:
    env = {"PA_DATA_DIR": str(tmp_path / "data"), "PA_MODE": "personal"}
    assert imported_after(["tasks"], env) == {name: False for name in HEAVY}
