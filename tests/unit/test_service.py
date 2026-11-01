"""D11.3c: the Windows autostart task, offline, against a fake `schtasks`.

No test here runs the real `schtasks.exe`: a `FakeSchtasks` stands in for it, keeps a task store
keyed by name and records every argument list it is given. The XML it was handed is read back with
a real XML parser, so the assertions are about the task Windows would have been asked to create.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest

from pa.ops import service
from pa.ops.service import (
    LAST_RESULT_NOT_RUN,
    LAST_RESULT_RUNNING,
    RESTART_COUNT,
    TASK_NAME,
    SchtasksResult,
    ServiceError,
    ServiceHost,
    ServiceProblem,
)

# The real wrapper, captured at import: tests/conftest.py replaces `service.run_schtasks` with a
# function that raises, so only a test that names this reference can reach the real code.
REAL_RUN_SCHTASKS = service.run_schtasks

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PROJECT = r"C:\Users\Zoë Müller\Code\John AI"  # a space and non-ASCII letters, on purpose
JOHN = r"C:\Users\Zoë Müller\.local\bin\john.exe"  # the installed command, a space in the path
CHECKOUT_JOHN = PROJECT + r"\.venv\Scripts\john.exe"  # what `uv run john` runs from a clone
DATA = r"C:\Users\Zoë Müller\AppData\Local\personal-assistant-agent"
ACCOUNT = "LAPTOP\\Zoë"
SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
ENV = {
    "USERPROFILE": r"C:\Users\Zoë Müller",
    "LOCALAPPDATA": r"C:\Users\Zoë Müller\AppData\Local",
    "ProgramFiles": r"C:\Program Files",
}


@dataclass
class FakeSchtasks:
    """Just enough of `schtasks.exe` to hold a task store. Answers in the shapes Windows uses."""

    tasks: dict[str, str] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)
    xml_files: list[Path] = field(default_factory=list)
    last_result: str = "267011"
    create_result: SchtasksResult | None = None  # a canned failure for /Create
    other: SchtasksResult | None = None  # a canned answer for everything else
    list_result: SchtasksResult | None = None  # a canned answer for the task listing
    foreign_names: tuple[str, ...] = (
        r"\Microsoft\Windows\Defrag\ScheduledDefrag",
        r"\Vendor\John AI",  # the same name in another folder: not ours
        r"\John AI Backup",
    )

    def __call__(self, args: Any) -> SchtasksResult:
        argv = list(args)
        self.calls.append(argv)
        if self.other is not None:
            return self.other
        if argv[0] == "/Query" and "/TN" not in argv:  # the listing, as CSV without a header
            if self.list_result is not None:
                return self.list_result
            names = [*self.foreign_names, *(f"\\{task}" for task in self.tasks)]
            body = "".join(f'"{n}","N/A","Ready"\r\n' for n in names)
            return SchtasksResult(0, body)
        verb, name = argv[0], argv[argv.index("/TN") + 1]
        if verb == "/Create":
            if self.create_result is not None:
                return self.create_result
            path = Path(argv[argv.index("/XML") + 1])
            self.xml_files.append(path)
            self.tasks[name] = path.read_text(encoding="utf-16")  # as schtasks would read it
            return SchtasksResult(0, "SUCCESS: The scheduled task was created.")
        if name not in self.tasks:
            return SchtasksResult(1, "", "ERROR: The system cannot find the file specified.")
        if verb == "/Delete":
            del self.tasks[name]
            return SchtasksResult(0, "SUCCESS: The scheduled task was deleted.")
        if "/XML" in argv:
            return SchtasksResult(0, self.tasks[name])
        if "/V" in argv:
            row = [
                "LAPTOP",
                name,
                "N/A",
                "Ready",
                "Interactive only",
                "28/10/2026 09:15:03",
                self.last_result,
            ]
            return SchtasksResult(0, ",".join(f'"{cell}"' for cell in row) + "\r\n")
        return SchtasksResult(0, "ok")

    def only(self, verb: str) -> list[list[str]]:
        return [c for c in self.calls if c[0] == verb]


def host(
    fake: FakeSchtasks,
    tmp_path: Path,
    *,
    have: set[str] | None = None,
    platform: str = "win32",
    **fields: Any,
) -> ServiceHost:
    existing = {JOHN, CHECKOUT_JOHN, DATA, DATA} if have is None else have
    settings: dict[str, Any] = {
        "platform": platform,
        "runner": fake,
        "argv0": JOHN,
        "which": lambda _name: None,
        "cwd": PROJECT,
        "environ": ENV,
        "account": lambda: ACCOUNT,
        "sid": lambda: SID,
        "exists": existing.__contains__,
        "temp_dir": tmp_path,
    }
    settings.update(fields)
    return ServiceHost(**settings)


def parse(xml: str) -> ET.Element:
    return ET.fromstring(xml.replace('encoding="UTF-16"', ""))  # noqa: S314 - XML this test rendered


def text(root: ET.Element, path: str) -> str:
    node = root.find(path, NS)
    assert node is not None and node.text is not None, path
    return node.text


# --- 1. install: the exact, code-owned invocation ------------------------------------------------


def test_install_creates_the_per_user_logon_task_with_restart_settings(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    result = service.install(host(fake, tmp_path), DATA)

    (create,) = fake.only("/Create")
    # A list of separate arguments; the only variable part is the throw-away XML path.
    assert create[:-1] == ["/Create", "/F", "/TN", "John AI", "/XML"]
    assert create == service.create_argv(create[-1]) and TASK_NAME == "John AI"
    root = parse(fake.tasks["John AI"])
    assert text(root, "t:Triggers/t:LogonTrigger/t:UserId") == "LAPTOP\\Zoë"  # only this user
    assert text(root, "t:Triggers/t:LogonTrigger/t:Delay") == "PT30S"
    assert text(root, "t:Principals/t:Principal/t:LogonType") == "InteractiveToken"
    assert text(root, "t:Principals/t:Principal/t:RunLevel") == "LeastPrivilege"
    assert text(root, "t:Settings/t:RestartOnFailure/t:Count") == str(RESTART_COUNT) == "5"
    assert text(root, "t:Settings/t:RestartOnFailure/t:Interval") == "PT2M"
    assert text(root, "t:Settings/t:MultipleInstancesPolicy") == "IgnoreNew"
    assert text(root, "t:Settings/t:ExecutionTimeLimit") == "PT0S"  # a long-running process
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'  # quoted: it holds a space
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "run"
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == DATA  # always the data folder
    assert result.updated is False


def test_install_asks_for_no_password_no_elevation_and_no_system_account(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)

    flat = [argument for call in fake.calls for argument in call]
    for forbidden in ("/RU", "/RP", "/NP", "/RL", "HIGHEST", "/SC", "SYSTEM", "/S", "/U", "/P"):
        assert forbidden not in flat
    assert all(
        isinstance(call, list) and all(isinstance(a, str) for a in call) for call in fake.calls
    )
    xml = fake.tasks["John AI"]
    for forbidden in ("SYSTEM", "HighestAvailable", "<Password", "S4U", "ServiceAccount"):
        assert forbidden not in xml


def test_install_twice_updates_the_one_task_instead_of_adding_another(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)

    first = service.install(where, DATA)
    second = service.install(where, DATA)

    assert (first.updated, second.updated) == (False, True)
    assert list(fake.tasks) == ["John AI"]
    # `/F` is what makes the second call a replacement rather than a refusal.
    assert all("/F" in call for call in fake.only("/Create"))


def test_a_changed_program_is_what_the_second_install_writes(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)
    moved = ENV["LOCALAPPDATA"] + r"\Programs\John\john.exe"
    have = {moved, DATA}
    service.install(host(fake, tmp_path, have=have, argv0=moved), DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{moved}"'


def test_the_task_starts_the_installed_john_command_and_nothing_else(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)

    root = parse(fake.tasks["John AI"])
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "run"
    xml = fake.tasks["John AI"].lower()
    for forbidden in ("python", "-m pa", "uv ", "uv.exe", "pa.exe", "pythonw"):
        assert forbidden not in xml


def test_when_this_process_was_not_started_as_an_absolute_path_the_one_on_path_is_used(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path, argv0="john", which=lambda name: JOHN if name == "john" else None)

    service.install(where, DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'


def test_a_john_run_from_a_checkout_is_not_the_installed_command(tmp_path: Path) -> None:
    """`uv run john` from a clone runs the copy in the clone's `.venv`: refused, with nothing
    created, unless a real install is found on PATH, which then wins."""
    fake = FakeSchtasks()
    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path, argv0=CHECKOUT_JOHN), DATA)
    assert caught.value.problem is ServiceProblem.NOT_INSTALLED and fake.calls == []

    both = host(fake, tmp_path, argv0=CHECKOUT_JOHN, which=lambda _name: JOHN)
    service.install(both, DATA)
    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'


def test_the_install_hint_is_one_constant() -> None:
    assert service.JOHN_INSTALL_HINT == r"scripts\install.ps1"
    source = Path(service.__file__).read_text(encoding="utf-8")
    assert source.count("install.ps1") == 1  # defined once, read by the refusal screen


INSTALLED = r"C:\Users\Zoë Müller\AppData\Local\JohnAI"


def test_the_installer_record_names_the_venv_script_before_the_shim(tmp_path: Path) -> None:
    """Started some other way, but the installer ran: its recorded launcher is the one used."""
    fake = FakeSchtasks()
    venv = INSTALLED + r"\venv\Scripts\john.exe"
    shim = INSTALLED + r"\bin\john.cmd"
    environ = ENV
    have = {INSTALLED + r"\install.json", venv, shim, DATA}

    service.install(host(fake, tmp_path, have=have, argv0="john", environ=environ), DATA)
    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{venv}"'

    only_shim = have - {venv}
    service.install(host(fake, tmp_path, have=only_shim, argv0="john", environ=environ), DATA)
    root = parse(fake.tasks["John AI"])
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{shim}"'
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "run"


def test_the_shim_on_path_is_accepted_when_that_is_what_resolves(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    shim = INSTALLED + r"\bin\john.cmd"
    where = host(fake, tmp_path, have={shim, DATA}, argv0="john", which=lambda _name: shim)

    service.install(where, DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{shim}"'


def test_without_an_install_record_or_a_john_on_path_it_is_not_installed(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    environ = ENV
    # The launcher files exist but no `install.json` says an installer put them there.
    have = {INSTALLED + r"\venv\Scripts\john.exe", DATA}

    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path, have=have, argv0="john", environ=environ), DATA)

    assert caught.value.problem is ServiceProblem.NOT_INSTALLED and fake.calls == []


def test_the_command_is_always_quoted_even_without_a_space(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    short = r"C:\Users\zoe\bin\john.exe"
    where = host(
        fake,
        tmp_path,
        have={short, DATA},
        argv0=short,
        environ={**ENV, "USERPROFILE": r"C:\Users\zoe"},
    )

    service.install(where, DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{short}"'


def test_the_working_directory_is_always_the_data_folder_whatever_the_install_cwd(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()
    for cwd in (PROJECT, r"C:\Temp", DATA, r"\\fileserver\share\work"):
        have = {JOHN, DATA, cwd + r"\.env"}
        service.install(host(fake, tmp_path, have=have, cwd=cwd), DATA)
        folder = text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:WorkingDirectory")
        assert folder == DATA, cwd


def test_settings_read_the_dotenv_from_the_working_directory_the_task_gets(
    tmp_path: Path,
) -> None:
    """Checked against the code that decides, not assumed: `env_search_paths` reads the data
    directory's `.env` and then the current folder's, the later one winning, so a task whose
    working directory is the data directory reads exactly one `.env`, and an install-time
    folder would have added a second source (a hostile one, if it were a shared folder)."""
    from pa.ops.paths import env_search_paths

    data = tmp_path / "data"
    environ = {"PA_DATA_DIR": str(data)}
    assert env_search_paths(environ, cwd=data) == (data / ".env", data / ".env")
    other = tmp_path / "project"
    assert env_search_paths(environ, cwd=other) == (data / ".env", other / ".env")


def test_a_dotenv_only_in_the_install_folder_is_not_used_and_the_result_says_so(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()
    only_here = {JOHN, DATA, PROJECT + r"\.env"}
    result = service.install(host(fake, tmp_path, have=only_here), DATA)
    assert result.env_left_behind is True
    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:WorkingDirectory") == DATA

    clean = service.install(host(fake, tmp_path, have={JOHN, DATA}), DATA)
    assert clean.env_left_behind is False
    own = {JOHN, DATA, DATA + r"\.env"}
    assert service.install(host(fake, tmp_path, have=own, cwd=DATA), DATA).env_left_behind is False


@pytest.mark.parametrize(
    ("fields", "have", "problem"),
    [
        ({"argv0": "john"}, None, ServiceProblem.NOT_INSTALLED),  # relative, nothing on PATH
        ({"argv0": ""}, None, ServiceProblem.NOT_INSTALLED),
        ({}, {DATA}, ServiceProblem.NOT_INSTALLED),  # the command is not there
        ({"argv0": CHECKOUT_JOHN}, None, ServiceProblem.NOT_INSTALLED),  # a clone's own copy
        (
            {"argv0": r"C:\Python312\python.exe"},
            {r"C:\Python312\python.exe"},
            ServiceProblem.NOT_INSTALLED,
        ),
        ({}, None, ServiceProblem.NO_FOLDER),  # the data folder is not an absolute local path
        ({"account": lambda: None}, None, ServiceProblem.NO_USER),
        ({"account": lambda: "  "}, None, ServiceProblem.NO_USER),
        ({"account": lambda: "a\nb"}, None, ServiceProblem.NO_USER),
    ],
)
def test_nothing_is_created_when_a_value_cannot_be_trusted(
    tmp_path: Path, fields: dict[str, Any], have: set[str] | None, problem: ServiceProblem
) -> None:
    fake = FakeSchtasks()

    with pytest.raises(ServiceError) as caught:
        # A data folder that is not absolute either, so the NO_FOLDER case has nowhere to fall back.
        service.install(host(fake, tmp_path, have=have, **fields), r"relative\data")

    assert caught.value.problem is problem
    assert fake.calls == []  # not even a query reached Windows


def test_a_quote_in_a_path_is_refused_rather_than_escaped(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    odd = ENV["USERPROFILE"] + '"x'
    where = host(fake, tmp_path, have={odd + r"\john.exe", DATA}, argv0=odd + r"\john.exe")

    with pytest.raises(ServiceError) as caught:
        service.install(where, DATA)

    assert caught.value.problem is ServiceProblem.UNSAFE_LAUNCHER and fake.calls == []


def test_a_value_is_escaped_so_it_cannot_add_structure_to_the_task(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    hostile = "D\\x</UserId><Exec><Command>calc</Command></Exec>&"
    service.install(host(fake, tmp_path, account=lambda: hostile), DATA)

    root = parse(fake.tasks["John AI"])
    assert len(root.findall("t:Actions/t:Exec", NS)) == 1  # still the one action
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'
    assert text(root, "t:Principals/t:Principal/t:UserId") == hostile


def test_the_throw_away_xml_is_removed_after_success_and_after_failure(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)
    failing = FakeSchtasks(create_result=SchtasksResult(1, "", "ERROR: anything"))
    with pytest.raises(ServiceError):
        service.install(host(failing, tmp_path), DATA)

    assert fake.calls and not list(tmp_path.iterdir())  # no john-ai-* folder left behind


def test_the_xml_is_read_back_as_utf16_with_the_account_name_intact(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)
    assert fake.xml_files and "Zoë" in fake.tasks["John AI"] and "Müller" in fake.tasks["John AI"]


# --- platform and failures -----------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["linux", "darwin", "cygwin"])
def test_every_call_refuses_off_windows_without_touching_schtasks(
    tmp_path: Path, platform: str
) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path, platform=platform)

    for call in (
        lambda: service.install(where, DATA),
        lambda: service.read_status(where),
        lambda: service.uninstall(where),
        lambda: service.is_installed(where),
    ):
        with pytest.raises(ServiceError) as caught:
            call()
        assert caught.value.problem is ServiceProblem.NOT_WINDOWS
    assert fake.calls == []


def test_the_default_host_is_not_windows_under_test() -> None:
    """The conftest guard: an unseamed call can never reach the real Task Scheduler."""
    assert ServiceHost().supported is False


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (SchtasksResult(1, "", "ERROR: Access is denied."), ServiceProblem.ACCESS_DENIED),
        (SchtasksResult(1, "", "FEHLER: Acceso denegado."), ServiceProblem.ACCESS_DENIED),
        (SchtasksResult(1, "", "FOUT: Toegang geweigerd."), ServiceProblem.ACCESS_DENIED),
        (SchtasksResult(124), ServiceProblem.TIMED_OUT),
        (SchtasksResult(125), ServiceProblem.UNAVAILABLE),
        (SchtasksResult(1, "", "ERROR: something else"), ServiceProblem.FAILED),
    ],
)
def test_a_failed_create_is_a_typed_problem_never_windows_own_words(
    tmp_path: Path, answer: SchtasksResult, problem: ServiceProblem
) -> None:
    fake = FakeSchtasks(create_result=answer)

    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path), DATA)

    assert caught.value.problem is problem and caught.value.code == answer.code
    assert str(caught.value) == problem.value  # the message is ours, not schtasks' text


def test_a_query_that_could_not_run_is_an_error_not_a_missing_task(tmp_path: Path) -> None:
    for answer, problem in (
        (SchtasksResult(124), ServiceProblem.TIMED_OUT),
        (SchtasksResult(125), ServiceProblem.UNAVAILABLE),
        (SchtasksResult(1, "", "Access is denied."), ServiceProblem.ACCESS_DENIED),
    ):
        with pytest.raises(ServiceError) as caught:
            service.is_installed(host(FakeSchtasks(other=answer), tmp_path))
        assert caught.value.problem is problem


# --- 2. status -----------------------------------------------------------------------------------


def test_status_of_a_missing_task_is_not_installed(tmp_path: Path) -> None:
    status = service.read_status(host(FakeSchtasks(), tmp_path))

    assert status.installed is False and status.enabled is None and not status.running


def test_status_reads_enabled_last_result_and_whether_the_program_is_still_there(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)

    fresh = service.read_status(where)
    assert fresh.installed and fresh.enabled is True and fresh.target_exists is True
    assert fresh.last_result == LAST_RESULT_NOT_RUN and not fresh.running

    fake.last_result = str(LAST_RESULT_RUNNING)
    assert service.read_status(where).running is True
    fake.last_result = "0"
    assert service.read_status(where).last_result == 0
    fake.last_result = "garbage"
    assert service.read_status(where).last_result is None  # unreadable is "not known"


def test_a_disabled_task_and_a_moved_program_are_seen(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        "<Enabled>true</Enabled>\n    <Hidden>", "<Enabled>false</Enabled>\n    <Hidden>"
    )
    assert service.read_status(where).enabled is False
    gone = host(fake, tmp_path, have={DATA, DATA})  # john.exe no longer exists
    assert service.read_status(gone).target_exists is False


def test_a_trigger_turned_off_in_task_scheduler_counts_as_disabled(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        "<LogonTrigger>\n      <Enabled>true", "<LogonTrigger>\n      <Enabled>false"
    )

    assert service.read_status(where).enabled is False


def test_status_is_read_only(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.calls.clear()

    service.read_status(where)

    assert {call[0] for call in fake.calls} == {"/Query"}


# --- 3. uninstall --------------------------------------------------------------------------------


def test_uninstall_removes_only_the_john_ai_task(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.tasks["Other Task"] = "<Task/>"
    fake.tasks["John AI Backup"] = "<Task/>"  # a name that merely starts the same way

    assert service.uninstall(where) is True

    assert fake.only("/Delete") == [["/Delete", "/TN", "John AI", "/F"]]
    assert service.delete_argv() == ["/Delete", "/TN", "John AI", "/F"]
    assert set(fake.tasks) == {"Other Task", "John AI Backup"}


def test_uninstall_twice_is_a_no_op_the_second_time(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)

    assert (service.uninstall(where), service.uninstall(where)) == (True, False)
    assert len(fake.only("/Delete")) == 1  # nothing was deleted the second time


def test_a_failed_delete_is_a_typed_problem(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.other = None

    class Deny(FakeSchtasks):
        def __call__(self, args: Any) -> SchtasksResult:
            if args[0] == "/Delete":
                return SchtasksResult(1, "", "ERROR: Access is denied.")
            return fake(args)

    with pytest.raises(ServiceError) as caught:
        service.uninstall(host(Deny(), tmp_path))
    assert caught.value.problem is ServiceProblem.ACCESS_DENIED


# --- the real wrapper, with subprocess replaced --------------------------------------------------


def test_the_real_runner_uses_the_system_binary_a_list_a_timeout_and_no_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: Any, **kwargs: Any) -> Any:
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Elsewhere")  # a variable any parent could set: ignored

    result = REAL_RUN_SCHTASKS(["/Query", "/TN", "John AI"], system_dir=r"C:\Windows\System32")

    assert result == SchtasksResult(0, "ok", "")
    assert seen["argv"] == [r"C:\Windows\System32\schtasks.exe", "/Query", "/TN", "John AI"]
    assert isinstance(seen["argv"], list)
    assert seen["kwargs"].get("shell", False) is False
    assert seen["kwargs"]["timeout"] == service.SCHTASKS_TIMEOUT_S
    assert seen["kwargs"]["stdin"] is subprocess.DEVNULL


def test_the_real_runner_turns_a_hang_and_a_missing_binary_into_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def hang(argv: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(argv, 15)

    def missing(argv: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(service.subprocess, "run", hang)
    system = r"C:\Windows\System32"
    assert REAL_RUN_SCHTASKS(["/Query"], system_dir=system).code == service.CODE_TIMED_OUT
    monkeypatch.setattr(service.subprocess, "run", missing)
    assert REAL_RUN_SCHTASKS(["/Query"], system_dir=system).code == service.CODE_NOT_RUN


def test_output_in_the_console_code_page_is_decoded_not_mangled() -> None:
    word = "Tâche planifiée"
    assert service.decode_output(word.encode("cp850"), ["cp850"]) == word
    assert service.decode_output(word.encode("utf-8"), ["cp850"]) == word  # UTF-8 still first
    assert service.decode_output("é".encode("utf-16"), ["cp850"]) == "é"  # byte-order mark
    assert service.decode_output(b"\xff\xfe\xfa", ["utf-8"]) != ""  # a lossy decode, no raise


# --- fix round: items 1 to 11 ---------------------------------------------------------------------


def stored(fake: FakeSchtasks, **changes: str) -> None:
    """Replace text in the stored definition, as another tool (or a person) editing the task."""
    xml = fake.tasks["John AI"]
    for old, new in changes.items():
        assert old in xml, old
        xml = xml.replace(old, new)
    fake.tasks["John AI"] = xml


def foreign_task(fake: FakeSchtasks, how: str) -> None:
    """Make the stored `John AI` task someone else's in one of the three ways."""
    if how == "description":
        stored(fake, **{service.DESCRIPTION: "Nightly backup of my photos"})
    elif how == "program":
        stored(fake, **{f'"{JOHN}"': r'"C:\Tools\backup.exe"'})
    else:  # another user's task
        xml = fake.tasks["John AI"].replace(ACCOUNT, r"LAPTOP\Someone Else")
        fake.tasks["John AI"] = xml


@pytest.mark.parametrize("how", ["description", "program", "user"])
def test_a_foreign_task_named_john_ai_is_never_replaced_or_deleted(
    tmp_path: Path, how: str
) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    foreign_task(fake, how)
    before = fake.tasks["John AI"]
    fake.calls.clear()

    for call in (lambda: service.install(where, DATA), lambda: service.uninstall(where)):
        with pytest.raises(ServiceError) as caught:
            call()
        assert caught.value.problem is ServiceProblem.NOT_OURS

    assert fake.only("/Create") == [] and fake.only("/Delete") == []  # never even tried
    assert fake.tasks["John AI"] == before


def test_status_and_doctor_never_call_a_foreign_task_a_working_autostart(
    tmp_path: Path,
) -> None:
    from pa.ops.doctor import Status as CheckStatus
    from pa.ops.doctor import check_autostart

    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    assert service.read_status(where).ours is True
    foreign_task(fake, "description")

    status = service.read_status(where)
    check = check_autostart(where)

    assert status.installed is True and status.ours is False
    assert check is not None and check.status is CheckStatus.WARN
    assert "did not create it" in check.detail and "will not touch it" in (check.fix or "")


def test_the_task_is_recognised_by_its_sid_as_well_as_its_name(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        f"<UserId>{ACCOUNT}</UserId>", f"<UserId>{SID}</UserId>"
    )
    assert service.read_status(where).ours is True
    other = host(fake, tmp_path, sid=lambda: "S-1-5-21-9-9-9-1002")
    assert service.read_status(other).ours is False


def test_an_enumerated_name_in_another_folder_or_with_a_suffix_is_not_the_task(
    tmp_path: Path,
) -> None:
    where = host(FakeSchtasks(), tmp_path)  # the listing holds \Vendor\John AI and \John AI Backup

    assert service.is_installed(where) is False


def test_installed_is_decided_by_the_listing_not_by_a_message(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    service.install(host(fake, tmp_path), DATA)
    fake.calls.clear()

    assert service.is_installed(host(fake, tmp_path)) is True
    assert fake.calls == [["/Query", "/FO", "CSV", "/NH"]]
    assert service.list_argv() == ["/Query", "/FO", "CSV", "/NH"]


@pytest.mark.parametrize(
    "words",
    [
        "ERRO: Acesso negado.",
        "FEHLER: Zugriff verweigert.",
        "FOUT: Toegang geweigerd.",
        "ERREUR : Accès refusé.",
    ],
)
def test_a_localized_denial_is_an_error_never_nothing_to_remove(tmp_path: Path, words: str) -> None:
    where = host(FakeSchtasks(list_result=SchtasksResult(1, "", words)), tmp_path)

    for call in (
        lambda: service.uninstall(where),
        lambda: service.is_installed(where),
        lambda: service.read_status(where),
    ):
        with pytest.raises(ServiceError) as caught:
            call()
        assert caught.value.problem is ServiceProblem.ACCESS_DENIED


def test_an_unknown_non_zero_exit_is_a_failure_never_not_installed(tmp_path: Path) -> None:
    where = host(
        FakeSchtasks(list_result=SchtasksResult(7, "", "eine unbekannte Meldung")), tmp_path
    )

    with pytest.raises(ServiceError) as caught:
        service.uninstall(where)

    assert caught.value.problem is ServiceProblem.FAILED and caught.value.code == 7


def test_the_account_comes_from_the_token_not_from_the_environment(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    hostile_env = {**ENV, "USERNAME": "mallory", "USERDOMAIN": "EVIL"}

    service.install(host(fake, tmp_path, environ=hostile_env), DATA)

    xml = fake.tasks["John AI"]
    assert ACCOUNT in xml and "mallory" not in xml and "EVIL" not in xml


def test_the_system_folder_comes_from_windows_not_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def spy(args: Any, *, system_dir: str | None = None) -> SchtasksResult:
        seen.append(system_dir)
        return SchtasksResult(0)

    monkeypatch.setattr(service, "run_schtasks", spy)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Planted")
    where = ServiceHost(platform="win32", system_dir=lambda: r"C:\Windows\System32")

    where.run(["/Query"])

    assert seen == [r"C:\Windows\System32"]


def test_without_a_system_folder_the_wrapper_never_starts_anything() -> None:
    assert REAL_RUN_SCHTASKS(["/Query"], system_dir=None).code == service.CODE_NOT_RUN
    assert REAL_RUN_SCHTASKS(["/Query"], system_dir=r"\\evil\share").code == service.CODE_NOT_RUN


def test_the_token_lookups_read_windows_itself_and_return_nothing_elsewhere() -> None:
    # On a Windows runner this runs the real ctypes calls, so CI checks them against Windows.
    if sys.platform == "win32":
        account, sid, folder = (
            service.current_account(),
            service.current_sid(),
            service.system_directory(),
        )
        assert account is not None and "\\" in account
        assert sid is not None and sid.startswith("S-1-")
        assert folder is not None and folder.lower().endswith("system32")
    else:
        assert service.current_account() is None
        assert service.current_sid() is None
        assert service.system_directory() is None


@pytest.mark.parametrize(
    "failure",
    [OSError("disk full: C:\\Users\\secret"), UnicodeError("surrogates not allowed")],
)
def test_a_file_error_is_a_plain_failure_with_no_path_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    fake = FakeSchtasks()

    def broken(self: Path, *args: Any, **kwargs: Any) -> int:
        raise failure

    monkeypatch.setattr(Path, "write_text", broken)

    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path), DATA)

    assert caught.value.problem is ServiceProblem.FAILED
    assert "secret" not in str(caught.value) and caught.value.__cause__ is None
    assert fake.only("/Create") == []


def test_a_cleanup_error_is_a_plain_failure_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Stuck:
        def __init__(self, *args: Any, **kwargs: Any) -> None: ...

        def __enter__(self) -> str:
            return str(tmp_path)

        def __exit__(self, *exc: Any) -> None:
            raise PermissionError("locked: C:\\Users\\secret")

    monkeypatch.setattr(service.tempfile, "TemporaryDirectory", Stuck)

    with pytest.raises(ServiceError) as caught:
        service.install(host(FakeSchtasks(), tmp_path), DATA)

    assert caught.value.problem is ServiceProblem.FAILED and "secret" not in str(caught.value)


def test_the_xml_folder_is_under_the_users_johnai_folder_and_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert service.work_root(ENV) == r"C:\Users\Zoë Müller\AppData\Local\JohnAI"
    with pytest.raises(ServiceError) as caught:
        service.work_root({"LOCALAPPDATA": r"\\server\share"})  # a network folder is no home for it
    assert caught.value.problem is ServiceProblem.NO_FOLDER
    monkeypatch.setattr(
        service.tempfile, "gettempdir", lambda: pytest.fail("the system temp folder was used")
    )
    root = tmp_path / "JohnAI"  # not there yet
    fake = FakeSchtasks()

    service.install(host(fake, tmp_path, temp_dir=root), DATA)

    assert root.is_dir() and fake.xml_files and fake.xml_files[0].is_relative_to(root)
    assert not list(root.iterdir())  # and nothing is left in it


@pytest.mark.parametrize(
    "path",
    [
        r"\\fileserver\share\john.exe",
        r"\\?\C:\Users\Zoë Müller\.local\bin\john.exe",
        r"\\.\C:\Users\Zoë Müller\.local\bin\john.exe",
    ],
)
def test_a_network_or_device_path_is_refused_and_never_probed(tmp_path: Path, path: str) -> None:
    fake = FakeSchtasks()
    probed: list[str] = []

    def exists(candidate: str) -> bool:
        probed.append(candidate)
        return candidate in {DATA, path}

    where = host(fake, tmp_path, argv0=path, exists=exists)

    with pytest.raises(ServiceError) as caught:
        service.install(where, DATA)

    assert caught.value.problem is ServiceProblem.UNSAFE_LAUNCHER and fake.calls == []
    assert path not in probed


@pytest.mark.parametrize("name", ["a&b", "a^b", "50%", "a!b", "a(b", "a)b", "a|b", "a<b", "a>b"])
def test_a_cmd_shim_with_shell_characters_in_its_path_is_refused(tmp_path: Path, name: str) -> None:
    shim = ENV["LOCALAPPDATA"] + "\\" + name + r"\john.cmd"
    where = host(FakeSchtasks(), tmp_path, argv0=shim, have={shim, DATA})

    with pytest.raises(ServiceError) as caught:
        service.install(where, DATA)

    assert caught.value.problem is ServiceProblem.UNSAFE_LAUNCHER


def test_the_same_characters_are_fine_in_an_exe_path(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    exe = ENV["LOCALAPPDATA"] + r"\Tools (x86)\john.exe"

    service.install(host(fake, tmp_path, argv0=exe, have={exe, DATA}), DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{exe}"'


def test_the_exe_beside_a_shim_is_preferred_to_the_shim(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    shim = ENV["LOCALAPPDATA"] + r"\bin\john.cmd"
    exe = ENV["LOCALAPPDATA"] + r"\bin\john.exe"
    where = host(fake, tmp_path, argv0="john", which=lambda _n: shim, have={shim, exe, DATA})

    service.install(where, DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{exe}"'


@pytest.mark.parametrize(
    "folder",
    [r"C:\Tools", "C:", r"C:\Users\Public", r"C:\Windows\Temp", r"D:\Shared"],
)
def test_a_launcher_in_a_folder_other_accounts_may_write_to_is_refused(
    tmp_path: Path, folder: str
) -> None:
    path = folder + r"\john.exe"
    fake = FakeSchtasks()

    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path, argv0=path, have={path, DATA}), DATA)

    assert caught.value.problem is ServiceProblem.UNSAFE_LAUNCHER and fake.calls == []


@pytest.mark.parametrize(
    "folder",
    [
        r"C:\Users\Zoë Müller\bin",
        r"C:\Users\Zoë Müller\AppData\Local\JohnAI\venv\Scripts",
        r"C:\Program Files\John AI",
    ],
)
def test_a_launcher_under_the_profile_or_program_files_is_accepted(
    tmp_path: Path, folder: str
) -> None:
    path = folder + r"\john.exe"
    fake = FakeSchtasks()

    service.install(host(fake, tmp_path, argv0=path, have={path, DATA}), DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{path}"'


def test_status_never_probes_a_network_path(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    stored(fake, **{f'"{JOHN}"': r'"\\fileserver\share\john.exe"'})
    probed: list[str] = []

    def exists(candidate: str) -> bool:
        probed.append(candidate)
        return True

    status = service.read_status(host(fake, tmp_path, exists=exists))

    assert status.target_exists is False
    assert not [p for p in probed if p.startswith("\\\\")]


def test_a_windows_host_without_a_fake_runner_cannot_reach_the_real_wrapper() -> None:
    """The conftest guard: leaving the runner out of a pretend-Windows host fails loudly."""
    with pytest.raises(AssertionError, match="real schtasks wrapper"):
        ServiceHost(platform="win32", system_dir=lambda: r"C:\Windows\System32").run(["/Query"])
