# ruff: noqa: F811  (the loop harness fixture `w` is imported and named again as a test parameter)
"""H1a part D: the supervisor answers questions from three interfaces (AD-38 R1, R2, R7).

An app or terminal question is stored with its interface's resource and transport ID, answered in
order by the one chat agent configuration with the turn's own chat ID, and read back by the asking
interface: it is never sent to Telegram, apologised for only where it was asked, named to the model
by its interface and answered in the transport's language. The route that stores such a question
is part E's, so these tests store it with `record_owner_message` the way the route will.

The supervisor, its ask step, the effects path and the conversation log are the real ones. The
Telegram channel is the fake owner channel; the model is scripted. Synthetic data only.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anyio
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.actions.adapters import FakeOwnerChannel
from pa.agents.ask_sources import SourceStatusReader
from pa.agents.chat_context import ChatContextReader
from pa.agents.shipped_skills import shipped_skills
from pa.channel.fallback_text import fallback
from pa.channel.inbound import LoopOutcome
from pa.channel.transport_language import TransportLanguages
from pa.core.ids import ConnectionId, EntityId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    Connection,
    ConnectionState,
    OwnerInterface,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store
from pa.memory.conversation import (
    API_APP_PREFIX,
    API_TERMINAL_PREFIX,
    APP_CHAT_ID,
    CLI_CHAT_ID,
    LAN_APP_PREFIX,
    ConversationLog,
    Turn,
    ensure_local_owner_connection,
    turn_origin,
)
from pa.memory.notes import OwnerNotes
from pa.memory.owner_profile import OwnerProfile
from pa.memory.retrieval import EvidenceRetriever
from pa.ops.ask_compose import ChatParts
from pa.ops.runtime import AskDeps, Supervisor
from pa.skills.registry import SkillRegistry
from tests.integration.ask_support import put_event
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER_HANDLE,
    ensure_calendar,
)
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.test_ask_john import distinct_answers
from tests.integration.test_owner_channel_loop import (  # noqa: F401  (`w` is a fixture)
    World,
    conversation_loop,
    qmsg,
    w,
)
from tests.integration.test_owner_channel_loop import owner_ctx as loop_ctx
from tests.integration.test_run_supervisor import (
    OWNER,
    FakeChannel,
    Rig,
    VirtualTime,
    make_rig,
    running,
    seed,
)

pytestmark = pytest.mark.anyio

QUESTION = "What time is my meeting today?"


def app_id() -> str:
    return f"{API_APP_PREFIX}{uuid.uuid4()}"


class TypingChannel(FakeChannel):
    """A Telegram-like channel: it counts typing actions and keeps a language map."""

    def __init__(self, adapter: FakeOwnerChannel) -> None:
        super().__init__(adapter)
        self.typed = 0
        self.languages = TransportLanguages()

    def send_typing(self) -> bool:
        self.typed += 1
        return True


@dataclass
class Spy:
    """What the model was shown, and what `ChatParts.agent` was asked for."""

    prompts: list[str] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)
    active: int = 0
    peak: int = 0
    gate: Any = None

    def model(self, script: Any = None) -> FunctionModel:
        answer = distinct_answers()
        count = 0

        async def respond(messages: Any, info: Any) -> ModelResponse:
            nonlocal count
            prompt = "\n".join(
                str(part.content)
                for m in messages
                for part in getattr(m, "parts", ())
                if getattr(part, "part_kind", "") in {"user-prompt", "tool-return"}
            )
            system = info.instructions or ""
            if not system.startswith("# John AI"):
                return ModelResponse(parts=[TextPart(json.dumps({"items": []}))])
            self.prompts.append(prompt)
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                if self.gate is not None:
                    await self.gate()
                await anyio.lowlevel.checkpoint()
                count += 1
                step = script(prompt, count) if script is not None else answer(prompt)
            finally:
                self.active -= 1
            part: Any = (
                ToolCallPart(step[0], step[1], tool_call_id=f"call_{count}")
                if isinstance(step, tuple)
                else TextPart(step)
            )
            return ModelResponse(
                parts=[part], usage=RequestUsage(input_tokens=300, output_tokens=60)
            )

        return FunctionModel(
            respond,
            model_name="synthetic-routing",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )


@dataclass
class Routing:
    rig: Rig
    channel: TypingChannel
    spy: Spy
    holder: dict[str, Any]

    def supervisor(self) -> Supervisor:
        return self.rig.supervisor()


def routing_rig(
    tmp_path: Path,
    spy: Spy | None = None,
    *,
    script: Any = None,
    open_channel: bool = True,
    telegram: bool = True,
    local_row: bool = True,
) -> Routing:
    """A supervisor with the ask step over an in-memory Telegram control connection. With
    `open_channel=False` the factory returns None until a test puts the channel in `holder`.
    `telegram=False` seeds no Telegram connection (an owner who never paired); `local_row=False`
    leaves the local owner connection to be created by code at the first question."""
    spy = spy or Spy()
    db = tmp_path / "pa.db"
    seed(db, *(((str(CONTROL_CONN), "telegram"),) if telegram else ()), owner=OWNER)
    store = open_store(db)
    try:
        shim = SimpleNamespace(store=store, ctx=d6_ctx(OWNER))
        # App and terminal turns live on the local owner connection (H1a-2).
        if local_row:
            ensure_local_owner_connection(store, shim.ctx, VirtualTime().clock)
        ensure_calendar(store, shim.ctx, datetime(2026, 10, 20, 9, tzinfo=UTC))
        put_event(
            shim,  # pyright: ignore[reportArgumentType] - a store-and-ctx stand-in for the D6 world
            "review",
            "Zanzibar review",
            "2026-10-26T14:00:00+01:00",
            "2026-10-26T15:00:00+01:00",
            owner=OWNER,
        )
    finally:
        store.close()
    vt = VirtualTime()
    rig = make_rig(tmp_path, {}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    channel = TypingChannel(
        FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock, owner_handle=OWNER_HANDLE)
    )
    holder: dict[str, Any] = {"channel": channel if open_channel else None}
    rig.parts.owner_channel = lambda store: holder["channel"]

    rig.parts.ask = ask_builder(vt, spy, script)
    return Routing(rig, channel, spy, holder)


def ask_builder(vt: VirtualTime, spy: Spy, script: Any = None) -> Any:
    """The `RuntimeParts.ask` factory of the routing rig: the real `ChatParts`, a scripted model
    and a spy on `ChatParts.agent`. A restart test hands a second one to the same rig."""
    model = spy.model(script)

    def ask(store: Any) -> AskDeps:
        log = ConversationLog(store, vt.clock)
        profile = OwnerProfile(
            store,
            vt.clock,
            log,
            control_connection_id=CONTROL_CONN,
            owner_entity=EntityId("ent_rig"),
        )
        notes = OwnerNotes(store, vt.clock)
        skills = SkillRegistry(store, vt.clock)
        sources = SourceStatusReader(store)
        context = ChatContextReader(
            store,
            vt.clock,
            sources=sources,
            notes=notes,
            log=log,
            skills=skills,
            retriever=EvidenceRetriever(store),
            shipped_skills=shipped_skills(),
        )
        parts = ChatParts(context=context, notes=notes, skills=skills, sources=sources)
        original = parts.agent

        def watched(*args: Any, **kwargs: Any) -> Any:
            spy.agents.append(kwargs)
            return original(*args, **kwargs)

        proxy = _AgentSpy(parts, watched)
        return AskDeps(model=model, log=log, profile=profile, chat_agent=cast("ChatParts", proxy))

    return ask


class _AgentSpy:
    """`ChatParts` with `agent` watched: every other attribute is the real one's."""

    def __init__(self, parts: ChatParts, watched: Any) -> None:
        self._parts = parts
        self.agent = watched

    def __getattr__(self, name: str) -> Any:
        return getattr(self._parts, name)


def ctx() -> Any:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def put(
    sup: Supervisor,
    text: str,
    mid: str,
    *,
    chat: str = CONTROL_CHAT,
    ago: timedelta = timedelta(0),
) -> Turn:
    """What the inbound loop (Telegram) or the chat route (app, terminal) does to store a
    question, then wake the ask step."""
    now = sup._clock.now()  # pyright: ignore[reportPrivateUsage] - the supervisor's clock
    turn = ConversationLog(sup.store, sup._clock).record_owner_message(  # pyright: ignore[reportPrivateUsage]
        ctx(),
        connection_id=str(CONTROL_CONN if chat == CONTROL_CHAT else LOCAL_OWNER_CONNECTION_ID),
        chat_id=chat,
        provider_message_id=mid,
        text=text,
        sent_at=now - ago,
    )
    sup.wake_ask()
    return turn


def replies(sup: Supervisor) -> list[tuple[int, int, str, dict[str, Any]]]:
    """(reply seq, the question's seq, text, plan) of every stored reply, in reply order."""
    with sup.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT seq, reply_to_seq, text, plan_json FROM conversation_turns"
            " WHERE role = 'assistant' ORDER BY seq"
        ).fetchall()
    return [
        (r["seq"], r["reply_to_seq"], r["text"], json.loads(r["plan_json"] or "{}")) for r in rows
    ]


def reply_to(sup: Supervisor, turn: Turn) -> tuple[str, dict[str, Any]] | None:
    found = [(text, plan) for _, to, text, plan in replies(sup) if to == turn.seq]
    return found[0] if found else None


def action_count(sup: Supervisor) -> int:
    with sup.store.db.reader() as conn:
        return int(conn.execute("SELECT count(*) FROM actions").fetchone()[0])


async def minutes(q: Routing, n: int) -> None:
    await q.rig.vt.run_for(timedelta(minutes=n))


# --- D1, D2 -------------------------------------------------------------------------------------


def slow_spy() -> tuple[Spy, anyio.Event]:
    """A spy whose first model call waits until the test releases it (so typing can be seen)."""
    release = anyio.Event()
    spy = Spy()
    spy.gate = release.wait
    return spy, release


async def test_d1_an_app_question_is_answered_in_the_app_and_nothing_goes_to_telegram(
    tmp_path: Path,
) -> None:
    spy, release = slow_spy()
    q = routing_rig(tmp_path, spy)
    async with running(q.supervisor()) as sup:
        turn = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await q.rig.vt.run_for(timedelta(seconds=30))  # the model is slow: a bubble would show
        assert q.channel.typed == 0
        release.set()
        await minutes(q, 3)
        found = reply_to(sup, turn)
        assert found is not None and found[1]["outcome"] == "answered"
        assert q.channel.adapter.log == []  # nothing sent
        assert action_count(sup) == 0  # no notify_owner action either
        assert q.channel.typed == 0  # and no typing
        assert len(q.spy.prompts) == 1


async def test_d2_a_telegram_question_is_unaffected(tmp_path: Path) -> None:
    spy, release = slow_spy()
    q = routing_rig(tmp_path, spy)
    async with running(q.supervisor()) as sup:
        turn = put(sup, QUESTION, "tg_1")
        await q.rig.vt.run_for(timedelta(seconds=30))
        assert q.channel.typed >= 1  # the typing bubble ran while it worked
        release.set()
        await minutes(q, 3)
        found = reply_to(sup, turn)
        assert found is not None
        assert [r.text for r in q.channel.adapter.log] == [found[0]]  # one Telegram reply


# --- D3, D4 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("order", [("tg", "app"), ("app", "tg")])
async def test_d3_two_interfaces_are_answered_one_at_a_time_in_question_order(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        first = put(sup, QUESTION, "tg_1" if order[0] == "tg" else app_id(),
                    chat=CONTROL_CHAT if order[0] == "tg" else APP_CHAT_ID)  # fmt: skip
        await q.rig.vt.run_for(timedelta(seconds=1))
        second = put(sup, "And what about tomorrow?", "tg_2" if order[1] == "tg" else app_id(),
                     chat=CONTROL_CHAT if order[1] == "tg" else APP_CHAT_ID)  # fmt: skip
        await minutes(q, 5)
        done = [(seq, to) for seq, to, _, _ in replies(sup)]
        assert [to for _, to in done] == [first.seq, second.seq]
        assert q.spy.peak == 1  # strictly sequential episodes


async def test_d4_a_second_app_question_stored_while_the_first_is_answered_is_queued(
    tmp_path: Path,
) -> None:
    release = anyio.Event()
    spy = Spy()
    state = {"first": True}

    async def hold() -> None:
        if state["first"]:
            state["first"] = False
            await release.wait()

    spy.gate = hold
    q = routing_rig(tmp_path, spy)
    async with running(q.supervisor()) as sup:
        a = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await q.rig.vt.run_for(timedelta(seconds=3))
        b = put(sup, "And tomorrow?", app_id(), chat=APP_CHAT_ID)
        await q.rig.vt.run_for(timedelta(seconds=30))
        assert reply_to(sup, b) is None  # waiting behind A
        release.set()
        await minutes(q, 5)
        assert [to for _, to, _, _ in replies(sup)] == [a.seq, b.seq]
        assert spy.peak == 1


# --- D5, D6, D7: the stale apology goes only to the asker --------------------------------------


async def test_d5_the_stale_apology_goes_only_to_the_asker_in_the_askers_language(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path)
    old = timedelta(minutes=30)
    async with running(q.supervisor()) as sup:
        app_mid = app_id()
        sup._api_languages.note(app_mid, "pt")  # pyright: ignore[reportPrivateUsage]
        q.channel.languages.note("tg_old", "en")
        tg = put(sup, QUESTION, "tg_old", ago=old)
        app = put(sup, QUESTION, app_mid, chat=APP_CHAT_ID, ago=old)
        await minutes(q, 3)
        assert [r.text for r in q.channel.adapter.log] == [fallback("stale", "en")]
        found = reply_to(sup, app)
        assert found == (fallback("stale", "pt"), {"outcome": "expired"})
        tg_found = reply_to(sup, tg)
        assert tg_found is not None and tg_found[0] == fallback("stale", "en")
        assert q.spy.prompts == []  # no model was asked


async def test_d6_a_mixed_expired_batch_uses_the_newest_telegram_turns_language(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        q.channel.languages.note("tg_a", "en")
        q.channel.languages.note("tg_b", "pt")
        app_mid = app_id()
        sup._api_languages.note(app_mid, "en")  # pyright: ignore[reportPrivateUsage]
        put(sup, "first?", "tg_a", ago=timedelta(minutes=50))
        put(sup, "second?", "tg_b", ago=timedelta(minutes=40))
        app = put(sup, "third?", app_mid, chat=APP_CHAT_ID, ago=timedelta(minutes=30))
        await minutes(q, 3)
        assert [r.text for r in q.channel.adapter.log] == [fallback("stale", "pt")]
        assert reply_to(sup, app) == (fallback("stale", "en"), {"outcome": "expired"})


async def test_d7_with_no_channel_telegram_turns_wait_and_app_turns_do_not(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path, open_channel=False)
    old = timedelta(minutes=30)
    async with running(q.supervisor()) as sup:
        tg = put(sup, QUESTION, "tg_old", ago=old)
        app = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID, ago=old)
        await minutes(q, 3)
        assert reply_to(sup, app) is not None  # its own apology, stored
        assert reply_to(sup, tg) is None  # nothing stored that nobody is sent
        assert q.channel.adapter.log == []
        q.holder["channel"] = q.channel  # the channel opens
        await minutes(q, 5)
        assert reply_to(sup, tg) is not None
        assert [r.text for r in q.channel.adapter.log] == [fallback("stale", "en")]
        await minutes(q, 3)
        assert len(q.channel.adapter.log) == 1  # sent once


# --- D8, D9, D20: what the model is told, the chat ID, the language ---------------------------


async def test_d8_the_model_is_told_which_interface_asked(tmp_path: Path) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await minutes(q, 2)
        put(sup, "And tomorrow?", f"{API_TERMINAL_PREFIX}{uuid.uuid4()}", chat=CLI_CHAT_ID)
        await minutes(q, 2)
        put(sup, "And the day after?", "tg_1")
        await minutes(q, 2)
    app_pack, terminal_pack, telegram_pack = q.spy.prompts[:3]

    def chat_line(pack: str) -> str:
        return next(line for line in pack.splitlines() if line.startswith("This chat:"))

    assert "the John AI app" in chat_line(app_pack)
    assert "(connected)" not in chat_line(app_pack)  # never named by the connection's provider
    assert chat_line(terminal_pack) == "This chat: terminal (the owner is at their computer)."
    assert "Telegram" in chat_line(telegram_pack) and "app" not in chat_line(telegram_pack)


def _task_alias(prompt: str, needle: str) -> str:
    for line in prompt.splitlines():
        head = line.split(" ", 1)[0]
        if needle in line and len(head) >= 2 and head[0] == "T" and head[1:].isdigit():
            return head
    raise AssertionError(f"no aliased task line holds {needle!r}")


async def test_d9_the_turns_chat_id_reaches_the_tools_and_the_command_handler(
    tmp_path: Path,
) -> None:
    # Turn 1 creates (call 1), then answers (call 2); turn 2 completes (call 3), then answers.
    def steps(prompt: str, n: int) -> Any:
        if n == 1:
            return ("task_create", {"title": "Call the dentist"})
        if n == 3:
            return (
                "task_update",
                {"task": _task_alias(prompt, "Call the dentist"), "action": "done"},
            )
        return f"ok {n}"

    q = routing_rig(tmp_path, script=steps)
    async with running(q.supervisor()) as sup:
        put(sup, "remind me to call the dentist", app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        with sup.store.db.reader() as conn:
            made = conn.execute(
                "SELECT o.state, e.resource_id, e.connection_id FROM obligations o"
                " JOIN source_events e ON e.event_id LIKE 'evt_ownertask_%'"
                " WHERE o.title = 'Call the dentist'"
            ).fetchall()
        assert [(r["state"], r["resource_id"], r["connection_id"]) for r in made] == [
            ("active", APP_CHAT_ID, str(LOCAL_OWNER_CONNECTION_ID))
        ]
        put(sup, "the dentist call is done", app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        with sup.store.db.reader() as conn:
            state = conn.execute(
                "SELECT state FROM obligations WHERE title = 'Call the dentist'"
            ).fetchone()["state"]
        assert state == "closed"
        put(sup, "and what about Telegram?", "tg_1")
        await minutes(q, 2)
    chats = [(k.get("control_chat_id"), str(k.get("control_connection_id"))) for k in q.spy.agents]
    assert chats == [
        (APP_CHAT_ID, str(LOCAL_OWNER_CONNECTION_ID)),
        (CONTROL_CHAT, str(CONTROL_CONN)),
    ]


async def test_d20_the_language_comes_from_the_transport_of_the_turn(tmp_path: Path) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        mid = app_id()
        sup._api_languages.note(mid, "pt")  # pyright: ignore[reportPrivateUsage]
        q.channel.languages.note("tg_1", "en")
        app_turn = put(sup, QUESTION, mid, chat=APP_CHAT_ID)
        await minutes(q, 2)
        assert "Transport language: pt" in q.spy.prompts[0]
        tg_turn = put(sup, "tomorrow?", "tg_1")
        await minutes(q, 2)
        assert "Transport language: en" in q.spy.prompts[1]
        # Joined readers give each its own map; a restart empties the API one.
        with sup.store.db.reader():
            pass
        fresh = Supervisor(q.rig.settings, q.rig.parts, owner=OWNER, db_path=q.rig.db)
        turns = ConversationLog(sup.store, sup._clock).unanswered(  # pyright: ignore[reportPrivateUsage]
            ctx(),
            sup._clock.now() - timedelta(days=1),
            routed=True,  # pyright: ignore[reportPrivateUsage]
        )
        assert turns == ()
        assert fresh.language_for(_joined(app_turn, APP_CHAT_ID)) is None
        assert sup.language_for(_joined(app_turn, APP_CHAT_ID)) == "pt"
        assert sup.language_for(_joined(tg_turn, CONTROL_CHAT)) == "en"


def _joined(turn: Turn, resource: str) -> Turn:
    return Turn(
        turn.seq,
        turn.session_id,
        turn.role,
        turn.text,
        turn.created_at,
        turn.event_id,
        turn.provider_message_id,
        resource_id=resource,
        connection_id=str(CONTROL_CONN),
    )


# --- D10, D11: no channel, the channel-open race ------------------------------------------------


async def test_d10_with_no_open_channel_app_questions_are_answered_and_one_loop_runs(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path, open_channel=False)
    async with running(q.supervisor()) as sup:
        first = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        assert reply_to(sup, first) is not None and q.channel.adapter.log == []
        q.holder["channel"] = q.channel
        await minutes(q, 3)  # the channel opens
        second = put(sup, "tomorrow?", app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        assert reply_to(sup, second) is not None
        assert len(q.spy.prompts) == 2  # exactly one episode per question
        assert not [line for line in sup.health.status_lines() if line.startswith("ask")]
        assert sup._ask_started  # pyright: ignore[reportPrivateUsage]


async def test_d11_a_channel_that_opens_mid_step_does_not_mix_two_states(tmp_path: Path) -> None:
    q = routing_rig(tmp_path, open_channel=False)
    release = anyio.Event()
    q.spy.gate = release.wait
    async with running(q.supervisor()) as sup:
        app = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await q.rig.vt.run_for(timedelta(seconds=5))  # the app turn is in the model call
        q.holder["channel"] = q.channel
        tg = put(sup, "tomorrow?", "tg_1")
        await q.rig.vt.run_for(timedelta(seconds=90))  # the channel opens meanwhile
        release.set()
        await minutes(q, 5)
        assert reply_to(sup, app) is not None  # answered with the captured state
        assert reply_to(sup, tg) is not None  # and the Telegram turn on the next step
        assert [to for _, to, _, _ in replies(sup)] == [app.seq, tg.seq]
        assert len(q.channel.adapter.log) == 1  # only the Telegram answer was sent
        assert len(q.spy.prompts) == 2


# --- D12, D13, D14 -------------------------------------------------------------------------------


async def test_d12_a_held_telegram_answer_does_not_block_or_absorb_an_app_answer(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        q.channel.adapter.refuse_next()  # the Telegram send is refused: known not sent, retried
        tg = put(sup, QUESTION, "tg_1")
        await q.rig.vt.run_for(timedelta(seconds=20))
        app = put(sup, "tomorrow?", app_id(), chat=APP_CHAT_ID)
        await q.rig.vt.run_for(timedelta(seconds=40))
        assert reply_to(sup, app) is not None  # answered and stored while Telegram was held
        held = list(sup._undelivered.values())  # pyright: ignore[reportPrivateUsage]
        assert len(held) <= 1
        await minutes(q, 5)
        assert reply_to(sup, tg) is not None
        assert len(q.channel.adapter.log) == 1  # the Telegram answer, once; never the app's
        assert q.channel.adapter.log[0].text == reply_to(sup, tg)[0]  # type: ignore[index]


async def test_d13_an_erased_source_erases_an_app_reply_and_nothing_is_sent(
    tmp_path: Path,
) -> None:
    holder: dict[str, Any] = {}

    def steps(prompt: str, n: int) -> Any:
        if n == 1:
            # The model works; meanwhile the cited calendar event is erased.
            store = holder["sup"].store
            with store.writer.transaction() as conn:
                conn.execute(
                    "UPDATE source_events SET retention = 'erased'"
                    " WHERE event_id NOT LIKE 'evt_ownerchat_%'"
                )
            return "The meeting is at 14:00."
        return "ok"

    q = routing_rig(tmp_path, script=steps)
    async with running(q.supervisor()) as sup:
        holder["sup"] = sup
        turn = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        found = reply_to(sup, turn)
        assert found is not None
        assert found[0] == "[erased]" and found[1]["outcome"] == "erased"
        assert q.channel.adapter.log == []


async def test_d14_minimal_replies_store_the_whole_text_for_an_app_turn(tmp_path: Path) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        deps = sup._ask  # pyright: ignore[reportPrivateUsage]
        assert deps is not None
        object.__setattr__(deps, "minimal_replies", True)  # PA_TELEGRAM_MINIMAL_REPLIES on
        turn = put(sup, QUESTION, app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        found = reply_to(sup, turn)
        assert found is not None and found[0].startswith("It is at 14:00")  # no pointer
        assert q.channel.adapter.log == []


# --- D15, D16: lan turns are not learned from ----------------------------------------------------


def _answered(sup: Supervisor, mid: str, chat: str, text: str) -> Turn:
    log = ConversationLog(sup.store, sup._clock)  # pyright: ignore[reportPrivateUsage]
    turn = log.record_owner_message(
        ctx(), connection_id=str(CONTROL_CONN), chat_id=chat, provider_message_id=mid, text=text
    )
    log.record_reply(ctx(), turn, "fine", plan={"outcome": "answered", "tainted": False})
    return turn


SHAPES = [
    (APP_CHAT_ID, f"{API_APP_PREFIX}{uuid.uuid4()}", "loopback", True),
    (APP_CHAT_ID, f"{API_APP_PREFIX}{str(uuid.uuid4()).upper()}", "lan", False),
    (APP_CHAT_ID, f"{LAN_APP_PREFIX}{uuid.uuid4()}", "lan", False),
    (APP_CHAT_ID, f"{API_APP_PREFIX}{str(uuid.uuid4())[: 35 - 1]}", "lan", False),
    (APP_CHAT_ID, f"{API_APP_PREFIX}{uuid.uuid4()}x", "lan", False),
    (APP_CHAT_ID, "123456789", "lan", False),  # an app resource with a Telegram-shaped ID
    (CLI_CHAT_ID, f"{API_TERMINAL_PREFIX}{uuid.uuid4()}", "loopback", True),
    (CLI_CHAT_ID, "cli_0123456789abcdef", "loopback", True),
    (CONTROL_CHAT, "555", None, True),
]


@pytest.mark.parametrize(("chat", "mid", "origin", "learnable"), SHAPES)
async def test_d16_python_and_sql_agree_about_every_transport_id_shape(
    tmp_path: Path, chat: str, mid: str, origin: str | None, learnable: bool
) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        turn = _answered(sup, mid, chat, "remember that I like tea")
        log = ConversationLog(sup.store, sup._clock)  # pyright: ignore[reportPrivateUsage]
        since = sup._clock.now() - timedelta(days=1)  # pyright: ignore[reportPrivateUsage]
        joined = [t for t in log.unanswered(ctx(), since, routed=True)]
        assert joined == []  # it has a reply
        # `turn_origin` needs the joined resource; build it from the stored event like a reader.
        assert turn_origin(_joined(turn, chat)) == origin
        pending = {t.seq for t in log.facts_pending(ctx(), since=since, limit=10)}
        learned = {t.seq for t in log.learn_turns(ctx(), since=since, limit=10)}
        assert (turn.seq in pending) is learnable
        assert (turn.seq in learned) is learnable


async def test_d16_the_routed_selection_agrees_with_the_shape_table(tmp_path: Path) -> None:
    q = routing_rig(tmp_path, open_channel=False)
    async with running(q.supervisor()) as sup:
        log = ConversationLog(sup.store, sup._clock)  # pyright: ignore[reportPrivateUsage]
        since = sup._clock.now() - timedelta(days=1)  # pyright: ignore[reportPrivateUsage]
        stored: dict[str, Turn] = {}
        for index, (chat, mid, _, _) in enumerate(SHAPES):
            stored[mid] = log.record_owner_message(
                ctx(),
                connection_id=str(CONTROL_CONN),
                chat_id=chat,
                provider_message_id=mid,
                text=f"question {index}",
            )
        selected = {
            t.provider_message_id for t in log.unanswered(ctx(), since, routed=True, telegram=False)
        }
        with_telegram = {t.provider_message_id for t in log.unanswered(ctx(), since, routed=True)}
    app_and_terminal = {m for c, m, _, _ in SHAPES if c == APP_CHAT_ID or m.startswith("terminal:")}
    assert selected == app_and_terminal  # the CliAsk's `cli_<hex>` turn is never selected
    assert with_telegram == app_and_terminal | {"555"}
    assert "cli_0123456789abcdef" not in with_telegram


async def test_d15_the_background_passes_never_receive_a_lan_turns_text(tmp_path: Path) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        loop_turn = _answered(sup, app_id(), APP_CHAT_ID, "loopback words for the passes")
        lan_turn = _answered(sup, f"{LAN_APP_PREFIX}{uuid.uuid4()}", APP_CHAT_ID, "lan words")
        odd_turn = _answered(sup, "app:strange", APP_CHAT_ID, "odd words")
        log = ConversationLog(sup.store, sup._clock)  # pyright: ignore[reportPrivateUsage]
        since = sup._clock.now() - timedelta(days=1)  # pyright: ignore[reportPrivateUsage]
        assert [t.seq for t in log.facts_pending(ctx(), since=since, limit=10)] == [loop_turn.seq]
        assert [t.seq for t in log.learn_turns(ctx(), since=since, limit=10)] == [loop_turn.seq]
        assert lan_turn.seq != odd_turn.seq


# --- D17: the CLI's own turns --------------------------------------------------------------------


async def test_d17_the_clis_own_terminal_turns_stay_the_clis_and_api_ones_are_answered(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        own = put(sup, QUESTION, "cli_0123456789abcdef", chat=CLI_CHAT_ID)
        api = put(sup, "tomorrow?", f"{API_TERMINAL_PREFIX}{uuid.uuid4()}", chat=CLI_CHAT_ID)
        await minutes(q, 4)  # inside the ten-minute window
        assert reply_to(sup, own) is None  # never selected, answered or apologised for
        assert reply_to(sup, api) is not None
        assert q.channel.adapter.log == []
        late = put(
            sup, "much later?", "cli_fedcba9876543210", chat=CLI_CHAT_ID, ago=timedelta(minutes=30)
        )
        await minutes(q, 3)
        assert reply_to(sup, late) is None  # not apologised for either
        assert len(q.spy.prompts) == 1


# --- D18: one cap for the three interfaces -------------------------------------------------------


async def test_d18_telegrams_cap_counts_the_database_and_a_refusal_takes_no_slot(
    w: World,
) -> None:
    loop, _, log = conversation_loop(w, ask_per_hour=3)
    for n in range(2):  # two app questions stored this hour
        log.record_owner_message(
            loop_ctx(),
            connection_id=CONTROL_CONN,
            chat_id=APP_CHAT_ID,
            provider_message_id=app_id(),
            text=f"app question {n}",
        )
    third = loop.process(qmsg(w, "a Telegram question"))
    assert third.outcome is LoopOutcome.QUEUED  # the third of the hour: admitted
    slots = len(loop._asked)  # pyright: ignore[reportPrivateUsage]
    fourth = loop.process(qmsg(w, "one more Telegram question"))
    assert fourth.outcome is LoopOutcome.REPLIED
    assert w.channel.log[-1].text == fallback("rate", "en")
    assert len(loop._asked) == slots  # pyright: ignore[reportPrivateUsage]  # the refusal took none
    assert log.count(loop_ctx()) == 3


async def test_d18_a_redelivered_telegram_update_at_the_cap_is_not_a_rate_refusal(
    w: World,
) -> None:
    loop, _, log = conversation_loop(w, ask_per_hour=1)
    question = qmsg(w, "the only question this hour", provider_message_id="pm_cap")
    assert loop.process(question).outcome is LoopOutcome.QUEUED
    slots = len(loop._asked)  # pyright: ignore[reportPrivateUsage]
    loop.process(question)  # the same update delivered again, now at the cap
    assert w.channel.log == []  # no "rate" line: the seen-store answered first
    assert len(loop._asked) == slots  # pyright: ignore[reportPrivateUsage]
    assert log.count(loop_ctx()) == 1


# --- D19: an unjoined turn never sends -----------------------------------------------------------


async def test_d19_a_turn_with_no_interface_is_recorded_and_sent_nowhere(tmp_path: Path) -> None:
    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        log = ConversationLog(sup.store, sup._clock)  # pyright: ignore[reportPrivateUsage]
        plain = log.record_owner_message(
            ctx(),
            connection_id=str(CONTROL_CONN),
            chat_id=CONTROL_CHAT,
            provider_message_id="tg_unjoined",
            text=QUESTION,
        )
        assert plain.interface is None  # this reader did not join the event
        deps = sup._ask  # pyright: ignore[reportPrivateUsage]
        assert deps is not None
        async with sup.model_lock:
            pass
        assert await sup._answer(deps, q.channel, plain)  # pyright: ignore[reportPrivateUsage]
        assert reply_to(sup, plain) is not None
        assert q.channel.adapter.log == [] and q.spy.prompts == []
        assert action_count(sup) == 0
        with sup.store.db.reader():
            pass
        for turn in log.unanswered(ctx(), sup._clock.now() - timedelta(days=1), routed=True):  # pyright: ignore[reportPrivateUsage]
            assert turn.interface in set(OwnerInterface)


def test_a_joined_turn_equals_an_unjoined_one() -> None:
    at = datetime(2026, 11, 27, tzinfo=UTC)
    bare = Turn(1, "s", "owner", "hi", at)
    joined = Turn(1, "s", "owner", "hi", at, resource_id=APP_CHAT_ID, connection_id="c")
    assert bare == joined  # the new fields stay out of equality
    assert joined.interface is OwnerInterface.APP and bare.interface is None


# --- H1a-2: a re-pair never lets a stale connection be answered ---------------------------------

NEW_BOT_CONN = ConnectionId("conn_owner_new_bot")
NEW_BOT_CHAT = "chat_owner_new_bot"


def put_on(sup: Supervisor, connection: str, chat: str, mid: str, text: str = QUESTION) -> Turn:
    """Store a question on an explicit connection, as a loop or a route of an earlier design did."""
    turn = ConversationLog(sup.store, sup._clock).record_owner_message(  # pyright: ignore[reportPrivateUsage]
        ctx(),
        connection_id=connection,
        chat_id=chat,
        provider_message_id=mid,
        text=text,
        sent_at=sup._clock.now(),  # pyright: ignore[reportPrivateUsage]
    )
    sup.wake_ask()
    return turn


def repaired_rig(tmp_path: Path) -> Routing:
    """Old bot A (`CONTROL_CONN`) is still in the database and active; the owner re-paired to bot
    B, and the open channel is B's."""
    q = routing_rig(tmp_path, open_channel=False)
    with open_store(q.rig.db) as store:
        store.connections.register_connection(
            d6_ctx(OWNER),
            Connection(
                connection_id=NEW_BOT_CONN,
                owner_id=OWNER,
                provider="telegram",
                provider_principal="principal_synthetic_b",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            q.rig.vt.clock.now(),
        )
    q.channel = TypingChannel(
        FakeOwnerChannel(str(NEW_BOT_CONN), NEW_BOT_CHAT, q.rig.vt.clock, owner_handle=OWNER_HANDLE)
    )
    q.holder["channel"] = q.channel
    return q


async def test_h1a2_a_re_pair_gets_the_stale_connection_a_fixed_reply_and_nothing_else(
    tmp_path: Path,
) -> None:
    q = repaired_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        old_tg = put_on(sup, str(CONTROL_CONN), CONTROL_CHAT, "tg_old_bot")
        old_app = put_on(sup, str(CONTROL_CONN), APP_CHAT_ID, app_id())
        await minutes(q, 3)
        for stale in (old_tg, old_app):
            found = reply_to(sup, stale)
            assert found is not None
            text, plan = found
            assert plan == {"outcome": "expired", "reason": "connection_changed"}
            assert text == fallback("stale", None)
        # (a) and (c): no model call, nothing delivered to B, no task or intent key on A.
        assert q.spy.prompts == [] and q.spy.agents == []
        assert q.channel.adapter.log == [] and q.channel.typed == 0
        assert action_count(sup) == 0
        # (e): no agent is keyed to the old connection.
        assert all(key[0] != str(CONTROL_CONN) for key in sup._chat_agents)  # pyright: ignore[reportPrivateUsage]
        # (b): a Telegram turn on B is answered as before, through B's channel.
        fresh_tg = put_on(sup, str(NEW_BOT_CONN), NEW_BOT_CHAT, "tg_new_bot")
        # (d): a new app question after the re-pair goes to the local connection.
        fresh_app = put(sup, "and tomorrow?", app_id(), chat=APP_CHAT_ID)
        await minutes(q, 3)
        for turn in (fresh_tg, fresh_app):
            found = reply_to(sup, turn)
            assert found is not None and found[1]["outcome"] == "answered"
        kept = {key[0] for key in sup._chat_agents}  # pyright: ignore[reportPrivateUsage]
        assert kept == {str(NEW_BOT_CONN), str(LOCAL_OWNER_CONNECTION_ID)}
        assert len(q.channel.adapter.log) == 1  # only the Telegram turn on B was delivered


async def test_h1a2_the_interface_connection_is_the_local_one_with_the_channel_open_or_closed(
    tmp_path: Path,
) -> None:
    from pa.appserver.chat import InterfaceState

    for index, open_channel in enumerate((True, False)):
        (tmp_path / str(index)).mkdir()
        q = routing_rig(tmp_path / str(index), open_channel=open_channel)
        sup = q.supervisor()
        async with running(sup):
            found = sup.interface_connection()
            assert found.state is InterfaceState.OK
            assert found.connection_id == LOCAL_OWNER_CONNECTION_ID
