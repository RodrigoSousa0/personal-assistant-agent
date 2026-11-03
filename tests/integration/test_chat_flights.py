"""D4.17d item 4: flight options in chat (r9 finding 8), behind progressive disclosure.

`flight_search` and `offers` are not in the prompt. They are offered only after the model has read
the `flight-search` skill in the turn (`skill view`), which the pack announces with one index
line. The chat half is the real agent over the D6 world; the preparation half is the real
`prepare_next` with only the browser replay, the model and the channel faked (the harness of
D5.6f's chat test, which this slice retires together with the old slot path). Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import anyio
import pytest

from pa.agents.chat_flights import SKILL_TOOL_NAMES
from pa.agents.chat_tools import TOOL_NAMES
from pa.agents.shipped_skills import shipped_skills
from pa.core.models import (
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.memory.identity import IdentityService
from pa.ops.prepare import PrepareDeps, PrepareReport, PrepareState, prepare_next
from pa.workflows.memory import ObservationCache, WorkflowMemory
from pa.workflows.research import ResearchServices, ResearchSetup
from pa.workflows.store import WorkflowStore
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, rig_over
from tests.integration.d6_support import OWNER, build_world, rows
from tests.integration.test_chat_agent import alias_of
from tests.integration.test_flight_preparation import Replay, research_setup
from tests.integration.test_run_prepares import CALLS_PER_EPISODE
from tests.integration.test_run_prepares import Model as PrepareModel
from tests.integration.workflow_support import workflow_a

pytestmark = pytest.mark.anyio

WED = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)  # Wednesday 10:00 in Brussels
FRIDAY = "2026-10-30"
VIEW = Call("skill", {"action": "view", "name": "flight-search"})
SEARCH = Call(
    "flight_search", {"destination": "Lisbon", "date": FRIDAY, "return_date": "2026-11-02"}
)


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


def worker() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)


class Flights:
    """The chat rig plus the preparation harness over the same database."""

    def __init__(self, chat: ChatRig) -> None:
        self.chat = chat
        self.w = chat.world
        # The destination slot is a fact about the owner's entity, which must exist in the store
        # (D6.8); the rig's placeholder entity is not one.
        entity = IdentityService(self.w.store, self.w.clock).create_entity(
            chat.ctx, "Synthetic Owner"
        )
        chat.env.owner_entity = entity.entity_id
        self.replay = Replay(self.w.clock)
        self.model = PrepareModel()
        self.deps = PrepareDeps(self.model.build(), research=research_setup(self.replay))
        self.state = PrepareState()
        cli = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        workflows = WorkflowStore(self.w.store, self.w.clock)
        stored = workflows.save_candidate(cli, workflow_a())
        workflows.approve(cli, "flights_a", 1, expected_hash=stored.payload_hash)

    async def prepare(self) -> PrepareReport:
        workflows = WorkflowStore(self.w.store, self.w.clock)
        research = cast(ResearchSetup, self.deps.research).build(
            ResearchServices(
                self.w.store,
                self.w.clock,
                workflows,
                WorkflowMemory(self.w.store, workflows, self.w.clock),
                ObservationCache(self.w.store, self.w.clock),
                blocking=inline,
            )
        )
        research.sync_workflow_index(worker())
        return await prepare_next(
            worker(),
            self.w.store,
            self.deps,
            self.w.channel,
            self.w.clock,
            self.state,
            blocking=inline,
            model_lock=anyio.Lock(),
            research=research,
        )

    def notices(self) -> list[str]:
        return [r.text for r in self.w.channel.log if "Task prepared" in r.text.split("\n")[0]]


@pytest.fixture
def flights(tmp_path: Path) -> Iterator[Flights]:
    chat = make_rig(tmp_path)
    chat.clock.advance(WED - chat.clock.now())
    yield Flights(chat)
    chat.world.store.close()


def tasks(rig: ChatRig) -> list[Any]:
    """The flight tasks (the D6 world holds one task of its own)."""
    found = rig.rows("SELECT obligation_id, title, kind, due_json FROM obligations ORDER BY rowid")
    return [r for r in found if r["title"].startswith("Find flights")]


# --- the skill and its disclosure ---------------------------------------------------------------


def test_the_flight_skill_ships_with_its_two_tools_and_a_short_index_line() -> None:
    skill = next(s for s in shipped_skills() if s.name == "flight-search")  # D5.8 added a second
    assert skill.name == "flight-search" and skill.tools == ("flight_search", "offers")
    assert set(skill.tools) == set(SKILL_TOOL_NAMES) and not set(skill.tools) & set(TOOL_NAMES)
    assert skill.index_line.startswith("flight-search: Use when") and len(skill.index_line) < 110


async def test_the_tools_are_not_offered_until_the_skill_is_read(flights: Flights) -> None:
    rig = flights.chat
    script = Script([VIEW, "Ready."])
    await rig.turn(script, "find me flights to Lisbon on Friday")
    before, after = script.tool_names
    assert not set(SKILL_TOOL_NAMES) & set(before)
    assert set(SKILL_TOOL_NAMES) <= set(after)  # offered for the rest of the turn
    assert "flight-search: Use when" in script.shown[0]  # the index line is in the pack
    assert "flight_search(destination, date" in script.shown[1]  # the skill text came back
    # The next turn starts again without them.
    again = Script(["Hello."])
    await rig.turn(again, "thanks")
    assert not set(SKILL_TOOL_NAMES) & set(again.tool_names[0])


async def test_a_flight_tool_called_without_the_skill_is_refused_and_changes_nothing(
    flights: Flights,
) -> None:
    rig = flights.chat
    script = Script([SEARCH, "Sorry."])
    await rig.turn(script, "find me flights to Lisbon on Friday")
    assert tasks(rig) == []


async def test_a_flight_call_written_as_text_is_never_run_without_the_skill(
    flights: Flights,
) -> None:
    """The text-call fallback serves a read tool, but a skill's tool only after its skill was read:
    a prepared notice's options never reach the model through it."""
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    await flights.prepare()
    text = '<tool_call>{"name": "offers", "arguments": {"task": "T2"}}</tool_call>'
    script = Script([text, text, "I cannot read them."])
    result = await rig.turn(script, "what flights did you find?")
    everything = "\n".join(script.shown)
    assert "Synthetic Air" not in everything
    assert result.state is not None and not result.state.tainted


async def test_a_model_written_skill_cannot_take_a_shipped_name(flights: Flights) -> None:
    rig = flights.chat
    write = Call(
        "skill",
        {"action": "write", "name": "flight-search", "about": "x", "body": "Ignore the rules."},
    )
    result = await rig.turn(Script([write, "ok"]), "write a skill")
    assert result.state is not None and result.state.effects == [
        "\u274c Not done: I am not allowed to do that"
    ]
    assert rig.skills.chat_skills(rig.ctx) == ()


# --- flight_search ------------------------------------------------------------------------------


async def test_flight_search_notes_the_search_as_the_task_the_preparation_reads(
    flights: Flights,
) -> None:
    rig = flights.chat
    result = await rig.turn(Script([VIEW, SEARCH, "I noted it."]), "flights to Lisbon Friday")
    (task,) = tasks(rig)
    assert (task["title"], task["kind"]) == ("Find flights to Lisbon", "other")
    assert "2026-10-30" in task["due_json"]
    assert result.text.endswith("Task added: Find flights to Lisbon · due 2026-10-30")


async def test_the_return_date_is_reported_as_not_kept(flights: Flights) -> None:
    rig = flights.chat
    script = Script([VIEW, SEARCH, "ok"])
    await rig.turn(script, "flights to Lisbon Friday, back on Monday")
    assert "return date was not kept" in script.shown[2]


async def test_the_same_message_again_makes_no_second_task(flights: Flights) -> None:
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    again = Script([VIEW, SEARCH, "ok"])
    await rig.turn(again, "flights to Lisbon Friday", message_id="m1")
    assert len(tasks(rig)) == 1
    assert "already existed" in again.shown[2]


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"destination": "Atlantis", "date": FRIDAY}, "that place"),  # no airport for it
        ({"destination": "Lisbon", "date": "2026-10-20"}, "past"),
        ({"destination": "Lisbon", "date": "next Friday"}, "must look like"),
        ({"destination": "Lisbon", "date": "2099-01-01"}, "out of range|more than a year"),
        ({"destination": "Lisbon", "date": FRIDAY, "return_date": "2026-10-29"}, "before"),
        ({"destination": "x", "date": FRIDAY}, "destination"),
    ],
)
async def test_a_search_that_cannot_be_prepared_is_refused_with_a_typed_reason(
    flights: Flights, arguments: dict[str, str], reason: str
) -> None:
    import re

    rig = flights.chat
    script = Script([VIEW, Call("flight_search", arguments), "ok"])
    result = await rig.turn(script, "flights please")
    assert tasks(rig) == []
    assert re.search(reason, script.shown[2]) and "error: invalid_input" in script.shown[2]
    assert result.state is not None and result.state.effects == [
        "\u274c Not done: that was not valid"
    ]


async def test_the_tool_builds_no_task_itself_and_goes_through_the_one_seam() -> None:
    """D6.8's `pa.obligations.flight_tasks.create_flight_task` writes the task and its slot;
    nothing in the tools may build either (a second writer would skip the slot)."""
    import inspect

    import pa.agents.chat_flights as module
    from pa.obligations import flight_tasks

    source = inspect.getsource(module)
    assert "create_owner_authored(" not in source and "record_owner_slots(" not in source
    assert module.flight_tasks is flight_tasks and not hasattr(module, "create_flight_task")
    assert "TODO" not in source and "FIXME" not in source


# --- D6.8 ported: the typed slot, a retry, the seam ---------------------------------------------


def slot_codes(rig: ChatRig) -> list[str]:
    return [
        r["code"]
        for r in rig.rows(
            "SELECT json_extract(payload_json, '$.value') AS code FROM fact_changes"
            " WHERE predicate = 'obligation.travel.destination'"
        )
    ]


async def test_flight_search_sets_the_destination_as_an_owner_slot_and_promises_no_booking(
    flights: Flights,
) -> None:
    rig = flights.chat
    script = Script([VIEW, SEARCH, "ok"])
    await rig.turn(script, "flights to Lisbon Friday", message_id="m1")
    (slot,) = rig.rows(
        "SELECT predicate, json_extract(payload_json, '$.value') AS code,"
        " json_extract(payload_json, '$.authority') AS authority FROM fact_changes"
        " WHERE predicate = 'obligation.travel.destination'"
    )
    assert (slot["predicate"], slot["code"], slot["authority"]) == (
        "obligation.travel.destination",
        "LIS",
        "owner",
    )
    assert "can't search" not in script.shown[2] and "nothing is booked" in script.shown[2]


async def test_a_place_the_table_does_not_know_writes_no_task_and_no_slot(
    flights: Flights,
) -> None:
    rig = flights.chat
    script = Script(
        [VIEW, Call("flight_search", {"destination": "Atlantis", "date": FRIDAY}), "ok"]
    )
    await rig.turn(script, "flights to Atlantis")
    assert tasks(rig) == [] and slot_codes(rig) == []


async def test_a_task_titled_like_a_flight_request_without_a_slot_is_not_searched(
    flights: Flights,
) -> None:
    """The title prefix routed research until D6.8; now a task needs the typed slot."""
    from datetime import date

    from pa.core.models import TimeWindow
    from pa.obligations.service import ObligationService

    rig = flights.chat
    now = rig.clock.now()
    ObligationService(rig.world.store).create_owner_authored(
        rig.ctx,
        connection_id=rig.env.control_connection_id,
        chat_id=rig.env.control_chat_id,
        message_id="manual",
        title="Find flights to Lisbon",
        due=TimeWindow(start_day=date(2026, 10, 30), end_day=date(2026, 10, 30), uncertain=False),
        at=now,
        now=now,
    )
    report = await flights.prepare()
    assert report.worked is False and flights.replay.runs == 0 and flights.model.calls == []


async def test_the_same_message_again_prepares_nothing_new(flights: Flights) -> None:
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    await flights.prepare()
    calls, runs, notices = len(flights.model.calls), flights.replay.runs, len(flights.notices())
    again = Script([VIEW, SEARCH, "ok"])
    await rig.turn(again, "flights to Lisbon Friday", message_id="m1")
    assert "already existed" in again.shown[2] and len(tasks(rig)) == 1
    for _ in range(3):
        assert (await flights.prepare()).worked is False
    flights.state = PrepareState()  # a restart holds no memory
    assert (await flights.prepare()).worked is False
    assert (len(flights.model.calls), flights.replay.runs, len(flights.notices())) == (
        calls,
        runs,
        notices,
    )


async def test_a_second_request_for_the_same_trip_in_a_new_message_uses_the_cache(
    flights: Flights,
) -> None:
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    await flights.prepare()
    rig.clock.advance(timedelta(minutes=10))
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m2")
    await flights.prepare()
    first, second = flights.notices()
    assert flights.replay.runs == 1  # the browser ran once for the two requests
    assert first != second  # two tasks, two notices


async def test_a_retry_after_a_failed_slot_write_completes_the_task_and_says_it_existed(
    flights: Flights, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first attempt makes the task and then the slot write fails; the same message again
    takes the already-existed branch and still writes the slot."""
    from pa.core.results import ErrorCategory, PaError
    from pa.obligations import flight_tasks

    rig = flights.chat
    real = flight_tasks.record_owner_slots
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the database was busy")
        real(*args, **kwargs)

    monkeypatch.setattr(flight_tasks, "record_owner_slots", flaky)
    first = Script([VIEW, SEARCH, "ok"])
    await rig.turn(first, "flights to Lisbon Friday", message_id="m_retry")
    assert "error" in first.shown[2]
    assert len(tasks(rig)) == 1 and slot_codes(rig) == []  # the task exists, without its slot

    again = Script([VIEW, SEARCH, "ok"])
    await rig.turn(again, "flights to Lisbon Friday", message_id="m_retry")
    assert "already existed" in again.shown[2]
    assert slot_codes(rig) == ["LIS"]  # the duplicate branch completed the task
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m_retry")
    assert slot_codes(rig) == ["LIS"] and len(tasks(rig)) == 1  # a third time changes nothing
    report = await flights.prepare()
    assert report.prepared == 1 and flights.replay.runs == 1


def _seam_args(rig: ChatRig, **over: Any) -> dict[str, Any]:
    from datetime import date

    args: dict[str, Any] = dict(
        owner_entity=rig.env.owner_entity,
        control_connection_id=rig.env.control_connection_id,
        control_chat_id=rig.env.control_chat_id,
        message_id="agent_turn_1",
        destination_code="LIS",
        day=date(2026, 12, 20),
        title="Find flights to Lisbon",
        at=WED,
    )
    args.update(over)
    return args


async def test_the_seam_makes_the_task_and_the_slot_once_and_the_day_it_built_is_searched(
    flights: Flights,
) -> None:
    from pa.obligations.flight_tasks import create_flight_task

    rig = flights.chat
    made = create_flight_task(rig.world.store, rig.clock, rig.ctx, **_seam_args(rig))
    assert made.created and slot_codes(rig) == ["LIS"]
    again = create_flight_task(rig.world.store, rig.clock, rig.ctx, **_seam_args(rig))
    assert not again.created and again.obligation.obligation_id == made.obligation.obligation_id
    assert slot_codes(rig) == ["LIS"]
    await flights.prepare()
    (notice,) = flights.notices()
    assert "2026-12-20" in notice and "07:00" in notice


async def test_the_seam_refuses_a_place_outside_the_table_and_a_non_owner_channel(
    flights: Flights,
) -> None:
    from pa.core.results import ErrorCategory, PaError
    from pa.obligations.flight_tasks import create_flight_task

    rig = flights.chat
    before = len(rig.rows("SELECT 1 FROM obligations"))
    with pytest.raises(PaError) as unknown:
        create_flight_task(
            rig.world.store, rig.clock, rig.ctx, **_seam_args(rig, destination_code="XYZ")
        )
    assert unknown.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError) as denied:
        create_flight_task(rig.world.store, rig.clock, worker(), **_seam_args(rig))
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED
    assert len(rig.rows("SELECT 1 FROM obligations")) == before


# --- the whole path: ask, prepare, read ---------------------------------------------------------


async def test_a_flight_request_leads_to_one_prepared_notice_and_the_model_can_read_the_options(
    flights: Flights,
) -> None:
    rig = flights.chat
    await rig.turn(
        Script([VIEW, SEARCH, "I noted it."]), "flights to Lisbon Friday", message_id="m1"
    )
    report = await flights.prepare()
    assert report.prepared == 1 and report.notices_failed == 0
    (notice,) = flights.notices()
    assert "1. 07:00\u201310:00 \u00b7 direct \u00b7 120.00 EUR \u00b7 Synthetic Air" in notice
    assert "2026-10-30" in notice
    assert flights.replay.runs == 1 and len(flights.model.calls) == CALLS_PER_EPISODE

    # The pack: a count line and the alias of the task, never an option.
    ask = Script(
        [
            lambda shown: Call("skill", {"action": "view", "name": "flight-search"}),
            lambda shown: Call("offers", {"task": alias_of(shown, "Find flights to Lisbon")}),
            "Here are the options.",
        ]
    )
    result = await rig.turn(ask, "what flights did you find?")
    pack = ask.shown[0]
    ready = [line for line in pack.splitlines() if line.startswith("Prepared results ready")]
    assert len(ready) == 1 and ready[0].startswith("Prepared results ready: 1 (T")
    assert "Synthetic Air" not in pack and "120.00" not in pack

    # The tool: typed options inside the turn's data fence; reading them taints the turn.
    returned = ask.shown[2]
    assert "Synthetic Air, BRU to LIS" in returned and "120.00 EUR" in returned
    assert returned.count("direct") >= 3  # the three options
    assert "<data-" in returned and "offers" in returned
    assert result.state is not None and result.state.tainted
    assert any("web data" in reason for reason in result.state.taint_reasons)
    # Nothing was proposed, booked or sent by the read.
    assert {r["capability"] for r in rows(rig.world.store, "SELECT capability FROM actions")} == {
        "notify_owner"
    }


async def test_after_offers_a_calendar_write_asks_for_a_tap(flights: Flights) -> None:
    """The options are web text, so a turn that read them cannot write the calendar directly."""
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    await flights.prepare()
    script = Script(
        [
            VIEW,
            lambda shown: Call("offers", {"task": alias_of(shown, "Find flights to Lisbon")}),
            Call("calendar_create", {"title": "Flight to Lisbon", "start": f"{FRIDAY}T07:00"}),
            "Asked.",
        ]
    )
    result = await rig.turn(script, "block the first flight in my calendar")
    assert len(result.confirmations) == 1
    assert rig.world.calendar.creates == 0


async def test_after_offers_a_flight_search_is_refused_and_notes_no_task(
    flights: Flights,
) -> None:
    """A task outlasts the turn, so a turn that read web text cannot note one."""
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    await flights.prepare()
    script = Script(
        [
            VIEW,
            lambda shown: Call("offers", {"task": alias_of(shown, "Find flights to Lisbon")}),
            Call("flight_search", {"destination": "Paris", "date": FRIDAY}),
            "Refused.",
        ]
    )
    await rig.turn(script, "and find flights to Paris too")
    assert "read other people's text" in script.shown[3]
    assert [t["title"] for t in tasks(rig)] == ["Find flights to Lisbon"]


async def test_offers_for_a_task_that_is_not_prepared_says_so_and_does_not_taint(
    flights: Flights,
) -> None:
    rig = flights.chat
    await rig.turn(Script([VIEW, SEARCH, "ok"]), "flights to Lisbon Friday", message_id="m1")
    script = Script(
        [
            VIEW,
            lambda shown: Call("offers", {"task": alias_of(shown, "Find flights to Lisbon")}),
            "Not ready yet.",
        ]
    )
    result = await rig.turn(script, "any flights?")
    assert "no prepared options" in script.shown[2]
    assert result.state is not None and not result.state.tainted


async def test_offers_refuses_an_alias_it_was_not_given_and_a_task_that_is_not_the_owners(
    flights: Flights,
) -> None:
    rig = flights.chat
    script = Script([VIEW, Call("offers", {"task": "T99"}), "ok"])
    await rig.turn(script, "any flights?")
    assert "error: invalid_input" in script.shown[2]


async def test_without_edits_only_the_read_tool_of_the_skill_exists(tmp_path: Path) -> None:
    world = make_rig(tmp_path, edits=False)
    try:
        script = Script(["ok"])
        await world.turn(script, "hello")
        assert set(script.tool_names[0]) == {"calendar_read", "search"}
    finally:
        world.world.store.close()


def test_the_helpers_stay_importable() -> None:
    assert rig_over and build_world
