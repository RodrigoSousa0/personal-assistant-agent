"""D5.8: `john onboard web` stores the Tavily key from a hidden prompt, in the keyring only, and
`john status` shows the web-search line. Synthetic data only; Tavily is never contacted."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from pa.cli.render import Marker
from pa.cli.views import build_status_view
from pa.ops import onboard
from pa.ops.onboard import SectionStatus, onboarding_status, section_names
from pa.ops.setup_steps import SETUP_STEPS
from pa.web.search import KEY_NAME, WebSearchState
from tests.cli_support import healthy_inputs
from tests.integration.test_onboard import World, fresh_answers, make_world

KEY = "tvly-synthetic-key-0123456789"


def set_up(tmp_path: Path, **console: Any) -> World:
    """A set-up John AI (the quickstart has run) with a fresh console for the web step."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    world.new_console(**console)
    return world


def test_the_web_section_is_an_optional_advanced_step_and_in_the_table() -> None:
    section = next(s for s in onboard._SECTIONS if s.name == "web")
    assert "web" in section_names() and not section.named_only and section.required is False
    assert "web" in onboard.ADVANCED_ONLY  # the quickstart leaves it to john sites add
    assert SETUP_STEPS["web"].command == "john onboard web" and not SETUP_STEPS["web"].from_chat


def test_the_key_is_asked_at_the_hidden_prompt_and_stored_in_the_keyring_only(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path, secrets=[KEY], search=[True])
    assert world.run("web") == 0, world.console.text
    assert world.secrets.get(KEY_NAME) == KEY
    assert world.console.prompts == [
        onboard.SITE_QUESTION,
        onboard.SEARCH_QUESTION,
        "Tavily API key",
    ]
    assert KEY not in world.console.text  # never echoed
    assert "api.tavily.com" in world.console.text  # the one host is named before the key is typed
    env = world.env_path
    assert not env.exists() or KEY not in env.read_text(encoding="utf-8")
    assert not any(
        KEY in path.read_text(errors="ignore") for path in tmp_path.rglob("*") if path.is_file()
    )


def test_a_key_that_does_not_look_like_one_is_asked_again_and_three_failures_stop(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path, secrets=["short", "has a space in it", KEY], search=[True])
    assert world.run("web") == 0, world.console.text
    assert world.secrets.get(KEY_NAME) == KEY
    failing = set_up(tmp_path / "b", secrets=["x", "y z", "q"], search=[True])
    assert failing.run("web") == 1
    assert failing.secrets.get(KEY_NAME) is None


def test_nothing_is_asked_without_a_terminal(tmp_path: Path) -> None:
    world = set_up(tmp_path, secrets=[])
    assert world.run("web", non_interactive=True) == 1
    assert world.secrets.get(KEY_NAME) is None


def test_a_stored_key_is_kept_unless_the_owner_agrees_to_replace_it(tmp_path: Path) -> None:
    world = set_up(tmp_path, secrets=[], confirms=[False])
    world.secrets.set(KEY_NAME, KEY)
    assert world.run("web") == 0, world.console.text
    assert world.secrets.get(KEY_NAME) == KEY and world.console.prompts == [
        onboard.SITE_QUESTION,
        "A Tavily key is already stored. Replace it?",
    ]
    replaced = world.new_console(secrets=["tvly-another-synthetic-key"], confirms=[True])
    assert world.run("web") == 0, replaced.text
    assert world.secrets.get(KEY_NAME) == "tvly-another-synthetic-key"


def test_the_status_list_reports_the_key_and_the_setting(tmp_path: Path) -> None:
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    assert "web" not in {s.name for s in world.status()}  # the quickstart leaves it out
    assert "web" in {s.name for s in world.status(advanced=True)}

    def web_status() -> SectionStatus:
        (found,) = onboarding_status(
            world.settings(world.env_path), secrets=world.secrets, sections=("web",)
        )
        return found

    before = web_status()
    assert (before.done, before.next_action) == (False, "john onboard web")
    world.secrets.set(KEY_NAME, KEY)
    after = web_status()
    assert after.done and "is on" in after.detail and KEY not in after.detail


# --- john status --------------------------------------------------------------------------------


def web_row(state: WebSearchState | None):  # type: ignore[no-untyped-def]  # a tiny helper
    inputs = replace(healthy_inputs(), web_search=state)
    rows = [row for _, group in build_status_view(inputs).blocks for row in group]
    return [row for row in rows if row.label == "Web search"]


def test_status_shows_the_web_search_line_in_each_state() -> None:
    (on,) = web_row(WebSearchState.ON)
    assert on.marker is Marker.DONE and "api.tavily.com" in on.detail and on.fix == ()
    (off,) = web_row(WebSearchState.OFF)
    assert "PA_WEB_SEARCH=off" in off.detail
    for state in (WebSearchState.NO_KEY, WebSearchState.NO_KEYRING):
        (none,) = web_row(state)
        assert none.marker is Marker.TODO_OPTIONAL and none.fix == ("`john onboard web`",)
        assert not none.is_problem  # optional: it never turns the verdict to "attention"


def test_a_status_without_the_input_has_no_such_line() -> None:
    assert web_row(None) == []
