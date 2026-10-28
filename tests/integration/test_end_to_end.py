"""D3.14 part A: the assistant end to end, offline, through the real `pa run` supervisor.

The wiring is the production wiring (`pa.app._runtime_parts`): the real source registry with its
Gmail and WhatsApp factories, the real production linker, the real Telegram channel over a fake
Bot API transport. Only the edges are fakes: an in-memory Gmail, a `FunctionModel` for triage, a
scripted Telegram, a fake WhatsApp bridge, an in-memory keyring and a virtual clock. The setup
and connect steps run through `pa setup` and `pa connect` themselves. Synthetic data only.

Part B (after D2.9 and D6.6) adds the approval round trip, the erased-object intake check and the
start-up retraction pass here.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.app import RuntimeSeams, _runtime_parts, build_parser
from pa.channel.telegram import (
    BINDING_KEY,
    TOKEN_KEY,
    TelegramBinding,
    TelegramEnvironment,
    telegram_connection_id,
)
from pa.connectors.fake_calendar import FakeCalendarApi
from pa.connectors.fake_gmail import FAKE_BASE_MS, FakeGmailApi
from pa.connectors.fake_whatsapp import FakeChatBridge
from pa.connectors.google_auth import PRINCIPAL_KEY
from pa.connectors.neonize_bridge import whatsapp_dir
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.codec import from_text
from pa.db.connection import connect
from pa.db.store import open_store
from pa.ops.onboarding import OnboardingSeams, run_onboarding_command
from pa.ops.run_status import read_run_status, read_run_view
from pa.ops.runtime import RuntimeParts, Supervisor, database_path
from pa.ops.secrets import SecretStore
from pa.ops.sources import ChatSelection
from tests.integration.telegram_support import (
    BOT_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    message,
    update,
)
from tests.integration.test_onboarding import FakePrincipals, consented
from tests.integration.test_run_supervisor import VirtualTime, inline, running, settings_for

OWNER = OwnerId("owner_e2e")
START = datetime(2026, 10, 26, 6, 30, tzinfo=UTC)  # Monday 07:30 in Brussels; digest at 08:00
MAILBOX = "owner.name@example.test"
ASK = "Could you send me the signed form by Friday? Thanks, Dana"
REPLY = "Yes, I will send it by Friday."
TITLE = "Send the signed form to Dana"


def ms(moment: datetime) -> int:
    return FAKE_BASE_MS + int((moment - datetime(2026, 10, 14, tzinfo=UTC)).total_seconds() * 1000)


class FakeGoogle:
    def __init__(self, gmail: FakeGmailApi) -> None:
        self._gmail = gmail
        self._calendar = FakeCalendarApi()

    def gmail(self) -> FakeGmailApi:
        return self._gmail

    def calendar(self) -> FakeCalendarApi:
        return self._calendar


def answer(commitment: str, *, kind: str = "deadline", when: str | None = "Friday") -> str:
    return json.dumps(
        dict(
            kind=kind,
            commitment=commitment,
            owner_must_act=commitment != "none",
            when_quote=when,
            destination_quote=None,
            origin_airport_quote=None,
            title=TITLE,
        )
    )


@dataclass
class World:
    vt: VirtualTime
    secrets: SecretStore
    gmail: FakeGmailApi
    fake: FakeTelegram
    prompts: list[str]
    parts: RuntimeParts
    close: Callable[[], Any]
    settings: Any
    updates: int = 0
    _supervisor: Supervisor | None = None

    @property
    def supervisor(self) -> Supervisor:
        """Built on first use: a `Supervisor` creates its events inside the running loop."""
        if self._supervisor is None:
            self._supervisor = Supervisor(
                self.settings, self.parts, owner=OWNER, db_path=database_path(self.settings)
            )
        return self._supervisor

    @property
    def db(self) -> Path:
        return database_path(self.settings)

    def say(self, text: str) -> None:
        """The owner types `text` in the Telegram chat with the bot."""
        self.updates += 1
        when = int(self.vt.clock.now().timestamp())
        self.fake.pending.append(
            update(self.updates, message(self.updates, text, date=when, chat_id=USER_ID))
        )

    def replies(self) -> list[str]:
        return [str(body["text"]) for body in self.fake.sent]

    def query(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        """A read on its own connection: usable while the supervisor runs and after it stopped."""
        with closing(connect(self.db, read_only=True)) as conn:
            return [tuple(row) for row in conn.execute(sql, args).fetchall()]


def build_mailbox() -> FakeGmailApi:
    """An email asking for something by Friday, and the owner's own reply in the same thread (a
    message Gmail labels SENT, so the owner's address is its author)."""
    gmail = FakeGmailApi()
    gmail.add_message(
        "m1",
        subject="Signed form",
        body=ASK,
        from_="Dana Example <dana@example.test>",
        to=(MAILBOX,),
        internal_date_ms=ms(START - timedelta(minutes=70)),
        zone="Europe/Brussels",
    )
    gmail.add_message(
        "m2",
        subject="Re: Signed form",
        body=REPLY,
        from_=f"Owner Name <{MAILBOX}>",
        to=("dana@example.test",),
        labels=("INBOX", "SENT"),
        internal_date_ms=ms(START - timedelta(minutes=65)),
        zone="Europe/Brussels",
    )
    # The fake gives every message its own thread; put the reply in the email's thread.
    stored = gmail._messages
    stored["m2"] = replace(stored["m2"], thread_id=stored["m1"].thread_id)
    return gmail


def prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> tuple[Any, ...]:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "must-stay-empty"))  # nothing leaks there
    settings = settings_for(
        tmp_path,
        run_owner=str(OWNER),
        run_triage_idle_s=20,
        run_outbox_tick_s=60,
        **overrides,
    )
    vt = VirtualTime(START)
    secrets = consented()
    secrets.set(TOKEN_KEY, TOKEN)
    secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    seams = OnboardingSeams(
        secrets=secrets,
        principals=FakePrincipals({"gmail": MAILBOX, "google_calendar": MAILBOX}),
        clock=vt.clock,
        synthetic=True,
    )
    lines: list[str] = []
    for argv in (
        ["setup", "--owner", str(OWNER)],
        ["connect", "telegram"],
    ):
        code = run_onboarding_command(
            build_parser().parse_args(argv), settings, lines.append, seams
        )
        assert code == 0, lines
    return settings, vt, secrets, seams, lines


def start_world(
    settings: Any,
    vt: VirtualTime,
    secrets: SecretStore,
    gmail: FakeGmailApi,
    *,
    bridge: FakeChatBridge | None = None,
    replies: list[str] | None = None,
) -> World:
    fake = FakeTelegram()
    prompts: list[str] = []
    queue = list(replies or [answer("confirmed")])

    def respond(messages: Any, info: Any) -> ModelResponse:
        prompts.append(repr(messages))
        text = queue.pop(0) if len(queue) > 1 else queue[0]
        return ModelResponse(
            parts=[TextPart(text)], usage=RequestUsage(input_tokens=300, output_tokens=60)
        )

    model = FunctionModel(
        respond,
        model_name="synthetic-triage",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )
    env = TelegramEnvironment(
        data_dir=settings.data_dir,
        mode=RuntimeMode.FIXTURE,
        secrets=secrets,
        transport=fake.transport(),
        clock=vt.clock,
        minimal_replies=False,
    )
    parts, close = _runtime_parts(
        settings,
        OWNER,
        RuntimeSeams(
            secrets=secrets,
            google=FakeGoogle(gmail),
            telegram=env,
            model=lambda: model,
            whatsapp_bridge=None if bridge is None else (lambda: bridge),
            clock=vt.clock,
        ),
    )
    parts.sleep, parts.blocking, parts.rng = vt.sleep, inline, random.Random(7)  # noqa: S311 - seeded jitter for a test
    parts.poll_gap_s = 60.0
    return World(vt, secrets, gmail, fake, prompts, parts, close, settings)


def scenario_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    settings, vt, secrets, seams, lines = prepare(tmp_path, monkeypatch)
    code = run_onboarding_command(
        build_parser().parse_args(["connect", "gmail"]), settings, lines.append, seams
    )
    assert code == 0, lines
    return start_world(settings, vt, secrets, build_mailbox())


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """Set up and connected through `pa setup` and `pa connect`, before any event loop runs."""
    return scenario_setup(tmp_path, monkeypatch)


# --- 3. email -> obligation with a temporal fact -> reminder -> /tasks -> /why -----------------


@pytest.mark.anyio
async def test_an_email_becomes_a_task_with_a_dated_fact_a_reminder_and_a_why(
    world: World, tmp_path: Path
) -> None:
    vt = world.vt

    async with running(world.supervisor):
        await vt.run_for(timedelta(minutes=20))

        # 3.1 The email was synced, triaged on the model, and became an obligation.
        events = world.query("SELECT provider_id, author_handle FROM source_events ORDER BY seq")
        assert [(row[0]) for row in events] == ["m1", "m2"]
        assert events[1][1] == MAILBOX  # the owner's reply is authored by the owner's address
        assert len(world.prompts) >= 1 and "signed form" in world.prompts[0].lower()
        obligations = world.query("SELECT obligation_id, state, title FROM obligations")
        assert len(obligations) == 1 and obligations[0][1] == "active"
        obligation_id = str(obligations[0][0])

        # ... with a temporal fact: the production linker confirmed the owner's alias from the
        # owner's own message and FactPublishingLinker published the deadline candidate.
        assert world.query("SELECT handle FROM identity_aliases") == [(MAILBOX,)]
        facts = world.query("SELECT predicate, subject_id FROM fact_slots")
        assert [row[0] for row in facts] == ["obligation.deadline.when"]
        (entity,) = world.query("SELECT entity_id FROM entities WHERE kind = 'person'")
        assert facts[0][1] == entity[0]  # the fact is about the owner's own entity

        # 3.3 /tasks lists it.
        world.say("/tasks")
        await vt.run_for(timedelta(minutes=2))
        assert any(
            text.startswith("Open tasks (1)") and obligation_id in text and TITLE in text
            for text in world.replies()
        ), world.replies()

        # 3.4 /why cites the email: both messages are the evidence, by event ID.
        world.say(f"/why {obligation_id}")
        await vt.run_for(timedelta(minutes=2))
        why = next(t for t in world.replies() if t.startswith(f"Obligation {obligation_id}"))
        event_ids = [
            str(row[0])
            for row in world.query("SELECT event_id FROM source_events WHERE provider_id = 'm1'")
        ]
        assert event_ids[0] in why and "observed 2026-10-26" in why

        # 3.2 The reminder is not sent early and is delivered to Telegram at the due time.
        (due,) = world.query(
            "SELECT run_at FROM jobs WHERE kind = 'obligation_reminder' AND state = 'pending'"
        )
        run_at = from_text(due[0])
        assert run_at > vt.clock.now()
        before = len(world.fake.sent)
        await vt.run_for(run_at - vt.clock.now() - timedelta(minutes=1))
        assert [t for t in world.replies()[before:] if t.startswith("Reminder:")] == []
        await vt.run_for(timedelta(minutes=3))
        # "by Friday" from a Monday email resolves (D4.10) to a dated reminder, not the
        # "Possible task - dates unclear" copy an unresolved quote gets.
        reminders = [t for t in world.replies()[before:] if t.startswith("Reminder:")]
        assert len(reminders) == 1 and TITLE in reminders[0] and "2026-10-30" in reminders[0]
        (notice,) = world.query(
            "SELECT state FROM actions WHERE capability = 'notify_owner' AND state = 'confirmed'"
            " AND payload_json LIKE '%Reminder:%'"
        )
        assert notice[0] == "confirmed"

    assert world.fake.violations == []  # nothing was ever sent to another chat
    assert world.fake.methods() <= {"getMe", "getUpdates", "sendMessage", "deleteWebhook"}
    assert not (tmp_path / "must-stay-empty").exists()
    await world.close()


# --- 5. /status shows runtime health while pa run holds the lock ------------------------------


@pytest.mark.anyio
async def test_status_shows_runtime_health_while_running_and_not_running_after(
    world: World,
) -> None:
    vt = world.vt

    async with running(world.supervisor):
        await vt.run_for(timedelta(minutes=10))
        world.say("/status")
        await vt.run_for(timedelta(minutes=2))
        reply = next(t for t in world.replies() if t.startswith("Status ("))
        assert "Runtime: running" in reply
        assert "Connections: 2 active" in reply  # gmail and the telegram control connection
        assert len(reply.splitlines()) <= 12
        assert read_run_view(world.db).running is True
        assert (read_run_status(world.db) or {}).get("state") == "running"

    # The supervisor stopped and released the lock: the same file is now only history.
    view = read_run_view(world.db)
    assert view.running is False and view.state == "stopped" and view.lines == ()
    await world.close()


@pytest.fixture
def consent_removed_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    settings, vt, secrets, seams, lines = prepare(tmp_path, monkeypatch)
    code = run_onboarding_command(
        build_parser().parse_args(["connect", "gmail"]), settings, lines.append, seams
    )
    assert code == 0
    for name in ("google_refresh_token", "google_client_secret", "google_client_id"):
        secrets.delete(name)  # the owner removed the credential after connecting
    return start_world(settings, vt, secrets, build_mailbox())


@pytest.mark.anyio
async def test_a_source_without_consent_is_shown_as_not_ready_and_never_called(
    consent_removed_world: World,
) -> None:
    world = consent_removed_world

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=10))
        issues = sup.health.status_lines()

    assert any(line.startswith("sync:gmail:1: not ready") for line in issues), issues
    assert world.gmail.list_calls == [] and world.gmail.get_calls == []  # Google was never asked
    assert world.query("SELECT COUNT(*) FROM source_events") == [(0,)]
    await world.close()


# --- 4. WhatsApp through the bridge seam; the control channel is never a source ----------------

CHAT_SELECTED = "chat_selected_0001"
CHAT_OTHER = "chat_not_selected_0002"


def register_whatsapp(settings: Any) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(database_path(settings)) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=ConnectionId("conn_whatsapp_synthetic"),
                owner_id=OWNER,
                provider="whatsapp",
                provider_principal="snd_owner_synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            START,
        )
    ChatSelection(whatsapp_dir(settings.data_dir)).write(frozenset({CHAT_SELECTED}))


@pytest.fixture
def whatsapp_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    settings, vt, secrets, _, _ = prepare(tmp_path, monkeypatch)
    bridge = FakeChatBridge()
    bridge.add_message(CHAT_SELECTED, "wa1", "Selected chat marker: dinner on Friday?")
    bridge.add_message(CHAT_OTHER, "wa2", "Other chat marker: a private matter.")
    register_whatsapp(settings)
    return start_world(
        settings, vt, secrets, FakeGmailApi(), bridge=bridge, replies=[answer("none", when=None)]
    )


@pytest.fixture
def bridgeless_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    settings, vt, secrets, _, _ = prepare(tmp_path, monkeypatch)
    register_whatsapp(settings)
    return start_world(settings, vt, secrets, FakeGmailApi())  # the production bridge: none yet


@pytest.mark.anyio
async def test_a_selected_whatsapp_chat_reaches_triage_and_another_chat_does_not(
    whatsapp_world: World,
) -> None:
    world = whatsapp_world

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=10))
        issues = sup.health.status_lines()

    assert world.query("SELECT DISTINCT resource_id FROM source_events") == [(CHAT_SELECTED,)]
    assert world.prompts and all("Selected chat marker" in p for p in world.prompts)
    assert not any("Other chat marker" in p for p in world.prompts)  # never read, never triaged
    telegram = telegram_connection_id(BOT_ID)
    assert world.query("SELECT COUNT(*) FROM source_events WHERE connection_id = ?", telegram) == [
        (0,)
    ]  # the control channel is not a source
    assert not any(line.startswith("sync:telegram") for line in issues), issues
    await world.close()


@pytest.mark.anyio
async def test_whatsapp_without_a_bridge_is_not_ready_not_an_error(
    bridgeless_world: World,
) -> None:
    world = bridgeless_world

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=5))
        issues = sup.health.status_lines()

    assert any(line.startswith("sync:whatsapp:1: not ready") for line in issues), issues
    assert not any("failing" in line for line in issues)
    await world.close()

    telegram = Connection(
        connection_id=telegram_connection_id(BOT_ID),
        owner_id=OWNER,
        provider="telegram",
        provider_principal=str(BOT_ID),
        state=ConnectionState.ACTIVE,
        generation=1,
    )
    assert world.parts.registry.build(telegram) is None  # the control channel has no source slot


# --- the owner entity: /correct works once pa setup has run -------------------------------------


@pytest.mark.anyio
async def test_correct_records_against_the_owner_entity_pa_setup_made(world: World) -> None:
    async with running(world.supervisor):
        await world.vt.run_for(timedelta(minutes=5))
        world.say("/correct Please call me Alex in reminders")
        await world.vt.run_for(timedelta(minutes=2))

        assert any(t.startswith("Correction recorded") for t in world.replies()), world.replies()
        (entity,) = world.query("SELECT entity_id FROM entities WHERE kind = 'person'")
        subjects = world.query(
            "SELECT subject_id FROM fact_slots WHERE predicate = 'preference.owner_correction'"
        )
        assert subjects == [(entity[0],)]  # about the owner, not an invented subject
    await world.close()


# --- P1: a credential that is no longer the connection's account is never synced ---------------


@pytest.fixture(params=["token_replaced", "consent_recorded_another_account"])
def reconsented_world(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> World:
    settings, vt, secrets, seams, lines = prepare(tmp_path, monkeypatch)
    code = run_onboarding_command(
        build_parser().parse_args(["connect", "gmail"]), settings, lines.append, seams
    )
    assert code == 0, lines
    if request.param == "token_replaced":
        secrets.set("google_refresh_token", "another-accounts-refresh-token")
    else:
        secrets.set(PRINCIPAL_KEY, "someone.else@example.test")
    return start_world(settings, vt, secrets, build_mailbox())


@pytest.mark.anyio
async def test_after_a_re_consent_as_another_account_nothing_is_ingested(
    reconsented_world: World,
) -> None:
    world = reconsented_world

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=15))
        issues = sup.health.status_lines()

    assert any(line.startswith("sync:gmail:1: not ready") for line in issues), issues
    assert world.gmail.list_calls == [] and world.gmail.get_calls == []  # nobody's mail was read
    assert world.query("SELECT COUNT(*) FROM source_events") == [(0,)]
    await world.close()


@pytest.fixture
def same_account_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    settings, vt, secrets, seams, lines = prepare(tmp_path, monkeypatch)
    parsed = build_parser().parse_args(["connect", "gmail"])
    assert run_onboarding_command(parsed, settings, lines.append, seams) == 0
    secrets.set("google_refresh_token", "same-account-after-a-weekly-re-consent")
    secrets.set(PRINCIPAL_KEY, MAILBOX.upper())  # `pa google consent` verified the same account
    return start_world(settings, vt, secrets, build_mailbox())


@pytest.mark.anyio
async def test_a_consent_that_recorded_the_same_account_keeps_the_source_ready(
    same_account_world: World,
) -> None:
    world = same_account_world

    async with running(world.supervisor):
        await world.vt.run_for(timedelta(minutes=15))

    assert world.query("SELECT provider_id FROM source_events ORDER BY seq") == [("m1",), ("m2",)]
    await world.close()


# --- P5: a failing alias confirmation is shown in the health lines, without identifiers -------


@pytest.mark.anyio
async def test_the_linkers_alias_note_reaches_the_health_lines(world: World) -> None:
    original = world.parts.triage
    assert original is not None
    note = "owner alias not confirmed (stale_revision x1); temporal facts wait"
    world.parts.triage = lambda store: replace(original(store), note=lambda: note)

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=10))
        lines = sup.health.status_lines()

    assert f"owner_alias: {note}" in lines, lines
    await world.close()


# --- N1: the account is checked before every fetch, not only when the adapter is built ----------


def gmail_calls(world: World) -> int:
    api = world.gmail
    return len(api.list_calls) + len(api.history_calls) + len(api.get_calls)


@pytest.mark.anyio
@pytest.mark.parametrize("swap", ["refresh_token", "recorded_principal"])
async def test_a_credential_swapped_while_pa_run_is_up_is_never_used_again(
    world: World, swap: str
) -> None:
    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=15))  # the first sync, as account A
        assert world.query("SELECT provider_id FROM source_events ORDER BY seq") == [
            ("m1",),
            ("m2",),
        ]
        before = gmail_calls(world)
        assert before > 0
        cursor = world.query("SELECT version, token FROM source_cursors")

        # The owner removes the credential and consents as account B while `pa run` is still up.
        if swap == "refresh_token":
            world.secrets.set("google_refresh_token", "another-accounts-refresh-token")
        else:
            world.secrets.set(PRINCIPAL_KEY, "someone.else@example.test")
        world.gmail.add_message(
            "m3",
            subject="Another account's mail",
            body="This belongs to account B.",
            internal_date_ms=ms(world.vt.clock.now()),
        )
        await world.vt.run_for(timedelta(minutes=30))  # several sync intervals later
        lines = sup.health.status_lines()

    assert gmail_calls(world) == before  # not one more Gmail call under the old connection
    assert world.query("SELECT provider_id FROM source_events ORDER BY seq") == [("m1",), ("m2",)]
    assert world.query("SELECT version, token FROM source_cursors") == cursor  # none moved
    assert any(
        line.startswith("sync:gmail:1: not ready: the stored credential is not") for line in lines
    ), lines
    await world.close()
