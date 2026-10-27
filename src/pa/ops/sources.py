"""The source registry: which connection runs which `SourceAdapter` (D3.7; AD-27 item 1).

The supervisor asks the registry, once per active connection, for an adapter. A provider has a
*slot* (a base interval and an optional factory). A slot with no factory means the provider is
known but nothing is configured for it yet: the answer is "no adapter", never an error, so the
rest of `pa run` is unaffected. Factories are trusted code that runs at start-up; a model or a
source can never name one. Real factories read the keyring and return None while a secret is
absent (`requires_secrets`); tests register fakes.

Nothing here talks to a provider. An adapter is only constructed, and only for a connection
that is `active`: a paused, revoked or forgotten connection has no adapter.

**The real factories (D3.14).** `register_real_sources` fills the Gmail, Calendar and WhatsApp
slots. Gmail and Calendar are built from the keyring through a `GoogleApis` (the production one
makes the HTTP clients lazily, inside the running loop, and owns closing them; tests hand in the
in-memory fakes). A factory is *not ready* (returns None) until the keyring holds the Google client
and a consent, so a fresh install runs, shows the source as not ready and never calls Google. The
adapter's principal is the connection's stored `provider_principal`, which `pa connect` set from
the account the provider itself named.

WhatsApp is read from a `ChatBridge` supplied by a callable and the chat selection the owner made
with `pa connect whatsapp` (hashed chat references, stored beside the bridge log). With no bridge,
no selection or no store the slot is not ready. The WhatsApp bridge that exists today (the Neonize
probe-mode log) stores no message text, so the production bridge supplier answers None until a
text-carrying bridge mode exists; the factory and its tests use the fake bridge.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Protocol

import httpx

from pa.channel.owner_router import StoredSentMessages
from pa.connectors.calendar import CALENDAR_PROVIDER, CalendarAdapter, CalendarApi
from pa.connectors.calendar_http import HttpCalendarApi
from pa.connectors.gmail import GMAIL_PROVIDER, GmailAdapter, GmailApi
from pa.connectors.gmail_http import HttpGmailApi
from pa.connectors.google_auth import (
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    REFRESH_TOKEN_KEY,
    GoogleTokenSource,
    build_google_client,
)
from pa.connectors.whatsapp import WHATSAPP_PROVIDER, ChatBridge, WhatsAppAdapter
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import Connection, ConnectionState
from pa.core.ports import SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.config import Settings
from pa.ops.secrets import SecretStore

__all__ = [
    "GOOGLE_SECRETS",
    "KNOWN_PROVIDERS",
    "SELECTION_FILE_NAME",
    "ChatSelection",
    "GoogleApis",
    "HttpGoogleApis",
    "SourceFactory",
    "SourceRegistry",
    "StoreHolder",
    "register_real_sources",
    "requires_secrets",
]

# What must be in the keyring before a Google source can be built: the client the owner imported
# and the refresh token consent stored. Presence only; the values are never kept here.
GOOGLE_SECRETS = (CLIENT_ID_KEY, CLIENT_SECRET_KEY, REFRESH_TOKEN_KEY)
CALENDAR_ID = "primary"
SELECTION_FILE_NAME = "selected-chats.json"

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


# --- Google -----------------------------------------------------------------------------------


class GoogleApis(Protocol):
    """The two read-only Google APIs a source factory builds adapters over."""

    def gmail(self) -> GmailApi: ...

    def calendar(self) -> CalendarApi: ...


class HttpGoogleApis:
    """The live clients, built from the keyring on first use and closed with `aclose`.

    One `httpx.AsyncClient` and one `GoogleTokenSource` serve both APIs, so a refreshed access
    token is shared. Construction touches nothing; the first `gmail()` or `calendar()` call
    creates the client (inside the running loop, which is where it is used). `transport` is the
    offline test seam."""

    def __init__(
        self,
        secrets: SecretStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._secrets = secrets
        self._transport = transport
        self._clock = clock or SystemClock()
        self._client: httpx.AsyncClient | None = None
        self._tokens: GoogleTokenSource | None = None

    def _parts(self) -> tuple[GoogleTokenSource, httpx.AsyncClient]:
        if self._client is None or self._tokens is None:
            self._client = build_google_client(self._transport)
            self._tokens = GoogleTokenSource(self._secrets, self._client, clock=self._clock)
        return self._tokens, self._client

    def gmail(self) -> HttpGmailApi:
        tokens, client = self._parts()
        return HttpGmailApi(tokens, client)

    def calendar(self) -> HttpCalendarApi:
        tokens, client = self._parts()
        return HttpCalendarApi(tokens, client)

    async def aclose(self) -> None:
        client, self._client, self._tokens = self._client, None, None
        if client is not None:
            await client.aclose()


def _gmail_factory(apis: GoogleApis, clock: Clock) -> SourceFactory:
    def build(connection: Connection) -> SourceAdapter | None:
        return GmailAdapter(
            apis.gmail(),
            owner_id=connection.owner_id,
            connection_id=connection.connection_id,
            mailbox=connection.provider_principal,
            clock=clock,
        )

    return build


def _calendar_factory(apis: GoogleApis, clock: Clock) -> SourceFactory:
    def build(connection: Connection) -> SourceAdapter | None:
        return CalendarAdapter(
            apis.calendar(),
            CALENDAR_ID,
            principal=connection.provider_principal,
            now=clock.now,
        )

    return build


# --- WhatsApp ---------------------------------------------------------------------------------


@dataclass(slots=True)
class StoreHolder:
    """The opened store, handed over by `RuntimeParts.on_store` once it exists. A factory that
    needs the store (the WhatsApp echo lookup) reads it here; until then it is not ready."""

    store: Store | None = None

    def set(self, store: Store) -> None:
        self.store = store


@dataclass(frozen=True, slots=True)
class ChatSelection:
    """The chats the owner chose for WhatsApp, as hashed chat references (never a phone number or
    a name), kept in `<data_dir>/whatsapp/selected-chats.json`. Only `pa connect` writes it."""

    folder: Path
    chats: frozenset[str] = field(default_factory=frozenset)

    @property
    def path(self) -> Path:
        return self.folder / SELECTION_FILE_NAME

    @classmethod
    def read(cls, folder: Path) -> ChatSelection:
        try:
            data = json.loads((folder / SELECTION_FILE_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(folder)
        raw = data.get("chats") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return cls(folder)
        return cls(folder, frozenset(item for item in raw if isinstance(item, str) and item))

    def write(self, chats: frozenset[str]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".partial")
        temporary.write_text(json.dumps({"chats": sorted(chats)}), encoding="utf-8")
        temporary.replace(self.path)


def _whatsapp_factory(
    owner: OwnerId,
    holder: StoreHolder,
    selection_folder: Path,
    bridge: Callable[[], ChatBridge | None],
    clock: Clock,
) -> SourceFactory:
    def build(connection: Connection) -> SourceAdapter | None:
        # Read on every build, so a later `pa connect whatsapp --chat` is picked up when the
        # supervisor next discovers the connection.
        chats = ChatSelection.read(selection_folder).chats
        source = bridge()
        if not chats or source is None or holder.store is None:
            return None
        return WhatsAppAdapter(
            source,
            owner_id=connection.owner_id,
            connection_id=connection.connection_id,
            principal=connection.provider_principal,
            selected_chats=chats,
            sent_messages=StoredSentMessages(holder.store, owner),
            clock=clock,
        )

    return build


def register_real_sources(
    registry: SourceRegistry,
    *,
    owner: OwnerId,
    secrets: SecretStore,
    google: GoogleApis,
    holder: StoreHolder,
    whatsapp_folder: Path,
    whatsapp_bridge: Callable[[], ChatBridge | None] = lambda: None,
    clock: Clock | None = None,
) -> None:
    """Fill the Gmail, Calendar and WhatsApp slots. Gmail and Calendar wait for the keyring
    (`requires_secrets`); a provider the owner has not connected simply has no connection, so
    none of this runs for it. The Telegram connection is the control channel and has no slot."""
    now = clock or SystemClock()
    registry.register(
        GMAIL_PROVIDER, requires_secrets(secrets, GOOGLE_SECRETS, _gmail_factory(google, now))
    )
    registry.register(
        CALENDAR_PROVIDER,
        requires_secrets(secrets, GOOGLE_SECRETS, _calendar_factory(google, now)),
    )
    registry.register(
        WHATSAPP_PROVIDER, _whatsapp_factory(owner, holder, whatsapp_folder, whatsapp_bridge, now)
    )
