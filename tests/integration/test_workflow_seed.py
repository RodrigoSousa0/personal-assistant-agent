"""D6.8 finding 4: a production way to get an approved flight workflow.

Fixture mode approves the bundled `site_a` workflow when the process starts (nothing in fixture mode
is real). Personal mode never approves it for the owner: `john workflow seed flights` stores it as a
candidate and prints the approval page, and the owner approves it (a second step, or `--approve` on
the same command). The bundled definition is the one the tests have always used. Synthetic data.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from pa import app
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.workflows.bundled import approve_bundled_flights, bundled_flights_workflow
from pa.workflows.model import WorkflowState
from pa.workflows.store import WorkflowStore
from tests.integration.test_flight_preparation import (
    Replay,
    flight_world,
    research_setup,
    running,
)
from tests.integration.workflow_support import T0, workflow_a

pytestmark = pytest.mark.anyio

OWNER = OwnerId("owner_seed")


def make_db(tmp_path: Path) -> Path:
    db = tmp_path / "seed.db"
    with open_store(db) as store, store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (OWNER, to_text(T0))
        )
    return db


def run(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = app.main(["workflow", *args])
    return code, capsys.readouterr().out


def states(db: Path) -> list[str]:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        return [s.state.value for s in WorkflowStore(store, VirtualClock(T0)).list_versions(ctx)]


def test_the_bundled_definition_is_the_one_the_tests_use() -> None:
    """One definition, no drift: the shipped workflow and the test helper are equal."""
    assert bundled_flights_workflow() == workflow_a()


def test_seed_stores_a_candidate_and_shows_the_page_but_approves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path)
    code, out = run(["seed", "flights", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 0, out
    assert states(db) == ["candidate"]  # it cannot run until approved
    assert "approved hosts: flights-a.fixture.invalid" in out  # what approval would cover
    assert "john workflow approve flights_a 1 sha256:" in out  # the owner's second step
    assert "synthetic" in out


def test_seed_twice_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = make_db(tmp_path)
    run(["seed", "flights", "--db", str(db), "--owner", OWNER], capsys)
    code, _ = run(["seed", "flights", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 0 and states(db) == ["candidate"]


def test_seed_with_approve_is_the_owners_own_yes_and_approves_exactly_the_page_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path)
    code, out = run(["seed", "flights", "--approve", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 0, out
    assert states(db) == ["approved"]
    assert out.count("payload hash sha256:") == 1 and "approved flights_a version 1" in out
    again, said = run(["seed", "flights", "--approve", "--db", str(db), "--owner", OWNER], capsys)
    assert again == 0 and "already approved" in said and states(db) == ["approved"]


def test_a_retired_workflow_is_not_brought_back_by_seed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path)
    run(["seed", "flights", "--approve", "--db", str(db), "--owner", OWNER], capsys)
    run(["retire", "flights_a", "1", "--db", str(db), "--owner", OWNER], capsys)
    code, out = run(["seed", "flights", "--approve", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 0 and "already retired" in out and states(db) == ["retired"]


def test_seed_needs_an_existing_database_and_never_creates_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(
        ["seed", "flights", "--db", str(tmp_path / "none.db"), "--owner", OWNER], capsys
    )
    assert code == 1 and "no database" in out and not (tmp_path / "none.db").exists()


def test_seed_takes_the_database_and_owner_from_the_settings_when_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.ops.config import Settings

    db = make_db(tmp_path)
    monkeypatch.setattr(app, "database_path", lambda settings: db)
    monkeypatch.setattr(
        app,
        "load_settings",
        lambda seams: Settings(_env_file=None, run_owner=str(OWNER)),  # pyright: ignore[reportCallIssue] - runtime-only argument
    )
    code, out = run(["seed", "flights"], capsys)
    assert code == 0, out
    assert states(db) == ["candidate"]


# --- fixture mode approves the bundled workflow at start-up, and only fixture mode -------------


def test_the_bundled_approval_refuses_any_mode_but_fixture(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    personal = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)
    with open_store(db) as store, pytest.raises(PaError) as refused:
        approve_bundled_flights(WorkflowStore(store, VirtualClock(T0)), personal)
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert states(db) == []


def test_the_bundled_approval_is_idempotent_and_leaves_an_owners_choice_alone(
    tmp_path: Path,
) -> None:
    db = make_db(tmp_path)
    fixture = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        workflows = WorkflowStore(store, VirtualClock(T0))
        assert approve_bundled_flights(workflows, fixture) is True
        assert approve_bundled_flights(workflows, fixture) is False
        stored = workflows.get(fixture, "flights_a", 1)
        assert stored is not None and stored.state is WorkflowState.APPROVED


async def test_a_fixture_run_with_no_approved_workflow_approves_the_bundled_one_and_reads(
    tmp_path: Path,
) -> None:
    """The review's blocker: even a fixture-mode run ended with "no approved flight workflow".
    With the setup that fixture mode builds (`seed_bundled`), the run approves the bundled
    workflow when it starts, and the read goes ahead."""
    flight = await flight_world(tmp_path, approved=False)
    setup = dataclasses.replace(research_setup(flight.replay), seed_bundled=True)
    from pa.ops.prepare import PrepareDeps

    flight.rig.parts.prepare = lambda store: PrepareDeps(flight.model.build(), research=setup)
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    (notice,) = flight.notices()
    assert "Options (one-way" in notice and flight.replay.runs == 1
    assert isinstance(flight.replay, Replay)


async def test_without_the_seed_the_same_run_finds_no_workflow(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path, approved=False)
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    assert flight.replay.runs == 0 and "No approved flight workflow" in flight.notices()[0]


# --- D6.8 fix round: --approve approves only the workflow that ships ----------------------------


def store_other_flights_a(db: Path) -> None:
    """A different workflow under the shipped identity (flights_a, version 1)."""
    from tests.integration.workflow_support import workflow_b

    other = workflow_b().model_copy(update={"workflow_id": "flights_a"})
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        WorkflowStore(store, VirtualClock(T0)).save_candidate(ctx, other)


def test_seed_approve_refuses_a_stored_flights_a_that_is_not_the_one_that_ships(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path)
    store_other_flights_a(db)
    code, out = run(["seed", "flights", "--approve", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 1 and "refused" in out
    assert states(db) == ["candidate"]  # nothing was approved


def test_seed_without_approve_only_warns_about_a_different_stored_flights_a(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path)
    store_other_flights_a(db)
    code, out = run(["seed", "flights", "--db", str(db), "--owner", OWNER], capsys)
    assert code == 0 and "is not the workflow that ships" in out
    assert states(db) == ["candidate"]


def test_the_fixture_start_up_approval_leaves_a_different_flights_a_alone(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    store_other_flights_a(db)
    fixture = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        assert approve_bundled_flights(WorkflowStore(store, VirtualClock(T0)), fixture) is False
    assert states(db) == ["candidate"]
