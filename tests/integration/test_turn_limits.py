"""H1a part C: what an interface may do with a turn (AD-38 N1, S12).

`TurnLimits(writes=False)` is a `lan` session: only `calendar_read`, `search` and `skill view` run,
every other tool answers `UNAVAILABLE_HERE` whatever the taint, and the turn's only database change
is its stored reply. `TurnLimits(confirm=False)` is an interface that cannot show a confirmation:
nothing that would need one is created. The model is scripted; the store, the effects gateway and
the fake calendar are the real ones. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pa.agents.chat import LAN_READ_TOOLS, ChatResult
from pa.agents.chat_flights import SKILL_TOOL_NAMES, skill_tools
from pa.agents.chat_state import TurnLimits, TurnState
from pa.agents.chat_tools import (
    TOOL_NAMES,
    UNAVAILABLE_HERE,
    ToolDeps,
    core_tools,
    guarded,
    settle_calendar_action,
)
from pa.agents.chat_web import web_tools
from pa.core.ids import EpisodeId, new_id
from pa.core.models import EpisodeBudget
from pa.web.search import SKILL_NAME as WEB_SKILL
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, seed_digest
from tests.integration.test_chat_agent import FRIDAY, action_rows, alias_of

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
LAN = TurnLimits(writes=False, confirm=False)
NO_CONFIRM = TurnLimits(writes=True, confirm=False)
NOT_FROM_HERE = "not from here: use the computer or Telegram"
FROM_MESSAGES = "Travel home for Christmas"  # the D6 world's task, extracted from a message
TAINT = Call("search", {"q": "lunch Ana Friday"})
READ_TASKS = Call("search", {"q": "tasks", "scope": "tasks"})
READ_FRIDAY = Call("calendar_read", {"day": FRIDAY, "days": 1})
SEEN_FLIGHT_SKILL = Call("skill", {"action": "view", "name": "flight-search"})


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    made.message("lunch", "Shall we have lunch with Ana next Friday at 13:00?")
    source = made.message("owner_note", "I like tea")
    made.seed_note("Owner likes tea", source)  # a note in the pack: `memory` is offered
    yield made
    made.world.store.close()


async def run(
    rig: ChatRig,
    script: Script,
    limits: TurnLimits | None,
    text: str = "do it",
) -> ChatResult:
    """One turn with `limits`, run as `ChatAgent.run` is called by the compose path."""
    rig.counter += 1
    mid = f"limits_{rig.counter}"
    return cast(
        "ChatResult",
        await rig.agent(script).run(
            rig.ctx,
            text,
            sent_at=rig.clock.now(),
            message_id=mid,
            turn_id=f"turn_{mid}",
            session_id=None,
            before_seq=None,
            message_event=None,
            episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
            limits=limits,
        ),
    )


def dump(rig: ChatRig) -> dict[str, list[str]]:
    """Every row of every table, in a fixed order: a snapshot of the whole database."""
    tables = [
        r["name"]
        for r in rig.rows(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    out: dict[str, list[str]] = {}
    for table in sorted(tables):
        out[table] = sorted(repr(tuple(row)) for row in rig.rows(f'SELECT * FROM "{table}"'))  # noqa: S608 - table names come from sqlite_master
    return out


def changes(rig: ChatRig) -> int:
    # The writer's one connection counts every row it ever changed: a hidden write moves it.
    return rig.world.store.db._write_conn.total_changes  # pyright: ignore[reportPrivateUsage]  # a test reads the counter


WRITES: list[tuple[str, list[Call | str]]] = [
    (
        "calendar_create",
        [Call("calendar_create", {"title": "Dentist", "start": f"{FRIDAY}T15:00"})],
    ),
    ("calendar_move", [Call("calendar_move", {"event": "E1", "start": f"{FRIDAY}T16:00"})]),
    ("calendar_delete", [Call("calendar_delete", {"event": "E1"})]),
    ("task_create", [Call("task_create", {"title": "Pay the rent"})]),
    *[
        (f"task_update_{action}", [Call("task_update", {"task": "T1", "action": action})])
        for action in (
            "done",
            "snooze",
            "accept",
            "dismiss",
            "reschedule",
            "wait",
            "resume",
            "step_done",
        )
    ],
    ("memory", [Call("memory", {"action": "forget", "note": "N1"})]),
    ("source_set", [Call("source_set", {"source": "email", "action": "pause"})]),
    ("site_add", [Call("site_add", {})]),
    (
        "flight_search",
        [SEEN_FLIGHT_SKILL, Call("flight_search", {"destination": "Lisbon", "date": FRIDAY})],
    ),
]


@pytest.mark.parametrize(("name", "calls"), WRITES, ids=[n for n, _ in WRITES])
async def test_c1_a_clean_lan_turn_writes_nothing(
    rig: ChatRig, name: str, calls: list[Call | str]
) -> None:
    before, before_changes = dump(rig), changes(rig)
    script = Script([*calls, "ok"])
    result = await run(rig, script, LAN)

    assert UNAVAILABLE_HERE in script.shown[-1]
    assert NOT_FROM_HERE in result.text  # the owner's record line
    assert result.confirmations == () and result.edits == ()
    assert dump(rig) == before  # no action, task, note, connection or site code
    assert changes(rig) == before_changes
    assert rig.world.calendar.creates == 0 and rig.world.calendar.deletes == 0
    assert action_rows(rig) == []


async def test_c1_control_the_same_clean_turn_without_the_limit_writes_the_calendar(
    rig: ChatRig,
) -> None:
    create = Call("calendar_create", {"title": "Dentist", "start": f"{FRIDAY}T15:00"})
    result = await run(rig, Script([create, "ok"]), None)

    assert rig.world.calendar.creates == 1
    assert NOT_FROM_HERE not in result.text


@pytest.mark.parametrize(("name", "calls"), WRITES, ids=[n for n, _ in WRITES])
async def test_c2_a_tainted_lan_turn_holds_nothing(
    rig: ChatRig, name: str, calls: list[Call | str]
) -> None:
    before = dump(rig)
    script = Script([TAINT, *calls, "ok"])
    result = await run(rig, script, LAN)

    assert result.state is not None and result.state.tainted  # a local read of a message taints
    assert UNAVAILABLE_HERE in script.shown[-1]
    assert result.confirmations == () and result.edits == ()
    assert result.private_text is None
    assert action_rows(rig) == []
    assert dump(rig) == before


async def test_c3_local_reads_still_answer_in_a_lan_turn(rig: ChatRig) -> None:
    rig.event("evt_dentist", "Dentist", f"{FRIDAY}T15:00:00+01:00", f"{FRIDAY}T16:00:00+01:00")
    script = Script(
        [
            READ_FRIDAY,
            Call("search", {"q": "lunch Ana Friday"}),
            Call("skill", {"action": "view", "name": "flight-search"}),
            "ok",
        ]
    )
    await run(rig, script, LAN)

    assert "Dentist" in script.shown[1]  # calendar_read answered
    assert "lunch with Ana" in script.shown[2]  # search answered
    assert UNAVAILABLE_HERE not in "\n".join(script.shown)
    assert "flight" in script.shown[3].lower()  # skill view answered


class _SpyWeb:
    """A configured web search that must never be asked: it records any call."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def ready(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        self.asked.append(name)
        raise AssertionError(f"web.{name} was reached from a lan turn")


async def test_c3_the_web_tools_fail_closed_in_a_lan_turn(rig: ChatRig) -> None:
    web = _SpyWeb()
    object.__setattr__(rig.env, "web", web)  # the env is frozen; this seam is the test's
    script = Script(
        [
            Call("skill", {"action": "view", "name": WEB_SKILL}),
            Call("web_search", {"query": "weather"}),
            Call("web_read", {"n": 1}),
            "ok",
        ]
    )
    result = await run(rig, script, LAN)

    assert "web_search" in script.tool_names[1]  # offered, so the guard is what refuses
    assert script.shown[-1].count(UNAVAILABLE_HERE) == 2
    assert NOT_FROM_HERE in result.text
    assert web.asked == []  # no outbound request
    assert not rig.rows("SELECT 1 FROM mcp_calls")


@pytest.mark.parametrize("taint", [False, True])
async def test_c4_the_lan_write_snapshot_is_the_reply_row_alone(rig: ChatRig, taint: bool) -> None:
    """Notes are in the pack. The note touch (a `last_used_at` update) is the hidden write this
    pins: after the question and before the reply nothing in the database moves."""
    question = rig.log.record_owner_message(
        rig.ctx,
        connection_id=rig.env.control_connection_id,
        chat_id=rig.env.control_chat_id,
        provider_message_id="lan_q",
        text="what do you know about tea",
    )
    before, before_changes = dump(rig), changes(rig)
    steps: list[Call | str] = [TAINT] if taint else []
    script = Script([*steps, Call("search", {"q": "tea", "scope": "memory"}), "ok"])
    result = await run(rig, script, LAN, text=question.text)

    assert any("note:" in ref for ref in result.cited)  # the notes really were rendered
    assert dump(rig) == before
    assert changes(rig) == before_changes
    rig.log.record_reply(rig.ctx, question, result.text, cited=result.cited, plan=result.plan)
    assert changes(rig) > before_changes  # the reply's insert is the one change


async def test_c4_control_a_writing_turn_does_touch_the_notes(rig: ChatRig) -> None:
    before = changes(rig)
    await run(rig, Script(["ok"]), None)

    assert changes(rig) > before  # without the limit the touch writes: the snapshot test bites


async def test_c5_deny_by_default_covers_every_tool_and_a_program_tool() -> None:
    assert frozenset({"calendar_read", "search", "skill"}) == LAN_READ_TOOLS
    names = {
        *TOOL_NAMES,
        *SKILL_TOOL_NAMES,
        *(t.name for t in core_tools()),
        *(t.name for t in skill_tools()),
        *(t.name for t in web_tools()),
        "mcp__owner_server__owner_tool",  # a program the owner added
    }
    assert {"web_search", "web_read", "flight_search", "offers", "site_add"} <= names
    for name in sorted(names - LAN_READ_TOOLS):
        state = TurnState("turn_x", "msg_x", NOW)
        state.allowed_tools = LAN_READ_TOOLS
        ran: list[str] = []

        async def body(ran: list[str] = ran) -> str:
            ran.append("ran")
            return "body"

        ctx = SimpleNamespace(deps=SimpleNamespace(state=state))
        result = await guarded(cast("Any", ctx), name, {}, body, effect=True)

        assert result == UNAVAILABLE_HERE and ran == [], name
        assert state.tool_trace[-1] == (name, "unavailable_here")
    for name in sorted(LAN_READ_TOOLS):
        state = TurnState("turn_x", "msg_x", NOW)
        state.allowed_tools = LAN_READ_TOOLS

        async def read_body() -> str:
            return "body"

        ctx = SimpleNamespace(deps=SimpleNamespace(state=state))
        assert await guarded(cast("Any", ctx), name, {}, read_body) == "body"


async def test_c6_without_a_confirmation_a_tainted_calendar_create_is_unavailable(
    rig: ChatRig,
) -> None:
    create = Call("calendar_create", {"title": "Lunch", "start": f"{FRIDAY}T13:00"})
    script = Script([TAINT, create, "ok"])
    result = await run(rig, script, NO_CONFIRM)

    assert UNAVAILABLE_HERE in script.shown[-1]
    assert action_rows(rig) == []
    assert result.confirmations == () and result.edits == ()
    assert rig.world.calendar.creates == 0


async def test_c6_without_a_confirmation_a_tainted_task_change_is_not_held(rig: ChatRig) -> None:
    script = Script(
        [
            READ_TASKS,
            lambda shown: Call(
                "task_update", {"task": alias_of(shown, FROM_MESSAGES), "action": "done"}
            ),
            "ok",
        ]
    )
    result = await run(rig, script, NO_CONFIRM)

    assert UNAVAILABLE_HERE in script.shown[-1]
    assert result.edits == () and result.confirmations == ()
    assert NOT_FROM_HERE in result.text


async def test_c6_without_a_confirmation_site_add_is_unavailable(rig: ChatRig) -> None:
    script = Script([Call("site_add", {}), "ok"])
    result = await run(rig, script, NO_CONFIRM, text="add https://example.test/docs")

    assert UNAVAILABLE_HERE in script.shown[-1]
    assert result.private_text is None


@pytest.mark.parametrize("tool", ["calendar_move", "calendar_delete"])
async def test_c6_a_clean_move_or_delete_of_an_event_with_guests_is_unavailable(
    rig: ChatRig, tool: str
) -> None:
    rig.event(
        "evt_party",
        "Team party",
        f"{FRIDAY}T18:00:00+01:00",
        f"{FRIDAY}T20:00:00+01:00",
        guests=True,
    )

    def change(shown: str) -> Call:
        args = {"event": alias_of(shown, "Team party")}
        if tool == "calendar_move":
            args["start"] = f"{FRIDAY}T19:00"
        return Call(tool, args)

    script = Script([READ_FRIDAY, change, "ok"])
    result = await run(rig, script, NO_CONFIRM)

    assert UNAVAILABLE_HERE in script.shown[-1]
    assert action_rows(rig) == []  # no awaiting_approval action was created and lost
    assert result.confirmations == ()
    assert rig.world.calendar.deletes == 0


async def test_c6_a_clean_turn_still_creates_directly_and_changes_a_task_without_a_hold(
    rig: ChatRig,
) -> None:
    create = Call("calendar_create", {"title": "Dentist", "start": f"{FRIDAY}T15:00"})
    result = await run(rig, Script([create, "ok"]), NO_CONFIRM)

    assert rig.world.calendar.creates == 1
    assert action_rows(rig) == [("calendar_create_event", "confirmed", "direct")]
    assert result.confirmations == ()
    task = await run(
        rig,
        Script([Call("task_create", {"title": "Call the dentist"}), "ok"]),
        NO_CONFIRM,
    )
    assert task.edits == () and UNAVAILABLE_HERE not in task.text


def test_c8_the_schema_budget_and_the_tool_descriptions_are_untouched() -> None:
    from tests.unit.test_chat_budgets import schema_tokens, tool_definitions

    assert schema_tokens(tool_definitions()) == 2_000
    assert {t.name: t.description for t in core_tools()} == {
        "calendar_read": "List events from day.",
        "calendar_create": "Add timed event (start).",
        "calendar_move": "Move E# to a new start.",
        "calendar_delete": "Delete E#.",
        "task_create": "Add untimed to-do (due).",
        "task_update": "Act on task T#.",
        "search": "Search messages, memory, tasks.",
        "memory": "Correct, forget, pin or unpin note N# or its ID on request.",
        "source_set": "Pause or resume a source.",
        "skill": "View a skill.",
        "site_add": "Add message address.",
    }


def test_the_defaults_are_todays_behaviour() -> None:
    assert TurnLimits() == TurnLimits(writes=True, confirm=True)
    state = TurnState("turn_x", "msg_x", NOW)
    assert state.limits == TurnLimits() and state.allowed_tools is None
    assert ToolDeps  # the tools' dependency type is the one the limits travel in


async def test_c4_a_lan_search_of_the_chats_returning_notes_writes_nothing(rig: ChatRig) -> None:
    """The chats search used to touch the notes it showed (`last_used_at`) in any turn with edits
    on, `lan` included. A turn that may not write leaves the whole database as it found it."""
    source = rig.message("trip", "Ana: the flight to Lisbon is on 23 December")
    seed_digest(rig, "Family flight to Lisbon on 23 December", [source])
    search = Call("search", {"q": "Lisbon flight", "scope": "chats"})
    before, before_changes = dump(rig), changes(rig)
    script = Script([search, "ok"])
    await run(rig, script, LAN)

    assert "Lisbon" in script.shown[1]  # the digest notes really came back
    assert dump(rig) == before and changes(rig) == before_changes
    await run(rig, Script([search, "ok"]), None)  # the same turn without the limit touches them
    assert changes(rig) > before_changes


@pytest.mark.parametrize(
    "call",
    [
        Call("search", {"q": "tea", "scope": "memory"}),
        Call("search", {"q": "lunch Ana Friday", "scope": "messages"}),
        Call("search", {"q": "tasks", "scope": "tasks"}),
        Call("search", {"q": "docs", "scope": "sites"}),
        Call("calendar_read", {"day": FRIDAY, "days": 7}),
        Call("skill", {"action": "view", "name": "flight-search"}),
    ],
    ids=["memory", "messages", "tasks", "sites", "calendar_read", "skill_view"],
)
async def test_c4_every_other_allowed_tool_also_leaves_the_database_unchanged(
    rig: ChatRig, call: Call
) -> None:
    before, before_changes = dump(rig), changes(rig)
    await run(rig, Script([call, "ok"]), LAN)

    assert dump(rig) == before and changes(rig) == before_changes


async def test_c6_the_settle_backstop_never_creates_a_confirmation_without_a_way_to_show_it() -> (
    None
):
    from pa.core.models import ActionState

    state = TurnState("turn_x", "msg_x", NOW)
    state.limits = NO_CONFIRM
    proposed = SimpleNamespace(
        state=ActionState.AWAITING_APPROVAL,
        proposal=SimpleNamespace(action_id="act_synthetic", preview="Add: Dentist"),
    )
    deps = SimpleNamespace(state=state, env=SimpleNamespace())
    result = await settle_calendar_action(
        cast("Any", deps), cast("Any", proposed), cast("Any", object()), success_line="done"
    )

    assert result == UNAVAILABLE_HERE
    assert state.confirmations == [] and any(NOT_FROM_HERE in line for line in state.effects)
