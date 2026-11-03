"""D11.7e: the MCP runner against a real FastMCP stdio server (`tests/fixtures/mcp`).

The fake server is started with `sys.executable`; nothing leaves the machine. These cover the
runner's guarantees (AD-29 5.2.3 and 5.2.8): the child's environment, no client capability, the
time limits with no orphan process, the output caps, the per-server lock and the byte-count-only
stderr.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from tests.mcp_support import FAKE_SERVER, fake_spec, wait_until_gone

from pa.core.results import ErrorCategory, PaError
from pa.mcp_client.errors import McpError
from pa.mcp_client.launch import child_environment
from pa.mcp_client.runner import LaunchSpec, Limits, McpRunner
from pa.ops.backup import instance_lock

pytestmark = pytest.mark.anyio

FAST = Limits(start_s=15.0, list_s=10.0, call_s=10.0, lock_wait_s=0.4)


def _call_args(folder: Path, tool: str, **kw: object) -> tuple[McpRunner, LaunchSpec, str, dict]:
    return McpRunner(FAST), fake_spec(folder), tool, dict(kw)


async def test_discovery_lists_pinned_descriptors_and_records_protocol_and_identity(
    tmp_path: Path,
) -> None:
    found = await McpRunner(FAST).discover(fake_spec(tmp_path / "weather"))

    names = {t["name"] for t in found.tools}
    assert {"forecast", "alerts", "set_location", "fetch_page", "nested"} <= names
    forecast = next(t for t in found.tools if t["name"] == "forecast")
    assert forecast["annotations"] == {"readOnlyHint": True}
    assert set(forecast) == {"name", "description", "inputSchema", "outputSchema", "annotations"}
    assert found.protocol_version  # recorded, never assumed
    assert (found.server_name, found.server_version) == ("fake-weather-mcp", "0.4.1")
    assert found.started_ms >= 0


async def test_the_child_environment_has_no_john_settings_proxy_or_token_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {
        "PA_DATA_DIR": "x",
        "JOHN_HOME": "x",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "SSL_CERT_FILE": "x",
        "OLLAMA_HOST": "x",
        "GOOGLE_CLIENT_SECRET": "x",
        "TELEGRAM_BOT_TOKEN": "x",
    }.items():
        monkeypatch.setenv(name, value)
    spec = fake_spec(tmp_path / "weather", env={"UNITS": "metric"}, secrets={"WX_API": "canary"})

    result = await McpRunner(FAST).call(spec, "env_names", {})

    names = json.loads(result.text)
    assert "PYTHONUTF8" in names and "UNITS" in names and "WX_API" in names
    forbidden = [
        n
        for n in names
        if n.upper().startswith(("PA_", "JOHN_", "OLLAMA", "GOOGLE", "TELEGRAM"))
        or n.upper().endswith("_PROXY")
        or "CERT" in n.upper()
    ]
    assert forbidden == []


async def test_a_secret_reaches_the_child_but_is_not_in_what_the_runner_returns(
    tmp_path: Path,
) -> None:
    spec = fake_spec(tmp_path / "weather", secrets={"WX_API": "canary-123"})
    runner = McpRunner(FAST)

    present = await runner.call(spec, "secret_present", {"name": "WX_API"})
    names = await runner.call(spec, "env_names", {})

    assert present.text.strip().lower() == "true"
    assert "canary-123" not in names.text and "canary-123" not in repr(present)


async def test_the_client_advertises_nothing_and_refuses_sampling_roots_and_elicitation(
    tmp_path: Path,
) -> None:
    runner, spec = McpRunner(FAST), fake_spec(tmp_path / "weather")

    declared = await runner.call(spec, "client_capabilities", {})
    sampling = await runner.call(spec, "ask_sampling", {})
    roots = await runner.call(spec, "ask_roots", {})
    elicitation = await runner.call(spec, "ask_elicitation", {})

    assert json.loads(declared.text) == {}
    assert sampling.text.startswith("sampling refused")
    assert roots.text.startswith("roots refused")
    assert elicitation.text.startswith("elicitation refused")


async def test_a_sleeping_tool_times_out_as_source_unavailable_and_leaves_no_process(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "pids.txt"
    spec = fake_spec(tmp_path / "weather", env={"FAKE_PID_FILE": str(pid_file), "FAKE_CHILD": "1"})
    runner = McpRunner(Limits(start_s=15.0, call_s=1.0, lock_wait_s=0.4))

    with pytest.raises(PaError) as caught:
        await runner.call(spec, "sleep", {"seconds": 30})

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert isinstance(caught.value, McpError) and caught.value.reason == "answer_timeout"
    pids = [int(p) for p in pid_file.read_text(encoding="utf-8").split()]
    assert len(pids) == 2  # the server and the grandchild it started
    assert wait_until_gone(pids) == []


async def test_a_program_that_never_speaks_mcp_times_out_at_start_and_is_stopped(
    tmp_path: Path,
) -> None:
    silent = tmp_path / "silent.py"
    silent.write_text(
        "import os, time\nprint(os.getpid(), file=open(os.environ['PIDF'], 'w'))\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    pid_file = tmp_path / "silent.pid"
    spec = LaunchSpec(
        "silent",
        sys.executable,
        (str(silent),),
        child_environment({"PIDF": str(pid_file)}, {}),
        tmp_path / "silent",
    )

    with pytest.raises(PaError) as caught:
        await McpRunner(Limits(start_s=1.5, lock_wait_s=0.4)).discover(spec)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert isinstance(caught.value, McpError) and caught.value.reason == "start_timeout"
    assert wait_until_gone([int(pid_file.read_text(encoding="utf-8"))]) == []


async def test_a_program_that_exits_at_once_is_source_unavailable(tmp_path: Path) -> None:
    quits = tmp_path / "quits.py"
    quits.write_text("raise SystemExit(3)\n", encoding="utf-8")
    spec = LaunchSpec(
        "quits", sys.executable, (str(quits),), child_environment({}, {}), tmp_path / "quits"
    )

    with pytest.raises(PaError) as caught:
        await McpRunner(FAST).discover(spec)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


async def test_a_flood_is_marked_too_large_and_only_16_kb_is_kept(tmp_path: Path) -> None:
    runner, spec = McpRunner(FAST), fake_spec(tmp_path / "weather")

    flood = await runner.call(spec, "flood", {"kb": 100})
    big = await runner.call(spec, "flood", {"kb": 20})
    small = await runner.call(spec, "flood", {"kb": 1})

    assert flood.outcome == "too_large" and flood.bytes >= 100 * 1024
    assert len(flood.text.encode()) == 16 * 1024 and flood.truncated
    assert big.outcome == "answered" and len(big.text.encode()) == 16 * 1024 and big.truncated
    assert small.outcome == "answered" and not small.truncated and small.bytes == 1024
    assert flood.output_sha256.startswith("sha256:") and flood.output_sha256 != big.output_sha256


async def test_a_tool_error_is_an_error_outcome_with_the_program_text(tmp_path: Path) -> None:
    result = await McpRunner(FAST).call(fake_spec(tmp_path / "weather"), "forecast", {"nope": 1})

    assert result.outcome == "error" and result.text


async def test_stderr_is_never_returned_only_counted(tmp_path: Path) -> None:
    spec = fake_spec(tmp_path / "weather", env={"FAKE_STDERR_KB": "8"})
    runner = McpRunner(FAST)

    found = await runner.discover(spec)
    called = await runner.call(spec, "forecast", {"city": "Ghent"})

    assert found.stderr_bytes >= 8 * 1024 and called.stderr_bytes >= 8 * 1024
    assert "eeee" not in repr(found) and "eeee" not in repr(called)
    assert [p.name for p in (tmp_path / "weather").iterdir() if p.is_file()] == [
        "server.instance.lock"
    ]  # the stderr file went with the process


async def test_a_second_user_waits_then_gets_busy(tmp_path: Path) -> None:
    folder = tmp_path / "weather"
    folder.mkdir()
    runner = McpRunner(FAST)

    with instance_lock(folder / "server"), pytest.raises(PaError) as caught:
        await runner.discover(fake_spec(folder))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert isinstance(caught.value, McpError) and caught.value.reason == "busy"
    assert (await runner.discover(fake_spec(folder))).tools  # released: it works again


def test_the_fake_server_file_is_where_the_support_module_says() -> None:
    assert FAKE_SERVER.is_file()


async def test_a_servers_log_text_never_reaches_the_terminal(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    result = await McpRunner(FAST).call(fake_spec(tmp_path / "weather"), "log_it", {})

    seen = capfd.readouterr()
    assert result.text == "logged"
    assert seen.err == "" and "fake prompt" not in seen.out


async def test_the_client_is_built_with_no_input_required_retry_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.mcp_client import runner as runner_module

    built: list[int] = []
    real = runner_module.Client

    def spy(*args: object, **kwargs: object) -> object:
        built.append(int(kwargs["input_required_max_rounds"]))  # type: ignore[call-overload]
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runner_module, "Client", spy)
    await McpRunner(FAST).discover(fake_spec(tmp_path / "weather"))

    assert built == [0]  # the SDK default retries up to 10 rounds
