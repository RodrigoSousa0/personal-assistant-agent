"""D5.6f acceptance 3: a flight-search request in chat (the D4.15 skill) leads to one prepared
notice with typed options, and the same message delivered again prepares nothing new.

The chat half is the real thing: `plain_action`, the skill catalog, `ChatTools._flight_search`
and `create_owner_authored`, driven by a scripted classifier. The preparation half is the real
`prepare_next` over the same database, with the ladder, the cache and the specialist's validation
real and only the browser replay, the model and the channel faked. A change of the task title in
the chat tool fails here, which is what couples `FLIGHT_TITLE_PREFIX` to it. Synthetic data.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import anyio
import pytest

from pa.channel.chat_tools import ChatTools
from pa.channel.nl_actions import NlActions
from pa.channel.plain_action import PlainOutcome, plain_action
from pa.core.ids import EpisodeId, new_id
from pa.core.models import (
    EpisodeBudget,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.memory.conversation import Turn
from pa.memory.identity import IdentityService
from pa.ops.prepare import PrepareDeps, PrepareReport, PrepareState, prepare_next
from pa.skills.chat import ChatSkills
from pa.workflows.memory import ObservationCache, WorkflowMemory
from pa.workflows.research import ResearchServices, ResearchSetup
from pa.workflows.store import WorkflowStore
from tests.integration.ask_support import start_world
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
    World,
    build_world,
    count,
    rows,
)
from tests.integration.test_chat_tools import Model as ChatModel
from tests.integration.test_chat_tools import tool_request
from tests.integration.test_flight_preparation import Replay, research_setup
from tests.integration.test_run_prepares import CALLS_PER_EPISODE
from tests.integration.test_run_prepares import Model as PrepareModel
from tests.integration.workflow_support import workflow_a

pytestmark = pytest.mark.anyio

WED = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)  # Wednesday 10:00 in Brussels


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


def owner_chat() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def worker() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)


@dataclass
class Rig:
    w: World
    nl: NlActions
    chat: ChatTools
    skills: ChatSkills
    replay: Replay
    model: PrepareModel
    deps: PrepareDeps
    state: PrepareState
    seq: int = 0

    async def say(self, text: str, *, mid: str) -> PlainOutcome | None:
        self.seq += 1
        script = ChatModel(
            tool_request("flight-search"),
            json.dumps(dict(destination_text="Lisbon", when_text="Friday", ambiguous=False)),
        )
        outcome, _ = await plain_action(
            script.build(),
            self.w.clock,
            self.nl,
            owner_chat(),
            Turn(
                seq=self.seq,
                session_id="session_1",
                role="owner",
                text=text,
                created_at=WED,
                provider_message_id=mid,
            ),
            EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
            blocking=inline,
            recent=lambda: (),
            chat=self.chat,
        )
        return outcome

    async def prepare(self) -> PrepareReport:
        research = cast(ResearchSetup, self.deps.research).build(
            ResearchServices(
                self.w.store,
                self.w.clock,
                *self._memory(),
                blocking=inline,
            )
        )
        research.sync_workflow_index(worker())  # what the supervisor does at start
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

    def _memory(self) -> tuple[Any, Any, Any]:
        workflows = WorkflowStore(self.w.store, self.w.clock)
        return (
            workflows,
            WorkflowMemory(self.w.store, workflows, self.w.clock),
            ObservationCache(self.w.store, self.w.clock),
        )

    def notices(self) -> list[str]:
        return [r.text for r in self.w.channel.log if r.text.startswith("Prepared")]


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    w = start_world(build_world(tmp_path))
    w.clock.advance(WED - w.clock.now())
    entity = IdentityService(w.store, w.clock).create_entity(owner_chat(), "Synthetic Owner")
    nl = NlActions(
        w.store,
        w.clock,
        owner_id=OWNER,
        control_connection_id=CONTROL_CONN,
        control_chat_id=CONTROL_CHAT,
        owner_entity=entity.entity_id,
    )
    chat = ChatTools(w.store, w.clock, nl, calendar_problem=lambda: None)
    skills = ChatSkills(w.store, w.clock)
    skills.enable(owner_chat(), "flight-search")
    workflows = WorkflowStore(w.store, w.clock)
    cli = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    stored = workflows.save_candidate(cli, workflow_a())
    workflows.approve(cli, "flights_a", 1, expected_hash=stored.payload_hash)
    replay = Replay(w.clock)
    model = PrepareModel()
    deps = PrepareDeps(model.build(), research=research_setup(replay))
    yield Rig(w, nl, chat, skills, replay, model, deps, PrepareState())
    w.store.close()


async def test_a_flight_request_in_chat_leads_to_one_prepared_notice_with_typed_options(
    rig: Rig,
) -> None:
    said = await rig.say("find flights to Lisbon on Friday", mid="tg_f1")
    assert said is not None and said.plan["outcome"] == "flight_noted"
    (task,) = rows(rig.w.store, "SELECT obligation_id, title, kind FROM obligations")[-1:]
    assert (task["title"], task["kind"]) == ("Find flights to Lisbon", "other")

    report = await rig.prepare()
    assert report.prepared == 1 and report.notices_failed == 0
    (notice,) = rig.notices()
    assert task["obligation_id"] in notice
    assert (
        "Options (observed at 10:00; availability not confirmed; times in "
        "Brussels time; nothing is booked):" in notice
    )
    # Friday 30 October 2026 (the day the chat resolved), Brussels to Lisbon, typed fields only.
    assert "1. Synthetic Air, BRU to LIS, Fri 30 Oct 07:00 to 10:00, direct, 120.00 EUR." in notice
    assert rig.replay.runs == 1 and len(rig.model.calls) == CALLS_PER_EPISODE
    # Nothing was booked or proposed: only the owner notice exists.
    assert {r["capability"] for r in rows(rig.w.store, "SELECT capability FROM actions")} == {
        "notify_owner"
    }


async def test_the_same_message_delivered_again_prepares_nothing_new(rig: Rig) -> None:
    await rig.say("find flights to Lisbon on Friday", mid="tg_f1")
    await rig.prepare()
    calls, runs, notices = len(rig.model.calls), rig.replay.runs, len(rig.notices())
    obligations = count(rig.w.store, "obligations")

    again = await rig.say("find flights to Lisbon on Friday", mid="tg_f1")
    assert again is not None and "already noted" in again.send_text
    assert count(rig.w.store, "obligations") == obligations  # the redelivery made no task
    for _ in range(3):  # more ticks, then a restart (a new process holds no memory)
        report = await rig.prepare()
        assert report.worked is False
    rig.state = PrepareState()
    assert (await rig.prepare()).worked is False

    assert (len(rig.model.calls), rig.replay.runs, len(rig.notices())) == (calls, runs, notices)


async def test_a_second_request_for_the_same_trip_in_a_new_message_uses_the_cache(
    rig: Rig,
) -> None:
    await rig.say("find flights to Lisbon on Friday", mid="tg_f1")
    await rig.prepare()
    rig.w.clock.advance(timedelta(minutes=10))
    again = await rig.say("find flights to Lisbon on Friday", mid="tg_f2")
    assert (
        again is not None and again.plan["outcome"] == "flight_noted"
    )  # a new message, a new task
    await rig.prepare()
    first, second = rig.notices()
    assert rig.replay.runs == 1  # the browser ran once for the two requests
    assert "observed at 10:00" in first and "observed at 10:00" in second
    assert first != second  # two tasks, two notices
