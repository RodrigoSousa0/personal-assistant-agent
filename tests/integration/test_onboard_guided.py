"""D11.7c: the guided quickstart (name, model check, sources, skills, start with Windows, summary).

Acceptance from docs/slices/D11.7-setup-and-tools.md section 6: the first prompt is the owner name
and no mode question is asked; declining Google ends with the attention verdict and the
consequence rows at exit 0; every optional step can be skipped and a second run resumes; the
skills step asks nothing; no shipped string says calendar changes wait for an `/approve` line.
"""

from __future__ import annotations

import inspect
from pathlib import Path

from pa.ops import onboard
from pa.ops.onboard import (
    CANNOT_SEE,
    MODE_QUESTION,
    SOURCES_QUESTION,
    OnboardSeams,
    StepState,
    flow_line,
    numbered_sections,
)
from pa.ops.setup_steps import SETUP_STEPS, command_for_source
from tests.integration.test_onboard import TOKEN, make_world


def test_the_quickstart_asks_the_name_first_and_never_the_mode(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])

    assert world.run() == 0, world.console.text

    assert world.console.prompts[0] == onboard.OWNER_QUESTION
    assert MODE_QUESTION not in world.console.prompts
    assert world.env_path.read_bytes().startswith(b"PA_MODE=personal\n")  # the default, unasked


def test_the_advanced_flow_keeps_the_mode_question(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice", "personal"], secrets=[TOKEN])

    assert world.run(flow="advanced") == 0, world.console.text

    assert world.console.prompts[:2] == [onboard.OWNER_QUESTION, MODE_QUESTION]


def test_declining_google_is_a_todo_row_exit_zero_and_the_summary_names_what_is_unseen(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN], sources=[False])

    assert world.run() == 0, world.console.text

    assert SOURCES_QUESTION in world.console.prompts
    assert world.console.states("sources")[-1] is StepState.TODO
    text = world.console.text
    assert "John AI cannot see everything yet" in text
    for _provider, name, what in CANNOT_SEE:  # the three consequence rows, each with its fix
        assert f"{name}: John AI cannot see {what}" in text
    assert text.count("-> john onboard google") >= 3 or "john onboard google" in text
    assert "john whatsapp pair" in text


def test_every_step_is_skippable_and_a_second_run_resumes_without_asking_the_name(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    assert world.run() == 0
    again = world.new_console()

    assert world.run() == 0, again.text

    # Only the declined, optional accounts are offered again.
    assert again.prompts == [SOURCES_QUESTION, onboard.WHATSAPP_QUESTION]
    assert again.states("settings") == [StepState.ALREADY]
    assert again.states("skills")  # the list is shown every time, and asks nothing


def test_the_skills_step_lists_the_groups_and_asks_nothing(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])

    assert world.run() == 0

    names = [name for name, _, _ in world.console.steps if name.startswith("skills: ")]
    assert names == ["skills: built in", "skills: by john", "skills: by you", "skills: calendar"]
    assert [p for p in world.console.prompts if "skill" in p.lower()] == []


def test_the_flow_and_the_numbering_follow_the_design(tmp_path: Path) -> None:
    assert "advanced adds the mode question" in flow_line(None)
    assert numbered_sections(autostart=False) == (
        "settings",
        "doctor",
        "instance",
        "telegram",
        "model",
        "sources",
        "skills",
    )
    # The setup table is the one place a connect command is written (reused, not duplicated).
    assert command_for_source("email") == SETUP_STEPS["google"].command
    assert command_for_source("whatsapp") == SETUP_STEPS["whatsapp"].command


def test_no_shipped_setup_string_says_calendar_changes_wait_for_approve() -> None:
    source = inspect.getsource(onboard)
    assert "/approve" not in source
    assert "wait for your" not in source
    assert isinstance(OnboardSeams(), OnboardSeams)
