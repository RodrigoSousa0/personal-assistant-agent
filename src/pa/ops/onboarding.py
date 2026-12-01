"""`pa setup` and `pa connect`: the owner's first steps, and the production linker (D3.14).

**`pa setup --owner <id>`** makes an empty data directory a working instance: the private data
directory, the database and its deletion manifest (through the same start-up path `pa run` uses,
so personal mode runs `pa doctor`'s storage checks first and refuses on a failure), the instance
identity, the owner and the owner entity. It is idempotent and refuses a data directory inside
the repository. It takes the instance lock, so it is refused while `pa run` is running.

**`pa connect <provider>`** registers one `Connection` per provider the owner picked and records
the owner's own handle on it:

- *Gmail and Calendar* need `pa google consent` first (no consent: refused). The account is the one
  the provider itself names for the stored credential, never a value the owner types. Connecting a
  different account while another one is connected is refused (D2.9's wrong-account rule); the
  check is `google_auth.check_reconsent_principal` (D2.9), and a connection that resumes is
  resumed through `set_connection_state(verified_principal=...)`.
- *WhatsApp* is read-only and needs `pa whatsapp pair`. `--list` shows the chats the bridge saw by
  hashed reference; `--chat` selects them. The account principal is the sender reference the log
  shows on the owner's own messages (`from_me`), which is what the adapter compares against.
- *Telegram* is the control channel. `pa telegram pair` registered it; connect confirms it is
  visible. It is never a source, so it has no owner alias.

**The owner alias.** `FactPublishingLinker` publishes a temporal fact only for an owner entity whose
handle on that connection is *confirmed*, and `IdentityService.confirm_alias` demands evidence:
a retained source event whose author is that handle. A connection that has just been registered has
no events, so the alias is *pending* and is confirmed the first time such an event exists, either
by a later `pa connect` or by `ProductionLinker` at the moment it publishes. The handle is never a
model or source value: it is derived from the connection's verified principal (Gmail: the mailbox
address, which the adapter reports as an author only on a message Gmail labels SENT; WhatsApp: the
sender reference of the account's own messages). Calendar events and the control channel carry no
author, so they have no alias to confirm. For Gmail this means the first owner-authored message must
be in the synced label (a note the owner sends to themselves is in INBOX and SENT).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import httpx

from pa.channel.telegram import load_binding, telegram_connection_id
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.gmail import GMAIL_PROVIDER
from pa.connectors.google_auth import (
    GRANTED_SCOPES_KEY,
    PRINCIPAL_KEY,
    check_reconsent_principal,
)
from pa.connectors.neonize_bridge import BridgeLog, log_path, read_own_identity, whatsapp_dir
from pa.connectors.whatsapp import WHATSAPP_PROVIDER, BridgeError, ChatNames
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    EntityKind,
    EvidenceRef,
    LinkResult,
    ObligationLinkCommand,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import connection_from_row, from_text
from pa.db.store import Store
from pa.ingest.publication import FactPublishingLinker
from pa.memory.identity import IdentityService
from pa.obligations.service import ObligationService
from pa.ops.backup import ensure_outside_repository
from pa.ops.config import Settings
from pa.ops.install import owner_command
from pa.ops.paths import RUN_ACTIVE_MESSAGE, InstanceBusy, database_path
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.sources import (
    GOOGLE_SECRETS,
    HttpGoogleApis,
    SourceRegistry,
    chat_rows,
    credential_digest,
    record_connected_credential,
    render_chat_rows,
    set_chat_excluded,
)
from pa.ops.storage import StorageGuard, ensure_private_directory

if TYPE_CHECKING:  # annotations only: the runtime pulls in the model libraries
    from pa.ops.runtime import RuntimeParts

__all__ = [
    "CONNECT_PROVIDERS",
    "OWNER_ENTITY_NAME",
    "AliasState",
    "ConnectResult",
    "ProductionLinker",
    "SetupReport",
    "add_onboarding_subcommands",
    "connect_provider",
    "find_owner_entity",
    "mode_banner",
    "owner_handle_for",
    "owner_handles",
    "run_onboarding_command",
    "run_setup",
]

CONNECT_PROVIDERS = (GMAIL_PROVIDER, CALENDAR_PROVIDER, WHATSAPP_PROVIDER, "telegram")
OWNER_ENTITY_NAME = "Owner"
# The providers that are real accounts: they are connected and read only in personal mode, after
# the storage gate, and one Google credential in the keyring serves both Google providers.
REAL_PROVIDERS = (GMAIL_PROVIDER, CALENDAR_PROVIDER, WHATSAPP_PROVIDER)
GOOGLE_PROVIDERS = (GMAIL_PROVIDER, CALENDAR_PROVIDER)
_BODY_MAX_CHARS = 16384  # the same bounds `seed_fixture_owner` puts on alias evidence
_BODY_MAX_BYTES = 65536
_SCAN_PAGE = 500
_SCAN_PAGES = 200  # at most 100,000 log rows are read to find the owner's own sender reference
_ID_PREFIX_CHARS = 12


# --- reading what exists ----------------------------------------------------------------------


def find_owner_entity(store: Store, ctx: TrustedContext) -> EntityId | None:
    """The owner's own entity (the one `pa setup` made), or None before setup."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT entity_id FROM entities WHERE owner_id = ? AND kind = ? AND display_name = ?"
            " ORDER BY created_at, entity_id LIMIT 1",
            (ctx.owner_id, EntityKind.PERSON.value, OWNER_ENTITY_NAME),
        ).fetchone()
    return None if row is None else EntityId(row["entity_id"])


def owner_handle_for(connection: Connection) -> str | None:
    """The owner's own handle on `connection`, as the adapter reports it as an event author, or
    None when the provider has no authored events (Calendar) or is not a source (Telegram)."""
    principal = connection.provider_principal.strip()
    if not principal:
        return None
    if connection.provider == GMAIL_PROVIDER:
        return principal.lower()  # `sender_address` lower-cases every author it reports
    if connection.provider == WHATSAPP_PROVIDER:
        return principal
    return None


def owner_handles(store: Store, owner: OwnerId) -> frozenset[str]:
    """Every handle that counts as the owner's own in an active source connection."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT * FROM connections WHERE owner_id = ? AND state = ?",
            (owner, ConnectionState.ACTIVE.value),
        ).fetchall()
    found = (owner_handle_for(connection_from_row(row)) for row in rows)
    return frozenset(handle for handle in found if handle)


# --- the owner alias --------------------------------------------------------------------------


class AliasState(StrEnum):
    CONFIRMED = "confirmed"
    PENDING = "pending"  # no retained event authored by the handle exists yet
    NOT_APPLICABLE = "not_applicable"  # the provider has no authored events
    NO_OWNER_ENTITY = "no_owner_entity"  # `pa setup` has not been run


def _alias_evidence(
    store: Store, ctx: TrustedContext, connection: Connection, handle: str
) -> EvidenceRef | None:
    """The first retained, current event on `connection` authored by `handle` (the same
    conditions `seed_fixture_owner` applies to a fixture's handle), as a one-character span."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT e.event_id,e.provider_id,e.revision,e.observed_at FROM source_events e"
            " JOIN connections c ON c.owner_id=e.owner_id AND c.connection_id=e.connection_id"
            " JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " WHERE e.owner_id=? AND e.connection_id=? AND e.author_handle=?"
            " AND e.retention='retained' AND e.body_ref IS NOT 'dropped' AND c.state='active'"
            " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)"
            " AND c.generation=e.connection_generation"
            " AND c.provider_principal=e.provider_principal"
            " AND length(b.body) BETWEEN 1 AND ? AND length(CAST(b.body AS BLOB))<=?"
            " AND instr(b.body,char(0))=0 ORDER BY e.seq LIMIT 1",
            (ctx.owner_id, connection.connection_id, handle, _BODY_MAX_CHARS, _BODY_MAX_BYTES),
        ).fetchone()
    if row is None:
        return None
    return EvidenceRef(
        source_event_id=EventId(row["event_id"]),
        provider_id=row["provider_id"],
        revision=row["revision"],
        observed_at=from_text(row["observed_at"]),
        span_start=0,
        span_end=1,
    )


def ensure_owner_alias(
    store: Store, clock: Clock, ctx: TrustedContext, connection: Connection
) -> AliasState:
    """Confirm the owner entity's handle on `connection` if evidence for it exists. `ctx` must
    be an owner channel (the CLI); `IdentityService.confirm_alias` refuses anything else."""
    handle = owner_handle_for(connection)
    if handle is None:
        return AliasState.NOT_APPLICABLE
    entity = find_owner_entity(store, ctx)
    if entity is None:
        return AliasState.NO_OWNER_ENTITY
    identities = IdentityService(store, clock)
    existing = identities.resolve_handle(ctx, connection.connection_id, handle)
    if existing is not None and existing.entity_id == entity:
        return AliasState.CONFIRMED
    evidence = _alias_evidence(store, ctx, connection, handle)
    if evidence is None:
        return AliasState.PENDING
    identities.confirm_alias(ctx, entity, connection.connection_id, handle, evidence)
    return AliasState.CONFIRMED


# Why confirming an alias may fail without being a bug: the evidence moved (stale), no longer
# validates (invalid), two entities claim the handle (ambiguous) or the store could not be read.
ALIAS_FAILURES = frozenset(
    {
        ErrorCategory.STALE_REVISION,
        ErrorCategory.INVALID_INPUT,
        ErrorCategory.AMBIGUOUS,
        ErrorCategory.SOURCE_UNAVAILABLE,
    }
)


class ProductionLinker:
    """The triage linker of `pa run`: `FactPublishingLinker` with the owner's handle on the
    connection a window came from, instead of the bare `ObligationService` (D3.14 item 4).

    One `FactPublishingLinker` is kept per handle because it carries a single handle and a
    deployment has one per connection (a mailbox address, a WhatsApp sender reference). A
    connection with no handle (Calendar) links without facts, as before. Before it publishes, the
    linker tries to confirm the alias if evidence has appeared since `pa connect`; the confirmation
    runs under an owner-channel context issued here, because it completes an owner decision made
    at `pa connect` (this handle is this owner's) and the evidence is a transport fact. A failure
    to confirm for an expected reason (`ALIAS_FAILURES`: the evidence changed, no longer validates,
    is ambiguous or cannot be read) never blocks the obligation: it leaves the fact unpublished and
    is counted by category, shown by `issue()` (and so in the health lines) without any identifier.
    Any other failure, a refused context above all, is a bug and propagates."""

    def __init__(self, store: Store, clock: Clock, owner: OwnerId, mode: RuntimeMode) -> None:
        self._store = store
        self._clock = clock
        self._plain = ObligationService(store)
        self._publishers: dict[str, FactPublishingLinker] = {}
        self._alias_ctx = issue_trusted_context(owner, TrustedChannel.CLI, mode)
        self._failures: dict[ErrorCategory, int] = {}

    def issue(self) -> str | None:
        """A content-free note while the last alias confirmation failed, else None."""
        if not self._failures:
            return None
        counts = ", ".join(f"{c.value} x{n}" for c, n in sorted(self._failures.items()))
        return f"owner alias not confirmed ({counts}); temporal facts wait"

    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        connection = self._store.connections.get_connection(ctx, command.connection_id)
        handle = None if connection is None else owner_handle_for(connection)
        if connection is None or handle is None:
            return self._plain.create_or_link(ctx, command)
        try:
            state = ensure_owner_alias(self._store, self._clock, self._alias_ctx, connection)
        except PaError as exc:
            if exc.category not in ALIAS_FAILURES:
                raise
            self._failures[exc.category] = self._failures.get(exc.category, 0) + 1
        else:
            if state is AliasState.CONFIRMED:
                self._failures.clear()
        publisher = self._publishers.get(handle)
        if publisher is None:
            publisher = self._publishers[handle] = FactPublishingLinker(
                self._store,
                self._clock,
                handle,
                slot_subject=lambda ctx: find_owner_entity(self._store, ctx),
            )
        return publisher.create_or_link(ctx, command)


# --- setup ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SetupReport:
    db_path: Path
    owner: OwnerId
    entity: EntityId
    database_created: bool
    entity_created: bool


def require_outside_repository(*folders: Path) -> None:
    """Refuse a folder inside a repository checkout (the repository holds the harness only)."""
    for folder in folders:
        try:
            ensure_outside_repository(folder)
        except PaError:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "the data directory is inside the repository; set PA_DATA_DIR to a folder "
                "outside it",
            ) from None


def run_setup(
    settings: Settings,
    parts: RuntimeParts,
    owner: OwnerId,
    *,
    db_path: Path | None = None,
) -> SetupReport:
    """Make `settings.data_dir` an instance for `owner`. Idempotent: a second run changes nothing.

    Refused before anything is created when the data directory (or the database) would be inside
    the repository. In personal mode the storage checks run inside `open_runtime_store`, before any
    file is touched; only the empty private data directory exists by then. Raises `InstanceBusy`
    while `pa run` holds the instance lock."""
    target = db_path if db_path is not None else database_path(settings)
    require_outside_repository(settings.data_dir, target.parent)
    ensure_private_directory(settings.data_dir)
    existing = target.exists() and target.stat().st_size > 0
    now = parts.clock.now()
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, settings.mode)
    with ExitStack() as stack:
        from pa.ops.runtime import open_runtime_store  # the runtime pulls in the model libraries

        store, _, _ = open_runtime_store(settings, parts, target, stack, now)
        entity = find_owner_entity(store, ctx)
        created = entity is None
        if entity is None:
            entity = (
                IdentityService(store, parts.clock)
                .create_entity(ctx, OWNER_ENTITY_NAME, kind=EntityKind.PERSON)
                .entity_id
            )
    return SetupReport(target, owner, entity, not existing, created)


# --- connect ----------------------------------------------------------------------------------


class PrincipalSource(Protocol):
    """Who the provider says the stored credential belongs to. Production asks Google (Gmail
    `users.getProfile`, the primary calendar's own ID); tests answer from a table."""

    async def principal(self, provider: str) -> str: ...


class GooglePrincipals:
    """The live `PrincipalSource` over the keyring credential (one read-only call each)."""

    def __init__(self, apis: HttpGoogleApis) -> None:
        self._apis = apis

    async def principal(self, provider: str) -> str:
        if provider == GMAIL_PROVIDER:
            return (await self._apis.gmail().get_profile()).email_address
        if provider == CALENDAR_PROVIDER:
            return await self._apis.calendar().get_calendar_id("primary")
        raise PaError(ErrorCategory.INVALID_INPUT, "this provider has no account to look up")


def check_same_whatsapp_account(stored: str, verified: str) -> None:
    """The WhatsApp analogue of D2.9's Google check: the account behind a connection never
    changes. The text names no reference."""
    if not stored.strip() or stored.strip() != verified.strip():
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "the linked WhatsApp account is a different account from the one already connected; "
            "forget that connection first (docs/setup.md, section 11), then connect again",
        )


def _mask(address: str) -> str:
    """`u***@d***.tld`: enough to recognise the account without printing it."""
    local, at, domain = address.strip().partition("@")
    head = local[:1] + "***"
    if not at:
        return head
    tld = domain.rpartition(".")[2] if "." in domain else ""
    return f"{head}@{domain[:1]}***" + (f".{tld}" if tld else "")


@dataclass(frozen=True, slots=True)
class ConnectResult:
    connection_id: ConnectionId
    provider: str
    created: bool
    state: ConnectionState
    alias: AliasState
    detail: tuple[str, ...] = ()
    alias_error: str | None = None  # the category of a failed confirmation, never a message


def _new_connection_id(provider: str, owner: OwnerId, principal: str, taken: set[str]) -> str:
    digest = hashlib.sha256(
        f"{owner}\x1f{provider}\x1f{principal.strip().casefold()}".encode()
    ).hexdigest()[:_ID_PREFIX_CHARS]
    base = f"conn_{provider}_{digest}"
    candidate, number = base, 1
    while candidate in taken:  # a forgotten connection keeps its ID for good
        number += 1
        candidate = f"{base}_{number}"
    return candidate


def _register(
    store: Store,
    ctx: TrustedContext,
    provider: str,
    principal: str,
    now: datetime,
    check: Callable[[str, str], None],
) -> tuple[Connection, bool]:
    """The owner's live connection of `provider` for this account, creating it if there is none.

    A live connection of another account is refused (`check`), across both Google providers
    because one credential serves both. A forgotten one is history. A revoked connection of the
    same account is resumed through `set_connection_state(verified_principal=...)`, which
    compares the account again inside the transaction; a paused one stays paused (that was the
    owner's choice)."""
    group = GOOGLE_PROVIDERS if provider in GOOGLE_PROVIDERS else (provider,)
    everything = [
        c
        for peer in group
        for c in store.connections.list_connections(ctx, provider=peer, include_forgotten=True)
    ]
    for connection in everything:
        if connection.state is not ConnectionState.FORGOTTEN:
            check(connection.provider_principal, principal)
    same = [c for c in everything if c.provider == provider]
    live = [c for c in same if c.state is not ConnectionState.FORGOTTEN]
    if live:
        found = live[0]
        if found.state is ConnectionState.REVOKED:
            found = store.connections.set_connection_state(
                ctx,
                found.connection_id,
                ConnectionState.ACTIVE,
                now,
                expected=ConnectionState.REVOKED,
                verified_principal=principal,
            )
        return found, False
    connection = Connection(
        connection_id=ConnectionId(
            _new_connection_id(provider, ctx.owner_id, principal, {c.connection_id for c in same})
        ),
        owner_id=ctx.owner_id,
        provider=provider,
        provider_principal=principal.strip(),
        state=ConnectionState.ACTIVE,
        generation=1,
    )
    store.connections.register_connection(ctx, connection, now)
    return connection, True


def _require_google_consent(secrets: SecretStore) -> None:
    if any(secrets.get(name) is None for name in (*GOOGLE_SECRETS, GRANTED_SCOPES_KEY)):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "no Google consent is stored; run john google import-client <path> and john google "
            "consent first",
        )


async def _connect_google(
    provider: str,
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    secrets: SecretStore,
    principals: PrincipalSource,
    check: Callable[[str, str], None],
) -> tuple[Connection, bool, tuple[str, ...]]:
    _require_google_consent(secrets)
    # The credential is hashed before the provider names its account and compared after: a
    # consent that finishes in between would otherwise leave this account's name beside another
    # account's token. Nothing is registered or recorded on a difference.
    before = credential_digest(secrets)
    verified = (await principals.principal(provider)).strip()
    if not verified:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the provider did not name the account")
    if credential_digest(secrets) != before:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "the stored Google credential changed while the account was being verified; "
            "run john connect again",
        )
    recorded = secrets.get(PRINCIPAL_KEY)  # the account `pa google consent` verified
    if recorded is not None:
        check(recorded, verified)
    connection, created = _register(store, ctx, provider, verified, now, check)
    # From here on `pa run` syncs this connection only while the credential is this one.
    record_connected_credential(secrets, connection, before)
    return connection, created, (f"account {_mask(verified)} (named by the provider)",)


def _scan_own_sender(log: BridgeLog, own: Sequence[str] = ()) -> str:
    """The sender reference of the owner's own messages (`from_me`), the handle the WhatsApp
    adapter reports for them.

    `own` is the linked device's own identity (phone and LID forms, as sender references, phone
    first) that the bridge recorded. When it is known, an own form in the log that is one of
    those is the owner, whatever other forms the log also holds (older logs mix the phone and LID
    forms of one account); a log with own forms and none of them the device's is refused. Without
    a recorded identity exactly one form is accepted."""
    found: set[str] = set()
    after: int | None = None
    for _ in range(_SCAN_PAGES):
        try:
            page = log.read(after, _SCAN_PAGE)
        except BridgeError as exc:
            # A pruned or unreadable log is the bridge's state, not a crash of the command.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "the WhatsApp bridge log cannot be read; run john whatsapp pair again",
            ) from exc
        if not page.events:
            break
        for event in page.events:
            if event.from_me:
                found.add(event.sender_handle)
        after = page.events[-1].seq
    if not found:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the bridge log has no message from your own account yet; send one from the linked "
            "phone while the bridge runs, then connect again",
        )
    if own:
        matched = [form for form in own if form in found]
        if matched:
            return matched[0]
        raise PaError(
            ErrorCategory.AMBIGUOUS,
            "the bridge log shows more than one own account, and none is the linked WhatsApp "
            "account; the log may come from another phone. Run john whatsapp pair to see the "
            "account that is linked now, and remove the WhatsApp folder in the data directory "
            "to start over with a different phone",
        )
    if len(found) > 1:
        raise PaError(
            ErrorCategory.AMBIGUOUS,
            "the bridge log shows more than one own account and the linked account is not "
            "recorded yet; run john whatsapp pair once (it reconnects without a new QR code and "
            "records which account is yours), then connect again",
        )
    return next(iter(found))


def list_whatsapp_chats(data_dir: Path) -> tuple[str, ...]:
    """The lines `john connect whatsapp --list` and `john sources` print: short reference, the
    chat's name from the local names file ("(no name yet)" when unknown), kind and count, and
    "(excluded)" for a chat the owner said never to read. The log itself holds hashes only."""
    rows = chat_rows(data_dir)
    if not rows:
        return ("the bridge log has seen no chat yet",)
    return render_chat_rows(rows)


def _open_bridge_log(data_dir: Path) -> BridgeLog:
    path = log_path(data_dir)
    if not path.is_file():
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "no WhatsApp bridge log; run john whatsapp pair first"
        )
    return BridgeLog(path)


def _connect_whatsapp(
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    data_dir: Path,
    chats: Sequence[str],
    remove: Sequence[str] = (),
) -> tuple[Connection, bool, tuple[str, ...]]:
    """Register the WhatsApp connection. Every chat is read (AD-31), so `--chat` means "read this
    chat again" (it undoes an exclusion) and `--remove` means "never read this chat"; the same
    toggles are `john sources include|exclude`."""
    log = _open_bridge_log(data_dir)
    try:
        sender = _scan_own_sender(log, read_own_identity(data_dir))
    finally:
        log.close()
    ChatNames(whatsapp_dir(data_dir)).clear_erased()  # a new connection starts names afresh
    for wanted in chats:
        set_chat_excluded(data_dir, wanted, False)
    for wanted in remove:
        set_chat_excluded(data_dir, wanted, True)
    connection, created = _register(
        store, ctx, WHATSAPP_PROVIDER, sender, now, check_same_whatsapp_account
    )
    excluded = sum(1 for row in chat_rows(data_dir) if row.excluded)
    detail = (
        "every chat is read in full; the text is dropped after it was processed "
        "(john sources lists the chats and excludes one)"
        + (f"; {excluded} excluded" if excluded else ""),
        "read-only: nothing is ever sent to a chat",
    )
    return connection, created, detail


def _connect_telegram(
    store: Store, ctx: TrustedContext, now: datetime, secrets: SecretStore
) -> tuple[Connection, bool, tuple[str, ...]]:
    binding = load_binding(secrets)
    if binding is None:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "Telegram is not paired; run john telegram import-token and john telegram pair first",
        )
    connection_id = telegram_connection_id(binding.bot_id)
    found = store.connections.get_connection(ctx, connection_id)
    created = found is None
    if found is None:
        # The pairing wrote the keyring but this database has no row (a new data directory).
        found = Connection(
            connection_id=connection_id,
            owner_id=ctx.owner_id,
            provider="telegram",
            provider_principal=str(binding.bot_id),
            state=ConnectionState.ACTIVE,
            generation=1,
        )
        store.connections.register_connection(ctx, found, now)
    detail = (
        f"paired {binding.masked()}",
        "control channel only: never a source, so it has no owner alias",
    )
    return found, created, detail


async def connect_provider(
    provider: str,
    *,
    store: Store,
    clock: Clock,
    owner: OwnerId,
    mode: RuntimeMode,
    data_dir: Path,
    secrets: SecretStore,
    principals: PrincipalSource | None = None,
    chats: Sequence[str] = (),
    remove: Sequence[str] = (),
    check: Callable[[str, str], None] = check_reconsent_principal,
) -> ConnectResult:
    """Register `provider`'s connection for `owner` and try to confirm the owner alias."""
    if provider not in CONNECT_PROVIDERS:
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown provider")
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, mode)
    now = clock.now()
    if provider in (GMAIL_PROVIDER, CALENDAR_PROVIDER):
        if principals is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no principal source was given")
        connection, created, detail = await _connect_google(
            provider, store, ctx, now, secrets, principals, check
        )
    elif provider == WHATSAPP_PROVIDER:
        connection, created, detail = _connect_whatsapp(store, ctx, now, data_dir, chats, remove)
    else:
        connection, created, detail = _connect_telegram(store, ctx, now, secrets)
    alias_error: str | None = None
    try:
        alias = ensure_owner_alias(store, clock, ctx, connection)
    except PaError as exc:
        alias = AliasState.PENDING  # evidence that fails validation is no evidence
        alias_error = exc.category.value
    return ConnectResult(
        connection.connection_id, provider, created, connection.state, alias, detail, alias_error
    )


# --- command line -----------------------------------------------------------------------------


def add_onboarding_subcommands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    setup = commands.add_parser(
        "setup",
        help="prepare the data directory, database, manifest and the owner",
        description="Idempotent. Refused while john run is running. In personal mode the storage "
        "checks of `john doctor` run first.",
    )
    setup.add_argument("--owner", required=True, help="the owner ID to create (a name you choose)")
    setup.add_argument(
        "--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)"
    )
    connect = commands.add_parser(
        "connect",
        help="register a source or the control channel for the owner",
        description="Gmail and Calendar need `john google consent`; WhatsApp needs `john whatsapp "
        "pair`; Telegram needs `john telegram pair`.",
    )
    connect.add_argument("provider", choices=CONNECT_PROVIDERS)
    connect.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
    connect.add_argument(
        "--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)"
    )
    connect.add_argument(
        "--list", action="store_true", dest="list_chats", help="whatsapp: list the chats seen"
    )
    connect.add_argument(
        "--chat",
        action="append",
        default=[],
        help="whatsapp: a chat reference to read (repeatable)",
    )
    connect.add_argument(
        "--remove",
        action="append",
        default=[],
        help="whatsapp: a chat reference to stop reading (repeatable)",
    )


@dataclass(slots=True)
class OnboardingSeams:
    """What a test replaces in the commands; the defaults are the real keyring, Google and clock."""

    secrets: SecretStore | None = None
    principals: PrincipalSource | None = None
    guard: StorageGuard | None = None
    clock: Clock | None = None
    # Fixture mode refuses real providers (it skips the storage gate); a test that supplies its
    # own fake account sets this to say so.
    synthetic: bool = False
    transport: httpx.AsyncBaseTransport | None = None  # Google HTTP, for offline tests


def mode_banner(mode: RuntimeMode) -> str:
    """The first line `pa setup` and `pa onboard` print: a fixture-mode run uses a different
    database folder and reads no real account, which a missing `.env` hides."""
    if mode is RuntimeMode.FIXTURE:
        return (
            "Mode: FIXTURE (synthetic data; your accounts will not be used). "
            "Set PA_MODE=personal in .env to use your own accounts."
        )
    return "Mode: PERSONAL (your own accounts; the storage checks run first)."


def _quoted(path: Path) -> str:
    text = str(path)
    return f'"{text}"' if " " in text else text


def _next_steps(settings: Settings, db: Path, owner: OwnerId) -> tuple[str, ...]:
    """Real values, no placeholders: the database this run used and the owner it set up."""
    lines: list[str] = []
    if settings.mode is RuntimeMode.FIXTURE:
        lines.append(
            "next: set PA_MODE=personal in .env (or run john onboard) to use your own "
            "accounts; this database is the fixture one"
        )
    lines += [
        "next: john onboard telegram  (token, pairing and connection in one go), or by hand: "
        f"john telegram import-token, then john telegram pair --db {_quoted(db)} "
        f"--owner {owner}",
        "next: john connect gmail, john connect google_calendar (after john google consent; "
        "docs/setup.md section 5.1)",
        f"then: john run --db {_quoted(db)} --owner {owner}",
    ]
    return tuple(lines)


def run_onboarding_command(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    seams: OnboardingSeams | None = None,
) -> int:
    """`pa setup` and `pa connect`. Prints IDs, counts and masked values; never a token, a
    message, a full account or a phone number."""
    seams = seams if seams is not None else OnboardingSeams()
    clock = seams.clock if seams.clock is not None else SystemClock()
    owner_text = args.owner or settings.run_owner
    if not owner_text:
        emit(f"{owner_command(args.command)}: set PA_RUN_OWNER or pass --owner")
        return 1
    owner = OwnerId(owner_text)
    try:
        secrets = seams.secrets if seams.secrets is not None else open_windows_secret_store()
        from pa.ops.runtime import RuntimeParts  # the runtime pulls in the model libraries

        parts = RuntimeParts(
            registry=SourceRegistry(settings), secrets=secrets, guard=seams.guard, clock=clock
        )
        if args.command == "setup":
            emit(mode_banner(settings.mode))
            report = run_setup(settings, parts, owner, db_path=args.db)
            emit(f"database: {report.db_path}")
            emit(
                f"data directory ready; database {'created' if report.database_created else 'kept'}"
            )
            emit(f"owner {owner}: entity {'created' if report.entity_created else 'kept'}")
            for line in _next_steps(settings, report.db_path, owner):
                emit(line)
            return 0
        return _run_connect(args, settings, emit, seams, parts, secrets, clock, owner)
    except InstanceBusy:
        emit(f"{RUN_ACTIVE_MESSAGE}; stop it first")
        return 1
    except PaError as exc:
        emit(f"{exc.category.value}: {exc.failure.message}")
        return 1
    except (OSError, sqlite3.Error) as exc:
        emit(f"{owner_command(args.command)}: the file operation failed ({type(exc).__name__})")
        return 1


def _run_connect(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    seams: OnboardingSeams,
    parts: RuntimeParts,
    secrets: SecretStore,
    clock: Clock,
    owner: OwnerId,
) -> int:
    provider: str = args.provider
    if settings.mode is RuntimeMode.FIXTURE and provider in REAL_PROVIDERS and not seams.synthetic:
        # Fixture mode skips the storage gate (encryption, access control), so real mail or
        # chats would land in an unchecked database. A missed `PA_MODE=personal` must fail here.
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"fixture mode never connects a real {provider} account (it skips the storage "
            "checks); put PA_MODE=personal in .env first, see docs/setup.md",
        )
    if args.list_chats:
        if provider != WHATSAPP_PROVIDER:
            raise PaError(ErrorCategory.INVALID_INPUT, "--list is for whatsapp only")
        for line in list_whatsapp_chats(settings.data_dir):
            emit(line)
        return 0
    if (args.chat or args.remove) and provider != WHATSAPP_PROVIDER:
        raise PaError(ErrorCategory.INVALID_INPUT, "--chat and --remove are for whatsapp only")
    target = args.db if args.db is not None else database_path(settings)
    require_outside_repository(settings.data_dir, target.parent)
    if not target.is_file():
        raise PaError(ErrorCategory.INVALID_INPUT, "no database yet; run john setup first")
    principals = seams.principals
    apis: HttpGoogleApis | None = None
    if principals is None and provider in (GMAIL_PROVIDER, CALENDAR_PROVIDER):
        apis = HttpGoogleApis(secrets, transport=seams.transport, clock=clock)
        principals = GooglePrincipals(apis)

    async def connect() -> ConnectResult:
        try:
            from pa.ops.runtime import open_runtime_store

            with ExitStack() as stack:
                store, _, _ = open_runtime_store(settings, parts, target, stack, clock.now())
                return await connect_provider(
                    provider,
                    store=store,
                    clock=clock,
                    owner=owner,
                    mode=settings.mode,
                    data_dir=settings.data_dir,
                    secrets=secrets,
                    principals=principals,
                    chats=args.chat,
                    remove=args.remove,
                )
        finally:
            if apis is not None:
                await apis.aclose()

    result = asyncio.run(connect())
    emit(
        f"{result.provider}: {'registered' if result.created else 'already registered'} "
        f"{result.connection_id} ({result.state.value})"
    )
    for line in result.detail:
        emit(f"  {line}")
    emit(f"  owner alias: {result.alias.value}{_alias_note(result.alias)}")
    if result.alias_error is not None:
        emit(f"  the alias could not be confirmed now ({result.alias_error}); connect again later")
    return 0


def _alias_note(alias: AliasState) -> str:
    notes = {
        AliasState.PENDING: " (confirmed when your first own message on it has synced)",
        AliasState.NO_OWNER_ENTITY: " (run john setup)",
    }
    return notes.get(alias, "")
