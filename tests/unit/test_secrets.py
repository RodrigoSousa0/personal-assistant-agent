"""D2.4 acceptance 4 and 5: the SecretStore wrapper and its runtime factory.

No test touches the real Credential Manager: a dict-backed fake stands in for the keyring
backend, and the factory tests monkeypatch the platform and viability checks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import keyring
import pytest

from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops import secrets as secrets_module
from pa.ops.config import default_data_dir
from pa.ops.secrets import (
    CHECK_NAME,
    SERVICE_NAME,
    SecretStore,
    open_windows_secret_store,
    service_name_for,
)

MARKER = "synthetic-secret-value-0451"


class MemoryBackend:
    """In-memory stand-in for a keyring backend (same three methods)."""

    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}
        self.calls: list[str] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.calls.append("get")
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.calls.append("set")
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.calls.append("delete")
        del self.items[(service, username)]


class BrokenBackend(MemoryBackend):
    """Fails and puts the secret into its own exception text, as a careless backend might."""

    def set_password(self, service: str, username: str, password: str) -> None:
        raise RuntimeError(f"cannot store {password} for {username}")


class ForgetfulBackend(MemoryBackend):
    def get_password(self, service: str, username: str) -> str | None:
        return None


class StickyBackend(MemoryBackend):
    """Reports a delete but keeps the value."""

    def delete_password(self, service: str, username: str) -> None:
        self.calls.append("delete")


# --- 4. Round trip and secrecy ------------------------------------------------------------------


def test_set_get_delete_use_the_fixed_service() -> None:
    backend = MemoryBackend()
    store = SecretStore(backend)
    store.set("whatsapp-session-key", MARKER)
    assert backend.items == {(SERVICE_NAME, "whatsapp-session-key"): MARKER}
    assert store.get("whatsapp-session-key") == MARKER
    store.delete("whatsapp-session-key")
    assert store.get("whatsapp-session-key") is None


def test_round_trip_passes_and_leaves_nothing_behind() -> None:
    backend = MemoryBackend()
    SecretStore(backend).round_trip_check()
    assert backend.calls == ["set", "get", "delete", "get"]
    assert backend.items == {}


def test_round_trip_writes_a_fresh_random_value_under_the_fixed_check_name() -> None:
    seen: list[tuple[str, str]] = []

    class Spy(MemoryBackend):
        def set_password(self, service: str, username: str, password: str) -> None:
            seen.append((username, password))
            super().set_password(service, username, password)

    store = SecretStore(Spy())
    store.round_trip_check()
    store.round_trip_check()
    assert [name for name, _ in seen] == [CHECK_NAME, CHECK_NAME]
    assert seen[0][1] != seen[1][1]
    assert len(seen[0][1]) >= 16


def test_round_trip_fails_when_the_value_does_not_come_back() -> None:
    with pytest.raises(PaError) as caught:
        SecretStore(ForgetfulBackend()).round_trip_check()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_round_trip_fails_when_the_delete_does_not_stick() -> None:
    with pytest.raises(PaError) as caught:
        SecretStore(StickyBackend()).round_trip_check()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "delete" in str(caught.value)


def test_backend_errors_become_typed_errors_without_the_secret() -> None:
    store = SecretStore(BrokenBackend())
    with pytest.raises(PaError) as caught:
        store.set("token", MARKER)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert MARKER not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__

    with pytest.raises(PaError) as round_trip:
        store.round_trip_check()
    # The random throwaway value is also kept out of the error text.
    assert "cannot store" not in str(round_trip.value)


def test_values_never_appear_in_repr_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    backend = MemoryBackend()
    store = SecretStore(backend)
    with caplog.at_level(logging.DEBUG):
        store.set("token", MARKER)
        store.get("token")
        store.round_trip_check()
    assert MARKER not in repr(store)
    assert MARKER not in str(store)
    assert MARKER not in caplog.text
    assert "MemoryBackend" in repr(store)


def test_empty_secret_names_are_refused() -> None:
    with pytest.raises(PaError) as caught:
        SecretStore(MemoryBackend()).get("")
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- 5. Runtime factory: Windows Credential Manager only ----------------------------------------


@pytest.fixture
def no_keyring_discovery(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any call into keyring's backend discovery (chainer, file or plaintext fallbacks) is a bug."""
    touched: list[str] = []

    def forbid(name: str) -> Callable[..., None]:
        def inner(*args: object, **kwargs: object) -> None:
            touched.append(name)
            raise AssertionError(f"keyring.{name} must not be called")

        return inner

    for name in ("get_keyring", "set_keyring", "get_password", "set_password"):
        monkeypatch.setattr(keyring, name, forbid(name))
    return touched


def test_factory_refuses_a_non_windows_platform(
    monkeypatch: pytest.MonkeyPatch, no_keyring_discovery: list[str]
) -> None:
    constructed: list[str] = []

    def build() -> MemoryBackend:
        constructed.append("built")
        return MemoryBackend()

    monkeypatch.setattr(secrets_module, "_platform", lambda: "linux")
    monkeypatch.setattr(secrets_module, "_new_winvault_backend", build)
    with pytest.raises(PaError) as caught:
        open_windows_secret_store()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "windows" in str(caught.value).lower()
    assert constructed == []
    assert no_keyring_discovery == []


def test_factory_refuses_a_non_viable_backend_and_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, no_keyring_discovery: list[str]
) -> None:
    class NotViable(MemoryBackend):
        viable = False

    monkeypatch.setattr(secrets_module, "_platform", lambda: "win32")
    monkeypatch.setattr(secrets_module, "_new_winvault_backend", NotViable)
    with pytest.raises(PaError) as caught:
        open_windows_secret_store()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "viable" in str(caught.value)
    assert no_keyring_discovery == []


def test_factory_returns_a_store_over_the_winvault_backend_it_built(
    monkeypatch: pytest.MonkeyPatch, no_keyring_discovery: list[str]
) -> None:
    backend = MemoryBackend()
    monkeypatch.setattr(secrets_module, "_platform", lambda: "win32")
    monkeypatch.setattr(secrets_module, "_new_winvault_backend", lambda: backend)
    store = open_windows_secret_store()
    store.round_trip_check()
    assert backend.calls  # the injected instance was used, not a discovered one
    assert no_keyring_discovery == []


def test_the_real_backend_is_constructed_directly_not_discovered() -> None:
    # Construction is side-effect free; nothing is read from or written to the Credential Manager.
    from keyring.backends.Windows import WinVaultKeyring

    assert type(secrets_module._new_winvault_backend()) is WinVaultKeyring


def test_personal_mode_keeps_the_personal_name_on_any_data_dir(tmp_path: Path) -> None:
    assert service_name_for(default_data_dir()) == SERVICE_NAME
    assert service_name_for(tmp_path / "encrypted-volume") == SERVICE_NAME


def test_fixture_and_demo_instances_get_their_own_stable_namespace_per_dir(
    tmp_path: Path,
) -> None:
    fixture = service_name_for(tmp_path / "dev", RuntimeMode.FIXTURE)
    assert fixture != SERVICE_NAME
    assert fixture.startswith(SERVICE_NAME + "-")
    assert fixture == service_name_for(tmp_path / "dev", RuntimeMode.FIXTURE)  # stable
    assert fixture != service_name_for(tmp_path / "other", RuntimeMode.FIXTURE)
    assert service_name_for(default_data_dir(), RuntimeMode.FIXTURE) != SERVICE_NAME


def test_a_fixture_instance_cannot_see_the_personal_entries(tmp_path: Path) -> None:
    backend = MemoryBackend()
    personal = SecretStore(backend, service_name_for(tmp_path / "volume"))
    dev = SecretStore(backend, service_name_for(tmp_path / "dev", RuntimeMode.FIXTURE))
    personal.set("telegram_token", MARKER)
    assert dev.get("telegram_token") is None
    dev.set("telegram_token", "dev-value")
    assert personal.get("telegram_token") == MARKER
    assert ("personal-assistant-agent", "telegram_token") in backend.items  # old name, no migration


def test_the_factory_follows_the_data_dir_the_settings_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend = MemoryBackend()
    monkeypatch.setattr(secrets_module, "_platform", lambda: "win32")
    monkeypatch.setattr(secrets_module, "_new_winvault_backend", lambda: backend)
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "dev"))
    monkeypatch.setenv("PA_MODE", "fixture")
    open_windows_secret_store().set("k", "v")
    assert list(backend.items) == [(service_name_for(tmp_path / "dev", RuntimeMode.FIXTURE), "k")]
