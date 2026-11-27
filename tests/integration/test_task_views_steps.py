"""TV2-a (AD-37 section 2, acceptance 22 and the terminal's views): the steps' progress reaches the
`/tasks` and `/why` screens of the terminal, and the scripts' JSON (`tasks_to_json`, `why_to_json`,
schema 1) stays byte for byte what it was for a task that has steps. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.cli import screens
from pa.cli.views import build_tasks_view, build_why_view, tasks_to_json, why_to_json
from pa.core.models import StepState
from pa.obligations.steps import StepService
from tests.cli_support import make_ui
from tests.integration.d6_support import T0, World, build_world
from tests.integration.test_task_edits_service import OWNER_CTX


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(T0)
    yield world
    world.store.close()


def test_the_views_carry_the_progress_of_a_task_that_has_steps(w: World) -> None:
    steps = StepService(w.store)
    steps.mark(OWNER_CTX, w.obligation_id, 1, StepState.DONE, now=T0)
    steps.mark(OWNER_CTX, w.obligation_id, 2, StepState.SKIPPED, now=T0)

    tasks = build_tasks_view(w.store, OWNER_CTX, T0, minimal=False)
    why = build_why_view(w.store, OWNER_CTX, w.obligation_id, T0, minimal=False)

    assert (tasks.open[0].steps_done, tasks.open[0].steps_total) == (1, 4)
    assert why is not None and (why.steps_done, why.steps_total) == (1, 4)


def test_the_screens_show_the_progress_only_when_a_task_has_steps(w: World) -> None:
    steps = StepService(w.store)
    steps.mark(OWNER_CTX, w.obligation_id, 1, StepState.DONE, now=T0)
    ui, buffer = make_ui("ascii80")
    view = build_tasks_view(w.store, OWNER_CTX, T0, minimal=False)
    screens.draw_tasks(ui, view)
    assert "Steps" in buffer.getvalue() and "1/5" in buffer.getvalue()

    why = build_why_view(w.store, OWNER_CTX, w.obligation_id, T0, minimal=False)
    assert why is not None
    ui, buffer = make_ui("ascii80")
    screens.draw_why(ui, why, T0)
    assert "Steps" in buffer.getvalue() and "1/5" in buffer.getvalue()

    with w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM obligation_steps")
    ui, buffer = make_ui("ascii80")
    screens.draw_tasks(ui, build_tasks_view(w.store, OWNER_CTX, T0, minimal=False))
    assert "Steps" not in buffer.getvalue()  # a task with none shows no column and no 0/0


def test_the_minimal_screens_keep_the_progress_and_hide_the_title(w: World) -> None:
    StepService(w.store).add(OWNER_CTX, w.obligation_id, "Buy a present for Ana", now=T0)
    ui, buffer = make_ui("ascii80")
    screens.draw_tasks(ui, build_tasks_view(w.store, OWNER_CTX, T0, minimal=True))
    shown = buffer.getvalue()
    assert "0/6" in shown and "Travel home for Christmas" not in shown
    assert "Buy a present" not in shown


def test_the_json_of_a_task_with_steps_is_what_it_was(w: World) -> None:
    """Schema 1 names no step field: the same task with its steps deleted gives the same JSON."""
    StepService(w.store).mark(OWNER_CTX, w.obligation_id, 1, StepState.DONE, now=T0)
    with_steps = (
        tasks_to_json(build_tasks_view(w.store, OWNER_CTX, T0, minimal=False)),
        why_to_json(
            build_why_view(w.store, OWNER_CTX, w.obligation_id, T0, minimal=False)  # type: ignore[arg-type]  # not None here
        ),
    )
    with w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM obligation_steps")
    without = (
        tasks_to_json(build_tasks_view(w.store, OWNER_CTX, T0, minimal=False)),
        why_to_json(
            build_why_view(w.store, OWNER_CTX, w.obligation_id, T0, minimal=False)  # type: ignore[arg-type]  # not None here
        ),
    )
    assert json.dumps(with_steps, sort_keys=True) == json.dumps(without, sort_keys=True)
    assert set(with_steps[0]) == {"schema", "open", "proposed", "more_open", "more_proposed"}
    assert set(with_steps[0]["open"][0]) == {  # type: ignore[index]  # a list of dicts
        "id", "state", "due", "due_is", "due_uncertain", "title",
    }  # fmt: skip
    assert "steps" not in json.dumps(with_steps)
