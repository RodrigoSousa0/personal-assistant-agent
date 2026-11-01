"""D4.15 end to end: the owner's Telegram chat through `pa run`'s supervisor.

The owner switches a skill on with `/skills`, asks in plain words, gets a proposal with the exact
approval line, and only that line changes the (synthetic) calendar, once. A scripted model plays
the classifier and the slot filler; the calendar is `FakeCalendar`, which has the fault modes of a
real provider (a lost answer, a timeout). Synthetic data only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.connectors.calendar_write import NO_WRITE_SCOPE_REPLY
from pa.core.ids import OwnerId
from pa.core.models import CapabilityId, RuntimeMode
from pa.ops.runtime import AskDeps, ChatWiring
from tests.integration.telegram_support import OTHER_USER_ID, failure
from tests.integration.test_ask_john import honest
from tests.integration.test_end_to_end import prepare, say_as
from tests.integration.test_nl_actions import (
    NO_TRIAGE,
    Chat,
    Mind,
    Prepared,
    chat_world,
    say,
    settle,
)
from tests.integration.test_run_supervisor import running

pytestmark = pytest.mark.anyio
CHAT_OWNER = OwnerId("owner_e2e")  # the owner `prepare` sets up through `pa setup`

CALENDAR_PROVIDER = "calendar_fixture"  # the provider of the synthetic calendar connection
APPROVE = re.compile(r"Approve: (/approve (\S+) (\S+) (\S+))")
FRIDAY_15H = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # 15:00 in Brussels, CET since the 25th

_MESSAGE = re.compile(r'<owner-message-data>\n[^\n]*\n("(?:[^"\\]|\\.)*")\n</owner-message-data>')


@pytest.fixture
def prepared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    cfg, vt, secrets, _seams, _lines = prepare(tmp_path, monkeypatch)
    return Prepared(cfg, vt, secrets)


def record(**fields: Any) -> str:
    base: dict[str, Any] = dict(
        intent="question",
        decision=None,
        title=None,
        when_text=None,
        old_when_text=None,
        day_text=None,
        target_text=None,
        ordinal=None,
        ambiguous=False,
        skill=None,
    )
    base.update(fields)
    return json.dumps(base)


@dataclass
class ToolMind(Mind):
    """The scripted model for every role, with the chat tools' two calls told apart: the
    classifier (by its instructions) and the slot filler (by its procedure block)."""

    intents: dict[str, str] = field(default_factory=dict)
    slots: dict[str, str] = field(default_factory=dict)

    def build(self) -> FunctionModel:
        async def respond(messages: Any, info: Any) -> ModelResponse:
            system = info.instructions or ""
            prompt = "\n".join(
                str(part.content)
                for m in messages
                for part in getattr(m, "parts", ())
                if getattr(part, "part_kind", "") == "user-prompt"
            )
            found = _MESSAGE.search(prompt)
            owner_text = json.loads(found.group(1)) if found else ""
            body: str
            if system.startswith("You classify one message"):
                kind = "intent"
                body = self.intents.get(owner_text, record())
            elif system.startswith("You fill in the slots"):
                kind = "slots"
                body = self.slots[owner_text]
            elif system.startswith("You are John"):
                kind, body = "ask", json.dumps(honest(prompt))
            elif system.startswith("You read one message"):
                kind, body = "profile", json.dumps({"items": []})
            else:
                kind, body = "triage", NO_TRIAGE
            self.calls.append((kind, prompt))
            return ModelResponse(
                parts=[TextPart(body)], usage=RequestUsage(input_tokens=300, output_tokens=60)
            )

        return FunctionModel(
            respond,
            model_name="synthetic-chat-runtime",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )


def tool_chat(
    prepared: Prepared,
    mind: ToolMind,
    *,
    problem: str | None = None,
) -> Chat:
    """The runtime of `pa run` over the synthetic world, with the chat tools wired and both
    calendar capabilities going to the fake calendar."""
    chat = chat_world(prepared, mind)
    parts = chat.world.parts
    parts.effect_adapters = {
        CapabilityId.CALENDAR_MOVE_EVENT: chat.calendar,
        CapabilityId.CALENDAR_CREATE_EVENT: chat.calendar,
    }
    wiring = ChatWiring(
        calendar_problem=(lambda: problem) if problem is not None else None,
        calendar_provider=CALENDAR_PROVIDER,
    )
    ask = parts.ask
    assert ask is not None

    def with_chat(store: Any) -> AskDeps | None:
        deps = ask(store)
        return None if deps is None else replace(deps, chat=wiring)

    parts.ask = with_chat
    return chat


def calendar_attempts(world: Any) -> list[tuple[Any, ...]]:
    """Dispatch attempts of the calendar write only (owner notices are dispatched too)."""
    return world.query(
        "SELECT COUNT(*) FROM dispatch_attempts d JOIN actions a ON a.action_id = d.action_id"
        " WHERE a.capability = 'calendar_create_event'"
    )


def calendar_actions(world: Any) -> list[tuple[Any, ...]]:
    return world.query("SELECT COUNT(*) FROM actions WHERE capability LIKE 'calendar_%'")


def models_calls(mind: ToolMind, role: str) -> int:
    return len(mind.of(role))


def script(mind: ToolMind) -> ToolMind:
    mind.intents["add dentist Friday at 3pm"] = record(
        intent="tool_request", skill="calendar-create-event"
    )
    mind.slots["add dentist Friday at 3pm"] = json.dumps(
        dict(title="dentist", when_text="Friday at 3pm", duration_text=None, ambiguous=False)
    )
    return mind


async def prepared_request(chat: Chat) -> tuple[str, str]:
    """Switch the skill on and ask; returns the reply and the exact approval line."""
    world = chat.world
    (enabled,) = await say(world, "/skills enable calendar-create-event")
    assert "calendar-create-event" in enabled
    (reply,) = await say(world, "add dentist Friday at 3pm")
    match = APPROVE.search(reply)
    assert match is not None, reply
    return reply, match.group(1)


async def test_ask_in_plain_words_then_the_exact_line_changes_the_calendar_once(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world, calendar = chat.world, chat.calendar
    async with running(world.supervisor):
        reply, line = await prepared_request(chat)
        # One selection call and one slot call for the request; the task commands before it made
        # none, and the reply says a changed request is a new message, not an edit of this one.
        assert (models_calls(mind, "intent"), models_calls(mind, "slots")) == (1, 1)
        assert "send a new message" in reply
        action_id = APPROVE.search(reply).group(2)  # type: ignore[union-attr]  # matched above
        assert world.query("SELECT state FROM actions WHERE action_id = ?", action_id) == [
            ("awaiting_approval",)
        ]
        assert calendar.creates == 0

        # A third party sending the exact line decides nothing.
        say_as(world, line, who=OTHER_USER_ID)
        await world.vt.run_for(timedelta(minutes=1))
        assert world.query("SELECT COUNT(*) FROM approval_decisions") == [(0,)]
        assert calendar.creates == 0

        # The owner's own exact line dispatches it, once, and the receipt confirms it.
        world.say(line)
        await world.vt.run_for(timedelta(minutes=3))
        assert calendar.creates == 1
        assert world.query("SELECT state FROM actions WHERE action_id = ?", action_id) == [
            ("confirmed",)
        ]
        assert calendar_attempts(world) == [(1,)]
        world.say(line)  # the same line again is a no-op
        await world.vt.run_for(timedelta(minutes=5))
    assert calendar.creates == 1
    assert world.query("SELECT COUNT(*) FROM approval_decisions") == [(1,)]
    assert world.fake.violations == []
    await world.close()


async def test_a_lost_answer_after_the_provider_accepted_is_one_event_not_two(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world, calendar = chat.world, chat.calendar
    async with running(world.supervisor):
        _, line = await prepared_request(chat)
        calendar.crash_after_accept_next()
        world.say(line)
        await world.vt.run_for(timedelta(minutes=30))
    # The write went out once; the answer was lost; reading the event back by its own ID
    # confirmed it. Nothing wrote a second event.
    assert calendar.creates == 1
    assert world.query("SELECT state FROM actions WHERE capability = 'calendar_create_event'") == [
        ("confirmed",)
    ]
    assert calendar_attempts(world) == [(1,)]
    await world.close()


async def test_a_timeout_is_unknown_and_is_never_repeated(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world, calendar = chat.world, chat.calendar
    async with running(world.supervisor):
        _, line = await prepared_request(chat)
        calendar.timeout_next()
        world.say(line)
        await world.vt.run_for(timedelta(minutes=30))
    assert calendar.creates == 0
    assert world.query("SELECT state FROM actions WHERE capability = 'calendar_create_event'") == [
        ("unknown",)
    ]
    assert calendar_attempts(world) == [(1,)]  # no automatic retry
    await world.close()


async def test_with_the_skill_off_the_owner_is_pointed_to_skills_and_nothing_is_prepared(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        (reply,) = await say(world, "add dentist Friday at 3pm")
    assert "/skills" in reply  # the owner learns where the skills are
    assert calendar_actions(world) == [(0,)]
    assert models_calls(mind, "slots") == 0
    await world.close()


async def test_without_the_calendar_write_consent_the_reply_names_the_command_and_asks_nothing(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind, problem=NO_WRITE_SCOPE_REPLY)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")
        (reply,) = await say(world, "add dentist Friday at 3pm")
    assert "john google consent" in reply
    assert calendar_actions(world) == [(0,)]
    assert models_calls(mind, "slots") == 0  # no model call spent on a request that cannot run
    await world.close()


async def test_a_task_command_still_costs_one_model_call_with_every_skill_on(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    mind.intents["accept that task"] = record(
        intent="decide_task", decision="accept", target_text="that task"
    )
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")
        before = models_calls(mind, "intent")
        await say(world, "accept that task")
    assert models_calls(mind, "intent") - before == 1
    assert models_calls(mind, "slots") == 0
    await world.close()


async def test_a_move_request_with_its_skill_off_says_so_and_changes_nothing(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    mind.intents["move my 3pm to 4pm"] = record(
        intent="calendar_change", old_when_text="3pm", when_text="4pm"
    )
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")  # another skill is on
        (reply,) = await say(world, "move my 3pm to 4pm")
    assert "John AI" in reply and "/skills" in reply and "skill is off" in reply
    assert world.query("SELECT COUNT(*) FROM actions WHERE capability = 'calendar_move_event'") == [
        (0,)
    ]
    assert models_calls(mind, "slots") == 0
    await world.close()


# --- the real wiring of `pa run` and the john session -------------------------------------------


def runtime_parts(prepared: Prepared, mode: RuntimeMode) -> Any:
    from pa.app import RuntimeSeams, _runtime_parts
    from pa.connectors.fake_gmail import FakeGmailApi
    from tests.integration.test_end_to_end import FakeGoogle

    settings = prepared.settings.model_copy(update={"mode": mode})
    mind = ToolMind()
    parts, _close = _runtime_parts(
        settings,
        CHAT_OWNER,
        RuntimeSeams(
            legacy_ask=True,  # the old ask path; D4.17c removes it
            secrets=prepared.secrets,
            google=FakeGoogle(FakeGmailApi()),
            model=mind.build,
            clock=prepared.vt.clock,
        ),
    )
    return parts, settings


def test_personal_mode_registers_one_live_calendar_adapter_for_both_calendar_capabilities(
    prepared: Prepared,
) -> None:
    from pa.connectors.calendar_write import LiveCalendarAdapter

    parts, _ = runtime_parts(prepared, RuntimeMode.PERSONAL)
    adapters = parts.effect_adapters
    assert set(adapters) == {
        CapabilityId.CALENDAR_MOVE_EVENT,
        CapabilityId.CALENDAR_CREATE_EVENT,
        CapabilityId.CALENDAR_DELETE_EVENT,
    }
    assert isinstance(adapters[CapabilityId.CALENDAR_CREATE_EVENT], LiveCalendarAdapter)
    assert (
        adapters[CapabilityId.CALENDAR_CREATE_EVENT]
        is adapters[CapabilityId.CALENDAR_MOVE_EVENT]
        is adapters[CapabilityId.CALENDAR_DELETE_EVENT]
    )
    assert parts.calendar_health is not None


def test_fixture_mode_never_gets_a_live_calendar_writer_or_the_chat_tools(
    prepared: Prepared,
) -> None:
    parts, _ = runtime_parts(prepared, RuntimeMode.FIXTURE)
    assert dict(parts.effect_adapters) == {} and parts.calendar_health is None


def test_the_ask_path_of_personal_mode_carries_the_chat_wiring_the_session_shares(
    prepared: Prepared,
) -> None:
    from pa.db.store import open_store
    from pa.ops.runtime import database_path

    parts, settings = runtime_parts(prepared, RuntimeMode.PERSONAL)
    store = open_store(database_path(settings))
    try:
        assert parts.ask is not None
        deps = parts.ask(store)
        assert deps is not None and deps.chat is not None
        # The calendar problem is the adapter's own: with no Google consent stored it names the
        # command, and the session's ChatTools gets the same callable.
        assert deps.chat.calendar_problem is not None
        assert deps.chat.calendar_problem() == NO_WRITE_SCOPE_REPLY
    finally:
        store.close()


# --- the plain-language approval request is a real approval request (N1) ---------------


def code_spans(sent: dict[str, Any]) -> list[str]:
    """The text each `code` entity of a sent message covers (offsets are UTF-16 units)."""
    units = sent["text"].encode("utf-16-le")
    return [
        units[e["offset"] * 2 : (e["offset"] + e["length"]) * 2].decode("utf-16-le")
        for e in sent.get("entities", [])
        if e["type"] == "code"
    ]


async def test_the_create_request_has_the_request_last_one_code_entity_and_no_stored_nonce(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        reply, line = await prepared_request(chat)
        await world.vt.run_for(timedelta(minutes=2))
    nonce = line.split()[-1]
    # The request is the last thing in the message, and the fixed footer sits above it.
    lines = reply.rstrip().splitlines()
    assert lines[-3].startswith("Valid until ")
    assert lines[-2] == f"Approve: {line}"
    assert lines[-1].startswith("Deny: /deny ")
    assert reply.index("send a new message") < reply.index("Valid until")
    # Exactly one tap-to-copy span, and it is the approve command.
    request = next(m for m in world.fake.sent if "Approve: /approve" in m["text"])
    assert code_spans(request) == [line]
    # The nonce was shown once: not in the conversation, the plan, any log or any model prompt.
    assert nonce not in " ".join(r[0] for r in world.query("SELECT text FROM conversation_turns"))
    assert nonce not in " ".join(
        str(r[0]) for r in world.query("SELECT plan_json FROM conversation_turns")
    )
    assert nonce not in " ".join(p for _, p in mind.calls)
    # And the stored notice no longer holds it once it was delivered.
    stored = world.query("SELECT payload_json FROM actions WHERE capability = 'notify_owner'")
    assert all(nonce not in str(row[0]) for row in stored)


async def test_a_request_whose_first_send_was_refused_is_resent_as_the_same_marked_request(
    prepared: Prepared,
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")
        world.fake.script["sendMessage"] = [lambda _r: failure(400, "Bad Request: refused")]
        world.say("add dentist Friday at 3pm")
        await settle(world, lambda: any("Approve: /approve" in t for t in world.replies()), 240)
    request = next(m for m in world.fake.sent if "Approve: /approve" in m["text"])
    (span,) = code_spans(request)
    assert span.startswith("/approve act_")
    assert world.fake.violations == []
    await world.close()


async def test_the_move_request_is_marked_too(prepared: Prepared) -> None:
    mind = ToolMind()
    mind.intents["move my 3pm to 4pm"] = record(
        intent="calendar_change", old_when_text="3pm", when_text="4pm"
    )
    mind.slots["move my 3pm to 4pm"] = json.dumps(
        dict(
            when_text="4pm",
            old_when_text="3pm",
            day_text=None,
            target_text=None,
            ambiguous=False,
        )
    )
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-move-event")
        (reply,) = await say(world, "move my 3pm to 4pm")
    line = APPROVE.search(reply)
    assert line is not None
    assert reply.rstrip().splitlines()[-2] == f"Approve: {line.group(1)}"
    request = next(m for m in world.fake.sent if "Approve: /approve" in m["text"])
    assert code_spans(request) == [line.group(1)]
    await world.close()
