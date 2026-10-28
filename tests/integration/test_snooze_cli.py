"""D11.3b: `/snooze` in the John AI session and as `john snooze`, against a real database.

The chat and the terminal share one router and one handler; these tests cover what is the
terminal's own: finding the task from the first characters of its ID, the words around the
answer, the help, and the usage error of the shell verb.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from tests.integration.d6_support import OTHER, OTHER_CONN, T0, World, build_world, rows
from tests.integration.test_john_cli_session import converse
from tests.integration.test_owner_commands import day, seed_obligation


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(T0)
    yield world
    world.store.close()


def pending(w: World) -> list[datetime]:
    found = rows(
        w.store,
        "SELECT run_at FROM jobs WHERE kind = 'obligation_reminder' AND state = 'pending'"
        " AND obligation_id = ?",
        w.obligation_id,
    )
    return [datetime.fromisoformat(r["run_at"]) for r in found]


def test_the_session_snoozes_a_task_named_by_the_start_of_its_id(w: World, tmp_path: Path) -> None:
    prefix = str(w.obligation_id)[:8]

    code, out, _ = converse(w, tmp_path, f"/snooze {prefix} 2026-11-03 09:00", "/quit")

    assert code == 0 and "Traceback" not in out
    assert "Snoozed" in out and "2026-11-03 09:00 CET" in out
    assert pending(w) == [datetime(2026, 11, 3, 8, 0, tzinfo=UTC)]


def test_the_session_says_what_is_missing_and_changes_nothing(w: World, tmp_path: Path) -> None:
    before = pending(w)
    prefix = str(w.obligation_id)[:8]

    code, out, _ = converse(
        w, tmp_path, "/snooze", f"/snooze {prefix}", "/snooze nosuchtask tomorrow", "/quit"
    )

    assert code == 0  # the session itself ended normally; each refusal is drawn as a failure line
    assert out.count("✗") == 3  # three failure lines, nothing else
    assert out.count("Say which task and when") == 2
    assert "No task with that ID." in out
    assert pending(w) == before


def test_the_session_asks_about_the_double_hour_instead_of_guessing(
    w: World, tmp_path: Path
) -> None:
    before = pending(w)
    prefix = str(w.obligation_id)[:8]

    _, out, _ = converse(w, tmp_path, f"/snooze {prefix} 25 Oct 02:30", "/quit")

    assert "02:30" in out and "CEST" in out and "CET" in out
    assert "Snoozed" not in out and pending(w) == before


def test_the_help_lists_snooze_and_explains_it(w: World, tmp_path: Path) -> None:
    _, out, _ = converse(w, tmp_path, "/help", "/help snooze", "/quit")

    assert "/snooze" in out
    assert "reminder" in out.lower()
    assert "tomorrow 9am" in out


def test_snooze_is_a_mutating_command_that_needs_its_full_name(w: World, tmp_path: Path) -> None:
    prefix = str(w.obligation_id)[:8]

    _, out, _ = converse(w, tmp_path, f"/snoo {prefix} 2026-11-03 09:00", "/quit")

    assert pending(w) == [datetime(2026, 10, 25, 7, 0, tzinfo=UTC)]  # nothing moved
    assert "Snoozed" not in out


def test_another_owners_task_is_not_found_from_the_terminal(w: World, tmp_path: Path) -> None:
    foreign = seed_obligation(
        w, 9, "Other owner task", day(date(2026, 11, 9)), owner=OTHER, connection=OTHER_CONN
    )

    _, out, _ = converse(w, tmp_path, f"/snooze {foreign} tomorrow", "/quit")

    assert "No task with that ID." in out and "Snoozed" not in out
