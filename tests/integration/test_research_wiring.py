"""D5.6f and D6.8: what `pa run` wires for flight research.

Fixture mode registers the synthetic fixture sites and approves the bundled workflow itself;
personal mode registers nothing until the owner switches research on (`PA_RESEARCH_ENABLED`, the
standing consent to read a travel site), and then still approves nothing for them; a test hands in
its own setup through the seam. The owner's departure airport is the `PA_HOME_AIRPORT` setting or
the preference they stated. Synthetic data.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.app import RuntimeSeams, _runtime_parts
from pa.browser.fixtures.sites import SITE_A_HOST
from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode
from pa.db.store import open_store
from pa.workflows.research import ResearchSetup
from tests.integration.telegram_support import memory_secrets
from tests.integration.test_flight_preparation import Replay, research_setup
from tests.integration.test_run_prepares import Model
from tests.integration.test_run_supervisor import OWNER, START, settings_for


def deps_of(
    tmp_path: Path, seams: RuntimeSeams | None = None, **overrides: object
) -> ResearchSetup | None:
    seams = seams or RuntimeSeams()
    seams.secrets = memory_secrets()
    seams.model = lambda: Model().build()
    seams.clock = VirtualClock(START)
    parts, _ = _runtime_parts(settings_for(tmp_path, **overrides), OWNER, seams)
    assert parts.prepare is not None
    with open_store(tmp_path / "wiring.db") as store:
        return parts.prepare(store).research


def test_fixture_mode_registers_the_synthetic_fixture_sites(tmp_path: Path) -> None:
    setup = deps_of(tmp_path, home_airport="BRU")
    assert setup is not None
    assert [site.target.host for site in setup.sites] == [SITE_A_HOST]
    assert setup.home_airport == "BRU"


def test_without_a_home_airport_no_search_can_be_built(tmp_path: Path) -> None:
    setup = deps_of(tmp_path)
    assert setup is not None and setup.home_airport is None


def test_personal_mode_reads_no_site_until_the_owner_switches_research_on(tmp_path: Path) -> None:
    assert deps_of(tmp_path, mode=RuntimeMode.PERSONAL, home_airport="BRU") is None


def test_personal_mode_with_research_enabled_builds_the_research_and_approves_nothing(
    tmp_path: Path,
) -> None:
    setup = deps_of(tmp_path, mode=RuntimeMode.PERSONAL, home_airport="BRU", research_enabled=True)
    assert setup is not None
    assert [site.target.host for site in setup.sites] == [SITE_A_HOST]  # synthetic sites only
    assert setup.seed_bundled is False  # the owner approves a workflow (john workflow seed)


def test_fixture_mode_seeds_the_bundled_workflow_personal_mode_never_does(tmp_path: Path) -> None:
    fixture = deps_of(tmp_path)
    assert fixture is not None and fixture.seed_bundled is True


def test_discovery_is_never_allowed_by_the_research(tmp_path: Path) -> None:
    """The research serves an approved workflow or says there is none: it has no way to explore
    a site, whatever the setting (D6.8: `discovery_allowed` stays False)."""
    import inspect

    from pa.workflows import research

    assert "discovery_allowed=False" in inspect.getsource(research.FlightResearch.read)


def test_a_setup_handed_in_by_a_test_is_the_one_used(tmp_path: Path) -> None:
    mine = research_setup(Replay(VirtualClock(START)), home="OPO")
    assert deps_of(tmp_path, RuntimeSeams(research=mine), mode=RuntimeMode.PERSONAL) is mine


@pytest.mark.parametrize("value", ["bru", "BRUS", "B1U", "../x", "MAD", "XYZ"])
def test_a_home_airport_the_research_cannot_start_from_is_unused_and_explained(
    tmp_path: Path, value: str
) -> None:
    """D6.8 fix round: not a crash on settings load (that would stop `john onboard`, the command
    that fixes it) but an unused value with an owner-facing reason."""
    settings = settings_for(tmp_path, home_airport=value)
    assert settings.home_airport is None
    assert settings.home_airport_problem is not None
    assert (
        "BRU, LIS" in settings.home_airport_problem and "not used" in settings.home_airport_problem
    )


@pytest.mark.parametrize("value", [None, "", "BRU", "LIS"])
def test_a_supported_or_empty_home_airport_has_no_problem(
    tmp_path: Path, value: str | None
) -> None:
    settings = settings_for(tmp_path, home_airport=value)
    assert settings.home_airport_problem is None
    assert settings.home_airport == (value or None)


def test_the_unused_airport_is_a_doctor_warning_with_the_command_that_fixes_it(
    tmp_path: Path,
) -> None:
    from pa.ops.doctor import Status, attach_fixes, check_home_airport

    bad = settings_for(tmp_path, home_airport="MAD")
    check = check_home_airport(bad)
    assert check is not None and check.status is Status.WARN
    (fixed,) = attach_fixes([check], bad)
    assert fixed.fix is not None and "john onboard travel" in fixed.fix
    assert check_home_airport(settings_for(tmp_path, home_airport="BRU")) is None
    assert check_home_airport(settings_for(tmp_path)) is None


def test_the_unused_airport_is_a_standing_status_line(tmp_path: Path) -> None:
    import anyio

    from pa.ops.runtime import Supervisor

    seams = RuntimeSeams()
    seams.secrets = memory_secrets()
    seams.model = lambda: Model().build()
    seams.clock = VirtualClock(START)
    settings = settings_for(tmp_path, home_airport="MAD")
    parts, _ = _runtime_parts(settings, OWNER, seams)

    async def start() -> tuple[str, ...]:
        supervisor = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "w.db")
        lines: list[str] = []
        async with anyio.create_task_group() as tg:
            tg.start_soon(supervisor.run)
            await anyio.sleep(0.2)
            lines.extend(supervisor.health.status_lines())
            supervisor.request_stop()
        return tuple(lines)

    lines = anyio.run(start)
    assert any("PA_HOME_AIRPORT" in line and "john onboard travel" in line for line in lines)
