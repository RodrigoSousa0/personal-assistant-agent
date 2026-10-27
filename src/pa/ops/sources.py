"""The source registry: which connection runs which `SourceAdapter` (D3.7; AD-27 item 1).

The supervisor asks the registry, once per active connection, for an adapter. A provider has a
*slot* (a base interval and an optional factory). A slot with no factory means the provider is
known but nothing is configured for it yet: the answer is "no adapter", never an error, so the
rest of `pa run` is unaffected. Factories are trusted code that runs at start-up; a model or a
source can never name one. Real factories read the keyring and return None while a secret is
absent (`requires_secrets`); tests register fakes.

Nothing here talks to a provider. An adapter is only constructed, and only for a connection
that is `active`: a paused, revoked or forgotten connection has no adapter.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta

from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.gmail import GMAIL_PROVIDER
from pa.connectors.whatsapp import WHATSAPP_PROVIDER
from pa.core.models import Connection, ConnectionState
from pa.core.ports import SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.secrets import SecretStore

__all__ = ["KNOWN_PROVIDERS", "SourceFactory", "SourceRegistry", "requires_secrets"]

KNOWN_PROVIDERS = (GMAIL_PROVIDER, CALENDAR_PROVIDER, WHATSAPP_PROVIDER)

# A factory returns None when it cannot build an adapter yet (for example the keyring has no
# token). Raising is for a real fault.
SourceFactory = Callable[[Connection], SourceAdapter | None]


def requires_secrets(
    store: SecretStore, names: Sequence[str], factory: SourceFactory
) -> SourceFactory:
    """Wrap `factory` so it builds only while every named secret is present in the keyring.

    Presence is tested with `SecretStore.get`, which reads the value and discards it at once:
    nothing is kept, logged or passed on, and a missing token reads as "not configured" instead
    of a failure at start-up. (`SecretStore` has no presence-only call.)"""
    wanted = tuple(names)

    def gated(connection: Connection) -> SourceAdapter | None:
        if any(store.get(name) is None for name in wanted):
            return None
        return factory(connection)

    return gated


class SourceRegistry:
    def __init__(self, settings: Settings | None = None) -> None:
        cfg = settings if settings is not None else Settings()
        self._default = timedelta(seconds=cfg.run_default_interval_s)
        self._intervals = {
            GMAIL_PROVIDER: timedelta(seconds=cfg.run_gmail_interval_s),
            CALENDAR_PROVIDER: timedelta(seconds=cfg.run_calendar_interval_s),
            WHATSAPP_PROVIDER: timedelta(seconds=cfg.run_whatsapp_interval_s),
        }
        self._factories: dict[str, SourceFactory] = {}

    def register(self, provider: str, factory: SourceFactory) -> None:
        """Set the factory for `provider` (replacing an earlier one)."""
        if not provider:
            raise PaError(ErrorCategory.INVALID_INPUT, "a source slot needs a provider name")
        self._factories[provider] = factory

    def interval(self, provider: str) -> timedelta:
        """The base interval between two runs of a healthy connection of `provider`."""
        return self._intervals.get(provider, self._default)

    def configured(self, provider: str) -> bool:
        return provider in self._factories

    def slots(self) -> tuple[str, ...]:
        """Every provider with a slot: the known ones plus anything registered."""
        return tuple(sorted({*KNOWN_PROVIDERS, *self._factories}))

    def build(self, connection: Connection) -> SourceAdapter | None:
        """The adapter for `connection`, or None when it is not active, its provider has no
        factory or the factory is not ready. A factory that raises, or returns an adapter for
        another provider, is a `PaError` with fixed text (the original message may name an
        account)."""
        if connection.state is not ConnectionState.ACTIVE:
            return None
        factory = self._factories.get(connection.provider)
        if factory is None:
            return None
        try:
            adapter = factory(connection)
        except PaError:
            raise
        except Exception as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"the {connection.provider} adapter could not be built ({type(exc).__name__})",
            ) from None
        if adapter is not None and adapter.provider != connection.provider:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"the adapter built for a {connection.provider} connection is for another provider",
            )
        return adapter
