"""AUDIT6-TG: what the owner reads in Telegram is plain words, and counts agree between commands.

Offline: the fake Bot API, the real router, loop and store (the `test_bare_commands` rig).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.core.results import ErrorCategory
from tests.integration.d6_support import OWNER, SOURCE_CONN
from tests.integration.test_new_task_notice import invite
from tests.integration.test_telegram_loop import Rig, build_rig


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    built.client.close()
    built.w.store.close()


def ask(rig: Rig, text: str, number: int = 1) -> str:
    rig.say(number, text)
    rig.poller.poll_once(0)
    return rig.fake.sent[-1]["text"]


def test_status_does_not_count_a_proposed_task_as_open_because_tasks_does_not(rig: Rig) -> None:
    invite(rig.w)  # one open task (the world's) and one only proposed

    tasks = ask(rig, "/tasks", 1)
    status = ask(rig, "/status", 2)

    assert "Open tasks · 1" in tasks and "Proposed · 1" in tasks
    assert "Tasks · 1 open · 1 waiting for you" in status


def test_a_failing_source_names_its_trouble_in_words_not_in_an_error_code(rig: Rig) -> None:
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_sync_state (owner_id, connection_id, query_fingerprint,"
            " last_failure_category, consecutive_failures) VALUES (?, ?, ?, ?, 3)",
            (OWNER, SOURCE_CONN, "sha256:" + "0" * 64, ErrorCategory.SOURCE_UNAVAILABLE.value),
        )

    status = ask(rig, "/status")

    assert "needs attention" in status and "sync failing" in status
    assert "source_unavailable" not in status and "_" not in status.replace("•", "")
    assert "I cannot reach the service right now" in status and "x3" in status
