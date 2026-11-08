"""A Telegram rig with buttons for the D4.17a tests: the paired owner channel over a real database,
the fake Bot API, the fake calendar as the effect adapter, conversation memory on, and the tap
handler wired exactly as `build_telegram_channel` wires it. Everything is synthetic.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pa.actions.adapters import EffectAdapter, FakeCalendar
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.notice_buttons import ButtonKind, NoticeButton, buttons_of
from pa.actions.proposals import ProposedAction
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.confirmations import TelegramConfirmations
from pa.channel.inbound import OwnerChannelLoop
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.channel.skill_confirm import SkillConfirmations
from pa.channel.tap_handler import ButtonTapHandler
from pa.channel.telegram import (
    BUTTON_LABELS,
    ReachableSeenMessages,
    TelegramBinding,
    TelegramClient,
    TelegramFiles,
    TelegramOwnerChannel,
    TelegramPoller,
    conversation_services,
    telegram_connection_id,
)
from pa.channel.tools_commands import ToolsService
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionPayload,
    CapabilityId,
    Connection,
    ConnectionState,
    ProposalOrigin,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.memory.conversation import ConversationLog
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.ops.source_admin import SourceActions
from tests.integration.d6_support import (
    OWNER,
    T0,
    World,
    build_world,
    ensure_calendar,
    rows,
)
from tests.integration.telegram_support import (
    BOT_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    callback,
    memory_secrets,
    message,
    update,
)

CONN: ConnectionId = telegram_connection_id(BOT_ID)
BINDING = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID)
CALENDAR = "cal_primary"
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # Friday 15:00 Brussels
FIRST_MESSAGE_ID = 9001  # the first message `FakeTelegram` sends


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


@dataclass
class TapRig:
    w: World
    fake: FakeTelegram
    poller: TelegramPoller
    adapter: TelegramOwnerChannel
    client: TelegramClient
    handler: OwnerCommandHandler
    log: ConversationLog
    loop: OwnerChannelLoop
    ctx: TrustedContext
    next_update: int = 1
    tools: ToolsService | None = None
    skills: SkillConfirmations | None = None

    @property
    def date(self) -> int:
        return int(self.w.clock.now().timestamp())

    def update_id(self) -> int:
        self.next_update += 1
        return self.next_update

    def say(self, text: str | None, **extra: Any) -> str:
        """Queue a message from the paired owner; returns its provider message ID."""
        uid = self.update_id()
        self.fake.pending.append(update(uid, message(uid + 1000, text, date=self.date, **extra)))
        return f"{USER_ID}:{uid + 1000}"

    def tap(self, data: str, **kwargs: Any) -> None:
        kwargs.setdefault("message_id", FIRST_MESSAGE_ID)
        self.fake.pending.append(callback(self.update_id(), data, **kwargs))

    def poll(self) -> None:
        self.poller.poll_once(0)

    def deliver_reminder(self) -> ReminderReport:
        return deliver_due_reminders(self.w.ctx, self.w.store, self.adapter, self.w.clock, "w1")

    def buttons_on(self, message_id: int = FIRST_MESSAGE_ID) -> dict[ButtonKind, str]:
        """kind -> token of the notice that was sent as `message_id` (read from the database)."""
        return {b.kind: b.token_id for b in self.ordered_buttons(message_id)}

    def ordered_buttons(self, message_id: int = FIRST_MESSAGE_ID) -> list[NoticeButton]:
        """The buttons of the notice sent as `message_id`, in the order shown."""
        found = rows(
            self.w.store,
            "SELECT a.payload_json FROM sent_messages m JOIN actions a"
            " ON a.action_id = m.action_id WHERE m.provider_message_id = ?",
            f"{USER_ID}:{message_id}",
        )
        payload = ActionPayload.model_validate_json(found[0]["payload_json"])
        return list(buttons_of(payload))

    def confirmations(self) -> TelegramConfirmations:
        return TelegramConfirmations(self.ctx, self.w.store, self.adapter, self.w.clock)

    def tainted_create(
        self,
        intent: str = "chat:1",
        title: str = "Dentist",
        *,
        ctx: TrustedContext | None = None,
    ) -> ProposedAction:
        """An owner-chat calendar create from a turn that read third-party text: it waits for a
        confirmation instead of being sent."""
        payload = calendar_create_payload(
            OWNER,
            calendar_id=CALENDAR,
            intent_key=intent,
            title=title,
            start=START,
            end=START + timedelta(hours=1),
        )
        return self.w.actions.propose(
            ctx or self.ctx,
            payload,
            intent_key=intent,
            now=self.w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id="turn_1",
            tainted=True,
        )

    def close(self) -> None:
        self.client.close()
        self.w.store.close()


def build_tap_rig(
    tmp_path: Path,
    *,
    effects: (
        bool
        | Mapping[CapabilityId, EffectAdapter]
        | Callable[[FakeCalendar], Mapping[CapabilityId, EffectAdapter]]
    ) = True,
    minimal: bool = False,
    skills: bool = False,
) -> TapRig:
    """`effects` True wires the fake calendar as the writer, False wires none (None), and a
    mapping is passed as given (an empty one is what fixture mode builds)."""
    w = build_world(tmp_path)
    ensure_calendar(w.store, w.ctx, T0)
    w.store.connections.register_connection(
        w.ctx,
        Connection(
            connection_id=CONN,
            owner_id=OWNER,
            provider="telegram",
            provider_principal=str(BOT_ID),
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=str(USER_ID),
        control_chat_id=str(USER_ID),
        control_connection_id=CONN,
    )
    ctx = owner_ctx()
    entity = IdentityService(w.store, w.clock).create_entity(ctx, "Synthetic Owner")
    handler = OwnerCommandHandler(
        w.approvals,
        OwnerCommandServices(
            store=w.store,
            feedback=FeedbackService(w.store, w.clock),
            channel=config,
            owner_entity=entity.entity_id,
        ),
    )
    fake = FakeTelegram()
    client = TelegramClient(TOKEN, transport=fake.transport(), owner_chat_id=USER_ID)
    adapter = TelegramOwnerChannel(client, BINDING, CONN, w.clock, minimal_replies=minimal)
    calendar: FakeCalendar = w.calendar
    adapters = {
        CapabilityId.CALENDAR_CREATE_EVENT: calendar,
        CapabilityId.CALENDAR_MOVE_EVENT: calendar,
        CapabilityId.CALENDAR_DELETE_EVENT: calendar,
    }
    # One Tools service for the loop and the tap handler, as `build_telegram_channel` builds it:
    # the loop issues disconnect codes in it and a tap redeems them.
    tools = ToolsService(
        w.store,
        w.clock,
        mode="fixture",
        actions=SourceActions(w.store, w.clock, secrets=memory_secrets()),
    )
    held_skills = SkillConfirmations(w.clock) if skills else None
    taps = ButtonTapHandler(
        ctx=ctx,
        store=w.store,
        config=config,
        handler=handler,
        adapter=adapter,
        clock=w.clock,
        effects=adapters
        if effects is True
        else (None if effects is False else effects(calendar) if callable(effects) else effects),
        tools=tools,
        skills=held_skills,
    )
    log, profile = conversation_services(w.store, ctx, w.clock, CONN)
    loop = OwnerChannelLoop(
        ctx=ctx,
        store=w.store,
        config=config,
        router=OwnerRouter(
            config,
            ReachableSeenMessages(
                DurableSeenMessages(w.store, OWNER, w.clock), adapter.owner_is_reachable
            ),
            w.clock,
            sent=StoredSentMessages(w.store, OWNER),
        ),
        handler=handler,
        adapter=adapter,
        clock=w.clock,
        conversation=log,
        profile=profile,
        taps=taps,
        tools=tools,
    )
    files = TelegramFiles(tmp_path / "data", BOT_ID, clock=w.clock)
    poller = TelegramPoller(
        client=client,
        binding=BINDING,
        connection_id=CONN,
        loop=loop,
        files=files,
        clock=w.clock,
    )
    return TapRig(
        w, fake, poller, adapter, client, handler, log, loop, ctx, tools=tools, skills=held_skills
    )


def notice_buttons_of(rig: TapRig, index: int = 0) -> list[NoticeButton]:
    """The buttons of the `index`-th message the fake Bot API received, in the order shown: the
    kinds come from the stored notice, and the keyboard the API got must match them exactly (its
    symbols and its `callback_data`)."""
    keyboard = rig.fake.sent[index]["reply_markup"]["inline_keyboard"][0]
    stored = rig.ordered_buttons(FIRST_MESSAGE_ID + index)
    assert [(BUTTON_LABELS[b.kind], b.token_id) for b in stored] == [
        (b["text"], b["callback_data"]) for b in keyboard
    ]
    return stored


def calendar_creates(rig: TapRig) -> int:
    return rig.w.calendar.creates


def occurrences(rig: TapRig, needle: str) -> list[tuple[str, str | None]]:
    """Every row of every table of the database whose text holds `needle`, as (table, action ID
    of that row or None). The whole database is searched, so a copy that a redaction missed in
    any table shows up."""
    found: list[tuple[str, str | None]] = []
    with rig.w.store.db.reader() as conn:
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in tables:
            for row in conn.execute(f'SELECT * FROM "{table}"'):  # noqa: S608 - names from sqlite_master
                if any(needle in str(value) for value in tuple(row)):
                    keys = row.keys()
                    found.append((table, row["action_id"] if "action_id" in keys else None))
    return found
