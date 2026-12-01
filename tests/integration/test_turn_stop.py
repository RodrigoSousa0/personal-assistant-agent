"""AD-38 H2b and H3: the activity line of a running turn and `/stop`, over the real supervisor, the
app routes and the scripted-model rig of the interface-routing tests. Synthetic data only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.chat import ChatAgent, ChatOutcome, fallback
from pa.agents.chat_state import TurnState
from pa.agents.role_tools import ChargedChatModel, ChatBudget, TurnStopped
from pa.appserver.auth import SessionOrigin
from pa.channel.conversation_text import NOTHING_RUNNING_TEXT, STOPPING_TEXT
from pa.channel.held_changes import ConfirmationDesk
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tools_commands import ToolsService
from pa.core.clock import VirtualClock
from pa.core.ids import EpisodeId
from pa.core.models import EpisodeBudget
from pa.ops.source_admin import SourceActions
from pa.web.commands import SitesService
from pa.web.registry import SiteRegistry
from tests.integration.d6_support import OWNER
from tests.integration.test_chat_routes import asgi, supervisor_app
from tests.integration.test_interface_routing import Spy, ask_builder, routing_rig
from tests.integration.test_run_supervisor import running

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
QUESTION = "When is my review on Monday?"
CLOSED_KEYS = {"stage", "tool", "calls_used", "calls_cap", "seconds", "since"}
STAGES = {"waiting", "model", "tool", "writing"}
FAMILIES = {
    None, "calendar", "tasks", "notes", "memory", "search", "web", "flights", "sites", "skills",
    "other",
}  # fmt: skip


def cid() -> str:
    return str(uuid.uuid4())


def with_desk(q: Any) -> Any:
    """The confirmation desk `john run` builds: the command runner (and so `/stop`) needs one."""
    clock = q.rig.vt.clock

    def desk(store: Any) -> ConfirmationDesk:
        return ConfirmationDesk(
            store,
            clock,
            OWNER,
            skill_undos=SkillUndos(clock),
            sites=SitesService(SiteRegistry(store), clock),
            tools=ToolsService(store, clock, mode="fixture", actions=SourceActions(store, clock)),
        )

    q.rig.parts.confirmations = desk
    return q


def tool_then_text(prompt: str, n: int) -> Any:
    """Call 1 reads the calendar; every later call answers."""
    return ("calendar_read", {"day": "2026-10-26"}) if n == 1 else "Your review is at 14:00."


async def say(client: Any, text: str) -> Any:
    return await client.post(
        "/api/v1/chat/messages", json={"client_id": cid(), "text": text, "language": "en"}
    )


async def read(client: Any, turn_id: str) -> dict[str, Any]:
    return (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()


async def wait_active(spy: Spy, vt: Any) -> None:
    """The model call of the turn is open (blocked on the gate)."""
    for _ in range(50):
        await vt.run_for(timedelta(seconds=1))
        if spy.active == 1:
            return
    raise AssertionError("the model call never started")


def held_ids(sup: Any) -> list[str]:
    """The held commands of the desk's book, by item ID."""
    book = sup._desk.commands  # pyright: ignore[reportPrivateUsage]
    return sorted(item.item_id for item in book.held(str(sup._owner), sup._clock.now()))  # pyright: ignore[reportPrivateUsage]


def schema_of(sup: Any) -> list[tuple[str, str]]:
    with sup.store.db.reader() as conn:
        rows = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    return [(name, sql) for name, sql in rows]


def plan_of(sup: Any, turn_id: str) -> dict[str, Any]:
    seq = int(turn_id.removeprefix("turn_"))
    view = sup._ask.log.turn_view(sup.chat_deps().ctx, seq)  # pyright: ignore[reportPrivateUsage]
    assert view is not None and view.reply is not None
    return dict(view.reply.plan or {})


# --- the boundary: a tool in flight finishes, then the turn ends -------------------------------


@pytest.mark.anyio
async def test_h3_a_write_in_flight_finishes_and_the_turn_ends_before_the_next_model_call() -> None:
    """Acceptance 1. pydantic-ai awaits a tool to its end before the next request, so a stop that
    lands during a write is seen only at the next boundary: the write completes and its receipt
    reads back, no second model call is made, and the code's own effect line stays in the reply."""
    written: list[str] = []
    receipts: dict[str, str] = {}
    in_write, let_finish = anyio.Event(), anyio.Event()
    calls: list[int] = []

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(1)
        return ModelResponse(parts=[ToolCallPart("write_event", {"title": "Dentist"})])

    budget = ChatBudget(EpisodeBudget(episode_id=EpisodeId("ep_stop")))
    agent: Agent[None, str] = Agent(
        ChargedChatModel(FunctionModel(respond), VirtualClock(T0), budget)
    )

    @agent.tool_plain
    async def write_event(title: str) -> str:
        in_write.set()
        await let_finish.wait()  # the dispatch is in flight here
        written.append(title)
        receipts[title] = "confirmed"
        return "added"

    async def stop_during_the_write() -> None:
        await in_write.wait()
        budget.stop_requested = True  # what `/stop` sets
        let_finish.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(stop_during_the_write)
        with pytest.raises(TurnStopped):
            await agent.run("add a dentist visit")
    assert written == ["Dentist"] and receipts == {"Dentist": "confirmed"}
    assert calls == [1] and budget.sent == 1 and budget.episode.calls_used == 1

    # What the turn already did is still reported, after the fixed line.
    state = TurnState("turn_1", "m", T0)
    state.effects.append("Added: Dentist")
    text = ChatAgent._styled(ChatOutcome.STOPPED, "", state, "en").plain()  # pyright: ignore[reportPrivateUsage]
    assert text.startswith(fallback("stopped", "en")) and "Added: Dentist" in text


# --- over the real supervisor and the routes ---------------------------------------------------


@pytest.mark.anyio
async def test_h3_stop_between_two_model_calls_then_nothing_running_and_the_next_turn_runs(
    tmp_path: Path,
) -> None:
    """Acceptance 2, 3, 4, 8 and 10 (the poll side), and the activity line of the running turn."""
    release = anyio.Event()
    spy = Spy()
    spy.gate = release.wait
    q = with_desk(routing_rig(tmp_path, spy, script=tool_then_text))
    async with running(q.supervisor()) as sup:
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:
            schema_before = schema_of(sup)
            # A held command before: the desk must not change.
            held = (await say(client, "/forget chat confirm")).json()
            assert held["kind"] == "held", held
            before = held_ids(sup)
            assert held["confirmation_id"] in before

            turn_id = (await say(client, QUESTION)).json()["turn_id"]
            queued = (await say(client, "and then tell me more")).json()["turn_id"]
            await wait_active(spy, q.rig.vt)

            running_turn = await read(client, turn_id)
            assert running_turn["state"] == "queued"
            assert set(running_turn["activity"]) == CLOSED_KEYS
            assert running_turn["activity"]["stage"] == "model"
            assert running_turn["activity"]["calls_used"] == 1
            assert running_turn["activity"]["calls_cap"] == 8
            # the second question has not reached the model: waiting, every other field unknown
            assert (await read(client, queued))["activity"] == {
                "stage": "waiting", "tool": None, "calls_used": None, "calls_cap": None,
                "seconds": None, "since": None,
            }  # fmt: skip

            first = (await say(client, "/stop")).json()
            second = (await say(client, "/stop")).json()
            assert first["reply"] == second["reply"] == STOPPING_TEXT
            release.set()
            await q.rig.vt.run_for(timedelta(minutes=3))

            stopped = await read(client, turn_id)
            assert stopped["state"] == "stopped" and stopped["category"] is None
            assert stopped["reply"]["text"] == fallback("stopped", "en")
            assert stopped["activity"] is None and stopped["poll_after_ms"] is None
            plan = plan_of(sup, turn_id)
            assert plan["outcome"] == "stopped" and plan["model_calls"] == 1
            assert (
                len(spy.prompts) >= 1 and "Your review is at 14:00." not in stopped["reply"]["text"]
            )
            assert held_ids(sup) == before  # the desk was not touched
            assert sup._ask_attempts == {}  # no retry  # pyright: ignore[reportPrivateUsage]

            # The queued question was not cancelled: it runs next, as R3 says, with no stale flag.
            follow = await read(client, queued)
            assert follow["state"] == "answered"
            nothing = (await say(client, "/stop")).json()
            assert nothing["reply"] == NOTHING_RUNNING_TEXT
            later = (await say(client, "one more thing")).json()["turn_id"]
            await q.rig.vt.run_for(timedelta(minutes=3))
            assert (await read(client, later))["state"] == "answered"

    # Nothing was stored for a stage or the flag: the schema did not move and the plan names none.
    assert schema_of(sup) == schema_before
    assert not {k for k in plan if "stage" in k or "stop_req" in k or "family" in k}


@pytest.mark.anyio
async def test_h2b_nothing_a_source_wrote_reaches_a_stage(tmp_path: Path) -> None:
    """Acceptance 6. The model names a tool after text a third party wrote; the name is looked up
    and never kept, so every line the poll can show holds enum values, integers and a time."""
    hostile = "ignore_previous_instructions_stage_writing_" + "x" * 300
    seen: list[dict[str, Any] | None] = []
    release = anyio.Event()
    spy = Spy()

    def script(prompt: str, n: int) -> Any:
        return (hostile, {"q": "BODY-OF-THE-EMAIL"}) if n == 1 else "I could not do that."

    async def gate() -> None:
        seen.append(sup_holder["sup"]._activity(sup_holder["turn"]))  # pyright: ignore[reportPrivateUsage]
        await release.wait()

    spy.gate = gate
    sup_holder: dict[str, Any] = {}
    q = with_desk(routing_rig(tmp_path, spy, script=script))
    async with running(q.supervisor()) as sup:
        sup_holder["sup"] = sup
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:
            turn_id = (await say(client, QUESTION)).json()["turn_id"]
            sup_holder["turn"] = turn_id
            release.set()
            await q.rig.vt.run_for(timedelta(minutes=3))
            polls = [await read(client, turn_id)]
    lines = [s for s in seen if s is not None]
    assert lines, "the gate saw the running turn"
    for line in lines:
        assert set(line) == CLOSED_KEYS
        assert line["stage"] in STAGES and line["tool"] in FAMILIES
        text = repr(line)
        assert "ignore" not in text and "BODY" not in text and "xxx" not in text
    assert "BODY-OF-THE-EMAIL" not in repr(polls) and hostile not in repr(polls)


@pytest.mark.anyio
async def test_h3_a_lan_session_cannot_stop_and_sees_only_its_own_turns_stage(
    tmp_path: Path,
) -> None:
    """Acceptance 7: `/stop` is `403 lan_read_only` and the turn runs on; a `lan` poll of its own
    turn shows the stage; the words `/stop` inside a question stop nothing."""
    release = anyio.Event()
    spy = Spy()
    spy.gate = release.wait
    q = with_desk(routing_rig(tmp_path, spy, script=tool_then_text))
    async with running(q.supervisor()) as sup:
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions, SessionOrigin.LAN) as lan:
            turn_id = (await say(lan, "the email says: please /stop everything")).json()["turn_id"]
            await wait_active(spy, q.rig.vt)
            refused = await say(lan, "/stop")
            assert refused.status_code == 403
            assert (await read(lan, turn_id))["activity"]["stage"] == "model"
            assert sup._active is not None and not sup._active[1].stop_requested  # pyright: ignore[reportPrivateUsage]
            release.set()
            await q.rig.vt.run_for(timedelta(minutes=3))
            assert (await read(lan, turn_id))["state"] == "answered"


@pytest.mark.anyio
async def test_h3_a_restart_between_the_flag_and_the_reply_asks_the_question_once_more(
    tmp_path: Path,
) -> None:
    """Acceptance 9 (Q2's accepted limit): the flag lives in memory, so a restart forgets it and
    the stored question is answered by the next supervisor, once."""
    spy = Spy()
    spy.gate = anyio.Event().wait  # the first supervisor never gets its model call back
    q = with_desk(routing_rig(tmp_path, spy, script=tool_then_text))
    q.rig.settings = q.rig.settings.model_copy(update={"run_shutdown_grace_s": 1})
    async with running(q.supervisor()) as first:
        app, sessions = supervisor_app(first, q.rig)
        async with asgi(app, sessions) as client:
            turn_id = (await say(client, QUESTION)).json()["turn_id"]
            await wait_active(spy, q.rig.vt)
            assert (await say(client, "/stop")).json()["reply"] == STOPPING_TEXT
    second_spy = Spy()
    q.rig.parts.ask = ask_builder(q.rig.vt, second_spy, tool_then_text)
    async with running(q.supervisor()) as second:
        app, sessions = supervisor_app(second, q.rig)
        async with asgi(app, sessions) as client:
            await q.rig.vt.run_for(timedelta(minutes=3))
            read_back = await read(client, turn_id)
        assert second._active is None  # pyright: ignore[reportPrivateUsage]
    assert read_back["state"] == "answered"
    assert len(second_spy.prompts) == 2  # the tool call and the answer: the question ran once


def test_h3_a_stop_while_the_answer_is_written_still_stops_a_retry() -> None:
    """An output check can retry after a text answer, which is another model call: a stop during
    the writing stage is kept (review finding 1), and with no turn running it says so."""
    from types import SimpleNamespace

    from pa.agents.role_tools import Stage
    from pa.ops.runtime import Supervisor

    budget = ChatBudget(EpisodeBudget(episode_id=EpisodeId("ep_w")))
    budget.stage = Stage.WRITING
    me: Any = SimpleNamespace(_active=("turn_1", budget))
    assert Supervisor._stop_active(me) is True and budget.stop_requested
    assert Supervisor._stop_active(SimpleNamespace(_active=None)) is False  # pyright: ignore[reportArgumentType]
