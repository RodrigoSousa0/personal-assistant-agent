"""D11.3c: `john onboard --flow advanced` offers autostart; the quickstart does not.

The section is optional and Windows only. It installs the same task as `john service install`,
through the same fake `schtasks` the other service tests use, and only after a yes.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from pa.agents.chat_slots import CHAT_TOOLS
from pa.ops import onboard, service
from pa.ops.onboard import StepState, section_names
from tests.integration.test_onboard import ScriptedConsole, World, fresh_answers, make_world
from tests.unit.test_service import FakeSchtasks, host

QUESTION = onboard.AUTOSTART_QUESTION


@pytest.fixture(autouse=True)
def posix_folders_count_as_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """These worlds keep their data folder under pytest's temporary folder, a POSIX path here.
    The local-drive rule has its own tests (tests/unit/test_service.py); here every absolute path
    stands in for a local one."""
    monkeypatch.setattr(service, "_is_local", lambda _path: True)


@dataclass
class Recording(ScriptedConsole):
    """A scripted console that also remembers the default each yes/no question offered."""

    defaults: list[tuple[str, bool]] = field(default_factory=list)

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self.defaults.append((prompt, default))
        return super().confirm(prompt, default=default)


def pretend_windows(world: World, fake: FakeSchtasks, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give this world's onboarding a Windows host over `fake`: the program and the `.env` exist."""
    scratch = world.tmp / "scratch"
    scratch.mkdir(exist_ok=True)
    where = replace(host(fake, scratch, platform="win32"), exists=lambda _path: True)
    original = world.seams
    monkeypatch.setattr(world, "seams", lambda: replace(original(), service=where))


def set_up_world(tmp_path: Path) -> World:
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    return world


def windows_world(
    tmp_path: Path, fake: FakeSchtasks, monkeypatch: pytest.MonkeyPatch, **console: Any
) -> World:
    """A set-up John AI (the quickstart has run) on a pretend Windows machine."""
    world = set_up_world(tmp_path)
    pretend_windows(world, fake, monkeypatch)
    world.console = Recording(**console)
    return world


def advanced_answers(autostart: bool) -> dict[str, Any]:
    """Google asks for a client file (left empty: that optional section stays to do), every skill
    is declined, and autostart gets the last answer."""
    return {"asks": [""], "confirms": [False] * len(CHAT_TOOLS) + [autostart]}


# --- the section --------------------------------------------------------------------------------


def test_autostart_is_an_optional_advanced_only_windows_only_section() -> None:
    section = next(s for s in onboard._SECTIONS if s.name == "autostart")

    assert "autostart" in section_names() and "autostart" in onboard.ADVANCED_ONLY
    assert section.required is False and section.available is not None


def test_the_quickstart_never_offers_it_and_never_touches_the_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = set_up_world(tmp_path)
    pretend_windows(world, fake, monkeypatch)
    world.console = Recording()

    assert world.run() == 0, world.console.text
    assert world.run(flow="quickstart") == 0

    assert world.console.states("autostart") == []
    assert QUESTION not in world.console.prompts
    assert fake.calls == [] and fake.tasks == {}
    assert "autostart" not in [s.name for s in world.status()]


def test_the_advanced_flow_asks_with_no_as_default_and_a_yes_installs_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(True))

    assert world.run(flow="advanced") == 0, world.console.text

    assert isinstance(world.console, Recording)
    assert (QUESTION, False) in world.console.defaults  # No unless the owner says yes
    assert world.console.states("autostart") == [StepState.START, StepState.DONE]
    assert list(fake.tasks) == ["John AI"]
    assert "never as administrator" in world.console.text
    assert "without storing a password" in world.console.text
    flat = [argument for call in fake.calls for argument in call]
    assert "/RU" not in flat and "/RP" not in flat and "HIGHEST" not in flat


def test_a_no_changes_nothing_and_says_how_to_add_it_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(False))

    assert world.run(flow="advanced") == 0, world.console.text

    assert fake.tasks == {} and fake.only("/Create") == []
    assert "john service install adds it later" in world.console.text


def test_without_a_terminal_it_is_to_do_and_nothing_is_asked_or_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, asks=[""])

    assert world.run(non_interactive=True, flow="advanced") == 0, world.console.text

    assert world.console.states("autostart") == [StepState.START, StepState.TODO]
    assert "autostart needs you at the keyboard" in world.console.text
    assert QUESTION not in world.console.prompts and fake.tasks == {}


def test_the_check_follows_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(True))
    ctx = onboard.OnboardContext(world.console, world.seams(), interactive=False, advanced=True)

    before = onboard._autostart_check(ctx)
    assert (before.done, before.required, before.detail) == (
        False,
        False,
        "not installed (optional)",
    )
    assert before.next_action == "john onboard autostart"
    assert [s.name for s in onboard._status_of(ctx)][-2:] == ["travel", "autostart"]

    assert world.run(flow="advanced") == 0
    after = onboard._autostart_check(ctx)
    assert (after.done, after.detail) == (True, "John AI starts when you sign in")


def test_a_refusal_from_windows_is_a_to_do_that_names_the_reason_not_windows_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks(create_result=service.SchtasksResult(1, "", "ERROR: Access is denied."))
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(True))

    assert world.run(flow="advanced") == 0, world.console.text  # optional: the run goes on

    assert world.console.states("autostart")[-1] is StepState.TODO
    assert "autostart could not be set up: Windows refused the request" in world.console.text
    assert "Access is denied" not in world.console.text and fake.tasks == {}


def test_onboarding_hands_the_task_its_own_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task starts where `john run` reads its settings, so the data folder is the one in the
    settings this onboarding run is using, not a default."""
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(True))
    seen: list[str] = []
    real = service.install

    def spy(where: service.ServiceHost, data_dir: str) -> service.InstallResult:
        seen.append(data_dir)
        return real(where, data_dir)

    monkeypatch.setattr(onboard, "install", spy)

    assert world.run(flow="advanced") == 0, world.console.text
    assert seen == [str(world.data_dir)]


def test_a_foreign_task_named_john_ai_is_not_autostart_and_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows_world(tmp_path, fake, monkeypatch, **advanced_answers(True))
    fake.tasks["John AI"] = "<Task><Description>Nightly backup</Description></Task>"
    ctx = onboard.OnboardContext(world.console, world.seams(), interactive=False, advanced=True)

    row = onboard._autostart_check(ctx)

    assert row.done is False and "John AI did not create it" in row.detail
    assert world.run(flow="advanced") == 0, world.console.text  # optional: the run goes on
    assert world.console.states("autostart")[-1] is StepState.TODO
    assert "a task named John AI exists that John AI did not create" in world.console.text
    assert fake.only("/Create") == [] and "Nightly backup" in fake.tasks["John AI"]


# --- off Windows ----------------------------------------------------------------------------------


def test_off_windows_the_advanced_flow_leaves_the_section_out(tmp_path: Path) -> None:
    world = set_up_world(tmp_path)  # no service seam: the default, non-Windows host
    console = world.new_console(asks=[""], confirms=[False] * len(CHAT_TOOLS))

    assert world.run(flow="advanced") == 0, console.text

    assert console.states("autostart") == []
    assert "autostart" not in [s.name for s in world.status(advanced=True)]
    assert "onboard autostart" not in console.text  # not in the closing list either


def test_naming_the_section_off_windows_explains_and_exits_1(tmp_path: Path) -> None:
    world = set_up_world(tmp_path)
    console = world.new_console()

    assert world.run("autostart") == 1

    assert "autostart is only available on Windows" in console.text
    assert console.prompts == []


def test_it_needs_a_set_up_instance_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSchtasks()
    world = make_world(tmp_path)  # nothing set up yet
    pretend_windows(world, fake, monkeypatch)

    assert world.run("autostart") == 1

    assert "the instance is not set up yet" in world.console.text and fake.calls == []
