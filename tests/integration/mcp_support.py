"""Support for the MCP integration tests (D11.7e): `john mcp ...` against a rig's database with
the fake FastMCP server, a scripted terminal and an in-memory secret store."""

from __future__ import annotations

import contextlib
import io
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from pa.app import main
from pa.cli.program import ProgramSeams
from pa.mcp_client.registry import McpRegistry
from pa.mcp_client.runner import Limits
from pa.ops.secrets import SecretStore
from tests.integration.d6_support import OWNER
from tests.integration.test_command_parity import Rig
from tests.integration.test_john_cli_session import Script
from tests.mcp_support import FAKE_SERVER

CANARY = "canary-secret-9f3a"  # pragma: allowlist secret
FAST = Limits(start_s=20.0, list_s=10.0, call_s=10.0, lock_wait_s=1.0)


@dataclass
class Run:
    code: int
    out: str
    script: Script
    secret_prompts: list[str] = field(default_factory=list)


def fake_argv(*extra: str) -> list[str]:
    """`-- <python> <fake server>`: the program and its script, as the owner would type them."""
    return ["--", sys.executable, str(FAKE_SERVER), *extra]


def john_mcp(
    rig: Rig,
    tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    *argv: str,
    lines: tuple[str, ...] = (),
    hidden: tuple[str, ...] = (),
    tty: bool = True,
    limits: Limits | None = FAST,
) -> Run:
    """Run `john mcp <argv>`. `lines` answer the visible prompts, `hidden` the hidden ones."""
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(rig.db.parent))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out = io.StringIO()
    script = Script(*lines)
    secrets_script = Script(*hidden)
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=script,
        read_secret=secrets_script,
        stdin_tty=lambda: tty,
        secrets=secret_store(rig),
        history=False,
        clock=rig.w.clock,
        mcp_limits=limits,
    )
    with contextlib.redirect_stdout(out):
        code = main(["mcp", *argv], prog="john", seams=seams)
    return Run(code, out.getvalue(), script, secrets_script.prompts)


def secret_store(rig: Rig) -> SecretStore:
    """The rig's in-memory secret store (the rig types it as `object`)."""
    return cast("SecretStore", rig.secrets)


def registry(rig: Rig) -> McpRegistry:
    return McpRegistry(rig.w.store)


def when() -> datetime:
    return datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


__all__ = [
    "CANARY",
    "FAST",
    "OWNER",
    "Run",
    "fake_argv",
    "john_mcp",
    "registry",
    "secret_store",
    "when",
]
