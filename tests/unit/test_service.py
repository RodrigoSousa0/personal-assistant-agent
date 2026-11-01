"""D11.3c: the Windows autostart task, offline, against a fake `schtasks`.

No test here runs the real `schtasks.exe`: a `FakeSchtasks` stands in for it, keeps a task store
keyed by name and records every argument list it is given. The XML it was handed is read back with
a real XML parser, so the assertions are about the task Windows would have been asked to create.
"""

from __future__ import annotations

import subprocess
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

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PROJECT = r"C:\Users\Zoë Müller\Code\John AI"  # a space and non-ASCII letters, on purpose
JOHN = r"C:\Users\Zoë Müller\.local\bin\john.exe"  # the installed command, a space in the path
CHECKOUT_JOHN = PROJECT + r"\.venv\Scripts\john.exe"  # what `uv run john` runs from a clone
DATA = r"C:\Users\Zoë Müller\AppData\Local\personal-assistant-agent"
USER = {"USERNAME": "Zoë", "USERDOMAIN": "LAPTOP"}


@dataclass
class FakeSchtasks:
    """Just enough of `schtasks.exe` to hold a task store. Answers in the shapes Windows uses."""

    tasks: dict[str, str] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)
    xml_files: list[Path] = field(default_factory=list)
    last_result: str = "267011"
    create_result: SchtasksResult | None = None  # a canned failure for /Create
    other: SchtasksResult | None = None  # a canned answer for everything else

    def __call__(self, args: Any) -> SchtasksResult:
        argv = list(args)
        self.calls.append(argv)
        if self.other is not None:
            return self.other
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
    existing = {JOHN, CHECKOUT_JOHN, PROJECT + r"\.env", DATA} if have is None else have
    settings: dict[str, Any] = {
        "platform": platform,
        "runner": fake,
        "argv0": JOHN,
        "which": lambda _name: None,
        "cwd": PROJECT,
        "environ": USER,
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
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == PROJECT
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
    moved = r"D:\Tools\bin\john.exe"
    have = {moved, PROJECT + r"\.env"}
    service.install(host(fake, tmp_path, have=have, argv0=moved), DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == moved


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
    environ = {**USER, "LOCALAPPDATA": r"C:\Users\Zoë Müller\AppData\Local"}
    have = {INSTALLED + r"\install.json", venv, shim, PROJECT + r"\.env"}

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
    where = host(
        fake, tmp_path, have={shim, PROJECT + r"\.env"}, argv0="john", which=lambda _name: shim
    )

    service.install(where, DATA)

    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:Command") == f'"{shim}"'


def test_without_an_install_record_or_a_john_on_path_it_is_not_installed(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    environ = {**USER, "LOCALAPPDATA": r"C:\Users\Zoë Müller\AppData\Local"}
    # The launcher files exist but no `install.json` says an installer put them there.
    have = {INSTALLED + r"\venv\Scripts\john.exe", PROJECT + r"\.env"}

    with pytest.raises(ServiceError) as caught:
        service.install(host(fake, tmp_path, have=have, argv0="john", environ=environ), DATA)

    assert caught.value.problem is ServiceProblem.NOT_INSTALLED and fake.calls == []


def test_a_path_without_spaces_is_not_quoted(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    short = r"C:\tools"
    where = host(
        fake,
        tmp_path,
        have={short + r"\john.exe", r"C:\john\.env"},
        argv0=short + r"\john.exe",
        cwd=r"C:\john",
    )
    service.install(where, DATA)

    root = parse(fake.tasks["John AI"])
    assert text(root, "t:Actions/t:Exec/t:Command") == short + r"\john.exe"


def test_the_task_starts_in_the_folder_with_the_dotenv_else_in_the_data_folder(
    tmp_path: Path,
) -> None:
    fake = FakeSchtasks()
    # No `.env` in the folder the command ran in: the data folder is where `john run` reads one.
    no_env = {JOHN, DATA}
    service.install(host(fake, tmp_path, have=no_env), DATA)
    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:WorkingDirectory") == DATA
    # With a `.env` there, that folder wins, exactly as it does for a `john run` typed there.
    service.install(host(fake, tmp_path), DATA)
    assert text(parse(fake.tasks["John AI"]), "t:Actions/t:Exec/t:WorkingDirectory") == PROJECT


@pytest.mark.parametrize(
    ("fields", "have", "problem"),
    [
        ({"argv0": "john"}, None, ServiceProblem.NOT_INSTALLED),  # relative, nothing on PATH
        ({"argv0": ""}, None, ServiceProblem.NOT_INSTALLED),
        ({}, {PROJECT + r"\.env"}, ServiceProblem.NOT_INSTALLED),  # the command is not there
        ({"argv0": CHECKOUT_JOHN}, None, ServiceProblem.NOT_INSTALLED),  # a clone's own copy
        (
            {"argv0": r"C:\Python312\python.exe"},
            {r"C:\Python312\python.exe"},
            ServiceProblem.NOT_INSTALLED,
        ),
        ({"cwd": "relative"}, {JOHN}, ServiceProblem.NO_FOLDER),  # nowhere to start in
        ({"environ": {}}, None, ServiceProblem.NO_USER),
        ({"environ": {"USERNAME": "  "}}, None, ServiceProblem.NO_USER),
        ({"environ": {"USERNAME": "a\nb"}}, None, ServiceProblem.NO_USER),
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
    odd = PROJECT + '"x'
    where = host(
        fake, tmp_path, have={odd + r"\john.exe", PROJECT + r"\.env"}, argv0=odd + r"\john.exe"
    )

    with pytest.raises(ServiceError) as caught:
        service.install(where, DATA)

    assert caught.value.problem is ServiceProblem.NOT_INSTALLED and fake.calls == []


def test_a_value_is_escaped_so_it_cannot_add_structure_to_the_task(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    hostile = {"USERNAME": "x</UserId><Exec><Command>calc</Command></Exec>&", "USERDOMAIN": "D"}
    service.install(host(fake, tmp_path, environ=hostile), DATA)

    root = parse(fake.tasks["John AI"])
    assert len(root.findall("t:Actions/t:Exec", NS)) == 1  # still the one action
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{JOHN}"'
    assert text(root, "t:Principals/t:Principal/t:UserId") == "D\\" + hostile["USERNAME"]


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
    gone = host(fake, tmp_path, have={PROJECT + r"\.env", DATA})  # john.exe no longer exists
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
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")

    result = service.run_schtasks(["/Query", "/TN", "John AI"])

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
    assert service.run_schtasks(["/Query"]).code == service.CODE_TIMED_OUT
    monkeypatch.setattr(service.subprocess, "run", missing)
    assert service.run_schtasks(["/Query"]).code == service.CODE_NOT_RUN


def test_output_in_the_console_code_page_is_decoded_not_mangled() -> None:
    word = "Tâche planifiée"
    assert service.decode_output(word.encode("cp850"), ["cp850"]) == word
    assert service.decode_output(word.encode("utf-8"), ["cp850"]) == word  # UTF-8 still first
    assert service.decode_output("é".encode("utf-16"), ["cp850"]) == "é"  # byte-order mark
    assert service.decode_output(b"\xff\xfe\xfa", ["utf-8"]) != ""  # a lossy decode, no raise
