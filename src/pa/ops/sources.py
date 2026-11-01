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

import hashlib
import hmac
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
    PRINCIPAL_KEY,
    REFRESH_TOKEN_KEY,
    GoogleTokenSource,
    build_google_client,
    check_reconsent_principal,
)
from pa.connectors.whatsapp import WHATSAPP_PROVIDER, ChatBridge, WhatsAppAdapter
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    CursorExpired,
    ProviderPage,
    SyncBatch,
)
from pa.core.ports import SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.config import Settings
from pa.ops.secrets import SecretStore

__all__ = [
    "GOOGLE_SECRETS",
    "KNOWN_PROVIDERS",
    "MAX_SELECTION_BYTES",
    "SELECTION_FILE_NAME",
    "ChatSelection",
    "CredentialMismatch",
    "GoogleApis",
    "HttpGoogleApis",
    "SourceFactory",
    "SourceRegistry",
    "StoreHolder",
    "credential_digest",
    "google_account_matches",
    "record_connected_credential",
    "register_real_sources",
    "requires_secrets",
]

# What must be in the keyring before a Google source can be built: the client the owner imported
# and the refresh token consent stored. Presence only; the values are never kept here.
GOOGLE_SECRETS = (CLIENT_ID_KEY, CLIENT_SECRET_KEY, REFRESH_TOKEN_KEY)
CALENDAR_ID = "primary"
SELECTION_FILE_NAME = "selected-chats.json"
MAX_SELECTION_BYTES = 64 * 1024  # a damaged or hostile file must not be read whole
# One entry per connection: a SHA-256 of the refresh token that was stored when `pa connect`
# verified the account. The keyring holds a single Google credential for every connection, so
# this is how a connection notices that the credential was replaced by another account's.
TOKEN_HASH_PREFIX = "google_connected_token:"  # noqa: S105  # pragma: allowlist secret  (a keyring name, not a credential)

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


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def credential_digest(secrets: SecretStore) -> str | None:
    """A hash of the stored refresh token (None when there is none), never the token."""
    token = secrets.get(REFRESH_TOKEN_KEY)
    return None if token is None else _token_digest(token)


def record_connected_credential(
    secrets: SecretStore, connection: Connection, digest: str | None = None
) -> None:
    """Remember which stored credential `pa connect` verified for this connection (a hash).
    `digest` is the hash taken *before* the provider was asked who the credential belongs to, so a
    consent that lands in between cannot record another account's token against this one."""
    found = digest if digest is not None else credential_digest(secrets)
    if found is not None:
        secrets.set(TOKEN_HASH_PREFIX + connection.connection_id, found)


def google_account_matches(secrets: SecretStore, connection: Connection) -> bool:
    """Is the stored Google credential still the account this connection was made for?

    The account a consent verified (`PRINCIPAL_KEY`, written by `pa google consent`) is the
    authority when it exists. Without one, the credential must be the one `pa connect` verified
    (the recorded hash); a replaced refresh token then reads as "not ready" until the owner runs
    `pa connect` again, which asks Google who the credential belongs to. Anything missing is a
    mismatch: a connection is never synced on a credential nobody verified for it."""
    recorded = secrets.get(PRINCIPAL_KEY)
    if recorded is not None:
        try:
            check_reconsent_principal(connection.provider_principal, recorded)
        except PaError:
            return False
        return True
    stored = secrets.get(TOKEN_HASH_PREFIX + connection.connection_id)
    token = secrets.get(REFRESH_TOKEN_KEY)
    if stored is None or token is None:
        return False
    return hmac.compare_digest(stored, _token_digest(token))


class CredentialMismatch(PaError):
    """The stored Google credential is no longer the account this connection was made for."""


class _CheckedAdapter:
    """A Google adapter that re-checks the account before every fetch.

    The build-time check is not enough: `GoogleTokenSource` re-reads the refresh token from the
    keyring whenever its access token lapses, so a consent as another account while `pa run` is up
    would otherwise be picked up by an adapter built earlier, and it would read the new account's
    mail from the old account's cursor. Checked before the call, a mismatch fetches nothing and
    stages nothing (the runner abandons the batch on `permission_denied`), so no cursor moves."""

    def __init__(self, inner: SourceAdapter, still_matches: Callable[[], bool]) -> None:
        self._inner = inner
        self._still_matches = still_matches
        self.provider = inner.provider

    def query_fingerprint(self) -> str:
        return self._inner.query_fingerprint()

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        if not self._still_matches():
            raise CredentialMismatch(
                ErrorCategory.PERMISSION_DENIED,
                "the stored Google credential is not this connection's account; stop john run "
                "and run john connect again",
            )
        return await self._inner.fetch_page(batch, token, page)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)  # `coverage_start` and any other read-only extras


def verified_account(secrets: SecretStore, factory: SourceFactory) -> SourceFactory:
    """Wrap a Google factory: it builds only while the credential is the connection's own, and
    the adapter it builds checks that again before every fetch."""

    def gated(connection: Connection) -> SourceAdapter | None:
        if not google_account_matches(secrets, connection):
            return None
        adapter = factory(connection)
        if adapter is None:
            return None
        return _CheckedAdapter(adapter, lambda: google_account_matches(secrets, connection))

    return gated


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
            with (folder / SELECTION_FILE_NAME).open("rb") as stream:
                raw_bytes = stream.read(MAX_SELECTION_BYTES + 1)
            if len(raw_bytes) > MAX_SELECTION_BYTES:
                return cls(folder)  # too large to be ours: no selection
            data = json.loads(raw_bytes.decode("utf-8"))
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
    google: GoogleApis | None,
    holder: StoreHolder,
    whatsapp_folder: Path,
    whatsapp_bridge: Callable[[], ChatBridge | None] | None = None,
    clock: Clock | None = None,
) -> None:
    """Fill the Gmail, Calendar and WhatsApp slots. Gmail and Calendar wait for the keyring
    (`requires_secrets`) and for the credential to be the connection's own account
    (`verified_account`); a provider the owner has not connected simply has no connection, so
    none of this runs for it. The Telegram connection is the control channel and has no slot.

    `google=None` leaves the Google slots unregistered and `whatsapp_bridge=None` leaves the
    WhatsApp slot unregistered: fixture mode passes neither, so a real provider can never be read
    into a database the storage gate has not checked."""
    now = clock or SystemClock()
    if google is not None:
        for provider, factory in (
            (GMAIL_PROVIDER, _gmail_factory(google, now)),
            (CALENDAR_PROVIDER, _calendar_factory(google, now)),
        ):
            registry.register(
                provider,
                requires_secrets(secrets, GOOGLE_SECRETS, verified_account(secrets, factory)),
            )
    if whatsapp_bridge is not None:
        registry.register(
            WHATSAPP_PROVIDER,
            _whatsapp_factory(owner, holder, whatsapp_folder, whatsapp_bridge, now),
        )
