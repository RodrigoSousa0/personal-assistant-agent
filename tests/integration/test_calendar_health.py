"""D4.15: calendar changes in the health lines of `pa run` and in `john doctor`.

The supervisor asks the calendar adapter each outbox tick whether changes are off (no consent, or
the account changed) and shows one content-free standing line; the line disappears when it works.
`john doctor` reports the same state from the stored scopes only, never from a request.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from pa.connectors.google_auth import (
    CALENDAR_SCOPE,
    GMAIL_SCOPE,
    GOOGLE_SCOPES,
    GRANTED_SCOPES_KEY,
    REFRESH_TOKEN_KEY,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.doctor import Status, check_calendar_changes, run_checks
from pa.ops.secrets import SecretStore
from tests.integration.telegram_support import MemoryBackend
from tests.integration.test_run_supervisor import WORLD_OWNER, running, world_rig
from tests.unit.test_doctor import fake_ollama

pytestmark = pytest.mark.anyio

LINE = "calendar: changes are off; run john google consent"


async def test_the_status_lines_show_calendar_changes_off_and_drop_the_line_once_fixed(
    tmp_path: Path,
) -> None:
    rig, _, _ = world_rig(tmp_path)
    problem: list[str | None] = ["the Google grant has no calendar write scope"]
    rig.parts.calendar_health = lambda: problem[0]
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        assert LINE in sup.health.status_lines()
        # Content-free: the provider's words and the account never reach the line.
        assert not any("grant" in line for line in sup.health.status_lines())
        problem[0] = None  # the owner consented
        await rig.vt.run_for(timedelta(minutes=2))
        assert not any(line.startswith("calendar:") for line in sup.health.status_lines())


async def test_a_health_probe_that_raises_never_stops_the_outbox_tick(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)

    def broken() -> str | None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the keyring is locked")

    rig.parts.calendar_health = broken
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=5))
        assert not any(line.startswith("calendar:") for line in sup.health.status_lines())
        assert not sup.health.failing("outbox")
    assert len(channel.adapter.log) == 1  # the due reminder was still delivered


async def test_a_probe_that_raises_keeps_the_previous_state_and_never_reports_healthy(
    tmp_path: Path,
) -> None:
    """A failing probe says nothing new: a line that was showing stays, and a state that was fine
    stays fine. It must not clear a standing warning just because the keyring was briefly locked."""
    rig, _, _ = world_rig(tmp_path)
    state: list[object] = ["off"]  # a string is a problem, None is healthy, an exception raises

    def probe() -> str | None:
        value = state[0]
        if isinstance(value, Exception):
            raise value
        return None if value is None else str(value)

    rig.parts.calendar_health = probe
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        assert LINE in sup.health.status_lines()
        state[0] = PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the keyring is locked")
        await rig.vt.run_for(timedelta(minutes=3))
        assert LINE in sup.health.status_lines()  # not cleared by a failed read
        state[0] = None  # a real answer: healthy
        await rig.vt.run_for(timedelta(minutes=2))
        assert not any(line.startswith("calendar:") for line in sup.health.status_lines())
        state[0] = PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the keyring is locked")
        await rig.vt.run_for(timedelta(minutes=3))
        assert not any(line.startswith("calendar:") for line in sup.health.status_lines())
        assert not sup.health.failing("outbox")


def secrets(scopes: tuple[str, ...] | None, *, refresh: bool = True) -> SecretStore:
    store = SecretStore(MemoryBackend())
    if refresh:
        store.set(REFRESH_TOKEN_KEY, "synthetic-refresh-token")  # pragma: allowlist secret
    if scopes is not None:
        store.set(GRANTED_SCOPES_KEY, " ".join(scopes))
    return store


def test_doctor_says_enabled_with_the_write_scope() -> None:
    check = check_calendar_changes(secrets(GOOGLE_SCOPES))
    assert (check.name, check.status, check.detail) == ("calendar changes", Status.OK, "enabled")


def test_doctor_warns_and_names_the_consent_command_when_only_read_scopes_are_held() -> None:
    check = check_calendar_changes(secrets((GMAIL_SCOPE, CALENDAR_SCOPE)))
    assert (check.status, check.detail) == (Status.WARN, "needs consent")


def test_doctor_skips_when_google_was_never_consented() -> None:
    check = check_calendar_changes(secrets(None, refresh=False))
    assert check.status is Status.SKIP and "no Google consent" in check.detail


def test_the_doctor_run_carries_the_check_and_its_fix_only_when_a_secret_store_is_given(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    repo = tmp_path / "repo"
    without = [c.name for c in run_checks(settings, repo_root=repo, transport=fake_ollama())]
    assert "calendar changes" not in without
    found = {
        c.name: c
        for c in run_checks(
            settings,
            repo_root=repo,
            transport=fake_ollama(),
            secrets=secrets((GMAIL_SCOPE, CALENDAR_SCOPE)),
        )
    }
    check = found["calendar changes"]
    assert check.status is Status.WARN
    assert check.fix is not None and "john google consent" in check.fix
