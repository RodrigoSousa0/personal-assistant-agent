"""`john eval ...`: the evaluation harness, run in its own process (D4.17c).

The harness holds the gold store, the verifiers and the splits, and the runtime must never import
it (`tests/unit/test_eval_manifest.py` scans for that), so `john eval` does not import it either:
it starts `python -m pa.evaluation` with the rest of the line and the program name `john eval`
in the environment, so the harness's own usage message names the command the person typed. A
separate process also keeps a `run` free of the scoring modules, as the plan asks (15.1).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence

__all__ = ["PROG_ENV", "run_evaluation"]

# The same name is read by `pa.evaluation.__main__` (a test pins that the two agree).
PROG_ENV = "PA_EVAL_PROG"


def run_evaluation(words: Sequence[str], prog: str) -> int:
    """Run the harness with `words` and return its exit code. Its output goes to this terminal."""
    env = {**os.environ, PROG_ENV: f"{prog} eval"}
    try:
        done = subprocess.run(  # noqa: S603 - our own interpreter and module; the words are the person's own arguments
            [sys.executable, "-m", "pa.evaluation", *words], env=env, check=False
        )
    except OSError:
        sys.stdout.write("Could not start the evaluation harness.\n")
        return 1
    return done.returncode
