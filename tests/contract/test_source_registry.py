"""D3.7: the source registry maps a connection to a `SourceAdapter` factory.

Contract: a factory runs only for an `active` connection of its own provider, a missing keyring
secret or an unconfigured provider is "no adapter" (not an error), a faulty factory surfaces as a
typed error with fixed text, and the base intervals are the plan's (Gmail 5 min, Calendar 10 min,
WhatsApp 1 min). Synthetic data only; no adapter here touches a provider.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from pa.connectors.fake_provider import FakeProvider
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import Connection, ConnectionState
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.secrets import SecretStore
from pa.ops.sources import KNOWN_PROVIDERS, SourceRegistry, requires_secrets

SECRET_MARKER = "never-in-an-error-3391"  # pragma: allowlist secret


class MemoryBackend:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def connection(
    provider: str = "gmail", state: ConnectionState = ConnectionState.ACTIVE
) -> Connection:
    return Connection(
        connection_id=ConnectionId("conn_registry"),
        owner_id=OwnerId("owner_registry"),
        provider=provider,
        provider_principal="principal_synthetic",
        state=state,
        generation=1,
    )


def fake(provider: str) -> FakeProvider:
    return FakeProvider({}, provider=provider)


def test_the_plan_s_base_intervals_are_the_defaults() -> None:
    registry = SourceRegistry(settings())
    assert registry.interval("gmail") == timedelta(minutes=5)
    assert registry.interval("google_calendar") == timedelta(minutes=10)
    assert registry.interval("whatsapp") == timedelta(minutes=1)
    assert registry.interval("some_other_provider") == timedelta(minutes=5)


def test_intervals_follow_the_settings() -> None:
    registry = SourceRegistry(
        settings(
            run_gmail_interval_s=120,
            run_calendar_interval_s=900,
            run_whatsapp_interval_s=30,
            run_default_interval_s=45,
        )
    )
    assert registry.interval("gmail") == timedelta(seconds=120)
    assert registry.interval("google_calendar") == timedelta(seconds=900)
    assert registry.interval("whatsapp") == timedelta(seconds=30)
    assert registry.interval("unlisted") == timedelta(seconds=45)


def test_every_known_provider_has_a_slot_before_anything_is_registered() -> None:
    registry = SourceRegistry(settings())
    assert set(KNOWN_PROVIDERS) <= set(registry.slots())
    assert not any(registry.configured(p) for p in KNOWN_PROVIDERS)
    # The WhatsApp slot exists so the bridge can be registered later; until then: no adapter.
    assert registry.build(connection("whatsapp")) is None


def test_a_registered_factory_builds_an_adapter_for_an_active_connection() -> None:
    registry = SourceRegistry(settings())
    seen: list[Connection] = []

    def factory(conn: Connection) -> FakeProvider:
        seen.append(conn)
        return fake("gmail")

    registry.register("gmail", factory)

    adapter = registry.build(connection("gmail"))

    assert adapter is not None and adapter.provider == "gmail"
    assert [c.connection_id for c in seen] == [ConnectionId("conn_registry")]
    assert registry.configured("gmail")


@pytest.mark.parametrize(
    "state", [ConnectionState.PAUSED, ConnectionState.REVOKED, ConnectionState.FORGOTTEN]
)
def test_a_connection_that_is_not_active_gets_no_adapter_and_no_factory_call(
    state: ConnectionState,
) -> None:
    registry = SourceRegistry(settings())
    calls: list[str] = []
    registry.register("gmail", lambda c: calls.append("built") or fake("gmail"))

    assert registry.build(connection("gmail", state)) is None
    assert calls == []


def test_a_provider_without_a_factory_is_no_adapter_not_an_error() -> None:
    registry = SourceRegistry(settings())
    registry.register("gmail", lambda c: fake("gmail"))
    assert registry.build(connection("google_calendar")) is None
    assert registry.build(connection("chat_fixture")) is None


def test_a_factory_that_is_not_ready_yields_no_adapter() -> None:
    registry = SourceRegistry(settings())
    registry.register("gmail", lambda c: None)
    assert registry.build(connection("gmail")) is None


def test_a_factory_for_the_wrong_provider_is_refused() -> None:
    registry = SourceRegistry(settings())
    registry.register("gmail", lambda c: fake("whatsapp"))
    with pytest.raises(PaError) as caught:
        registry.build(connection("gmail"))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_factory_fault_is_a_typed_error_that_does_not_echo_its_message() -> None:
    registry = SourceRegistry(settings())

    def broken(conn: Connection) -> FakeProvider:
        raise RuntimeError(f"token {SECRET_MARKER} for someone@example.invalid")

    registry.register("gmail", broken)

    with pytest.raises(PaError) as caught:
        registry.build(connection("gmail"))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert SECRET_MARKER not in str(caught.value) and "example.invalid" not in str(caught.value)
    assert "RuntimeError" in str(caught.value)


def test_requires_secrets_builds_only_while_every_secret_is_present() -> None:
    store = SecretStore(MemoryBackend())
    built: list[str] = []

    def real_factory(conn: Connection) -> FakeProvider:
        built.append(conn.connection_id)
        return fake("gmail")

    registry = SourceRegistry(settings())
    registry.register("gmail", requires_secrets(store, ["google_refresh_token"], real_factory))

    assert registry.build(connection("gmail")) is None  # absent: not configured, not an error
    assert built == []

    store.set("google_refresh_token", "synthetic-value")
    adapter = registry.build(connection("gmail"))
    assert adapter is not None and built == ["conn_registry"]
