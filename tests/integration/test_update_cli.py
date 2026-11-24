"""DR1c review fixes: what the owner reads at the terminal when John AI was updated but the running
copy has not restarted yet (the database is behind the code), and the doctor check for it.

The database is a synthetic one made "version 35" by deleting its last `schema_version` row.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from pa.cli.main import guarded
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, UPDATE_RESTART_TEXT
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, run_checks
from tests.cli_support import make_ui
from tests.integration.test_command_parity import Rig, build
from tests.integration.test_john_entry import call

GENERIC = "cannot reach that service"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "home")
    yield made
    made.w.store.close()


def downgrade(rig: Rig) -> None:
    rig.w.store.close()
    with closing(sqlite3.connect(rig.db)) as conn:
        conn.execute("DELETE FROM schema_version WHERE version = ?", (SUPPORTED_SCHEMA_VERSION,))
        conn.commit()


def version(db: Path) -> int:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]


@pytest.mark.parametrize("argv", [["tasks"], ["status"], ["status", "--db", "{db}"], ["logs"]])
def test_a_pending_upgrade_tells_the_owner_to_restart_and_changes_nothing(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    downgrade(rig)
    args = [a.replace("{db}", str(rig.db)) for a in argv]
    code, out = call(rig, monkeypatch, *args)
    flat = " ".join(out.split())
    assert code == 1, out
    assert UPDATE_RESTART_TEXT in flat, out
    assert GENERIC not in flat
    assert "source_unavailable: source_unavailable" not in out
    assert version(rig.db) == SUPPORTED_SCHEMA_VERSION - 1


def test_an_owner_visible_message_that_is_not_registered_gets_the_generic_copy() -> None:
    ui, buffer = make_ui()

    def raising() -> int:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "Some unregistered text.", owner_visible=True
        )

    assert guarded(raising, ui) == 1
    text = " ".join(buffer.getvalue().split())
    assert "Some unregistered text" not in text and GENERIC in text


# --- john doctor ------------------------------------------------------------------------------


def _doctor(rig: Rig, tmp_path: Path) -> dict[str, Check]:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    checks = run_checks(settings, repo_root=tmp_path / "repo", db_path=rig.db)
    return {c.name: c for c in checks}


def test_doctor_fails_a_database_behind_the_code_with_the_restart_sentence_and_changes_nothing(
    rig: Rig, tmp_path: Path
) -> None:
    downgrade(rig)
    check = _doctor(rig, tmp_path)["database upgrade"]
    assert check.status is Status.FAIL
    assert check.fix == UPDATE_RESTART_TEXT
    assert version(rig.db) == SUPPORTED_SCHEMA_VERSION - 1


def test_doctor_passes_a_current_database(rig: Rig, tmp_path: Path) -> None:
    rig.w.store.close()
    assert _doctor(rig, tmp_path)["database upgrade"].status is Status.OK
