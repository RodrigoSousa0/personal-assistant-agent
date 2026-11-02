"""D6.8 findings 4, 5 and 14: `john onboard travel` asks for the home airport, validated against
the supported table, writes it as the owner's preference, asks for the standing consent to read a
travel site and, if the owner agrees, approves the bundled synthetic flight workflow. Advanced flow
only; nothing is asked without a terminal. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

from pa.core.ids import OwnerId
from pa.core.models import TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.memory.travel_preferences import read_preferences
from pa.ops import onboard
from pa.ops.onboard import section_names
from pa.workflows.store import WorkflowStore
from tests.integration.test_onboard import World, fresh_answers, make_world

OWNER = "owner_alice"


def set_up(tmp_path: Path) -> World:
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    return world


def departure(world: World) -> str | None:
    ctx = issue_trusted_context(OwnerId(OWNER), TrustedChannel.CLI, world.mode)
    with open_store(world.db, mode=world.mode) as store:
        return read_preferences(store, ctx).departure_airport


def approved(world: World) -> int:
    ctx = issue_trusted_context(OwnerId(OWNER), TrustedChannel.CLI, world.mode)
    with open_store(world.db, mode=world.mode) as store:
        return len(WorkflowStore(store, world.clock).approved_for_family(ctx, "flight_search"))


def test_the_travel_section_is_advanced_only_and_not_required() -> None:
    assert "travel" in section_names()
    assert "travel" in onboard.ADVANCED_ONLY
    assert next(s for s in onboard._SECTIONS if s.name == "travel").required is False


def test_the_quickstart_asks_nothing_about_travel(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    assert not any("airport" in p.lower() for p in world.console.prompts)
    assert departure(world) is None


def test_the_home_airport_is_written_as_the_owners_preference(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console(asks=["BRU"], confirms=[False, False])
    assert world.run("travel") == 0, console.text
    assert departure(world) == "BRU"
    assert approved(world) == 0  # nothing was approved without a yes


def test_an_airport_the_research_cannot_start_from_is_asked_again(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console(asks=["MAD", "Atlantis", "LIS"], confirms=[False, False])
    assert world.run("travel") == 0, console.text
    assert departure(world) == "LIS"
    assert console.text.count("BRU, LIS") >= 2  # each refusal says what is supported


def test_three_wrong_answers_stop_with_the_next_command(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console(asks=["MAD", "XYZ", "Atlantis"])
    assert world.run("travel") == 1
    assert "john onboard travel" in console.text
    assert departure(world) is None


def test_the_consent_to_read_a_travel_site_is_written_to_the_settings_file(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    before = world.env_path.read_text()
    console = world.new_console(asks=["BRU"], confirms=[True, True, True])
    assert world.run("travel") == 0, console.text
    after = world.env_path.read_text()
    assert after.startswith(before) and "PA_RESEARCH_ENABLED=true" in after
    assert approved(world) == 1  # the bundled workflow, approved on a yes
    assert "synthetic" in console.text  # the owner is told what site it is


def test_declining_the_consent_leaves_the_settings_alone(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    before = world.env_path.read_bytes()
    console = world.new_console(asks=["BRU"], confirms=[False, False])
    assert world.run("travel") == 0, console.text
    assert world.env_path.read_bytes() == before
    assert approved(world) == 0


def test_running_it_again_does_not_ask_what_is_already_set(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    world.new_console(asks=["BRU"], confirms=[True, True, True])
    assert world.run("travel") == 0
    again = world.new_console()
    assert world.run("travel") == 0, again.text
    assert again.prompts == []
    before = {s.name: s for s in world.status(advanced=True)}["travel"]
    assert before.done


def test_without_a_terminal_nothing_is_asked_or_written(tmp_path: Path) -> None:
    world = set_up(tmp_path)
    console = world.new_console()
    assert world.run("travel", non_interactive=True) == 1
    assert "travel needs you at the keyboard" in console.text
    assert console.prompts == [] and departure(world) is None


def test_an_unsupported_home_airport_in_the_settings_is_refused_at_load_time() -> None:
    import pytest
    from pydantic import ValidationError

    from pa.ops.config import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None, home_airport="MAD")  # pyright: ignore[reportCallIssue] - runtime-only argument
    assert Settings(_env_file=None, home_airport="LIS").home_airport == "LIS"  # pyright: ignore[reportCallIssue] - runtime-only argument
