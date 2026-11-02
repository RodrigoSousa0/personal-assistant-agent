"""D4.17d item 6 (AD-30 12.2): `john run` proposes the calendar move its schedule repair computed,
in personal mode, behind `PA_PROPOSE_CALENDAR_MOVES` (on by default).

The wiring test builds the real `_runtime_parts` and asks it for the prepare dependencies, on and
off and in both modes. The planner test runs the lazy planner over a real store: it finds the
calendar connection when it runs, never before, and proposes nothing without exactly one active
one. Synthetic data only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.app import RuntimeSeams, _runtime_parts
from pa.channel.telegram import TelegramEnvironment
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.codec import to_text
from pa.db.store import Store, open_store
from pa.ops.config import Settings
from pa.ops.move_planner import lazy_calendar_move_planner
from tests.integration.telegram_support import FakeTelegram, memory_secrets
from tests.integration.test_end_to_end import FakeGoogle
from tests.unit.test_calendar_move_planner import obligation, publication, repair

OWNER = OwnerId("owner_a")  # the owner of the planner test's synthetic records
NOW = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
CLI = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def settings_in(tmp_path: Path, mode: RuntimeMode, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "mode": mode,
        "data_dir": tmp_path / "data",
        "run_owner": str(OWNER),
        **extra,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only argument


def parts_for(settings: Settings, tmp_path: Path) -> Any:
    secrets = memory_secrets()
    fake = FakeTelegram()
    env = TelegramEnvironment(
        data_dir=settings.data_dir,
        mode=settings.mode,
        secrets=secrets,
        transport=fake.transport(),
    )
    parts, _close = _runtime_parts(
        settings,
        OWNER,
        RuntimeSeams(
            secrets=secrets,
            google=FakeGoogle(FakeGmailApi()),
            telegram=env,
            model=lambda: object(),  # type: ignore[arg-type,return-value]  # never called here
        ),
    )
    return parts


@pytest.fixture
def store(tmp_path: Path) -> Any:
    opened = open_store(tmp_path / "pa.db")
    yield opened
    opened.close()


# --- the setting ----------------------------------------------------------------------------


def test_the_setting_is_on_by_default_and_off_when_the_owner_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PA_PROPOSE_CALENDAR_MOVES", raising=False)
    assert Settings(_env_file=None).propose_calendar_moves is True  # pyright: ignore[reportCallIssue]
    for text in ("false", "0", "no"):
        monkeypatch.setenv("PA_PROPOSE_CALENDAR_MOVES", text)
        assert Settings(_env_file=None).propose_calendar_moves is False  # pyright: ignore[reportCallIssue]


# --- the wiring of `john run` ---------------------------------------------------------------


def test_personal_mode_proposes_calendar_moves_by_default(tmp_path: Path, store: Store) -> None:
    parts = parts_for(settings_in(tmp_path, RuntimeMode.PERSONAL), tmp_path)
    deps = parts.prepare(store)
    assert len(deps.planners) == 1


def test_the_setting_off_proposes_nothing(tmp_path: Path, store: Store) -> None:
    parts = parts_for(
        settings_in(tmp_path, RuntimeMode.PERSONAL, propose_calendar_moves=False), tmp_path
    )
    assert parts.prepare(store).planners == ()


def test_fixture_mode_never_proposes_a_calendar_move(tmp_path: Path, store: Store) -> None:
    parts = parts_for(settings_in(tmp_path, RuntimeMode.FIXTURE), tmp_path)
    assert parts.prepare(store).planners == ()


# --- the planner finds the calendar when it runs --------------------------------------------


def connect(
    store: Store,
    connection: str,
    provider: str,
    state: ConnectionState,
    *,
    calendar: str | None = "cal_primary",
) -> None:
    """Register the connection and, for a calendar, stage one event read from `calendar`: the
    calendar a connection serves is known from what it has delivered."""
    store.connections.register_connection(
        CLI,
        Connection(
            connection_id=ConnectionId(connection),
            owner_id=OWNER,
            provider=provider,
            provider_principal=f"principal_{connection}",
            state=state,
            generation=1,
        ),
        NOW,
    )
    if calendar is None:
        return
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " VALUES (?, ?, ?, 1, 'evt_seed', 'r1', 'provider_ordered', 'calendar_change', ?, ?,"
            " '{}', ?, ?, 'retained')",
            (
                f"ev_{connection}",
                OWNER,
                connection,
                f"principal_{connection}",
                calendar,
                to_text(NOW),
                "sha256:" + "0" * 64,
            ),
        )


def plan(store: Store) -> Any:
    return lazy_calendar_move_planner(store)(CLI, obligation(), publication(repair()))


def test_without_a_calendar_connection_there_is_no_proposal(store: Store) -> None:
    assert plan(store) == ()


def test_the_connection_made_after_start_up_is_used_from_then_on(store: Store) -> None:
    planner = lazy_calendar_move_planner(store)
    args = (CLI, obligation(), publication(repair()))
    assert planner(*args) == ()
    connect(store, "conn_cal", "google_calendar", ConnectionState.ACTIVE)
    (effect,) = planner(*args)
    assert effect.target_connection_id == ConnectionId("conn_cal")
    assert effect.payload.arguments["event_id"] == "evt_cal_1"


def test_a_paused_calendar_or_a_mail_connection_is_not_a_target(store: Store) -> None:
    connect(store, "conn_cal", "google_calendar", ConnectionState.PAUSED)
    connect(store, "conn_mail", "gmail", ConnectionState.ACTIVE)
    assert plan(store) == ()


def test_two_active_calendars_are_not_guessed_between(store: Store) -> None:
    connect(store, "conn_cal_a", "google_calendar", ConnectionState.ACTIVE)
    connect(store, "conn_cal_b", "calendar_fixture", ConnectionState.ACTIVE)
    assert plan(store) == ()


def test_a_repair_that_is_not_proposed_still_gives_nothing(store: Store) -> None:
    connect(store, "conn_cal", "google_calendar", ConnectionState.ACTIVE)
    planner = lazy_calendar_move_planner(store)
    assert planner(CLI, obligation(), publication(None)) == ()


def test_a_repair_on_another_connections_calendar_proposes_nothing(store: Store) -> None:
    connect(store, "conn_cal", "google_calendar", ConnectionState.ACTIVE, calendar="cal_other")
    assert plan(store) == ()  # the repair names "cal_primary", which this connection never served
