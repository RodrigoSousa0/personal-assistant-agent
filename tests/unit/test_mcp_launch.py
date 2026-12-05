"""D11.7e: the launch gate. Refusals, pins and the child's environment (AD-29 5.2.2).

Nothing here starts a program: `plan_launch` only judges and hashes. Programs are throwaway files
in `tmp_path`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pa.core.results import PaError
from pa.mcp_client.launch import (
    LaunchRefusal,
    check_env_name,
    check_server_name,
    child_environment,
    file_sha256,
    forbidden_env_name,
    pins_match,
    plan_launch,
)
from pa.mcp_client.runner import LaunchSpec


def _program(folder: Path, name: str = "weather-mcp", body: bytes = b"binary-v1") -> str:
    """A throwaway executable. The `.exe` suffix keeps `shutil.which` happy on Windows too."""
    path = folder / (name + ".exe")
    path.write_bytes(body)
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize(
    ("argv", "code", "word"),
    [
        (["powershell", "-File", "x.ps1"], "shell", "powershell"),
        (["C:\\Windows\\System32\\CMD.EXE", "/d"], "shell", "cmd"),
        (["/bin/bash", "run.sh"], "shell", "bash"),
        (["wsl", "tool"], "shell", "wsl"),
        (["python", "-c", "import calc; calc.serve()"], "inline_code", "-c"),
        (["node", "--eval", "1"], "inline_code", "--eval"),
        (["tool", "-Command", "x"], "inline_code", "-Command"),
        (["tool", "/K", "x"], "inline_code", "/K"),
        (["C:\\Tools\\notes.ps1"], "script_target", "C:\\Tools\\notes.ps1"),
        (["setup.BAT"], "script_target", "setup.BAT"),
        ([], "empty", ""),
        (["conhost.exe", "powershell.exe", "-enc", "x"], "shell", "powershell"),
        (["tool", r"C:\Windows\System32\cmd.exe"], "shell", "cmd"),
        (["python", "-cprint(1)"], "inline_code", "-cprint(1)"),
        (["python", "-Wignore", "-cimport os"], "inline_code", "-cimport os"),
        (["tool", "-enc", "x"], "inline_code", "-enc"),
        (["node", "--eval=1"], "inline_code", "--eval=1"),
    ],
)
def test_shells_inline_code_and_script_targets_are_refused_before_anything_is_looked_up(
    argv: list[str], code: str, word: str
) -> None:
    def never(_: str) -> str | None:
        raise AssertionError("a refused launch must not be resolved")

    with pytest.raises(LaunchRefusal) as caught:
        plan_launch(argv, which=never)
    assert (caught.value.code, caught.value.word) == (code, word)


def test_a_program_that_is_not_found_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LaunchRefusal) as caught:
        plan_launch([str(tmp_path / "nothing")])
    assert (caught.value.code, caught.value.word) == ("not_found", str(tmp_path / "nothing"))


def test_a_script_named_in_the_arguments_that_is_a_shell_script_is_refused(tmp_path: Path) -> None:
    runner = _program(tmp_path, "runner")
    script = tmp_path / "go.cmd"
    script.write_text("echo", encoding="utf-8")
    with pytest.raises(LaunchRefusal) as caught:
        plan_launch([runner, str(script)])
    assert caught.value.code == "script_target"


def test_the_program_and_the_first_existing_file_argument_are_pinned(tmp_path: Path) -> None:
    program = _program(tmp_path)
    script = tmp_path / "server.py"
    script.write_text("print(1)", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("x", encoding="utf-8")

    plan = plan_launch([program, "--units", "metric", str(script), str(other)])

    assert plan.program == str(Path(program).absolute())
    assert plan.program_sha256 == file_sha256(program)
    assert plan.script_path == str(script) and plan.script_sha256 == file_sha256(script)
    assert plan.args == ("--units", "metric", str(script), str(other))
    assert plan.unpinned_launcher is None


def test_a_relative_script_is_stored_absolute_because_the_child_runs_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _program(tmp_path)
    (tmp_path / "server.py").write_text("print(1)", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = plan_launch([program, "server.py"])

    assert plan.script_path == str(tmp_path / "server.py") and plan.args == (plan.script_path,)


@pytest.mark.parametrize(
    ("launcher", "args", "warned"),
    [
        ("npx", ["-y", "weather-mcp"], "npx"),
        ("npx", ["-y", "weather-mcp@latest"], "npx"),
        ("npx", ["-y", "weather-mcp@0.4.1"], None),
        ("uvx", ["weather-mcp"], "uvx"),
        ("uvx", ["weather-mcp==0.4.1"], None),
        ("bunx", ["weather-mcp@^1"], "bunx"),
        ("pipx", ["run", "weather-mcp"], "pipx"),
        ("pipx", ["run", "weather-mcp==1.2.3"], None),
        ("pipx", ["list"], None),
        ("weather-mcp", ["--units", "metric"], "weather-mcp"),  # no code file to pin
        ("weather-mcp", [], None),
        ("uv", ["--directory", "x", "run", "server.py"], "uv"),
        ("uv", ["--with", "pkg", "tool"], "uv"),
        ("uv", ["tool", "list"], None),
    ],
)
def test_launchers_that_download_code_are_flagged_unless_the_version_is_exact(
    tmp_path: Path, launcher: str, args: list[str], warned: str | None
) -> None:
    program = _program(tmp_path, launcher)
    assert plan_launch([program, *args]).unpinned_launcher == warned


def test_pins_match_until_either_file_changes_or_disappears(tmp_path: Path) -> None:
    program = _program(tmp_path)
    script = tmp_path / "s.py"
    script.write_text("v1", encoding="utf-8")
    plan = plan_launch([program, str(script)])
    args = (plan.program, plan.program_sha256, plan.script_path, plan.script_sha256)
    assert pins_match(*args)

    script.write_text("v2", encoding="utf-8")
    assert not pins_match(*args)
    script.write_text("v1", encoding="utf-8")
    assert pins_match(*args)
    _program(tmp_path, body=b"binary-v2")
    assert not pins_match(*args)
    Path(program).unlink()
    assert not pins_match(*args)


def test_server_and_environment_names() -> None:
    assert all(check_server_name(n) for n in ("weather", "notes-search", "ab", "a1-2"))
    # A verb of `john mcp` or the built-in server's name could not be addressed as a server.
    assert not any(
        check_server_name(n) for n in ("add", "on", "off", "try", "forget", "context", "review")
    )
    assert not any(
        check_server_name(n) for n in ("a", "Weather", "9a", "a_b", "a" * 25, "", "a b", "../x")
    )
    assert check_env_name("WEATHER_API_KEY")
    assert not check_env_name("1X") and not check_env_name("A=B")


@pytest.mark.parametrize(
    "name",
    [
        "PA_DATA_DIR",
        "pa_mode",
        "JOHN_X",
        "HTTPS_PROXY",
        "http_proxy",
        "my_PROXY",
        "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS",
        "OLLAMA_HOST",
        "GOOGLE_CLIENT_ID",
        "TELEGRAM_TOKEN",
    ],
)
def test_names_that_would_carry_john_ai_settings_proxies_or_credentials_are_forbidden(
    name: str,
) -> None:
    assert forbidden_env_name(name)
    with pytest.raises(PaError):
        child_environment({name: "v"}, {})
    with pytest.raises(PaError):
        child_environment({}, {name: "v"})


def test_the_environment_is_utf8_plus_the_owners_values_and_secrets_only() -> None:
    value = "canary-value"  # pragma: allowlist secret
    env = child_environment({"UNITS": "metric"}, {"WEATHER_API_KEY": value})
    assert env == {"PYTHONUTF8": "1", "UNITS": "metric", "WEATHER_API_KEY": value}


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows search-path answer (npx.CMD)")
def test_a_command_script_found_by_the_search_path_is_refused_by_its_resolved_name() -> None:
    """On Windows `which("npx")` answers `npx.CMD`: a shell script, whatever was typed."""
    with pytest.raises(LaunchRefusal) as caught:
        plan_launch(["npx", "-y", "pkg@1.0.0"], which=lambda _: "C:\\x\\npx.CMD")
    assert (caught.value.code, caught.value.word) == ("script_target", "C:\\x\\npx.CMD")


@pytest.mark.parametrize(
    "name", ["PATH", "path", "PYTHONPATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "NODE_OPTIONS"]
)
def test_search_path_and_loader_variables_are_forbidden(name: str) -> None:
    assert forbidden_env_name(name)


def test_a_code_file_is_pinned_not_the_first_file_and_every_file_is_stored_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`node --env-file cfg.env server.js`: the config is a file, the server is the code."""
    program = _program(tmp_path, "node")
    (tmp_path / "cfg.env").write_text("A=1", encoding="utf-8")
    (tmp_path / "server.js").write_text("1", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = plan_launch([program, "--env-file", "cfg.env", "server.js"])

    assert plan.script_path == str(tmp_path / "server.js")
    assert plan.args == ("--env-file", str(tmp_path / "cfg.env"), str(tmp_path / "server.js"))
    assert plan.unpinned_launcher is None


def test_uv_with_a_directory_pins_no_script_and_is_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`uv --directory repo run server.py`: `server.py` is not in the current folder, so nothing
    can be pinned, and uv resolves dependencies at start anyway."""
    program = _program(tmp_path, "uv")
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "server.py").write_text("1", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = plan_launch([program, "--directory", "repo", "run", "server.py"])

    assert plan.script_path is None and plan.unpinned_launcher == "uv"


def test_a_program_found_only_in_the_current_folder_is_refused_unless_a_path_was_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = _program(tmp_path, "python")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(LaunchRefusal) as caught:
        plan_launch(["python.exe", "server.py"], which=lambda _: planted)
    assert (caught.value.code, caught.value.word) == ("cwd_program", "python.exe")
    # The owner typed a path: that is a deliberate choice of this file.
    assert plan_launch(["./python.exe"], which=lambda _: planted).program == planted
    # Found on the search path elsewhere: fine.
    elsewhere = tmp_path / "bin"
    elsewhere.mkdir()
    other = _program(elsewhere, "python")
    assert plan_launch(["python.exe"], which=lambda _: other).program == other


@pytest.mark.parametrize(
    "name",
    [
        "NODE_PATH", "PYTHONUSERBASE", "PYTHONINSPECT", "PYTHONSTARTUP", "NODE_OPTIONS",
        "JAVA_TOOL_OPTIONS", "RUBYOPT", "PERL5OPT", "PERL5LIB", "CLASSPATH", "BASH_ENV", "COMSPEC",
    ],
)  # fmt: skip
def test_interpreter_loader_variables_are_forbidden(name: str) -> None:
    assert forbidden_env_name(name) and forbidden_env_name(name.lower())


def test_a_launch_spec_never_shows_its_environment_in_a_repr() -> None:
    value = "canary-value"  # pragma: allowlist secret
    spec = LaunchSpec("w", "p", (), {"WEATHER_API_KEY": value}, Path())
    assert value not in repr(spec)
