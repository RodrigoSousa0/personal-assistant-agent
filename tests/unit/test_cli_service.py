"""D11.3c: the `john service` screens, offline, over a fake `schtasks`.

Drawn at the design spec's widths (80 and 60, Unicode and ASCII); every claim about the text is
read from the plain rendering a pipe gets, the same one the snapshots pin.
"""

# ruff: noqa: RUF001 - the markers are the design spec's exact glyphs, asserted as drawn
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from tests.cli_support import assert_snapshot, make_ui
from tests.unit.test_service import DATA, JOHN, PROJECT, FakeSchtasks, host

from pa.cli.service import ServiceContext, run_service
from pa.ops import service
from pa.ops.service import LAST_RESULT_RUNNING, LAST_RESULT_STOPPED

CANARIES = ("Zoë", "LAPTOP", "Müller", "John AI Backup", "personal-assistant-agent")


def run(
    command: str,
    fake: FakeSchtasks,
    tmp_path: Path,
    *,
    profile: str = "plain80",
    width: int | None = None,
    answers: tuple[str, ...] = (),
    tty: bool = True,
    yes: bool | None = None,
    as_json: bool = False,
    set_up: bool = True,
    running: bool = False,
    platform: str = "win32",
    verbose: bool = False,
    host_fields: dict[str, Any] | None = None,
) -> tuple[int, str, list[str]]:
    ui, buffer = make_ui(profile, width, verbose=verbose)
    json_out: list[str] = []
    prompts: list[str] = []
    replies = iter(answers)

    def read(prompt: str) -> str:
        prompts.append(prompt)
        return next(replies)

    ctx = ServiceContext(
        host=host(fake, tmp_path, platform=platform, **(host_fields or {})),
        data_dir=DATA,
        set_up=set_up,
        running=lambda: running,
        read=read,
        tty=tty,
        out=json_out.append,
        as_json=as_json,
        yes=(command == "install") if yes is None else yes,  # an install asks unless told not to
    )
    code = run_service(command, ui, ctx)
    return code, "".join(json_out) if as_json else buffer.getvalue(), prompts


def installed(tmp_path: Path, **fields: Any) -> FakeSchtasks:
    fake = FakeSchtasks(**fields)
    service.install(host(fake, tmp_path), DATA)
    fake.calls.clear()
    return fake


# --- install ---------------------------------------------------------------------------------


def test_install_says_what_will_happen_and_where_to_look(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    code, out, _ = run("install", fake, tmp_path)

    assert code == 0 and list(fake.tasks) == ["John AI"]
    assert out == (
        "✓ Autostart installed. John AI starts when you sign in to Windows.\n"
        "  It starts about 30 seconds after you sign in. If it stops, Windows starts it\n"
        "  again, up to 5 times.\n"
        "  → john service status shows it, and john logs shows what John AI does.\n"
    )


def test_a_second_install_says_updated_and_leaves_one_task(tmp_path: Path) -> None:
    fake = installed(tmp_path)

    code, out, _ = run("install", fake, tmp_path)

    assert code == 0 and "Autostart updated." in out and list(fake.tasks) == ["John AI"]


def test_install_while_john_runs_says_nothing_changes_until_the_next_sign_in(
    tmp_path: Path,
) -> None:
    code, out, _ = run("install", FakeSchtasks(), tmp_path, running=True)

    assert code == 0
    assert "! John AI is running now, so nothing changes until you sign in next time." in out


def test_install_before_setup_is_refused_and_creates_nothing(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    code, out, _ = run("install", fake, tmp_path, set_up=False)

    assert code == 1 and fake.calls == []
    assert out == ("✗ John AI is not set up yet, so there is nothing to start.\n  → john onboard\n")


def test_install_without_an_installed_john_says_so_and_names_the_installer(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()

    code, out, _ = run("install", fake, tmp_path, host_fields={"argv0": "john"})

    assert code == 1 and fake.calls == []
    assert out == (
        "\N{BALLOT X} John AI is not installed as a command yet.\n"
        "  \N{RIGHTWARDS ARROW} Run scripts\\install.ps1 once, then try again.\n"
    )
    words = " ".join(out.replace("\N{RIGHTWARDS ARROW}", "").replace("\N{BALLOT X}", "").split())
    message = "John AI is not installed as a command yet."
    assert words == message + " Run scripts\\install.ps1 once, then try again."
    assert "uv" not in out.split() and "pa " not in out


def test_verbose_install_names_the_program_and_folder_only_then(tmp_path: Path) -> None:
    _, quiet, _ = run("install", FakeSchtasks(), tmp_path)
    _, loud, _ = run("install", FakeSchtasks(), tmp_path, verbose=True)

    assert "john.exe" not in quiet and PROJECT not in quiet
    assert "john.exe" in loud and "Folder:" in loud


@pytest.mark.parametrize(
    ("answer", "needle", "fix"),
    [
        (
            service.SchtasksResult(1, "", "Access is denied."),
            "Windows refused the request.",
            "administrator",
        ),
        (service.SchtasksResult(124), "did not answer in time", "john service status"),
        (service.SchtasksResult(125), "schtasks.exe", "new terminal window"),
        (service.SchtasksResult(1, "", "boom"), "could not complete that", "keep john run open"),
    ],
)
def test_a_failed_install_has_what_why_and_the_next_step(
    tmp_path: Path, answer: service.SchtasksResult, needle: str, fix: str
) -> None:
    code, out, _ = run("install", FakeSchtasks(create_result=answer), tmp_path)

    assert code == 1 and out.startswith("✗ ") and needle in out and fix in out
    assert "→ " in out
    assert "boom" not in out and "Access is denied" not in out  # Windows' words are never echoed


def test_a_refusal_never_suggests_elevation(tmp_path: Path) -> None:
    _, out, _ = run(
        "install",
        FakeSchtasks(create_result=service.SchtasksResult(1, "", "Access is denied.")),
        tmp_path,
    )

    assert "never asks for administrator rights" in out
    assert "Run as administrator" not in out and "elevated" not in out


# --- every verb, off Windows ---------------------------------------------------------------------


@pytest.mark.parametrize("command", ["install", "status", "uninstall"])
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_off_windows_every_verb_refuses_and_says_what_to_use_instead(
    tmp_path: Path, command: str, platform: str
) -> None:
    fake = FakeSchtasks()

    code, out, _ = run(command, fake, tmp_path, platform=platform)

    assert code == 1 and fake.calls == []
    words = " ".join(out.split())  # the copy wraps at 80 columns
    assert "✗ Autostart is only available on Windows." in words
    assert "Linux and macOS are not covered." in words
    assert "systemd user service (Linux) or a launchd agent (macOS)" in words
    assert "keep john run open in a terminal" in words
    assert_snapshot("service_not_windows", out)


def test_off_windows_status_json_is_a_refusal_not_a_document_of_guesses(tmp_path: Path) -> None:
    code, out, _ = run("status", FakeSchtasks(), tmp_path, platform="linux", as_json=True)

    assert code == 1 and json.loads(out) == {"schema": 1, "error": "not_windows"}


# --- 2. status -----------------------------------------------------------------------------------


def test_status_when_not_installed_leads_with_the_state_and_ends_in_the_command(
    tmp_path: Path,
) -> None:
    code, out, _ = run("status", FakeSchtasks(), tmp_path)

    assert code == 0
    assert_snapshot("service_status_off", out)
    assert out.splitlines()[2].startswith("○ Autostart is off.")
    assert out.splitlines()[-1] == "  → john service install"


def test_status_when_healthy(tmp_path: Path) -> None:
    fake = installed(tmp_path, last_result="0")

    code, out, _ = run("status", fake, tmp_path, running=True)

    assert code == 0
    assert_snapshot("service_status_on", out)
    assert_snapshot(
        "service_status_on",
        run("status", fake, tmp_path, profile="ascii80", running=True)[1],
        "ascii80",
    )
    assert_snapshot(
        "service_status_on",
        run("status", fake, tmp_path, profile="plain60", running=True)[1],
        "plain60",
    )


def test_status_of_a_task_that_has_not_started_yet_is_calm_not_a_problem(tmp_path: Path) -> None:
    fake = installed(tmp_path)  # Windows' "has not run yet"

    _, out, _ = run("status", fake, tmp_path)

    assert "✓ Autostart is on. John AI starts when you sign in." in out
    assert "– Last start" in out and "has not started yet" in out
    assert "– Running" in out and "not now" in out


def test_status_names_each_problem_and_gives_a_fix_under_it(tmp_path: Path) -> None:
    fake = installed(tmp_path, last_result=str(0x80070005))
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        "<Enabled>true</Enabled>\n    <Hidden>", "<Enabled>false</Enabled>\n    <Hidden>"
    )
    gone = {"exists": {PROJECT + r"\.env", DATA}.__contains__}  # john.exe is no longer there

    code, out, _ = run("status", fake, tmp_path, host_fields=gone)

    assert code == 0  # it rendered; like `john status`, problems are shown, not exit codes
    assert_snapshot("service_status_attention", out)
    problems = [line for line in out.splitlines() if line.lstrip().startswith("!")]
    fixes = [line for line in out.splitlines() if line.lstrip().startswith("→")]
    assert len(problems) == 4 and len(fixes) == 3  # the verdict, then a fix under each row
    assert "failed (code 0x80070005)" in out


def test_status_marks_a_stopped_task(tmp_path: Path) -> None:
    fake = installed(tmp_path, last_result=str(LAST_RESULT_STOPPED))

    _, out, _ = run("status", fake, tmp_path)

    assert "! Last start" in out and "was stopped" in out


def test_status_json_has_flags_and_numbers_and_no_content(tmp_path: Path) -> None:
    fake = installed(tmp_path, last_result=str(LAST_RESULT_RUNNING))

    code, out, _ = run("status", fake, tmp_path, as_json=True, running=True)

    assert code == 0
    assert json.loads(out) == {
        "enabled": True,
        "installed": True,
        "last_result": "running",
        "last_result_code": LAST_RESULT_RUNNING,
        "next_start": "sign_in",
        "program_found": True,
        "recognised": True,
        "running": True,
        "schema": 1,
        "supported": True,
        "task": "John AI",
    }
    for canary in CANARIES:
        assert canary not in out


def test_status_json_when_not_installed(tmp_path: Path) -> None:
    code, out, _ = run("status", FakeSchtasks(), tmp_path, as_json=True)

    document = json.loads(out)
    assert code == 0 and document["installed"] is False and document["next_start"] is None
    assert document["last_result"] is None and document["enabled"] is None


def test_status_json_error_is_one_object(tmp_path: Path) -> None:
    code, out, _ = run(
        "status", FakeSchtasks(other=service.SchtasksResult(124)), tmp_path, as_json=True
    )

    assert code == 1 and json.loads(out) == {"schema": 1, "error": "timed_out"}


@pytest.mark.parametrize("command", ["install", "status", "uninstall"])
def test_no_default_output_shows_an_account_a_path_or_another_task(
    tmp_path: Path, command: str
) -> None:
    fake = installed(tmp_path)
    fake.tasks["John AI Backup"] = "<Task/>"

    _, out, _ = run(command, fake, tmp_path, answers=("y",))

    for canary in CANARIES:
        assert canary not in out, canary


# --- 3. uninstall --------------------------------------------------------------------------------


def test_uninstall_asks_with_no_as_default_and_removes_on_yes(tmp_path: Path) -> None:
    fake = installed(tmp_path)

    code, out, prompts = run("uninstall", fake, tmp_path, answers=("y",))

    assert code == 0 and fake.tasks == {}
    assert prompts == ["Remove it? [y/N]: "]
    assert out == (
        "Remove the Task Scheduler task John AI?\n"
        "John AI will no longer start when you sign in. Your data and settings stay.\n"
        "✓ Autostart removed. John AI no longer starts when you sign in.\n"
        "  → john service install turns it on again.\n"
    )
    assert fake.only("/Delete") == [["/Delete", "/TN", "John AI", "/F"]]


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", " ", "yy"])
def test_anything_but_yes_removes_nothing(tmp_path: Path, answer: str) -> None:
    fake = installed(tmp_path)

    code, out, _ = run("uninstall", fake, tmp_path, answers=(answer,))

    assert code == 1 and list(fake.tasks) == ["John AI"] and "Nothing was removed." in out
    assert fake.only("/Delete") == []


def test_yes_skips_only_the_question(tmp_path: Path) -> None:
    fake = installed(tmp_path)

    code, out, prompts = run("uninstall", fake, tmp_path, yes=True)

    assert code == 0 and fake.tasks == {} and prompts == []
    assert "Remove it?" not in out and "✓ Autostart removed." in out


def test_without_a_terminal_and_without_yes_it_exits_1_and_removes_nothing(
    tmp_path: Path,
) -> None:
    fake = installed(tmp_path)

    code, out, prompts = run("uninstall", fake, tmp_path, tty=False)

    assert code == 1 and list(fake.tasks) == ["John AI"] and prompts == []
    assert out == "✗ This needs a yes or no from you.\n  → Run it in a terminal, or add --yes.\n"


def test_without_a_terminal_yes_still_works(tmp_path: Path) -> None:
    fake = installed(tmp_path)

    code, _, _ = run("uninstall", fake, tmp_path, tty=False, yes=True)

    assert code == 0 and fake.tasks == {}


def test_uninstall_when_nothing_is_installed_is_a_calm_no_op(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    code, out, prompts = run("uninstall", fake, tmp_path, tty=False)

    assert code == 0 and prompts == [] and fake.only("/Delete") == []
    assert out == "– Autostart is not installed. Nothing to remove.\n"


def test_uninstall_leaves_every_other_task_alone(tmp_path: Path) -> None:
    fake = installed(tmp_path)
    fake.tasks["John AI Backup"] = "<Task/>"
    fake.tasks["Windows Update"] = "<Task/>"

    run("uninstall", fake, tmp_path, yes=True)

    assert set(fake.tasks) == {"John AI Backup", "Windows Update"}


def test_uninstall_while_john_runs_says_it_keeps_running(tmp_path: Path) -> None:
    _, out, _ = run("uninstall", installed(tmp_path), tmp_path, yes=True, running=True)

    assert "! John AI is running now and keeps running until you stop it or sign out." in out


def test_a_failed_uninstall_is_a_typed_problem(tmp_path: Path) -> None:
    inner = installed(tmp_path)

    class Deny(FakeSchtasks):
        def __call__(self, args: Any) -> service.SchtasksResult:
            if args[0] == "/Delete":
                return service.SchtasksResult(1, "", "ERROR: Access is denied.")
            return inner(args)

    code, out, _ = run("uninstall", Deny(), tmp_path, yes=True)

    assert code == 1 and "✗ Windows refused the request." in out and "John AI" in inner.tasks


# --- the design's properties, for these three screens --------------------------------------


def screens(tmp_path: Path, profile: str, width: int | None) -> dict[str, str]:
    healthy = installed(tmp_path, last_result="0")
    broken = installed(tmp_path, last_result=str(0x80070005))
    broken.tasks["John AI"] = broken.tasks["John AI"].replace(
        "<Enabled>true</Enabled>\n    <Hidden>", "<Enabled>false</Enabled>\n    <Hidden>"
    )
    out = {
        "off": run("status", FakeSchtasks(), tmp_path, profile=profile, width=width)[1],
        "on": run("status", healthy, tmp_path, profile=profile, width=width, running=True)[1],
        "attention": run("status", broken, tmp_path, profile=profile, width=width)[1],
        "install": run("install", FakeSchtasks(), tmp_path, profile=profile, width=width)[1],
        "install_denied": run(
            "install",
            FakeSchtasks(create_result=service.SchtasksResult(1, "", "Access is denied.")),
            tmp_path,
            profile=profile,
            width=width,
        )[1],
        "uninstall": run(
            "uninstall", healthy, tmp_path, profile=profile, width=width, answers=("y",)
        )[1],
        "other_os": run(
            "status", FakeSchtasks(), tmp_path, profile=profile, width=width, platform="linux"
        )[1],
    }
    return out


@pytest.mark.parametrize("width", [80, 60, 40])
def test_no_line_is_wider_than_the_screen_and_none_ends_in_a_space(
    tmp_path: Path, width: int
) -> None:
    for name, text in screens(tmp_path, "plain80", width).items():
        for line in text.splitlines():
            assert len(line) <= width, (name, width, line)
            assert line == line.rstrip() and "\t" not in line, (name, line)


def test_the_ascii_rendering_is_ascii_and_encodes_in_cp1252(tmp_path: Path) -> None:
    for name, text in screens(tmp_path, "ascii80", None).items():
        assert text.isascii(), name
        text.encode("cp1252")


def test_every_problem_row_has_a_fix_and_every_marker_has_text(tmp_path: Path) -> None:
    for name, text in screens(tmp_path, "plain80", None).items():
        lines = text.splitlines()
        for line in lines:
            stripped = line.lstrip()
            if stripped[:1] in {"✓", "✗", "!", "○", "–"}:
                assert re.match(r"^\S \S", stripped), (name, line)
        rows = [
            i
            for i, line in enumerate(lines)
            if line.startswith("  ") and line.lstrip()[:1] in {"✗", "!"}
        ]
        for i in rows:
            assert lines[i + 1].lstrip().startswith("→"), (name, lines[i])


def test_the_words_of_the_glossary_hold(tmp_path: Path) -> None:
    forbidden = ("obligation", "payload", "nonce", "generation", "revision", "quarantine", "lease")
    for name, text in screens(tmp_path, "plain80", None).items():
        for word in forbidden:
            assert word not in text.lower(), (name, word)
        assert "\N{EM DASH}" not in text, name  # the voice has no em dash


# --- fix round ------------------------------------------------------------------------------------


def test_install_asks_with_yes_as_the_default_and_a_no_creates_nothing(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    code, out, prompts = run("install", fake, tmp_path, yes=False, answers=("n",))

    assert code == 1 and fake.calls == [] and prompts == ["Create it? [Y/n]: "]
    assert "Create the Task Scheduler task John AI?" in out and "Nothing was changed." in out
    code, out, _ = run("install", fake, tmp_path, yes=False, answers=("",))  # Enter is a yes
    assert code == 0 and list(fake.tasks) == ["John AI"]


def test_install_without_a_terminal_and_without_yes_exits_1_and_creates_nothing(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()

    code, out, prompts = run("install", fake, tmp_path, yes=False, tty=False)

    assert code == 1 and fake.calls == [] and prompts == [] and fake.tasks == {}
    assert out == "✗ This needs a yes or no from you.\n  → Run it in a terminal, or add --yes.\n"
    code, _, _ = run("install", fake, tmp_path, yes=True, tty=False)  # --yes works anywhere
    assert code == 0 and list(fake.tasks) == ["John AI"]


def test_install_says_when_a_dotenv_in_this_folder_will_not_be_used(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    only_here = {JOHN, DATA, PROJECT + r"\.env"}

    code, out, _ = run("install", fake, tmp_path, host_fields={"have": only_here})

    words = " ".join(out.split())
    assert code == 0
    assert (
        "! The .env in this folder is not used by autostart. Move it to your data folder" in words
    )
    quiet = run("install", FakeSchtasks(), tmp_path)[1]
    assert ".env" not in quiet


def foreign(tmp_path: Path) -> FakeSchtasks:
    fake = installed(tmp_path)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        service.DESCRIPTION, "Nightly backup of my photos"
    )
    fake.calls.clear()
    return fake


def test_a_foreign_task_is_named_and_left_alone_by_install_and_uninstall(tmp_path: Path) -> None:
    for command in ("install", "uninstall"):
        fake = foreign(tmp_path)

        code, out, _ = run(command, fake, tmp_path, yes=True)

        words = " ".join(out.split())
        assert code == 1
        assert "A task named John AI is already in the Windows Task Scheduler" in words
        assert "John AI did not create it" in words and "will not change or remove it" in words
        assert fake.only("/Create") == [] and fake.only("/Delete") == []
        assert "Nightly backup" in fake.tasks["John AI"]


def test_status_of_a_foreign_task_is_a_warning_never_autostart_is_on(tmp_path: Path) -> None:
    fake = foreign(tmp_path)

    code, out, _ = run("status", fake, tmp_path)
    _, document, _ = run("status", fake, tmp_path, as_json=True)

    assert code == 0
    assert_snapshot("service_status_foreign", out)
    assert "Autostart is on" not in out
    parsed = json.loads(document)
    assert parsed["installed"] is True and parsed["recognised"] is False
    assert parsed["next_start"] is None


def test_the_unsafe_launcher_refusal_names_the_fix(tmp_path: Path) -> None:
    odd = r"C:\Tools\john.exe"
    fields = {"argv0": odd, "have": {odd, DATA}}

    code, out, _ = run("install", FakeSchtasks(), tmp_path, host_fields=fields)

    words = " ".join(out.split())
    assert code == 1 and "will not start the john command from where it is" in words
    assert "scripts\\install.ps1" in words


def test_an_account_that_cannot_be_read_is_a_plain_refusal(tmp_path: Path) -> None:
    code, out, _ = run("install", FakeSchtasks(), tmp_path, host_fields={"account": lambda: None})

    assert code == 1 and "could not tell which Windows account this is" in out


def test_a_file_error_during_install_shows_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: Path, *args: Any, **kwargs: Any) -> int:
        raise OSError("C:\\Users\\secret-name\\x")

    monkeypatch.setattr(Path, "write_text", broken)

    code, out, _ = run("install", FakeSchtasks(), tmp_path)

    assert code == 1 and "secret-name" not in out and "Traceback" not in out
    assert "Windows could not complete that." in out
