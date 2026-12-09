"""The real setup ports (`pa.ops.app_setup.AppSetup`, APP-7b) over the CLI's service functions.

Each test uses the seams the CLI's own tests use: an in-memory keyring, a fake `schtasks`, the
confirmation rig's store and desk, and a temporary `.env`. Nothing here starts a program, opens the
real keyring or touches the network. Synthetic values only.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.pairing_requests import PendingPairings, PendingRequest
from pa.channel.telegram import BINDING_KEY, TOKEN_KEY, TelegramBinding, TelegramFiles
from pa.core.models import ConnectionState
from pa.core.results import ErrorCategory, PaError
from pa.mcp_client.registry import secret_key
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.ops.app_setup import AppSetup, write_env_value
from pa.ops.config import HOSTED_KEY_NAME
from pa.ops.secrets import SecretStore
from pa.web.search import KEY_NAME
from tests.integration.telegram_support import MemoryBackend
from tests.integration.test_appserver_api import settings_for
from tests.integration.test_confirmation_routes import Rig, connect_gmail, make
from tests.unit.test_service import FakeSchtasks, host

TOKEN = "123456789:" + "A" * 35  # pragma: allowlist secret  (the bot-token shape, synthetic)
KEY = "sk-test-SYNTHETIC-0123456789"  # pragma: allowlist secret  (a synthetic value)
USER = 4242424242


@dataclass
class PRig:
    base: Rig
    backend: MemoryBackend
    ports: AppSetup
    env: Path


@pytest.fixture
def prig(tmp_path: Path) -> Iterator[PRig]:
    base = make(tmp_path)
    backend = MemoryBackend()
    settings = settings_for(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    env = tmp_path / ".env"
    ports = AppSetup(
        settings=settings,
        store=base.store,
        ctx=base.confirm.ctx,
        clock=base.clock,
        secrets=SecretStore(backend),
        env_path=env,
        db_path=tmp_path / "pa.db",
        desk=base.desk,
        service_host=host(FakeSchtasks(), tmp_path),
    )
    yield PRig(base, backend, ports, env)
    base.store.close()


def stored(rig: PRig) -> dict[str, str]:
    return {user: value for (_service, user), value in rig.backend.values.items()}


# --- secrets ------------------------------------------------------------------------------------


def test_each_secret_name_goes_to_its_own_keyring_entry(prig: PRig) -> None:
    prig.ports.store_secret("telegram_token", TOKEN)
    prig.ports.store_secret("claude_key", KEY)
    prig.ports.store_secret("tavily_key", KEY + "t")
    prig.ports.store_secret("mcp:files:API_KEY", KEY + "m")
    assert stored(prig) == {
        TOKEN_KEY: TOKEN,
        HOSTED_KEY_NAME: KEY,
        KEY_NAME: KEY + "t",
        secret_key("files", "API_KEY"): KEY + "m",
    }


def test_a_bad_shape_or_a_replaced_bot_token_is_refused_and_stores_nothing(prig: PRig) -> None:
    with pytest.raises(PaError) as bad:
        prig.ports.store_secret("telegram_token", "not-a-token")
    assert bad.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        prig.ports.store_secret("claude_key", "two words")
    assert stored(prig) == {}
    prig.ports.store_secret("telegram_token", TOKEN)
    with pytest.raises(PaError) as again:
        prig.ports.store_secret("telegram_token", "987654321:" + "B" * 35)
    assert again.value.category is ErrorCategory.PERMISSION_DENIED
    assert stored(prig)[TOKEN_KEY] == TOKEN  # the running channel's token is kept
    assert KEY not in str(bad.value) + str(again.value)


# --- settings -----------------------------------------------------------------------------------


def test_the_provider_line_is_replaced_or_added_and_other_lines_kept_byte_for_byte(
    tmp_path: Path,
) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"\xef\xbb\xbfPA_RUN_OWNER=owner\r\nPA_MODEL_PROVIDER=ollama\r\n# note\r\n")
    write_env_value(env, "PA_MODEL_PROVIDER", "anthropic")
    assert env.read_bytes() == (
        b"\xef\xbb\xbfPA_RUN_OWNER=owner\r\nPA_MODEL_PROVIDER=anthropic\r\n# note\r\n"
    )
    other = tmp_path / "other.env"
    other.write_bytes(b"PA_RUN_OWNER=owner")
    write_env_value(other, "PA_MODEL_PROVIDER", "ollama")
    assert other.read_bytes() == b"PA_RUN_OWNER=owner\nPA_MODEL_PROVIDER=ollama\n"


def test_a_settings_line_is_written_atomically_and_never_with_a_line_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"PA_RUN_OWNER=owner\n")
    for key, value in (("PA_X", "a\nPA_EVIL=1"), ("PA_X", "a\rb"), ("PA_X\n", "a")):
        with pytest.raises(PaError) as refused:
            write_env_value(env, key, value)
        assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert env.read_bytes() == b"PA_RUN_OWNER=owner\n"

    def broken(self: Path, target: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", broken)
    with pytest.raises(PaError):
        write_env_value(env, "PA_MODEL_PROVIDER", "ollama")
    assert env.read_bytes() == b"PA_RUN_OWNER=owner\n"  # the old file is whole
    assert [p.name for p in tmp_path.iterdir()] == [".env"]  # and no temp file is left behind


def test_set_provider_writes_the_settings_file_and_says_a_restart_is_needed(
    prig: PRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PA_MODEL_PROVIDER", raising=False)
    view = prig.ports.settings_view()
    assert view["claude_key_stored"] is False
    assert (view["provider"], view["active_provider"]) == ("ollama", "ollama")
    assert view["model"] == prig.ports.settings.agent_model
    with pytest.raises(PaError) as no_key:  # the hosted model needs its key first (AD-34)
        prig.ports.set_provider("anthropic")
    assert no_key.value.category is ErrorCategory.PERMISSION_DENIED
    assert not prig.env.exists()

    prig.ports.store_secret("claude_key", KEY)
    assert prig.ports.set_provider("anthropic") is True  # differs from the running provider
    assert prig.env.read_text(encoding="utf-8") == "PA_MODEL_PROVIDER=anthropic\n"
    view = prig.ports.settings_view()
    assert (view["provider"], view["active_provider"]) == ("anthropic", "ollama")
    assert view["claude_key_stored"] is True and KEY not in str(view)
    assert prig.ports.set_provider("ollama") is False  # back to what runs: nothing to restart
    with pytest.raises(ValueError):
        prig.ports.set_provider("elsewhere")
    assert prig.ports.hosted_disclosure()  # the AD-34 words, from the onboarding section


def test_a_provider_pinned_in_the_process_environment_is_not_saved_over(
    prig: PRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prig.ports.store_secret("claude_key", KEY)
    monkeypatch.setenv("PA_MODEL_PROVIDER", "ollama")
    with pytest.raises(PaError) as pinned:  # `.env` would lose to the environment at restart
        prig.ports.set_provider("anthropic")
    assert pinned.value.category is ErrorCategory.PERMISSION_DENIED
    assert not prig.env.exists()


def test_restart_calls_the_supervisor_or_refuses_without_one(prig: PRig) -> None:
    with pytest.raises(PaError) as refused:
        prig.ports.restart()
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    asked: list[bool] = []
    prig.ports.restarter = lambda: asked.append(True)
    prig.ports.restart()
    assert asked == [True]


# --- Telegram pairing ---------------------------------------------------------------------------


def _pending(prig: PRig, user: int = USER) -> str:
    files = TelegramFiles(prig.ports.settings.data_dir)
    request = PendingRequest("ABC234", user, prig.base.clock.now() - timedelta(minutes=5))
    files.write_pending(PendingPairings([request]))
    files.write_bot_username("test_bot")
    return request.code


def test_pairing_lists_no_code_and_approves_only_a_first_owner(prig: PRig) -> None:
    code = _pending(prig)
    listing = prig.ports.telegram_pairing()
    (row,) = listing["requests"]  # type: ignore[misc]  # a list of one
    assert row["code"] is None and str(USER) not in row["name"]
    assert listing["paired"] is None
    assert prig.ports.telegram_request(code)["bound_other"] is False
    prig.backend.set_password("personal-assistant-agent", TOKEN_KEY, TOKEN)
    prig.ports.telegram_approve(code)
    binding = TelegramBinding.from_json(stored(prig)[BINDING_KEY])
    assert binding.user_id == USER
    assert prig.ports.telegram_pairing()["requests"] == []


def test_pairing_says_whether_a_bot_is_set_up_and_never_carries_the_token(prig: PRig) -> None:
    """Without a bot the app's Telegram screen told the owner to message one that did not exist
    (personal-mode clean install); the listing now says so, as a flag only."""
    assert prig.ports.telegram_pairing()["bot"] is False
    prig.backend.set_password("personal-assistant-agent", TOKEN_KEY, TOKEN)
    listing = prig.ports.telegram_pairing()
    assert listing["bot"] is True and TOKEN not in str(listing)


def test_pairing_never_replaces_the_bound_owner(prig: PRig) -> None:
    code = _pending(prig)
    service = "personal-assistant-agent"
    prig.backend.set_password(service, TOKEN_KEY, TOKEN)
    prig.backend.set_password(service, BINDING_KEY, TelegramBinding(1, 1, 123456789).to_json())
    assert prig.ports.telegram_request(code)["bound_other"] is True
    with pytest.raises(PaError):
        prig.ports.telegram_approve(code)
    assert TelegramBinding.from_json(stored(prig)[BINDING_KEY]).user_id == 1
    with pytest.raises(PaError):
        prig.ports.telegram_request("ZZZ999")


# --- sources ------------------------------------------------------------------------------------


def test_disconnect_makes_the_desks_own_item(prig: PRig) -> None:
    connect_gmail(prig.base)
    item_id, digest = prig.ports.disconnect("gmail")
    assert digest == "disconnect:gmail"
    (held,) = prig.base.tools.held(str(prig.base.confirm.ctx.owner_id))
    assert held.item_id == item_id
    with pytest.raises(PaError):
        prig.ports.disconnect("calendar")  # not connected


def test_disconnect_and_sign_out_removes_the_sign_in_only_when_both_are_gone(prig: PRig) -> None:
    from pa.connectors.google_auth import REFRESH_TOKEN_KEY

    connect_gmail(prig.base)
    prig.backend.set_password("personal-assistant-agent", REFRESH_TOKEN_KEY, "refresh-synthetic")
    line = prig.ports.disconnect_and_sign_out("gmail")
    ctx = prig.base.chat.ctx
    assert prig.base.store.connections.list_connections(ctx)[-1].state is ConnectionState.REVOKED
    # Google Calendar was never connected, so the sign-in is not removable yet: it stays.
    assert "stays" in line and REFRESH_TOKEN_KEY in stored(prig)


# --- the Windows service (a fake `schtasks`) --------------------------------------------------


def test_service_status_and_uninstall_read_the_fake_scheduler_only(
    prig: PRig, tmp_path: Path
) -> None:
    assert prig.ports.service_status() == {"installed": False, "state": None}
    assert prig.ports.service_uninstall() == "There was no autostart to remove."
    with pytest.raises(PaError) as refused:  # a data folder the scheduler cannot use
        prig.ports.service_install()
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    prig.ports.service_host = host(FakeSchtasks(), tmp_path, platform="linux")
    assert prig.ports.service_status() == {"installed": False, "state": "unsupported"}


# --- memory -------------------------------------------------------------------------------------


def test_the_memory_export_is_the_cli_markdown(prig: PRig) -> None:
    OwnerNotes(prig.base.store, prig.base.clock).save(
        prig.base.confirm.ctx,
        kind=NoteKind.NOTE,
        text="Likes green tea",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_seed",
    )
    text = prig.ports.memory_export()
    assert text.startswith("# John AI memory export")
    assert "Likes green tea" in text
