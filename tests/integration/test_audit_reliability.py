"""AUDIT-REL (architecture audit, 6 Dec 2026): a busy database is a typed failure, and the
settle after a provider call outlasts a short lock without asking the provider again (R4).

Offline: a temporary SQLite file held by a second connection, the real outbox and the real
Telegram adapter over `httpx.MockTransport`.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import pa.actions.outbox as outbox_module
import pa.db.connection as connection_module
from pa.actions.outbox import Outbox
from pa.channel.cli import run_owner_cli
from pa.core.models import DispatchOutcome, JobKind
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.db.writer import BUSY_TEXT, DatabaseBusy
from tests.integration.d6_support import OWNER, World, build_world, count
from tests.integration.telegram_support import FakeTelegram
from tests.integration.test_telegram_resilience import propose_notice, telegram_adapter


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def hold_write_lock(path: Path) -> sqlite3.Connection:
    """Another program in the middle of a write: it holds SQLite's write lock."""
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    return other


def test_a_locked_database_is_a_typed_source_unavailable_with_a_fixed_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connection_module, "BUSY_TIMEOUT_MS", 50)  # do not wait five seconds
    path = tmp_path / "pa.db"
    with (
        open_store(path) as store,
        closing(hold_write_lock(path)),
        pytest.raises(PaError) as caught,
        store.writer.transaction(),
    ):
        pass
    assert isinstance(caught.value, DatabaseBusy)
    assert isinstance(caught.value, sqlite3.OperationalError)  # existing store-fault handlers
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert caught.value.failure.message == BUSY_TEXT


def test_another_operational_error_is_not_called_busy(tmp_path: Path) -> None:
    with (
        open_store(tmp_path / "pa.db") as store,
        pytest.raises(sqlite3.OperationalError),
        store.writer.transaction() as conn,
    ):
        conn.execute("SELECT * FROM no_such_table")


def test_a_terminal_command_beside_a_writer_prints_one_plain_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(connection_module, "BUSY_TIMEOUT_MS", 50)
    path = tmp_path / "pa.db"
    open_store(path).close()
    lines: list[str] = []
    args = argparse.Namespace(
        command="approve",
        db=path,
        owner=OWNER,
        action_id="act_synthetic",
        payload_hash="0" * 64,
        nonce="synthetic-nonce",
    )
    with closing(hold_write_lock(path)):
        code = run_owner_cli(args, lines.append)
    printed = "\n".join(lines) + capsys.readouterr().out
    assert "Traceback" not in printed and "OperationalError" not in printed
    assert code == 1 and lines == [f"source_unavailable: {BUSY_TEXT}"]  # one plain, typed line


def test_a_settle_that_is_busy_twice_then_succeeds_ends_confirmed_after_one_send(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox_module.time, "sleep", lambda _s: None)
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter, "A notice", template="reminder")
    real = Outbox._write_confirmed  # pyright: ignore[reportPrivateUsage]
    tries: list[int] = []

    def busy_twice(self: Outbox, *args: Any) -> Any:
        tries.append(1)
        if len(tries) <= 2:
            raise DatabaseBusy
        return real(self, *args)

    monkeypatch.setattr(Outbox, "_write_confirmed", busy_twice)
    result = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert len(tries) == 3 and fake.count("sendMessage") == 1  # the provider was asked once
    assert count(w.store, "actions", "state = 'confirmed'") == 1


def test_a_settle_that_stays_busy_raises_the_typed_error_and_never_sends_again(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox_module.time, "sleep", lambda _s: None)
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter, "A notice", template="reminder")

    def always_busy(self: Outbox, *args: Any) -> Any:
        raise DatabaseBusy

    monkeypatch.setattr(Outbox, "_write_confirmed", always_busy)
    with pytest.raises(DatabaseBusy):
        w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
    assert fake.count("sendMessage") == 1
    # Still `dispatching`: recovery makes it `unknown` at the next start, never a resend.
    assert count(w.store, "actions", "state = 'dispatching'") == 1


# --- R7: the lease cap leaves reminders alone -------------------------------------------------


def test_a_reminder_job_waiting_out_a_paused_channel_is_not_capped(w: World) -> None:
    from pa.db.jobs import MAX_LEASE_ATTEMPTS

    (job,) = (j for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE jobs SET attempt = ? WHERE job_id = ?", (MAX_LEASE_ATTEMPTS + 5, job.job_id)
        )
    leased = w.store.jobs.lease_next(
        w.ctx, "worker_1", job.run_at, timedelta(minutes=5), kinds=[JobKind.OBLIGATION_REMINDER]
    )
    assert leased is not None and leased.attempt == MAX_LEASE_ATTEMPTS + 6
