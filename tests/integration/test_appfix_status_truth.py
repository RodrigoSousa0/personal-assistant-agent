"""APPFIX: the app's Status and Setup agree with `john status` without reading the keyring on
the idle poll (acceptance 1, 2 and 3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from pa.appserver.views import ViewDeps, status
from pa.channel.telegram import TelegramFiles
from pa.core.models import Connection, ConnectionState, RuntimeMode
from pa.ops.config import ModelProvider
from tests.integration.test_app_setup_ports import PRig, prig  # noqa: F401  # a fixture
from tests.integration.test_appserver_api import Rig, rig  # noqa: F401  # a fixture

BOT = "synthetic_bot"


def _hosted(deps: ViewDeps, key: bool | None) -> ViewDeps:
    settings = deps.settings.model_copy(update={"model_provider": ModelProvider.ANTHROPIC})
    return replace(deps, settings=settings, hosted_key=key)


def _codes(deps: ViewDeps) -> set[tuple[str, str]]:
    view = status(deps)
    rows = [*view["problems"], *view["decisions"]]  # type: ignore[misc]
    return {(str(r["area"]), str(r["code"])) for r in rows}


def _poll(deps: ViewDeps, ago: timedelta, bot: bool = True) -> None:
    files = TelegramFiles(deps.settings.data_dir)
    files.write_last_poll(deps.clock.now() - ago)
    if bot:
        files.write_bot_username(BOT)


def test_a_recent_poll_with_no_keyring_reads_as_telegram_paired(rig: Rig) -> None:  # noqa: F811
    _poll(rig.deps, timedelta(seconds=20))
    assert not {c for a, c in _codes(rig.deps) if a == "telegram"} - {"poll_stale"}


def test_no_poll_file_and_no_username_reads_as_telegram_not_set_up(rig: Rig) -> None:  # noqa: F811
    assert ("telegram", "not_set_up") in _codes(rig.deps)


def test_the_claude_key_loaded_in_process_reads_as_working(rig: Rig) -> None:  # noqa: F811
    assert not {c for a, c in _codes(_hosted(rig.deps, True)) if a == "model"}


def test_an_unknown_claude_key_is_neutral_and_never_a_raw_code(rig: Rig) -> None:  # noqa: F811
    deps = _hosted(rig.deps, None)
    assert not {c for a, c in _codes(deps) if a == "model"}
    assert "hosted_key_unreadable" not in repr(status(deps))
    assert status(deps)["notes"] == [{"area": "model", "code": "hosted_key_unchecked", "fix": []}]


def test_a_known_claude_key_adds_no_note(rig: Rig) -> None:  # noqa: F811
    assert status(_hosted(rig.deps, True))["notes"] == []


def test_no_stored_claude_key_is_still_a_problem(rig: Rig) -> None:  # noqa: F811
    assert ("model", "hosted_no_key") in _codes(_hosted(rig.deps, False))


@pytest.fixture
def p(prig: PRig) -> PRig:  # noqa: F811
    return prig


def _link_whatsapp(p: PRig) -> None:
    owner = p.base.chat.ctx.owner_id
    p.ports.settings = p.ports.settings.model_copy(
        update={"run_owner": owner, "data_dir": p.base.tmp, "mode": RuntimeMode.PERSONAL}
    )
    p.base.store.connections.register_connection(
        p.base.chat.ctx,
        Connection(
            connection_id="conn_whatsapp_1",  # type: ignore[arg-type]  # a synthetic ID
            owner_id=owner,
            provider="whatsapp",
            provider_principal="wa-principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        p.base.clock.now(),
    )


def _states(p: PRig) -> dict[str, bool]:
    return {str(r["name"]): bool(r["done"]) for r in p.ports.onboarding()}


def test_setup_offers_whatsapp_and_telegram_when_neither_is_connected(p: PRig) -> None:
    states = _states(p)
    assert states["whatsapp"] is False and states["telegram"] is False


def test_setup_marks_telegram_done_from_a_recent_poll(p: PRig) -> None:
    TelegramFiles(p.ports.settings.data_dir).write_last_poll(
        p.base.clock.now() - timedelta(seconds=30)
    )
    rows = {str(r["name"]): r for r in p.ports.onboarding()}
    assert rows["telegram"]["done"] is True and rows["telegram"]["next_action"] is None


def test_setup_ignores_an_old_poll(p: PRig) -> None:
    TelegramFiles(p.ports.settings.data_dir).write_last_poll(
        p.base.clock.now() - timedelta(hours=3)
    )
    assert _states(p)["telegram"] is False


def test_setup_marks_whatsapp_done_when_linked(p: PRig) -> None:
    _link_whatsapp(p)
    assert _states(p)["whatsapp"] is True
