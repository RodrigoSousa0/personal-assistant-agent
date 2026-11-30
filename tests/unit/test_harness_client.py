"""H2a: the terminal's client stays light (C4) and its lines are a closed table."""

from __future__ import annotations

import subprocess
import sys

from pa.cli.harness_client import CLIENT_SENTENCES

KEYS = [
    "api_off",
    "api_not_listening",
    "api_starting",
    "api_not_john",
    "signin_refused",
    "signin_busy",
    "api_lost",
    "not_received",
    "too_long",
    "unreadable",
    "no_answer_in_time",
    "answer_erased",
    "question_forgotten",
]


def test_c4_the_api_path_loads_no_model_library_and_no_local_ask() -> None:
    code = (
        "import sys, pa.cli.lazy_ask, pa.cli.harness_client;"
        "bad = [m for m in ('pydantic_ai','fastmcp','mcp','openai','anthropic','uvicorn',"
        "'pa.cli.ask') if m in sys.modules]; print(bad)"
    )
    out = subprocess.run(  # noqa: S603 - this interpreter and a fixed program text
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert out.stdout.strip() == "[]"


def test_the_client_has_every_briefed_sentence_once() -> None:
    from pa.cli import harness_client

    assert all(key in harness_client._LINES for key in KEYS)
    assert len(CLIENT_SENTENCES) == len(harness_client._LINES)
