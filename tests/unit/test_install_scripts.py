"""D11.5: the installer scripts, offline.

`install.sh` is run for real, with stub programs on a minimal PATH that record their arguments (a
`python3.12`, and `git`/`winget`/`reg`/`uv` stubs that fail the test if anything starts them). The
helper it hands over to is run for real in `--dry-run`, which prints the commands instead of
running them, so no pip and no network is involved.

`install.ps1` cannot run on this platform. Its logic is the shared helper (`pa.ops.install`,
covered by `test_install.py` with a fake runner and a fake user PATH); what the script itself adds
(finding Python 3.12, the winget offer, the hand-over) is small and asserted on its text here, and
executed with PowerShell when PowerShell is installed.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SH = ROOT / "scripts" / "install.sh"
PS1 = ROOT / "scripts" / "install.ps1"
HELPER = ROOT / "src" / "pa" / "ops" / "install.py"
BIN = "/usr/bin:/bin"  # only to find the utilities to link, never given to the script

needs_sh = pytest.mark.skipif(
    sys.platform == "win32" or not Path("/bin/sh").exists(), reason="needs a POSIX shell"
)


def stub(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def recording_stub(directory: Path, name: str, log: Path, exit_code: int = 0) -> Path:
    return stub(directory, name, f'echo "$0 $*" >> "{log}"\nexit {exit_code}\n')


def utilities(tmp_path: Path) -> Path:
    """The few tools the script itself uses, linked into a folder of their own. The real PATH is
    never given to the script: this machine has a system Python 3.12 that must not be found, and
    a test must never reach a real installer."""
    folder = tmp_path / "utilities"
    folder.mkdir(exist_ok=True)
    for name in ("dirname", "uname", "cat"):
        link = folder / name
        if not link.exists():
            link.symlink_to(shutil.which(name, path=BIN) or name)
    return folder


def run_sh(
    tmp_path: Path, *args: str, stubs: Path | None = None, extra_path: str = ""
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    path = ":".join(
        p for p in (str(stubs) if stubs else "", extra_path, str(utilities(tmp_path))) if p
    )
    env = {"PATH": path, "HOME": str(home), "LANG": "C"}
    return subprocess.run(  # noqa: S603 - fixed test command
        ["/bin/sh", str(SH), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        cwd=tmp_path,
        timeout=60,
    )


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    directory = tmp_path / "stubs"
    directory.mkdir()
    # Anything the installer must never start fails loudly if it does.
    for name in ("uv", "uvx", "winget", "reg", "curl", "wget"):
        recording_stub(directory, name, tmp_path / "forbidden.log")
    return directory


def forbidden_calls(tmp_path: Path) -> str:
    log = tmp_path / "forbidden.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


# --- install.sh -----------------------------------------------------------------------------------


@needs_sh
def test_install_sh_hands_over_to_the_helper_with_python_3_12_in_isolated_mode(
    tmp_path: Path, stubs: Path
) -> None:
    log = tmp_path / "python.log"
    recording_stub(stubs, "python3.12", log)
    done = run_sh(tmp_path, stubs=stubs)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("-c import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)")
    handover = lines[1].split(" ", 1)[1]
    assert handover == f"-I {HELPER} install --repo {ROOT} --branch main"
    assert forbidden_calls(tmp_path) == ""


@needs_sh
def test_install_sh_passes_its_options_through(tmp_path: Path, stubs: Path) -> None:
    log = tmp_path / "python.log"
    recording_stub(stubs, "python3.12", log)
    done = run_sh(tmp_path, "--no-onboard", "--branch", "release", "--dry-run", stubs=stubs)
    assert done.returncode == 0
    handover = log.read_text(encoding="utf-8").splitlines()[1]
    assert handover.endswith(f"--repo {ROOT} --branch release --no-onboard --dry-run")


@needs_sh
def test_install_sh_without_python_3_12_prints_one_line_with_the_fix_and_stops(
    tmp_path: Path, stubs: Path
) -> None:
    done = run_sh(tmp_path, stubs=stubs)
    assert done.returncode == 1
    lines = done.stdout.strip().splitlines()
    assert len(lines) == 1
    assert "Python 3.12" in lines[0] and "scripts/install.sh" in lines[0]
    assert forbidden_calls(tmp_path) == ""


@needs_sh
def test_install_sh_with_the_wrong_python_is_treated_as_missing(
    tmp_path: Path, stubs: Path
) -> None:
    stub(stubs, "python3.12", "exit 1\n")  # the version probe fails
    done = run_sh(tmp_path, stubs=stubs)
    assert done.returncode == 1 and "needs Python 3.12" in done.stdout


@needs_sh
def test_install_sh_rejects_an_option_it_does_not_know(tmp_path: Path, stubs: Path) -> None:
    done = run_sh(tmp_path, "--evil", stubs=stubs)
    assert done.returncode == 2 and "--evil" in done.stdout


@needs_sh
def test_install_sh_says_nothing_about_uv_or_pa(tmp_path: Path, stubs: Path) -> None:
    for args in (("--help",), ("--evil",), ()):
        done = run_sh(tmp_path, *args, stubs=stubs)
        assert not re.search(r"\buv\b|\bpa\b", done.stdout + done.stderr)


@needs_sh
def test_the_helper_runs_standalone_in_isolated_mode_and_a_dry_run_changes_nothing(
    tmp_path: Path, stubs: Path
) -> None:
    """The helper is run as a file before anything is installed: it must import with the standard
    library alone, even though its folder has modules named like the standard library's. The
    stub `python3.12` is the real interpreter, so this is the whole script path."""
    python = tmp_path / "py"
    python.mkdir()
    (python / "python3.12").symlink_to(shutil.which("python3.12") or sys.executable)
    done = run_sh(tmp_path, "--dry-run", stubs=stubs, extra_path=str(python))
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert re.search(
        r'would run environment: \[".*python.*", "-m", "venv", ".*john-ai/venv"\]', out
    )
    assert "--require-hashes" in out and "--no-deps" in out
    assert "requirements/john.lock.txt" in out
    assert "would run check:" in out and '"onboard"' in out
    assert not (tmp_path / "home" / ".local").exists()  # a dry run writes nothing
    assert forbidden_calls(tmp_path) == ""
    assert not re.search(r"\buv\b(?![-_]build)", out)


@needs_sh
def test_the_dry_run_with_no_onboard_does_not_mention_onboarding(
    tmp_path: Path, stubs: Path
) -> None:
    python = tmp_path / "py"
    python.mkdir()
    (python / "python3.12").symlink_to(shutil.which("python3.12") or sys.executable)
    done = run_sh(tmp_path, "--dry-run", "--no-onboard", stubs=stubs, extra_path=str(python))
    assert done.returncode == 0 and "onboard" not in done.stdout


def test_install_sh_is_executable_and_downloads_nothing() -> None:
    assert os.access(SH, os.X_OK)
    text = SH.read_text(encoding="utf-8")
    assert not re.search(r"\b(curl|wget|eval)\b|https?://|\bsh -c\b|\|\s*(sh|bash)\b", text)
    assert not re.search(r"^\s*sudo\b", text, re.MULTILINE)  # advice text only, never run
    assert not re.search(r"\buv\b", text)


# --- install.ps1 ----------------------------------------------------------------------------------


def powershell_text() -> str:
    return PS1.read_text(encoding="utf-8")


def test_install_ps1_looks_for_python_3_12_in_the_order_the_owner_was_promised() -> None:
    text = powershell_text()
    assert text.index("-3.12") < text.index("python3.12")
    assert "Prefix = @('-3.12')" in text


def test_install_ps1_sets_utf8_before_it_captures_the_python_path() -> None:
    # An accented Windows user name is garbled, or crashes Python, when the piped path is read
    # in another code page than it was written in.
    text = powershell_text()
    first_call = text.index("$Python = Find-Python312")
    assert text.index("$env:PYTHONIOENCODING = 'utf-8'") < first_call
    assert text.index("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8") < first_call


def test_install_ps1_offers_winget_once_for_the_user_only_with_the_exact_command() -> None:
    text = powershell_text()
    command = "install -e --id Python.Python.3.12 --scope user --source winget"
    assert text.count(command) == 2
    assert f"& $Winget.Source {command}" in text  # the call
    assert f"$PythonFix = 'winget {command}'" in text  # the sentence for a person who declines
    assert "[Y/n]" in text  # default yes
    assert "-contains $Answer.Trim().ToLowerInvariant()" in text
    assert text.index("exit 1") > text.index("then run scripts\\install.ps1 again")


def test_install_ps1_takes_python_only_from_the_winget_source() -> None:
    """Security review item 12: the same package id could exist in another source."""
    text = powershell_text()
    assert text.count("--source winget") == 2


def probe_line() -> str:
    (line,) = [
        line for line in powershell_text().splitlines() if line.strip().startswith("$probe = ")
    ]
    return line


def test_the_powershell_python_probe_has_no_double_quote_for_windows_powershell_5_1() -> None:
    """Security review item 6: PowerShell 5.1 drops embedded double quotes from the arguments it
    passes to a program, which turned the old probe into a syntax error."""
    assert '"' not in probe_line()


def test_the_powershell_python_probe_is_valid_python_and_answers_by_exit_code() -> None:
    code = probe_line().split("=", 1)[1].strip().strip("'")
    here = subprocess.run(  # noqa: S603 - the probe from our own script, the interpreter running the test
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False
    )
    assert (here.returncode, here.stdout.strip()) == (0, sys.executable)  # this is Python 3.12
    other = code.replace("(3,12)", "(2,7)")
    gone = subprocess.run(  # noqa: S603 - the same probe with another version
        [sys.executable, "-I", "-c", other], capture_output=True, text=True, check=False
    )
    assert gone.returncode == 1 and gone.stdout == ""


def test_install_ps1_hands_over_to_the_helper_in_isolated_mode() -> None:
    text = powershell_text()
    assert "@('-I', $Helper, 'install', '--repo', $Repo, '--branch', $Branch)" in text
    assert "'src\\pa\\ops\\install.py'" in text
    assert "--no-onboard" in text and "--dry-run" in text and "$WhatIfPreference" in text
    assert "& $Python @HelperArgs" in text


def test_install_ps1_needs_no_admin_and_touches_neither_machine_state_nor_the_network() -> None:
    text = powershell_text()
    forbidden = (
        r"\buv\b|\buvx\b|\bpa\s+(run|onboard|doctor)\b",
        r"Invoke-WebRequest|Invoke-RestMethod|\biwr\b|\birm\b|DownloadString|DownloadFile",
        r"Invoke-Expression|\biex\b|Start-BitsTransfer|\bcurl\b|\bwget\b",
        r"https?://",
        r"-Verb\s+RunAs|RunAsAdministrator|HKLM|EnvironmentVariableTarget\]::Machine|setx\s+/M",
        r"Set-ExecutionPolicy",
    )
    for pattern in forbidden:
        assert not re.search(pattern, text, re.IGNORECASE), pattern


def test_install_ps1_is_plain_ascii_so_every_powershell_reads_it_the_same() -> None:
    PS1.read_bytes().decode("ascii")


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is not installed")
def test_install_ps1_runs_in_whatif_mode_when_powershell_exists(tmp_path: Path) -> None:
    done = subprocess.run(  # noqa: S603 - fixed test command
        [shutil.which("pwsh") or "pwsh", "-NoProfile", "-File", str(PS1), "-WhatIf"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        cwd=tmp_path,
    )
    assert "would run" in done.stdout or "Python 3.12" in done.stdout


# Both PowerShells an owner may start the script from: 7 (`pwsh`) and Windows PowerShell 5.1.
SHELLS = [name for name in ("pwsh", "powershell") if shutil.which(name)]


def run_ps1_without_python(
    shell: str, tmp_path: Path, *flags: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run `install.ps1` where no Python 3.12 can be found and `winget` is a stub that leaves a
    marker when anything starts it. There is no console to answer the question from."""
    program = shutil.which(shell)
    assert program is not None
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    marker = tmp_path / "winget-was-started.txt"
    (stubs / "winget.cmd").write_text(f'@echo started> "{marker}"\r\n', encoding="ascii")
    system32 = Path(os.environ["SYSTEMROOT"]) / "System32"
    done = subprocess.run(  # noqa: S603 - fixed test command
        [program, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1), *flags],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{stubs}{os.pathsep}{system32}"},
        stdin=subprocess.DEVNULL,
    )
    return done, marker


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer")
@pytest.mark.parametrize("shell", SHELLS)
def test_install_ps1_without_python_and_without_a_console_says_what_to_do(
    shell: str, tmp_path: Path
) -> None:
    """`Read-Host` gives nothing when there is no console (a piped or scheduled run). The script
    called a method on that nothing and stopped with "You cannot call a method on a null-valued
    expression" instead of its own line. No answer is not a yes: winget is not started."""
    done, marker = run_ps1_without_python(shell, tmp_path)
    assert done.returncode == 1
    assert "John AI needs Python 3.12" in done.stdout
    assert "null-valued" not in done.stderr
    assert not marker.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer")
@pytest.mark.parametrize("shell", SHELLS)
def test_install_ps1_whatif_without_python_asks_nothing_and_installs_nothing(
    shell: str, tmp_path: Path
) -> None:
    """`-WhatIf` is documented as "print what would run and change nothing", but the winget offer
    ignored it: a yes (the default answer) installed Python during a dry run."""
    done, marker = run_ps1_without_python(shell, tmp_path, "-WhatIf")
    assert "would run: winget install" in done.stdout
    assert "null-valued" not in done.stderr
    assert not marker.exists()
