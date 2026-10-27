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
  check lives in `check_principal`, the one seam D2.9's verified-principal API replaces.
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
import contextlib
import hashlib
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

import httpx

from pa.channel.telegram import load_binding, telegram_connection_id
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.gmail import GMAIL_PROVIDER
from pa.connectors.google_auth import GRANTED_SCOPES_KEY
from pa.connectors.neonize_bridge import BridgeLog, log_path, short_ref, whatsapp_dir
from pa.connectors.whatsapp import WHATSAPP_PROVIDER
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
from pa.ops.runtime import (
    RUN_ACTIVE_MESSAGE,
    InstanceBusy,
    RuntimeParts,
    database_path,
    open_runtime_store,
)
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.sources import GOOGLE_SECRETS, ChatSelection, HttpGoogleApis, SourceRegistry
from pa.ops.storage import StorageGuard, ensure_private_directory

__all__ = [
    "CONNECT_PROVIDERS",
    "OWNER_ENTITY_NAME",
    "AliasState",
    "ConnectResult",
    "ProductionLinker",
    "SetupReport",
    "add_onboarding_subcommands",
    "check_principal",
    "connect_provider",
    "find_owner_entity",
    "owner_handle_for",
    "owner_handles",
    "run_onboarding_command",
    "run_setup",
]

CONNECT_PROVIDERS = (GMAIL_PROVIDER, CALENDAR_PROVIDER, WHATSAPP_PROVIDER, "telegram")
OWNER_ENTITY_NAME = "Owner"
# What D2.9's consent records beside the stored credential (`google_auth.PRINCIPAL_KEY`). Read here
# by name so this slice does not depend on that constant before D2.9 merges; absent until then.
RECORDED_GOOGLE_PRINCIPAL_KEY = "google_principal"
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


def _connections_of(store: Store, owner: OwnerId, provider: str) -> list[Connection]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT * FROM connections WHERE owner_id = ? AND provider = ? ORDER BY connection_id",
            (owner, provider),
        ).fetchall()
    return [connection_from_row(row) for row in rows]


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
            " AND e.retention='retained' AND c.state='active'"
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


class ProductionLinker:
    """The triage linker of `pa run`: `FactPublishingLinker` with the owner's handle on the
    connection a window came from, instead of the bare `ObligationService` (D3.14 item 4).

    One `FactPublishingLinker` is kept per handle because it carries a single handle and a
    deployment has one per connection (a mailbox address, a WhatsApp sender reference). A
    connection with no handle (Calendar) links without facts, as before. Before it publishes, the
    linker tries to confirm the alias if evidence has appeared since `pa connect`; the confirmation
    runs under an owner-channel context issued here, because it completes an owner decision made
    at `pa connect` (this handle is this owner's) and the evidence is a transport fact. A failure
    to confirm never blocks the obligation: it only leaves the fact unpublished."""

    def __init__(self, store: Store, clock: Clock, owner: OwnerId, mode: RuntimeMode) -> None:
        self._store = store
        self._clock = clock
        self._plain = ObligationService(store)
        self._publishers: dict[str, FactPublishingLinker] = {}
        self._alias_ctx = issue_trusted_context(owner, TrustedChannel.CLI, mode)

    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        connection = self._store.connections.get_connection(ctx, command.connection_id)
        handle = None if connection is None else owner_handle_for(connection)
        if connection is None or handle is None:
            return self._plain.create_or_link(ctx, command)
        # Evidence that no longer validates leaves the alias unconfirmed, nothing more.
        with contextlib.suppress(PaError):
            ensure_owner_alias(self._store, self._clock, self._alias_ctx, connection)
        publisher = self._publishers.get(handle)
        if publisher is None:
            publisher = self._publishers[handle] = FactPublishingLinker(
                self._store, self._clock, handle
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


def _same_account(a: str, b: str) -> bool:
    return bool(a.strip()) and a.strip().casefold() == b.strip().casefold()


def check_principal(stored: str, verified: str) -> None:
    """Refuse an account that is not the one on record (D2.9: a different account never reuses a
    connection, its cursors or its aliases). The text names no address.

    This is the one place D2.9's verified-principal API takes over: once `run_consent` verifies the
    account at consent and `set_connection_state(verified_principal=...)` checks it again, this
    function is replaced by (or delegates to) `google_auth.check_reconsent_principal`."""
    if not _same_account(stored, verified):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "this is a different account from the one already connected; forget that connection "
            "and remove its stored credential first, then connect again",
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
    A live connection of another account is refused (`check`); a forgotten one is history."""
    existing = _connections_of(store, ctx.owner_id, provider)
    live = [c for c in existing if c.state is not ConnectionState.FORGOTTEN]
    for connection in live:
        check(connection.provider_principal, principal)
    if live:
        return live[0], False
    connection = Connection(
        connection_id=ConnectionId(
            _new_connection_id(
                provider, ctx.owner_id, principal, {c.connection_id for c in existing}
            )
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
            "no Google consent is stored; run pa google import-client <path> and pa google "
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
    verified = (await principals.principal(provider)).strip()
    if not verified:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the provider did not name the account")
    recorded = secrets.get(RECORDED_GOOGLE_PRINCIPAL_KEY)  # written by D2.9's consent, if any
    if recorded is not None:
        check(recorded, verified)
    connection, created = _register(store, ctx, provider, verified, now, check)
    return connection, created, (f"account {_mask(verified)} (named by the provider)",)


def _scan_own_sender(log: BridgeLog) -> str:
    """The sender reference of the owner's own messages (`from_me`), the handle the WhatsApp
    adapter reports for them. Exactly one is expected; none or several is refused."""
    found: set[str] = set()
    after: int | None = None
    for _ in range(_SCAN_PAGES):
        page = log.read(after, _SCAN_PAGE)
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
    if len(found) > 1:
        raise PaError(
            ErrorCategory.AMBIGUOUS, "the bridge log shows more than one own account; pair again"
        )
    return next(iter(found))


def _whatsapp_chats(log: BridgeLog) -> dict[str, tuple[bool, int]]:
    """chat reference -> (is a group, events logged), busiest first."""
    return {t.chat_ref: (t.is_group, t.total) for t in log.summary().chats}


def list_whatsapp_chats(data_dir: Path) -> tuple[str, ...]:
    """The lines `pa connect whatsapp --list` prints: short reference, kind and count. Hashed
    references only: the log holds no names, numbers or text."""
    log = _open_bridge_log(data_dir)
    try:
        chats = _whatsapp_chats(log)
    finally:
        log.close()
    if not chats:
        return ("the bridge log has seen no chat yet",)
    selected = ChatSelection.read(whatsapp_dir(data_dir)).chats
    return tuple(
        f"{short_ref(ref)}  {'group' if group else 'chat'}  {total} events"
        f"{'  (selected)' if ref in selected else ''}"
        for ref, (group, total) in chats.items()
    )


def _open_bridge_log(data_dir: Path) -> BridgeLog:
    path = log_path(data_dir)
    if not path.is_file():
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "no WhatsApp bridge log; run pa whatsapp pair first"
        )
    return BridgeLog(path)


def _resolve_chats(known: Mapping[str, tuple[bool, int]], wanted: Sequence[str]) -> frozenset[str]:
    chosen: set[str] = set()
    for text in wanted:
        needle = text.strip()
        matches = [ref for ref in known if needle and (ref == needle or short_ref(ref) == needle)]
        if len(matches) != 1:
            raise PaError(
                ErrorCategory.INVALID_INPUT if not matches else ErrorCategory.AMBIGUOUS,
                "a --chat value does not match exactly one chat in the bridge log; "
                "run pa connect whatsapp --list",
            )
        chosen.add(matches[0])
    return frozenset(chosen)


def _connect_whatsapp(
    store: Store, ctx: TrustedContext, now: datetime, data_dir: Path, chats: Sequence[str]
) -> tuple[Connection, bool, tuple[str, ...]]:
    log = _open_bridge_log(data_dir)
    try:
        sender = _scan_own_sender(log)
        selected = _resolve_chats(_whatsapp_chats(log), chats)
    finally:
        log.close()
    connection, created = _register(store, ctx, WHATSAPP_PROVIDER, sender, now, check_principal)
    folder = whatsapp_dir(data_dir)
    keep = ChatSelection.read(folder).chats | selected
    if selected:
        ChatSelection(folder).write(keep)
    detail = (
        f"{len(keep)} chat(s) selected" if keep else "no chat selected yet: pass --chat <ref>",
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
            "Telegram is not paired; run pa telegram import-token and pa telegram pair first",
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
    check: Callable[[str, str], None] = check_principal,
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
        connection, created, detail = _connect_whatsapp(store, ctx, now, data_dir, chats)
    else:
        connection, created, detail = _connect_telegram(store, ctx, now, secrets)
    try:
        alias = ensure_owner_alias(store, clock, ctx, connection)
    except PaError:
        alias = AliasState.PENDING  # evidence that fails validation is no evidence
    return ConnectResult(
        connection.connection_id, provider, created, connection.state, alias, detail
    )


# --- command line -----------------------------------------------------------------------------


def add_onboarding_subcommands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    setup = commands.add_parser(
        "setup",
        help="prepare the data directory, database, manifest and the owner",
        description="Idempotent. Refused while pa run is running. In personal mode the storage "
        "checks of `pa doctor` run first.",
    )
    setup.add_argument("--owner", required=True, help="the owner ID to create (a name you choose)")
    setup.add_argument(
        "--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)"
    )
    connect = commands.add_parser(
        "connect",
        help="register a source or the control channel for the owner",
        description="Gmail and Calendar need `pa google consent`; WhatsApp needs `pa whatsapp "
        "pair`; Telegram needs `pa telegram pair`.",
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


@dataclass(slots=True)
class OnboardingSeams:
    """What a test replaces in the commands; the defaults are the real keyring, Google and clock."""

    secrets: SecretStore | None = None
    principals: PrincipalSource | None = None
    guard: StorageGuard | None = None
    clock: Clock | None = None
    transport: httpx.AsyncBaseTransport | None = None  # Google HTTP, for offline tests


def _next_steps() -> tuple[str, ...]:
    return (
        "next: pa google import-client <path>, then pa google consent (Gmail and Calendar)",
        "next: pa telegram import-token, then pa telegram pair --db <db> --owner <owner>",
        "next: pa connect gmail, pa connect google_calendar, pa connect telegram",
        "then: pa run",
    )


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
        emit(f"pa {args.command}: set PA_RUN_OWNER or pass --owner")
        return 1
    owner = OwnerId(owner_text)
    try:
        secrets = seams.secrets if seams.secrets is not None else open_windows_secret_store()
        parts = RuntimeParts(
            registry=SourceRegistry(settings), secrets=secrets, guard=seams.guard, clock=clock
        )
        if args.command == "setup":
            report = run_setup(settings, parts, owner, db_path=args.db)
            emit(
                f"data directory ready; database {'created' if report.database_created else 'kept'}"
            )
            emit(f"owner {owner}: entity {'created' if report.entity_created else 'kept'}")
            for line in _next_steps():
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
        emit(f"pa {args.command}: the file operation failed ({type(exc).__name__})")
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
    if args.list_chats:
        if provider != WHATSAPP_PROVIDER:
            raise PaError(ErrorCategory.INVALID_INPUT, "--list is for whatsapp only")
        for line in list_whatsapp_chats(settings.data_dir):
            emit(line)
        return 0
    if args.chat and provider != WHATSAPP_PROVIDER:
        raise PaError(ErrorCategory.INVALID_INPUT, "--chat is for whatsapp only")
    target = args.db if args.db is not None else database_path(settings)
    require_outside_repository(settings.data_dir)
    if not target.is_file():
        raise PaError(ErrorCategory.INVALID_INPUT, "no database yet; run pa setup first")
    principals = seams.principals
    apis: HttpGoogleApis | None = None
    if principals is None and provider in (GMAIL_PROVIDER, CALENDAR_PROVIDER):
        apis = HttpGoogleApis(secrets, transport=seams.transport, clock=clock)
        principals = GooglePrincipals(apis)

    async def connect() -> ConnectResult:
        try:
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
    return 0


def _alias_note(alias: AliasState) -> str:
    notes = {
        AliasState.PENDING: " (confirmed when your first own message on it has synced)",
        AliasState.NO_OWNER_ENTITY: " (run pa setup)",
    }
    return notes.get(alias, "")
