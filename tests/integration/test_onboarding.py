"""D3.14 part A acceptance: `john setup`, `john connect`, the owner alias, the `/status` runtime
line and the setup guide. Everything is synthetic: the keyring is in memory, the provider names the
account from a table, and no test reaches a network or the owner's data directory.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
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
from pa.app import RuntimeSeams, _runtime_parts, build_parser
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import OwnerChannelConfig
from pa.channel.telegram import (
    BINDING_KEY,
    TOKEN_KEY,
    TelegramBinding,
    TelegramEnvironment,
    TelegramSettings,
    run_telegram_command,
    telegram_connection_id,
)
from pa.connectors.fake_calendar import FakeCalendarApi
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.google_auth import GRANTED_SCOPES_KEY, PRINCIPAL_KEY, check_reconsent_principal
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
from pa.connectors.whatsapp import EXCLUSIONS_FILE_NAME
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.memory.feedback import FeedbackService
from pa.ops.backup import instance_lock
from pa.ops.config import Settings
from pa.ops.deletion_manifest import KEY_SECRET_NAME
from pa.ops.onboarding import (
    ALIAS_FAILURES,
    OnboardingSeams,
    ProductionLinker,
    connect_provider,
    run_onboarding_command,
)
from pa.ops.run_status import MAX_STATUS_BYTES, read_run_status, read_run_view, status_file_path
from pa.ops.runtime import STATUS_FILE_SUFFIX, RuntimeHealth, database_path
from pa.ops.secrets import SecretStore
from pa.ops.sources import (
    GOOGLE_SECRETS,
    TOKEN_HASH_PREFIX,
    GoogleApis,
    google_account_matches,
)
from tests.integration.telegram_support import BOT_ID, TOKEN, USER_ID, FakeTelegram, memory_secrets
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
        synthetic=True,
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


# --- 1. john setup ------------------------------------------------------------------------------


def test_setup_creates_the_database_manifest_identity_and_owner(rig: Rig) -> None:
    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert rig.db.is_file() and rig.db.stat().st_size > 0
    assert rig.db.with_name(rig.db.name + ".instance.id").is_file()  # the instance identity
    assert rig.secrets.get(KEY_SECRET_NAME)  # the deletion manifest's key was made
    assert rows(rig.db, "SELECT owner_id FROM owners") == [(OWNER,)]
    entities = rows(rig.db, "SELECT display_name, kind FROM entities WHERE owner_id = ?", OWNER)
    assert entities == [("Owner", "person")]
    assert "john connect" in out and "john run" in out  # the next steps are printed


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

    assert code == 1 and "john run is running; stop it first" in out


# --- 2. john connect ----------------------------------------------------------------------------


def test_connect_gmail_without_consent_is_refused_and_registers_nothing(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, secrets=memory_secrets())  # a keyring with no Google entries
    set_up(rig)

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "no Google consent" in out
    assert rig.principals.asked == []  # the provider was never asked
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_connect_before_setup_says_to_run_setup(rig: Rig) -> None:
    code, out = rig.run("connect", "gmail")

    assert code == 1 and "john setup" in out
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
    rig.secrets.set(PRINCIPAL_KEY, OTHER_MAILBOX)

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "different account" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_the_principal_check_ignores_case_and_refuses_a_stranger() -> None:
    check_reconsent_principal("Owner@Example.test", " owner@example.TEST ")
    with pytest.raises(PaError):
        check_reconsent_principal("owner@example.test", "other@example.test")
    with pytest.raises(PaError):
        check_reconsent_principal("", "owner@example.test")  # an empty record proves nothing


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
            whatsapp_bridge=lambda: None,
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

    verified = consented()
    verified.set(PRINCIPAL_KEY, MAILBOX)  # the account `john google consent` verified
    ready = registry_for(verified)
    gmail = ready.build(connection("gmail"))
    assert gmail is not None and gmail.provider == "gmail" and hasattr(gmail, "coverage_start")
    calendar = ready.build(connection("google_calendar"))
    assert calendar is not None and calendar.provider == "google_calendar"
    assert ready.build(connection("whatsapp")) is None  # no bridge and no store

    empty = registry_for(memory_secrets())
    assert empty.build(connection("gmail")) is None
    assert empty.build(connection("google_calendar")) is None
    assert empty.build(connection("telegram")) is None  # the control channel has no slot


# --- WhatsApp: list, exclude, principal --------------------------------------------------------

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


def test_whatsapp_connect_registers_the_account_and_reads_every_chat(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig)

    code, out = rig.run("connect", "whatsapp")

    assert code == 0, out
    assert rows(rig.db, "SELECT provider, provider_principal FROM connections") == [
        ("whatsapp", OWN)
    ]
    assert not (whatsapp_dir(rig.settings.data_dir) / EXCLUSIONS_FILE_NAME).exists()
    assert "every chat is read" in out and "read-only" in out and "owner alias: pending" in out
    _, listed = rig.run("connect", "whatsapp", "--list")
    assert "excluded" not in listed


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


def test_whatsapp_connect_takes_the_account_the_device_recorded_when_the_log_has_two_forms(
    rig: Rig,
) -> None:
    set_up(rig)
    seed_bridge_log(rig, second_own=True)
    folder = whatsapp_dir(rig.settings.data_dir)
    (folder / "own-identity.json").write_text(json.dumps({"senders": [OWN, "snd_lid_form"]}))

    code, out = rig.run("connect", "whatsapp")

    assert code == 0, out
    assert rows(rig.db, "SELECT provider, provider_principal FROM connections") == [
        ("whatsapp", OWN)
    ]


def test_whatsapp_connect_still_refuses_own_forms_that_are_not_the_linked_account(
    rig: Rig,
) -> None:
    set_up(rig)
    seed_bridge_log(rig, own=False, second_own=True)
    folder = whatsapp_dir(rig.settings.data_dir)
    (folder / "own-identity.json").write_text(json.dumps({"senders": [OWN]}))

    code, out = rig.run("connect", "whatsapp")

    assert code == 1 and "more than one own account" in out and "pair again" not in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]


def test_whatsapp_connect_without_a_bridge_log_says_to_pair(rig: Rig) -> None:
    set_up(rig)

    code, out = rig.run("connect", "whatsapp", "--list")

    assert code == 1 and "john whatsapp pair" in out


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
    assert status_rig.reply().startswith("Status \u00b7 not running")


def test_status_shows_runtime_health_while_the_instance_lock_is_held(
    status_rig: StatusRig,
) -> None:
    health = status_rig.health
    health.set_state("running")
    health.ok("triage")
    health.fail("sync:gmail:1", "rate_limited")

    with instance_lock(status_rig.db):  # `john run` holds this for as long as it lives
        reply = status_rig.reply()

    lines = reply.splitlines()
    assert lines[0] == "Status \u00b7 running"
    assert any(line.startswith("\u26a0\ufe0f Gmail: failing (rate_limited x1") for line in lines), (
        reply
    )
    assert len(lines) <= 12


def test_status_calls_a_dead_supervisors_file_stale_and_hides_its_lines(
    status_rig: StatusRig,
) -> None:
    health = status_rig.health
    health.fail("sync:gmail:1", "rate_limited")
    health.set_state("running")  # the process died without writing "stopped"
    (status_rig.db.with_name(status_rig.db.name + ".instance.lock")).write_bytes(b"\0")

    reply = status_rig.reply()  # nobody holds the lock

    assert reply.startswith("Status \u00b7 not running")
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

    assert reply.splitlines()[0].startswith("Status \u00b7 ")
    assert "Sources \u00b7 0 active" in reply and "Tasks \u00b7 0 open" in reply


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
        if in_block and "john " in line:
            tail = line.split("john ", 1)[1].split("#", 1)[0]  # the comment is not an argument
            if tail.strip():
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
        "john doctor --load",
        "john google import-client",
        "john google consent",
        "@botfather",
        "john telegram import-token",
        "john telegram pair",
        "john whatsapp pair",
        "john setup",
        "john connect",
        "john run",
        "/status",
        "/tasks",
        "/why",
        "troubleshooting",
        "john backup create",
        "%localappdata%",
    ):
        assert needle in text, needle


# --- B1: a real provider never connects, or runs, in fixture mode -----------------------------


@pytest.mark.parametrize("provider", ["gmail", "google_calendar", "whatsapp"])
def test_fixture_mode_refuses_to_connect_a_real_provider(tmp_path: Path, provider: str) -> None:
    rig = make_rig(tmp_path)
    set_up(rig)
    rig.seams.synthetic = False  # no test seam: this is what a missed PA_MODE=personal looks like

    code, out = rig.run("connect", provider)

    assert code == 1 and "PA_MODE=personal" in out and "fixture mode" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]
    assert rig.principals.asked == []  # Google was never asked
    if provider == "whatsapp":
        assert rig.run("connect", "whatsapp", "--list")[0] == 1  # not even to list the log


def test_personal_mode_connects_a_real_provider_after_the_storage_gate(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, guard_encrypted=True)
    rig.seams.synthetic = False
    set_up(rig)

    code, out = rig.run("connect", "gmail")

    assert code == 0, out
    assert rows(rig.db, "SELECT provider FROM connections") == [("gmail",)]


def real_registry_state(
    tmp_path: Path, mode: RuntimeMode, google: GoogleApis | None = None
) -> dict[str, bool]:
    parts, _ = _runtime_parts(
        make_settings(tmp_path, mode),
        OWNER,
        RuntimeSeams(secrets=consented(), clock=VirtualClock(START), google=google),
    )
    return {p: parts.registry.configured(p) for p in ("gmail", "google_calendar", "whatsapp")}


def test_pa_run_registers_no_real_provider_factory_in_fixture_mode(tmp_path: Path) -> None:
    state = real_registry_state(tmp_path, RuntimeMode.FIXTURE)

    assert state == {"gmail": False, "google_calendar": False, "whatsapp": False}


def test_pa_run_registers_the_real_factories_in_personal_mode(tmp_path: Path) -> None:
    state = real_registry_state(tmp_path, RuntimeMode.PERSONAL)

    assert state == {"gmail": True, "google_calendar": True, "whatsapp": True}


def test_a_fake_provider_handed_in_by_a_test_is_the_one_way_to_a_fixture_source(
    tmp_path: Path,
) -> None:
    class Fakes:
        def gmail(self) -> FakeGmailApi:
            return FakeGmailApi()

        def calendar(self) -> FakeCalendarApi:
            return FakeCalendarApi()

    state = real_registry_state(tmp_path, RuntimeMode.FIXTURE, Fakes())

    assert state == {"gmail": True, "google_calendar": True, "whatsapp": False}


# --- B2: PA_TELEGRAM_MINIMAL_REPLIES is read from .env, and every guide variable is read -------


def test_the_minimal_replies_setting_is_read_from_the_dotenv_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PA_TELEGRAM_MINIMAL_REPLIES", raising=False)
    assert TelegramSettings().telegram_minimal_replies is False
    (tmp_path / ".env").write_text("PA_TELEGRAM_MINIMAL_REPLIES=true\n", encoding="utf-8")

    assert TelegramSettings().telegram_minimal_replies is True
    monkeypatch.setenv("PA_TELEGRAM_MINIMAL_REPLIES", "false")  # the environment still wins
    assert TelegramSettings().telegram_minimal_replies is False


def test_every_pa_variable_the_guide_names_is_read_from_the_environment_and_dotenv() -> None:
    read: set[str] = set()
    for cls in (Settings, TelegramSettings):
        config = cls.model_config
        assert config.get("env_file") == ".env", cls  # the guide says: put it in .env
        prefix = str(config.get("env_prefix", ""))
        read |= {(prefix + name).upper() for name in cls.model_fields}
    named = set(re.findall(r"\bPA_[A-Z][A-Z_]*\b", guide_text()))
    # Read by the desktop app from its own process environment, not by John AI's settings: the
    # Rust source must really read each one, so the exception cannot outlive the reader.
    desktop = REPO_ROOT / "desktop-app" / "src-tauri" / "src" / "main.rs"
    read_by_desktop = {"PA_JOHN_EXE"}
    for name in read_by_desktop:
        assert f'env::var_os("{name}")' in desktop.read_text(encoding="utf-8"), name

    assert {"PA_MODE", "PA_RUN_OWNER", "PA_DATA_DIR", "PA_TELEGRAM_MINIMAL_REPLIES"} <= named
    assert named - read_by_desktop <= read, sorted(named - read_by_desktop - read)


# --- P1: the credential must still be the connection's account ---------------------------------


def test_a_connection_records_which_credential_was_verified_for_it(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    (connection_id,) = rows(rig.db, "SELECT connection_id FROM connections")[0]

    stored = rig.secrets.get(TOKEN_HASH_PREFIX + str(connection_id))

    assert stored is not None and len(stored) == 64
    assert "synthetic" not in stored  # a hash, never the token


def make_connection(provider: str = "gmail", principal: str = MAILBOX) -> Connection:
    return Connection(
        connection_id=ConnectionId(f"conn_{provider}_check"),
        owner_id=OWNER,
        provider=provider,
        provider_principal=principal,
        state=ConnectionState.ACTIVE,
        generation=1,
    )


def test_the_run_time_account_check(tmp_path: Path) -> None:
    connection = make_connection()
    # Nothing recorded for the connection: nobody verified this credential for it.
    assert google_account_matches(consented(), connection) is False

    # The account `john google consent` verified is the authority, compared without case.
    verified = consented()
    verified.set(PRINCIPAL_KEY, MAILBOX.upper())
    assert google_account_matches(verified, connection) is True
    verified.set(PRINCIPAL_KEY, OTHER_MAILBOX)  # re-consented as another account
    assert google_account_matches(verified, connection) is False

    # Without it, the credential must be the one `john connect` hashed.
    from pa.ops.sources import record_connected_credential

    plain = consented()
    record_connected_credential(plain, connection)
    assert google_account_matches(plain, connection) is True
    plain.set("google_refresh_token", "another-account-token")
    assert google_account_matches(plain, connection) is False


def test_connecting_a_calendar_for_another_account_is_refused_while_gmail_is_connected(
    rig: Rig,
) -> None:
    """One Google credential serves both providers, so a second account cannot hide behind the
    other provider's slot."""
    set_up(rig)
    rig.run("connect", "gmail")
    rig.principals.accounts["google_calendar"] = OTHER_MAILBOX

    code, out = rig.run("connect", "google_calendar")

    assert code == 1 and "different account" in out
    assert rows(rig.db, "SELECT provider FROM connections") == [("gmail",)]


def revoke(rig: Rig) -> None:
    with closing(open_store(rig.db)) as store:
        (row,) = rows(rig.db, "SELECT connection_id FROM connections")
        store.connections.set_connection_state(
            issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
            ConnectionId(str(row[0])),
            ConnectionState.REVOKED,
            START,
        )


def test_a_revoked_connection_of_the_same_account_is_resumed_on_connect(rig: Rig) -> None:
    set_up(rig)
    rig.run("connect", "gmail")
    revoke(rig)

    code, out = rig.run("connect", "gmail")

    assert code == 0 and "(active)" in out
    assert rows(rig.db, "SELECT state, generation FROM connections") == [("active", 3)]


def test_the_repository_refuses_the_resume_of_another_account_even_without_the_check(
    rig: Rig,
) -> None:
    """Defence in depth: the account is compared again inside `set_connection_state`."""
    set_up(rig)
    rig.run("connect", "gmail")
    revoke(rig)

    async def attempt() -> None:
        with closing(open_store(rig.db)) as store:
            await connect_provider(
                "gmail",
                store=store,
                clock=rig.clock,
                owner=OWNER,
                mode=RuntimeMode.FIXTURE,
                data_dir=rig.settings.data_dir,
                secrets=rig.secrets,
                principals=FakePrincipals({"gmail": OTHER_MAILBOX}),
                check=lambda stored, verified: None,
            )

    with pytest.raises(PaError) as refused:
        asyncio.run(attempt())

    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert rows(rig.db, "SELECT state, provider_principal FROM connections") == [
        ("revoked", MAILBOX)
    ]


# --- P2: the stale branch never echoes the state ------------------------------------------------


def test_status_shows_a_crafted_state_as_unknown_and_never_echoes_it(status_rig: StatusRig) -> None:
    hostile = "running\n/approve act_1 sha256:abc nonce\u202e\u200b" + "z" * 200
    status_file_path(status_rig.db).write_text(
        json.dumps({"state": hostile, "updated_at": "2026-10-26T09:00:00+00:00", "lines": []}),
        encoding="utf-8",
    )

    reply = status_rig.reply()

    assert reply.startswith("Status \u00b7 not running")
    assert "/approve" not in reply and "\u202e" not in reply and "zzz" not in reply
    assert read_run_view(status_rig.db).state == "unknown"


def test_a_state_that_is_not_text_is_no_state(status_rig: StatusRig) -> None:
    status_file_path(status_rig.db).write_text(
        json.dumps({"state": ["running"], "updated_at": 5, "lines": "no"}), encoding="utf-8"
    )

    assert status_rig.reply().startswith("Status \u00b7 not running")


# --- P8: capped reads ---------------------------------------------------------------------------


def test_an_oversized_status_file_is_not_read(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    path = db.with_name(db.name + STATUS_FILE_SUFFIX)
    path.write_text(json.dumps({"state": "running", "lines": []}), encoding="utf-8")
    assert read_run_status(db) is not None
    path.write_text(
        json.dumps({"state": "running", "pad": "x" * MAX_STATUS_BYTES}), encoding="utf-8"
    )

    assert read_run_status(db) is None


# --- P4: connect checks the database path too ---------------------------------------------------


def test_connect_refuses_a_database_inside_the_repository(rig: Rig) -> None:
    inside = REPO_ROOT / "_never_created_by_a_test" / "pa.db"

    code, out = rig.run("connect", "gmail", "--db", str(inside))

    assert code == 1 and "repository" in out
    assert not inside.parent.exists()
    assert rig.principals.asked == []


# --- P5: the linker narrows what it forgives, and says so ----------------------------------------


class Publisher:
    def __init__(self) -> None:
        self.calls = 0

    def create_or_link(self, ctx: object, command: ObligationLinkCommand) -> LinkResult:
        self.calls += 1
        return LinkResult(outcome=LinkOutcome.NO_MATCH)


def a_command(connection_id: ConnectionId) -> ObligationLinkCommand:
    return ObligationLinkCommand(
        owner_id=OWNER,
        connection_id=connection_id,
        resource_id="thr_1",
        window_id="win_1",
        intent=LinkIntent.UPSERT,
        kind=ObligationKind.DEADLINE,
        state=ObligationState.ACTIVE,
        tentative=False,
        title="Synthetic task",
        due=TimeWindow(uncertain=True),
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_1"),
                revision="1",
                provider_id="m1",
                span_start=0,
                span_end=1,
                observed_at=START,
            ),
        ),
        requested_at=START,
    )


@pytest.fixture
def linker_rig(rig: Rig) -> Iterator[tuple[ProductionLinker, Publisher, ConnectionId]]:
    set_up(rig)
    rig.run("connect", "gmail")
    store = open_store(rig.db)
    cid = ConnectionId(str(rows(rig.db, "SELECT connection_id FROM connections")[0][0]))
    linker = ProductionLinker(store, rig.clock, OWNER, RuntimeMode.FIXTURE)
    publisher = Publisher()
    linker._publishers[MAILBOX.lower()] = publisher  # type: ignore[assignment]  # pyright: ignore[reportAttributeAccessIssue] - a stand-in publisher
    yield linker, publisher, cid
    store.close()


def fail_with(monkeypatch: pytest.MonkeyPatch, category: ErrorCategory) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise PaError(category, "synthetic failure that names mail.owner@example.test")

    monkeypatch.setattr("pa.ops.onboarding.ensure_owner_alias", refuse)


def test_an_expected_alias_failure_never_blocks_the_obligation_and_is_counted(
    linker_rig: tuple[ProductionLinker, Publisher, ConnectionId], monkeypatch: pytest.MonkeyPatch
) -> None:
    linker, publisher, cid = linker_rig
    fail_with(monkeypatch, ErrorCategory.STALE_REVISION)
    cx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)

    linker.create_or_link(cx, a_command(cid))
    linker.create_or_link(cx, a_command(cid))

    assert publisher.calls == 2  # the obligation went on
    note = linker.issue()
    assert note == "owner alias not confirmed (stale_revision x2); temporal facts wait"
    assert "example.test" not in (note or "")  # no identifier, no message text


def test_an_unexpected_alias_failure_propagates(
    linker_rig: tuple[ProductionLinker, Publisher, ConnectionId], monkeypatch: pytest.MonkeyPatch
) -> None:
    linker, publisher, cid = linker_rig
    fail_with(monkeypatch, ErrorCategory.PERMISSION_DENIED)  # a refused context is a bug
    cx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)

    with pytest.raises(PaError) as raised:
        linker.create_or_link(cx, a_command(cid))

    assert raised.value.category is ErrorCategory.PERMISSION_DENIED
    assert publisher.calls == 0
    assert ErrorCategory.PERMISSION_DENIED not in ALIAS_FAILURES


def test_the_alias_note_clears_once_the_alias_is_confirmed(
    linker_rig: tuple[ProductionLinker, Publisher, ConnectionId],
    monkeypatch: pytest.MonkeyPatch,
    rig: Rig,
) -> None:
    linker, _, cid = linker_rig
    cx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    fail_with(monkeypatch, ErrorCategory.INVALID_INPUT)
    linker.create_or_link(cx, a_command(cid))
    assert linker.issue() is not None
    monkeypatch.undo()

    seed_owner_event(rig, MAILBOX.lower())
    linker.create_or_link(cx, a_command(cid))

    assert linker.issue() is None


# --- P6: deselecting a WhatsApp chat ---------------------------------------------------------


def test_a_whatsapp_chat_can_be_excluded_and_read_again(rig: Rig) -> None:
    set_up(rig)
    seed_bridge_log(rig)
    exclusions = whatsapp_dir(rig.settings.data_dir) / EXCLUSIONS_FILE_NAME

    code, out = rig.run("connect", "whatsapp", "--remove", short_ref(WORK_CHAT))

    assert code == 0 and "1 excluded" in out
    assert json.loads(exclusions.read_text(encoding="utf-8"))["chats"] == [WORK_CHAT]
    _, listed = rig.run("connect", "whatsapp", "--list")
    assert "excluded" in listed.split(short_ref(WORK_CHAT))[1].splitlines()[0]
    assert rig.run("connect", "whatsapp", "--remove", "chat_000000000000")[0] == 1
    assert json.loads(exclusions.read_text(encoding="utf-8"))["chats"] == [WORK_CHAT]

    assert rig.run("connect", "whatsapp", "--chat", short_ref(WORK_CHAT))[0] == 0
    assert json.loads(exclusions.read_text(encoding="utf-8"))["chats"] == []


def test_remove_is_whatsapp_only(rig: Rig) -> None:
    set_up(rig)

    assert rig.run("connect", "gmail", "--remove", "chat_x")[0] == 1


# --- P3: the standalone Telegram runner prunes ----------------------------------------------


def test_the_standalone_telegram_runner_prunes_at_start_and_after_every_batch(
    rig: Rig, tmp_path: Path
) -> None:
    set_up(rig)
    rig.secrets.set(TOKEN_KEY, TOKEN)
    rig.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    assert rig.run("connect", "telegram")[0] == 0
    old = to_text(rig.clock.now() - timedelta(days=31))

    def seed(key: str) -> None:
        with closing(open_store(rig.db)) as store, store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO owner_command_receipts (owner_id, message_key, recorded_at)"
                " VALUES (?, ?, ?)",
                (OWNER, key, old),
            )

    seed("old_before_start")
    fake = FakeTelegram()
    polls: list[int] = []
    at_first_poll: list[str] = []  # recorded here: an assertion inside the hook is retried
    at_second_poll: list[str] = []

    def on_poll(_: FakeTelegram) -> None:
        polls.append(len(polls))
        if polls[-1] == 0:
            at_first_poll.extend(
                str(r[0]) for r in rows(rig.db, "SELECT message_key FROM owner_command_receipts")
            )
            seed("old_during_first_batch")  # something stale appears while the runner is up
        else:
            at_second_poll.extend(
                str(r[0]) for r in rows(rig.db, "SELECT message_key FROM owner_command_receipts")
            )
            raise KeyboardInterrupt

    fake.on_poll = on_poll
    env = TelegramEnvironment(
        data_dir=rig.settings.data_dir,
        mode=RuntimeMode.FIXTURE,
        secrets=rig.secrets,
        transport=fake.transport(),
        clock=rig.clock,
        sleep=lambda _: None,
    )
    args = build_parser().parse_args(
        ["telegram", "run", "--db", str(rig.db), "--owner", str(OWNER)]
    )
    lines: list[str] = []

    assert run_telegram_command(args, lines.append, env) == 0

    assert len(polls) == 2, lines
    assert at_first_poll == []  # pruned at start, before the first poll
    assert at_second_poll == []  # pruned after the first batch
    assert rows(rig.db, "SELECT COUNT(*) FROM owner_command_receipts") == [(0,)]


# --- P7: the guide ----------------------------------------------------------------------------


def test_the_guide_sets_personal_mode_before_any_connect_and_before_doctor() -> None:
    text = guide_text()

    assert "only synthetic data" not in text  # fixture mode is no place for real accounts
    first_connect = text.index("john connect")
    assert text.index("PA_MODE=personal") < first_connect
    assert "before any `john connect`" in text
    assert text.index("PA_MODE=personal") < text.index("\njohn doctor --load\n")  # the step


def test_the_guide_names_no_command_that_does_not_exist() -> None:
    text = guide_text()

    assert "forget the old connection first" not in text
    assert "john forget" in text  # said to be missing, with the manual way out
    assert "section 11" in text


# --- N1: the Calendar adapter checks the account before every fetch, too ----------------------


def test_a_built_calendar_adapter_refuses_to_fetch_once_the_credential_is_another_account(
    tmp_path: Path,
) -> None:
    from typing import cast

    from pa.connectors.fake_calendar import FakeCalendarApi
    from pa.core.models import SyncBatch
    from pa.ops.sources import CredentialMismatch, SourceRegistry, StoreHolder
    from pa.ops.sources import register_real_sources as register

    secrets = consented()
    secrets.set(PRINCIPAL_KEY, MAILBOX)
    calendar = FakeCalendarApi()

    class Apis:
        def gmail(self) -> FakeGmailApi:
            return FakeGmailApi()

        def calendar(self) -> FakeCalendarApi:
            return calendar

    registry = SourceRegistry(make_settings(tmp_path))
    register(
        registry,
        owner=OWNER,
        secrets=secrets,
        google=Apis(),
        holder=StoreHolder(),
        whatsapp_folder=tmp_path / "wa",
    )
    connection = make_connection("google_calendar")
    adapter = registry.build(connection)
    assert adapter is not None and adapter.provider == "google_calendar"  # built under account A
    secrets.set(PRINCIPAL_KEY, OTHER_MAILBOX)  # consent as B while the adapter is held

    with pytest.raises(CredentialMismatch) as refused:
        asyncio.run(adapter.fetch_page(cast(SyncBatch, None), None, None))

    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert calendar.calls == []  # the provider was never asked
    assert OTHER_MAILBOX not in str(refused.value) and MAILBOX not in str(refused.value)


# --- N1: john google consent is refused while john run holds the lock ----------------------------


def test_google_consent_is_refused_while_pa_run_holds_the_instance_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from pa.app import main

    db = tmp_path / "pa.db"

    def must_not_open_a_keyring() -> SecretStore:
        raise AssertionError("consent must be refused before the keyring is touched")

    def must_not_open_a_browser(url: str) -> bool:
        raise AssertionError("consent must be refused before anything is opened")

    monkeypatch.setattr("pa.connectors.google_auth._default_opener", must_not_open_a_browser)
    monkeypatch.setattr("pa.connectors.google_auth._open_store", must_not_open_a_keyring)
    with instance_lock(db):
        assert main(["google", "consent", "--db", str(db), "--owner", str(OWNER)]) == 1
        said = capsys.readouterr().out
        assert "john run is running; stop it first" in said

        # Without --db the default database for PA_DATA_DIR and PA_MODE is the one that counts.
        monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("PA_MODE", "fixture")
        default_db = database_path(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
        with instance_lock(default_db):
            assert main(["google", "consent"]) == 1
        assert "john run is running; stop it first" in capsys.readouterr().out


# --- N2: a consent that lands while the account is being verified records nothing -----------


class SwappingPrincipals(FakePrincipals):
    """A provider that answers for account A while the owner finishes a consent as account B."""

    def __init__(self, secrets: SecretStore) -> None:
        super().__init__()
        self._secrets = secrets

    async def principal(self, provider: str) -> str:
        answer = await super().principal(provider)
        self._secrets.set("google_refresh_token", "account-b-refresh-token")
        return answer


def test_a_credential_replaced_during_verification_registers_and_records_nothing(
    rig: Rig,
) -> None:
    set_up(rig)
    rig.seams.principals = SwappingPrincipals(rig.secrets)

    code, out = rig.run("connect", "gmail")

    assert code == 1 and "changed while the account was being verified" in out
    assert rows(rig.db, "SELECT COUNT(*) FROM connections") == [(0,)]

    # The account was not paired with the other credential: connecting again, with the provider
    # answering normally now, verifies the credential that is stored, and records that one.
    rig.seams.principals = FakePrincipals()
    assert rig.run("connect", "gmail")[0] == 0
    (cid,) = rows(rig.db, "SELECT connection_id FROM connections")[0]
    assert (
        rig.secrets.get(TOKEN_HASH_PREFIX + str(cid))
        == hashlib.sha256(b"account-b-refresh-token").hexdigest()
    )


def test_the_recorded_hash_is_the_hash_of_the_credential_that_was_verified(rig: Rig) -> None:
    set_up(rig)
    token = rig.secrets.get("google_refresh_token")
    assert token is not None

    assert rig.run("connect", "gmail")[0] == 0

    (cid,) = rows(rig.db, "SELECT connection_id FROM connections")[0]
    assert (
        rig.secrets.get(TOKEN_HASH_PREFIX + str(cid)) == hashlib.sha256(token.encode()).hexdigest()
    )


# --- N3: a failed alias confirmation at connect time says why -------------------------------


def test_connect_prints_the_category_when_the_alias_cannot_be_confirmed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(rig)

    def refuse(*args: object, **kwargs: object) -> None:
        raise PaError(ErrorCategory.STALE_REVISION, "synthetic failure naming a message")

    monkeypatch.setattr("pa.ops.onboarding.ensure_owner_alias", refuse)

    code, out = rig.run("connect", "gmail")

    assert code == 0, out
    assert "owner alias: pending" in out and "stale_revision" in out
    assert "synthetic failure" not in out  # the category only, never the message


# --- N5: the guide ---------------------------------------------------------------------------


def test_the_guide_says_remove_does_not_erase_and_consent_needs_pa_run_stopped() -> None:
    text = guide_text()

    assert "Excluding stops future reads" in text and "--forget" in text  # D3.21: not an erasure
    consent_row = next(line for line in text.splitlines() if line.startswith("| `consent expired"))
    assert "Stop `john run` first" in consent_row


# --- D3.18: setup says the mode first and prints real values ------------------------------------


def test_setup_says_the_fixture_mode_on_its_first_line_and_prints_real_values(rig: Rig) -> None:
    code, out = rig.run("setup", "--owner", str(OWNER))

    lines = out.splitlines()
    assert code == 0, out
    assert lines[0] == (
        "Mode: FIXTURE (synthetic data; your accounts will not be used). "
        "Set PA_MODE=personal in .env to use your own accounts."
    )
    assert f"database: {rig.db}" in lines  # the path it actually used, under fixture/
    assert rig.db.parent.name == "fixture"
    steps = [line for line in lines if line.startswith(("next:", "then:"))]
    assert any("set PA_MODE=personal in .env" in line for line in steps)
    pair = next(line for line in steps if "john telegram pair" in line)
    assert f"--db {rig.db}" in pair and f"--owner {OWNER}" in pair
    assert f"john run --db {rig.db} --owner {OWNER}" in out
    assert "<" not in out and ">" not in out  # no placeholder survives


def test_setup_says_the_personal_mode_on_its_first_line(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, guard_encrypted=True)

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert out.splitlines()[0].startswith("Mode: PERSONAL (your own accounts")
    assert f"database: {rig.db}" in out and "set PA_MODE=personal" not in out


def test_setup_quotes_a_database_path_that_contains_a_space(tmp_path: Path) -> None:
    rig = make_rig(tmp_path / "with space")

    code, out = rig.run("setup", "--owner", str(OWNER))

    assert code == 0, out
    assert f'--db "{rig.db}"' in out  # copy and paste works in PowerShell


def test_the_minimal_replies_setting_is_read_from_the_data_directory_env_from_any_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    elsewhere = tmp_path / "elsewhere"
    data.mkdir()
    elsewhere.mkdir()
    (data / ".env").write_text("PA_TELEGRAM_MINIMAL_REPLIES=true\n", encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("PA_TELEGRAM_MINIMAL_REPLIES", raising=False)
    monkeypatch.setenv("PA_DATA_DIR", str(data))

    assert TelegramSettings().telegram_minimal_replies is True
    (elsewhere / ".env").write_text("PA_TELEGRAM_MINIMAL_REPLIES=false\n", encoding="utf-8")
    assert TelegramSettings().telegram_minimal_replies is False  # the current folder wins
