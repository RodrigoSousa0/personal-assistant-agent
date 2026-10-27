"""D3.14 part A acceptance: `pa setup`, `pa connect`, the owner alias, the `/status` runtime line
and the setup guide. Everything is synthetic: the keyring is in memory, the provider names the
account from a table, and no test reaches a network or the owner's data directory.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from pa.actions.approvals import ApprovalService
from pa.app import build_parser
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import OwnerChannelConfig
from pa.channel.telegram import (
    BINDING_KEY,
    TOKEN_KEY,
    TelegramBinding,
    telegram_connection_id,
)
from pa.connectors.google_auth import GRANTED_SCOPES_KEY
from pa.connectors.neonize_bridge import (
    BridgeLog,
    IdHasher,
    LogKind,
    LogRow,
    Origin,
    TimeSource,
    log_path,
    short_ref,
    whatsapp_dir,
)
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    ConnectionState,
    EventKind,
    OwnerCommand,
    OwnerCommandKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import PaError
from pa.db.store import open_store
from pa.memory.feedback import FeedbackService
from pa.ops.backup import instance_lock
from pa.ops.config import Settings
from pa.ops.deletion_manifest import KEY_SECRET_NAME
from pa.ops.onboarding import OnboardingSeams, check_principal, run_onboarding_command
from pa.ops.run_status import read_run_view, status_file_path
from pa.ops.runtime import RuntimeHealth, database_path
from pa.ops.secrets import SecretStore
from pa.ops.sources import GOOGLE_SECRETS, SELECTION_FILE_NAME
from tests.integration.telegram_support import BOT_ID, TOKEN, USER_ID, memory_secrets
from tests.integration.test_run_supervisor import guard

OWNER = OwnerId("owner_onboard")
START = datetime(2026, 10, 26, 9, tzinfo=UTC)
MAILBOX = "Owner.Name@example.test"  # synthetic; mixed case on purpose
OTHER_MAILBOX = "someone.else@example.test"
REPO_ROOT = Path(__file__).resolve().parents[2]


# --- harness ----------------------------------------------------------------------------------


@dataclass
class FakePrincipals:
    """The provider's own statement of who the stored credential belongs to."""

    accounts: dict[str, str] = field(
        default_factory=lambda: {"gmail": MAILBOX, "google_calendar": MAILBOX}
    )
    asked: list[str] = field(default_factory=list)

    async def principal(self, provider: str) -> str:
        self.asked.append(provider)
        return self.accounts[provider]


def make_settings(tmp_path: Path, mode: RuntimeMode = RuntimeMode.FIXTURE) -> Settings:
    return Settings(_env_file=None, mode=mode, data_dir=tmp_path / "data", run_owner=str(OWNER))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def consented() -> SecretStore:
    secrets = memory_secrets()
    for name in (*GOOGLE_SECRETS, GRANTED_SCOPES_KEY):
        secrets.set(name, "synthetic")
    return secrets


@dataclass
class Rig:
    settings: Settings
    secrets: SecretStore
    principals: FakePrincipals
    clock: VirtualClock
    seams: OnboardingSeams

    @property
    def db(self) -> Path:
        return database_path(self.settings)

    def run(self, *argv: str) -> tuple[int, str]:
        lines: list[str] = []
        args = build_parser().parse_args(list(argv))
        code = run_onboarding_command(args, self.settings, lines.append, self.seams)
        return code, "\n".join(lines)


def make_rig(
    tmp_path: Path,
    *,
    mode: RuntimeMode = RuntimeMode.FIXTURE,
    secrets: SecretStore | None = None,
    guard_encrypted: bool | None = None,
) -> Rig:
    settings = make_settings(tmp_path, mode)
    store = secrets if secrets is not None else consented()
    principals = FakePrincipals()
    clock = VirtualClock(START)
    seams = OnboardingSeams(
        secrets=store,
        principals=principals,
        clock=clock,
        guard=None if guard_encrypted is None else guard(tmp_path, encrypted=guard_encrypted),
    )
    return Rig(settings, store, principals, clock, seams)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path)


def set_up(rig: Rig) -> None:
    assert rig.run("setup", "--owner", str(OWNER))[0] == 0


def rows(db: Path, sql: str, *args: object) -> list[tuple[object, ...]]:
    with closing(open_store(db)) as store, store.db.reader() as conn:
        return [tuple(row) for row in conn.execute(sql, args).fetchall()]


# --- 1. pa setup ------------------------------------------------------------------------------


def test_setup_creates_the_database_manifest_identity_and_owner(rig: Rig) -> None:
    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert rig.db.is_file() and rig.db.stat().st_size > 0
    assert rig.db.with_name(rig.db.name + ".instance.id").is_file()  # the instance identity
    assert rig.secrets.get(KEY_SECRET_NAME)  # the deletion manifest's key was made
    assert rows(rig.db, "SELECT owner_id FROM owners") == [(OWNER,)]
    entities = rows(rig.db, "SELECT display_name, kind FROM entities WHERE owner_id = ?", OWNER)
    assert entities == [("Owner", "person")]
    assert "pa connect" in out and "pa run" in out  # the next steps are printed


def test_setup_is_idempotent_and_keeps_the_same_owner_entity(rig: Rig) -> None:
    set_up(rig)
    first = rows(rig.db, "SELECT entity_id FROM entities")
    identity = rig.db.with_name(rig.db.name + ".instance.id").read_text(encoding="utf-8")

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert rows(rig.db, "SELECT entity_id FROM entities") == first  # no second owner entity
    assert rows(rig.db, "SELECT COUNT(*) FROM owners") == [(1,)]
    assert rig.db.with_name(rig.db.name + ".instance.id").read_text(encoding="utf-8") == identity
    assert "kept" in out


def test_setup_refuses_a_data_directory_inside_the_repository(tmp_path: Path) -> None:
    inside = REPO_ROOT / "_never_created_by_a_test"
    rig = make_rig(tmp_path)
    rig.settings = Settings(_env_file=None, mode=RuntimeMode.FIXTURE, data_dir=inside)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 1
    assert "repository" in out
    assert not inside.exists()  # refused before anything was created
    assert rig.secrets.get(KEY_SECRET_NAME) is None


def test_setup_in_personal_mode_refuses_when_a_storage_check_fails(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, guard_encrypted=False)

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 1
    assert "personal mode refused" in out and "volume_encryption" in out
    assert not rig.db.exists()  # no database, no lock file, no manifest key
    assert not rig.db.with_name(rig.db.name + ".instance.lock").exists()
    assert rig.secrets.get(KEY_SECRET_NAME) is None


def test_setup_in_personal_mode_succeeds_when_every_check_passes(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, guard_encrypted=True)

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert rig.db == rig.settings.data_dir / "pa.db" and rig.db.is_file()


def test_setup_is_refused_while_pa_run_holds_the_instance_lock(rig: Rig) -> None:
    set_up(rig)

    with instance_lock(rig.db):
        code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 1 and "pa run is active" in out


# --- 2. pa connect ----------------------------------------------------------------------------


def test_connect_gmail_without_consent_is_refused_and_registers_nothing(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, secrets=memory_secrets())  # a keyring with no Google entries
    set_up(rig)

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "no Google consent" in out
    assert rig.principals.asked == []  # the provider was never asked
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_connect_before_setup_says_to_run_setup(rig: Rig) -> None:
    code, out = rig.run("connect", "gmail")

    assert code == 1 and "pa setup" in out
    assert not rig.db.exists()


def test_connect_gmail_registers_the_account_the_provider_named(rig: Rig) -> None:
    set_up(rig)

    code, out = rig.run("connect", "gmail")

    assert code == 0, out
    found = rows(rig.db, "SELECT provider, provider_principal, state FROM connections")
    assert found == [("gmail", MAILBOX, "active")]
    assert MAILBOX not in out and "O***@e***.test" in out  # the account is masked on screen
    assert "owner alias: pending" in out  # no owner-authored message has synced yet


def test_connect_is_idempotent(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")

    code, out = rig.run("connect", "gmail")

    assert code == 0 and "already registered" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(1,)]


def test_connect_calendar_has_no_authored_events_so_no_alias(rig: Rig) -> None:
    set_up(rig)

    code, out = rig.run("connect", "google_calendar")

    assert code == 0, out
    assert rows(rig.db, "SELECT provider FROM connections") == [("google_calendar",)]
    assert "owner alias: not_applicable" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM identity_aliases") == [(0,)]


def test_connect_refuses_a_different_account_while_another_is_connected(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    rig.principals.accounts["gmail"] = OTHER_MAILBOX

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "different account" in out
    assert OTHER_MAILBOX not in out and MAILBOX not in out  # no address in the refusal
    assert rows(rig.db, "SELECT provider_principal FROM connections") == [(MAILBOX,)]


def test_connect_refuses_an_account_other_than_the_one_consent_recorded(rig: Rig) -> None:
    """D2.9 records the consenting account beside the credential; a connect that finds another
    account behind the credential is refused even when no connection exists yet."""
    set_up(rig)
    rig.secrets.set("google_principal", OTHER_MAILBOX)

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "different account" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_the_principal_check_ignores_case_and_refuses_a_stranger() -> None:
    check_principal("Owner@Example.test", " owner@example.TEST ")
    with pytest.raises(PaError):
        check_principal("owner@example.test", "other@example.test")
    with pytest.raises(PaError):
        check_principal("", "owner@example.test")  # an empty record proves nothing


def test_a_forgotten_connection_is_history_and_a_new_one_gets_its_own_id(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    (old,) = rows(rig.db, "SELECT connection_id FROM connections")
    with closing(open_store(rig.db)) as store:
        store.connections.set_connection_state(
            issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
            ConnectionId(str(old[0])),
            ConnectionState.FORGOTTEN,
            START,
        )

    code, out = rig.run("connect", "gmail")

    assert code == 0, out
    found = rows(rig.db, "SELECT connection_id, state FROM connections ORDER BY connection_id")
    assert len(found) == 2 and {state for _, state in found} == {"forgotten", "active"}
    assert len({cid for cid, _ in found}) == 2


def seed_owner_event(rig: Rig, handle: str, *, text: str = "Synthetic note to self.") -> None:
    """A retained event authored by `handle` on the owner's Gmail connection: the evidence an
    alias needs. Written the way the Gmail adapter would (author set, principal matching)."""
    with closing(open_store(rig.db)) as store:
        cx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        connection = store.connections.get_connection(
            cx, ConnectionId(str(rows(rig.db, "SELECT connection_id FROM connections")[0][0]))
        )
        assert connection is not None
        store.events.record_source_event(
            cx,
            SourceEvent(
                event_id=EventId("evt_alias_seed"),
                owner_id=OWNER,
                connection_id=connection.connection_id,
                connection_generation=connection.generation,
                provider_id="msg_alias_seed",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.EMAIL,
                provider_principal=connection.provider_principal,
                resource_id="thr_alias_seed",
                author_handle=handle,
                observed_at=START,
                content_hash=content_hash(text),
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=START,
                ),
            ),
            text,
        )


def test_the_alias_is_confirmed_once_an_owner_authored_message_exists(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    assert rows(rig.db, "SELECT COUNT(*) FROM identity_aliases") == [(0,)]

    seed_owner_event(rig, MAILBOX.lower())  # the adapter reports the author lower-cased
    code, out = rig.run("connect", "gmail")

    assert code == 0 and "owner alias: confirmed" in out
    (alias,) = rows(rig.db, "SELECT handle, entity_id FROM identity_aliases")
    assert alias[0] == MAILBOX.lower()
    (owner_entity,) = rows(rig.db, "SELECT entity_id FROM entities WHERE kind = 'person'")
    assert alias[1] == owner_entity[0]


def test_a_message_by_someone_else_never_confirms_the_owner_alias(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    seed_owner_event(rig, OTHER_MAILBOX)  # authored by another sender

    code, out = rig.run("connect", "gmail")

    assert code == 0 and "owner alias: pending" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM identity_aliases") == [(0,)]


def test_connect_telegram_needs_a_pairing(rig: Rig) -> None:
    set_up(rig)

    code, out = rig.run("connect", "telegram")

    assert code == 1 and "not paired" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_connect_telegram_confirms_the_pairing_and_is_never_a_source(rig: Rig) -> None:
    set_up(rig)
    rig.secrets.set(TOKEN_KEY, TOKEN)
    rig.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())

    code, out = rig.run("connect", "telegram")

    assert code == 0, out
    assert rows(rig.db, "SELECT connection_id, provider, state FROM connections") == [
        (telegram_connection_id(BOT_ID), "telegram", "active")
    ]
    assert str(USER_ID) not in out  # the pairing is shown masked
    assert "never a source" in out
    code, out = rig.run("connect", "telegram")
    assert code == 0 and "already registered" in out


# --- the real Google path, over a mock transport ----------------------------------------------

BEARER = "synthetic-access-token"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
)


class MockGoogle:
    """Plays Google: a token endpoint, Gmail's profile and the primary calendar's own ID."""

    def __init__(self, account: str = MAILBOX) -> None:
        self.account = account
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "oauth2.googleapis.com":
            return httpx.Response(
                200, json={"access_token": BEARER, "expires_in": 3599, "scope": " ".join(SCOPES)}
            )
        assert request.headers["authorization"] == f"Bearer {BEARER}"
        if host == "gmail.googleapis.com" and path.endswith("/users/me/profile"):
            return httpx.Response(200, json={"emailAddress": self.account, "historyId": "10"})
        if host == "www.googleapis.com" and path.endswith("/calendars/primary"):
            return httpx.Response(200, json={"id": self.account})
        raise AssertionError(f"unexpected request {request.method} {request.url.host}{path}")


def test_connect_asks_google_who_the_credential_is_for_over_the_real_client(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    google = MockGoogle()
    rig.seams.principals = None  # the production path: Gmail's profile, the calendar's own ID
    rig.seams.transport = httpx.MockTransport(google)
    set_up(rig)
    rig.secrets.set(GRANTED_SCOPES_KEY, " ".join(SCOPES))

    assert rig.run("connect", "gmail")[0] == 0
    assert rig.run("connect", "google_calendar")[0] == 0

    assert rows(
        rig.db, "SELECT provider, provider_principal FROM connections ORDER BY provider"
    ) == [
        ("gmail", MAILBOX),
        ("google_calendar", MAILBOX),
    ]
    paths = [(r.url.host, r.url.path.rsplit("/", 1)[-1]) for r in google.requests]
    assert ("gmail.googleapis.com", "profile") in paths and (
        "www.googleapis.com",
        "primary",
    ) in paths
    assert {r.method for r in google.requests} == {"GET", "POST"}  # token refresh and two reads


def test_a_credential_that_belongs_to_another_account_is_refused_over_the_real_client(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path)
    google = MockGoogle()
    rig.seams.principals = None
    rig.seams.transport = httpx.MockTransport(google)
    set_up(rig)
    rig.secrets.set(GRANTED_SCOPES_KEY, " ".join(SCOPES))
    assert rig.run("connect", "gmail")[0] == 0
    google.account = OTHER_MAILBOX  # the stored credential now belongs to someone else

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "different account" in out
    assert rows(rig.db, "SELECT provider_principal FROM connections") == [(MAILBOX,)]


def test_the_real_source_registry_builds_adapters_only_from_the_keyring_and_calls_nobody(
    tmp_path: Path,
) -> None:
    """Building is not calling: the Gmail and Calendar adapters exist after consent, with the
    connection's principal, and an empty keyring yields no adapter at all."""
    from pa.connectors.calendar import CalendarAdapter
    from pa.connectors.gmail import GmailAdapter
    from pa.core.models import Connection
    from pa.ops.sources import (
        HttpGoogleApis,
        SourceRegistry,
        StoreHolder,
        register_real_sources,
    )

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("building an adapter must not call a provider")

    def registry_for(secrets: SecretStore) -> SourceRegistry:
        registry = SourceRegistry(make_settings(tmp_path))
        register_real_sources(
            registry,
            owner=OWNER,
            secrets=secrets,
            google=HttpGoogleApis(secrets, transport=httpx.MockTransport(never)),
            holder=StoreHolder(),
            whatsapp_folder=tmp_path / "wa",
        )
        return registry

    def connection(provider: str) -> Connection:
        return Connection(
            connection_id=ConnectionId(f"conn_{provider}_x"),
            owner_id=OWNER,
            provider=provider,
            provider_principal=MAILBOX,
            state=ConnectionState.ACTIVE,
            generation=1,
        )

    ready = registry_for(consented())
    assert isinstance(ready.build(connection("gmail")), GmailAdapter)
    assert isinstance(ready.build(connection("google_calendar")), CalendarAdapter)
    assert ready.build(connection("whatsapp")) is None  # no bridge, no selection, no store

    empty = registry_for(memory_secrets())
    assert empty.build(connection("gmail")) is None
    assert empty.build(connection("google_calendar")) is None
    assert empty.build(connection("telegram")) is None  # the control channel has no slot


# --- WhatsApp: list, select, principal --------------------------------------------------------

HASHER = IdHasher(b"synthetic-key-for-tests-0123456789")
OWN = HASHER.sender("own-jid")
FRIEND = HASHER.sender("friend-jid")
FAMILY_CHAT = HASHER.chat("family-chat")
WORK_CHAT = HASHER.chat("work-chat")


def log_message(
    log: BridgeLog, chat: str, sender: str, n: int, *, from_me: bool, group: bool = False
) -> None:
    log.append(
        LogRow(
            LogKind.MESSAGE,
            Origin.LIVE,
            START,
            chat_ref=chat,
            sender_ref=sender,
            message_ref=HASHER.message(f"m{n}"),
            from_me=from_me,
            forwarded=False,
            has_text=True,
            is_group=group,
            sent_at=START + timedelta(minutes=n),
            time_source=TimeSource.PROVIDER,
        )
    )


def seed_bridge_log(rig: Rig, *, own: bool = True, second_own: bool = False) -> None:
    folder = whatsapp_dir(rig.settings.data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    log = BridgeLog(log_path(rig.settings.data_dir), rig.clock)
    try:
        log_message(log, FAMILY_CHAT, FRIEND, 1, from_me=False)
        log_message(log, FAMILY_CHAT, FRIEND, 2, from_me=False)
        log_message(log, WORK_CHAT, FRIEND, 3, from_me=False, group=True)
        if own:
            log_message(log, FAMILY_CHAT, OWN, 4, from_me=True)
        if second_own:
            log_message(log, FAMILY_CHAT, HASHER.sender("other-own"), 5, from_me=True)
    finally:
        log.close()


def test_whatsapp_list_shows_hashed_references_only(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig)

    code, out = rig.run("connect", "whatsapp", "--list")

    assert code == 0, out
    assert short_ref(FAMILY_CHAT) in out and short_ref(WORK_CHAT) in out
    assert FAMILY_CHAT not in out  # the full reference is not needed to choose
    assert "group" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]  # listing registers nothing


def test_whatsapp_connect_registers_the_account_and_stores_the_selection(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig)

    code, out = rig.run("connect", "whatsapp", "--chat", short_ref(FAMILY_CHAT))

    assert code == 0, out
    assert rows(rig.db, "SELECT provider, provider_principal FROM connections") == [
        ("whatsapp", OWN)
    ]
    selection = whatsapp_dir(rig.settings.data_dir) / SELECTION_FILE_NAME
    assert FAMILY_CHAT in selection.read_text(encoding="utf-8")
    assert WORK_CHAT not in selection.read_text(encoding="utf-8")
    assert "read-only" in out and "owner alias: pending" in out
    _, listed = rig.run("connect", "whatsapp", "--list")
    assert "(selected)" in listed


def test_whatsapp_connect_refuses_a_chat_the_bridge_never_saw(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig)

    code, out = rig.run("connect", "whatsapp", "--chat", "chat_000000000000")

    assert code == 1 and "--list" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_whatsapp_connect_needs_a_message_from_the_owners_own_account(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig, own=False)

    code, out = rig.run("connect", "whatsapp", "--chat", short_ref(FAMILY_CHAT))

    assert code == 1 and "your own account" in out


def test_whatsapp_connect_refuses_two_own_accounts(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig, second_own=True)

    code, out = rig.run("connect", "whatsapp", "--chat", short_ref(FAMILY_CHAT))

    assert code == 1 and "more than one own account" in out


def test_whatsapp_connect_without_a_bridge_log_says_to_pair(rig: Rig) -> None:
    set_up(rig)

    code, out = rig.run("connect", "whatsapp", "--list")

    assert code == 1 and "pa whatsapp pair" in out


def test_list_and_chat_flags_are_whatsapp_only(rig: Rig) -> None:
    set_up(rig)

    assert rig.run("connect", "gmail", "--list")[0] == 1
    assert rig.run("connect", "gmail", "--chat", "chat_x")[0] == 1


# --- 5. /status runtime health ----------------------------------------------------------------


@dataclass
class StatusRig:
    db: Path
    handler: OwnerCommandHandler
    clock: VirtualClock
    health: RuntimeHealth

    def reply(self) -> str:
        command = OwnerCommand(
            owner_id=OWNER,
            kind=OwnerCommandKind.STATUS,
            channel=TrustedChannel.OWNER_CHAT,
            provider_message_id="pm_status",
            received_at=self.clock.now(),
        )
        cx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
        return self.handler.handle(cx, command, self.clock.now()).reply


@pytest.fixture
def status_rig(tmp_path: Path) -> Iterator[StatusRig]:
    db = tmp_path / "pa.db"
    clock = VirtualClock(START)
    with closing(open_store(db)) as store:
        config = OwnerChannelConfig(
            owner_id=OWNER,
            owner_handle="owner_handle",
            control_chat_id="control_chat",
            control_connection_id=ConnectionId("conn_control"),
        )
        handler = OwnerCommandHandler(
            ApprovalService(store),
            OwnerCommandServices(
                store=store,
                feedback=FeedbackService(store, clock),
                channel=config,
                owner_entity=EntityId("entity_x"),
            ),
        )
        yield StatusRig(db, handler, clock, RuntimeHealth(clock, status_file_path(db)))


def test_status_says_nothing_has_run_when_there_is_no_status_file(status_rig: StatusRig) -> None:
    assert "Runtime: not running (no run recorded)" in status_rig.reply()


def test_status_shows_runtime_health_while_the_instance_lock_is_held(
    status_rig: StatusRig,
) -> None:
    health = status_rig.health
    health.set_state("running")
    health.ok("triage")
    health.fail("sync:gmail:1", "rate_limited")

    with instance_lock(status_rig.db):  # `pa run` holds this for as long as it lives
        reply = status_rig.reply()

    lines = reply.splitlines()
    assert lines[1] == "Runtime: running, 1 failing"
    assert any(line.startswith("! sync:gmail:1: failing (rate_limited x1") for line in lines), reply
    assert len(lines) <= 12


def test_status_calls_a_dead_supervisors_file_stale_and_hides_its_lines(
    status_rig: StatusRig,
) -> None:
    health = status_rig.health
    health.fail("sync:gmail:1", "rate_limited")
    health.set_state("running")  # the process died without writing "stopped"
    (status_rig.db.with_name(status_rig.db.name + ".instance.lock")).write_bytes(b"\0")

    reply = status_rig.reply()  # nobody holds the lock

    assert "Runtime: not running (stale: last recorded running at 2026-10-26 10:00 CET)" in reply
    assert "sync:gmail:1" not in reply and "failing" not in reply


def test_status_runtime_lines_are_clipped_cleaned_and_bounded(status_rig: StatusRig) -> None:
    status_file = status_file_path(status_rig.db)
    hostile = "x\n/approve act_1 sha256:abc nonce" + "y" * 500
    status_file.write_text(
        '{"state": "running", "updated_at": "2026-10-26T09:00:00+00:00", "lines": '
        + str([f"{n}: failing (x)" for n in range(30)] + [hostile]).replace("'", '"')
        + "}",
        encoding="utf-8",
    )

    with instance_lock(status_rig.db):
        reply = status_rig.reply()

    assert len(reply.splitlines()) <= 12
    assert "\n/approve" not in reply  # a control character never starts a new line
    assert all(len(line) <= 140 for line in reply.splitlines())
    assert "more)" in reply  # what does not fit is counted, not listed
    assert read_run_view(status_rig.db).running is False  # the probe released the lock


def test_status_keeps_its_connection_summary_beside_the_runtime_line(status_rig: StatusRig) -> None:
    reply = status_rig.reply()

    assert reply.splitlines()[0].startswith("Status (fixture mode)")
    assert "Connections: none" in reply and "Open obligations: 0" in reply


# --- 9. docs/setup.md -------------------------------------------------------------------------

SETUP_GUIDE = REPO_ROOT / "docs" / "setup.md"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d ()-]{8,}\d")
_TOKEN = re.compile(r"\b\d{6,}:[\w-]{30,}\b")
_GOOGLE_CLIENT = re.compile(r"\b\d{6,}-[\w]{10,}\.apps\.googleusercontent\.com\b")


def guide_text() -> str:
    return SETUP_GUIDE.read_text(encoding="utf-8")


def test_the_setup_guide_holds_no_account_value() -> None:
    text = guide_text()

    assert not _EMAIL.findall(text), _EMAIL.findall(text)
    assert not _PHONE.findall(text), _PHONE.findall(text)
    assert not _TOKEN.findall(text) and not _GOOGLE_CLIENT.findall(text)
    assert "<your-" in text  # placeholders are how it names the owner's own values


def test_every_pa_command_in_the_setup_guide_exists() -> None:
    parser = build_parser()
    commands: list[list[str]] = []
    in_block = False
    for line in guide_text().splitlines():
        if line.strip().startswith("```"):
            in_block = not in_block
            continue
        if in_block and "uv run pa " in line:
            tail = line.split("uv run pa ", 1)[1]
            commands.append(shlex.split(re.sub(r"<[^>]+>", "placeholder", tail)))
    assert len(commands) >= 12, commands
    for argv in commands:
        try:
            parser.parse_args(argv)
        except SystemExit as exc:  # argparse exits on an unknown verb, flag or choice
            raise AssertionError(f"`pa {' '.join(argv)}` is not a pa command") from exc


def test_the_setup_guide_covers_the_steps_the_brief_names() -> None:
    text = guide_text().lower()
    for needle in (
        "windows 11",
        "ollama",
        "uv sync --locked",
        "pa doctor --load",
        "pa google import-client",
        "pa google consent",
        "@botfather",
        "pa telegram import-token",
        "pa telegram pair",
        "pa whatsapp pair",
        "pa setup",
        "pa connect",
        "pa run",
        "/status",
        "/tasks",
        "/why",
        "troubleshooting",
        "pa backup create",
        "%localappdata%",
    ):
        assert needle in text, needle
