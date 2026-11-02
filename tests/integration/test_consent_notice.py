"""D3.20b S4: one fixed owner notice when Google keeps refusing the saved sign-in.

Through the real gateway (propose, dispatch, receipt) on the D6 synthetic world, with sync state
written by the repository the runner uses. Synthetic data only.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.consent_notice import (
    CONSENT_FAILURE_RUNS,
    CONSENT_NOTICE_TEMPLATE,
    ConsentNoticeReport,
    deliver_consent_notice,
    render_consent_notice,
)
from pa.core.ids import ConnectionId
from pa.core.models import Connection, ConnectionState
from pa.core.results import ErrorCategory
from pa.ops.recovery import RecoveryReason
from tests.integration.d6_support import OWNER, T0, World, build_world, rows

MAIL = ConnectionId("conn_google_mail")
CALENDAR = ConnectionId("conn_google_calendar")
FINGERPRINT = "sha256:" + "ab" * 32
RNG = random.Random(7)  # noqa: S311 - the jitter of a test fixture


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    for connection_id, provider in ((MAIL, "gmail"), (CALENDAR, "google_calendar")):
        world.store.connections.register_connection(
            world.ctx,
            Connection(
                connection_id=connection_id,
                owner_id=OWNER,
                provider=provider,
                provider_principal="principal_google",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    yield world
    world.store.close()


def fail(w: World, connection_id: ConnectionId, category: ErrorCategory, times: int) -> None:
    for n in range(times):
        w.store.sync.record_sync_failure(
            w.ctx, connection_id, FINGERPRINT, T0 + timedelta(minutes=n), category, RNG
        )


def succeed(w: World, connection_id: ConnectionId, version: int, minutes: int) -> None:
    w.store.sync.record_sync_success(
        w.ctx,
        connection_id,
        FINGERPRINT,
        T0 + timedelta(minutes=minutes),
        published_version=version,
    )


def send(w: World) -> ConsentNoticeReport:
    return deliver_consent_notice(w.ctx, w.store, w.channel, w.clock)


def sent(w: World) -> list[str]:
    return [record.text for record in w.channel.log]


def test_the_notice_is_fixed_text_that_names_the_fix_and_nothing_else() -> None:
    text = render_consent_notice()
    assert "john onboard google" in text
    assert "\n" not in text and len(text) < 120


def test_two_refused_runs_in_a_row_send_one_notice(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, CONSENT_FAILURE_RUNS)

    report = send(w)

    assert (report.affected, report.delivered) == (1, 1)
    assert sent(w) == [render_consent_notice()]
    (action,) = rows(w.store, "SELECT state, capability, payload_json FROM actions")
    assert (action["state"], action["capability"]) == ("confirmed", "notify_owner")
    assert CONSENT_NOTICE_TEMPLATE in action["payload_json"]


def test_one_refused_run_is_a_hiccup_and_sends_nothing(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, CONSENT_FAILURE_RUNS - 1)
    assert send(w) == ConsentNoticeReport()
    assert sent(w) == []


@pytest.mark.parametrize(
    "category",
    [
        ErrorCategory.SOURCE_UNAVAILABLE,
        ErrorCategory.RATE_LIMITED,
        ErrorCategory.INVALID_INPUT,
        ErrorCategory.BUDGET_EXHAUSTED,
    ],
)
def test_other_failures_never_send_the_notice(w: World, category: ErrorCategory) -> None:
    fail(w, MAIL, category, 6)
    assert send(w).affected == 0 and sent(w) == []


def test_permission_denied_must_be_the_last_failure(w: World) -> None:
    """A streak that ended in another category is not a refusal now."""
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 3)
    fail(w, MAIL, ErrorCategory.SOURCE_UNAVAILABLE, 1)
    assert send(w).affected == 0 and sent(w) == []


def test_the_same_episode_is_announced_once_however_often_the_pass_runs(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 2)
    assert send(w).delivered == 1
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 5)  # the hourly retries go on failing
    for _ in range(3):
        report = send(w)
        assert (report.affected, report.delivered) == (1, 0)
    assert len(sent(w)) == 1
    assert len(rows(w.store, "SELECT 1 FROM actions")) == 1


def test_mail_and_calendar_refused_together_are_one_notice(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 2)
    fail(w, CALENDAR, ErrorCategory.PERMISSION_DENIED, 2)
    report = send(w)
    assert (report.affected, report.delivered) == (2, 1)
    assert send(w).delivered == 0
    assert len(sent(w)) == 1


def test_a_source_that_syncs_again_makes_the_next_loss_a_new_episode(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 2)
    assert send(w).delivered == 1

    succeed(w, MAIL, version=2, minutes=30)  # the owner signed in again
    assert send(w).affected == 0

    for n in range(2):  # and it was refused again later
        w.store.sync.record_sync_failure(
            w.ctx,
            MAIL,
            FINGERPRINT,
            T0 + timedelta(hours=2, minutes=n),
            ErrorCategory.PERMISSION_DENIED,
            RNG,
        )
    assert send(w).delivered == 1
    assert len(sent(w)) == 2


def test_a_paused_connection_is_not_announced(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 3)
    w.store.connections.set_connection_state(w.ctx, MAIL, ConnectionState.PAUSED, T0)
    assert send(w).affected == 0 and sent(w) == []


def test_nothing_is_sent_during_a_recovery_fence(w: World) -> None:
    fail(w, MAIL, ErrorCategory.PERMISSION_DENIED, 3)
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    report = send(w)
    assert report.skipped_recovery and sent(w) == []
    assert rows(w.store, "SELECT 1 FROM actions") == []
