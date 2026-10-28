"""The onboarding section for chat skills (D4.15): the owner's consent, asked for in words, once per
skill, and only in the advanced flow."""

from __future__ import annotations

from pathlib import Path

from pa.agents.chat_slots import CHAT_TOOLS
from pa.connectors.google_auth import GRANTED_SCOPES_KEY, REFRESH_TOKEN_KEY
from pa.core.ids import OwnerId
from pa.core.models import TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops import onboard
from pa.ops.onboard import StepState, section_names
from pa.skills.chat import ChatSkills
from tests.integration.test_onboard import World, fresh_answers, make_world

OWNER = "owner_alice"
CALENDAR_WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"


def skills_on(world: World) -> set[str]:
    ctx = issue_trusted_context(OwnerId(OWNER), TrustedChannel.CLI, world.mode)
    with open_store(world.db, mode=world.mode) as store:
        return {e.name for e in ChatSkills(store, world.clock).entries(ctx) if e.on}


def set_up(tmp_path: Path) -> World:
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    return world


def test_the_skills_section_is_advanced_only_and_not_required() -> None:
    assert "skills" in section_names()
    assert "skills" in onboard.ADVANCED_ONLY
    assert next(s for s in onboard._SECTIONS if s.name == "skills").required is False


def test_the_quickstart_turns_no_skill_on_and_never_asks(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    assert world.console.states("skills") == []
    assert not any("Let John AI use" in p for p in world.console.prompts)
    assert skills_on(world) == set()


def test_declining_every_skill_changes_nothing(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console(confirms=[False] * len(CHAT_TOOLS))
    assert world.run("skills") == 0, console.text
    assert skills_on(world) == set()
    assert "No skill was changed" in console.text


def test_a_yes_turns_that_skill_on_and_a_calendar_skill_says_what_stays_manual(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    # One answer per skill, in the order /skills lists them: only the first one is accepted.
    answers = [index == 0 for index, _ in enumerate(_listing_order(world))]
    console = world.new_console(confirms=answers)
    assert world.run("skills") == 0, console.text
    on = skills_on(world)
    assert len(on) == 1
    assert console.states(f"skills: {next(iter(on))}") == [StepState.DONE]
    # Every calendar-changing skill explained the approval line before asking.
    effect = [n for n, tool in CHAT_TOOLS.items() if tool.effect]
    assert effect
    assert "exact approval line" in console.text


def test_consenting_to_a_calendar_skill_without_a_google_consent_names_the_command(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    console = world.new_console(confirms=[True] * len(CHAT_TOOLS))
    assert world.run("skills") == 0, console.text
    assert skills_on(world) == set(CHAT_TOOLS)
    assert "run john google consent" in console.text


def test_with_the_write_consent_in_the_keyring_the_hint_is_not_shown(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    world.secrets.set(REFRESH_TOKEN_KEY, "synthetic-refresh")
    world.secrets.set(GRANTED_SCOPES_KEY, CALENDAR_WRITE_SCOPE)
    console = world.new_console(confirms=[True] * len(CHAT_TOOLS))
    assert world.run("skills") == 0, console.text
    assert "run john google consent" not in console.text


def test_the_check_reads_the_database_and_is_done_only_when_every_skill_is_on(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    before = {s.name: s for s in world.status(advanced=True)}["skills"]
    assert not before.done and before.next_action == "uv run pa onboard skills"
    world.new_console(confirms=[True] * len(CHAT_TOOLS))
    assert world.run("skills") == 0
    after = {s.name: s for s in world.status(advanced=True)}["skills"]
    assert after.done and after.detail == f"all {len(CHAT_TOOLS)} skills on"
    again = world.new_console()
    assert world.run("skills") == 0
    assert not any("Let John AI use" in p for p in again.prompts)  # nothing left to ask


def test_without_a_terminal_nothing_is_asked_and_nothing_turns_on(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console()
    assert world.run("skills", non_interactive=True) == 1
    assert "skills need you at the keyboard" in console.text
    assert console.prompts == []
    assert skills_on(world) == set()


def test_in_a_full_advanced_run_the_skills_section_is_to_do_when_not_interactive(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    console = world.new_console()
    assert world.run(non_interactive=True, flow="advanced") == 0, console.text
    assert console.states("skills")[-1] is StepState.TODO
    assert skills_on(world) == set()


def _listing_order(world: World) -> list[str]:
    ctx = issue_trusted_context(OwnerId(OWNER), TrustedChannel.CLI, world.mode)
    with open_store(world.db, mode=world.mode) as store:
        return [e.name for e in ChatSkills(store, world.clock).entries(ctx)]
