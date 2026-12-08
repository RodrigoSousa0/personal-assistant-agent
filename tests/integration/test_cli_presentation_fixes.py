"""Clean-install findings of 2026-12-08 on the terminal verbs: an edit that changed nothing exits
1, `john sources` without a paired WhatsApp is the overview, every verb takes the look flags after
it, and help text keeps the product name's capitals. Synthetic data only."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import cast

import pytest

from pa.app import build_parser
from pa.obligations.service import ObligationService
from tests.integration.test_command_parity import Rig, build
from tests.integration.test_john_entry import TITLE, call
from tests.integration.test_owner_commands import day, seed_obligation


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "home")
    seed_obligation(made.w, 9, TITLE, day(date(2026, 12, 24)))
    yield made
    made.w.store.close()


def _task_id(rig: Rig) -> str:
    (task,) = [
        o for o in ObligationService(rig.w.store).list_obligations(rig.w.ctx) if o.title == TITLE
    ]
    return task.obligation_id


def test_an_edit_naming_a_step_that_does_not_exist_changes_nothing_and_exits_1(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = call(rig, monkeypatch, "step", _task_id(rig), "9", "done")
    assert code == 1
    assert "Nothing changed" in out
    assert "⚠" not in out  # the chat's warning emoji is not drawn after the screen marker


def test_sources_without_a_paired_whatsapp_shows_the_overview(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = call(rig, monkeypatch, "sources")
    assert code == 0
    assert "WhatsApp" in out and "john whatsapp pair" in out


def test_every_verb_takes_the_look_flags_after_it() -> None:
    parser = build_parser("john")
    (verbs,) = [a for a in parser._actions if isinstance(a.choices, dict)]
    choices = cast("dict[str, argparse.ArgumentParser]", verbs.choices)
    for name, sub in choices.items():
        flags = {o for action in sub._actions for o in action.option_strings}
        assert {"--ascii", "--json", "--no-color"} <= flags, name


def test_verb_help_keeps_the_capitals_of_john_ai() -> None:
    parser = build_parser("john")
    (verbs,) = [a for a in parser._actions if isinstance(a.choices, dict)]
    choices = cast("dict[str, argparse.ArgumentParser]", verbs.choices)
    description = choices["tasks"].description or ""
    assert "John AI" in description and "john ai" not in description
