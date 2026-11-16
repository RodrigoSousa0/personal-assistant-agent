"""AD-34 section 4 item 11, the two background passes: a hosted model that is not taking calls
is waited out before the owner-facts and the skill-learner pass touch anything.

Before, only triage, the digest, preparation and the briefing asked first. The owner-facts pass
met the refusal inside its read, counted it as a try and gave the message up after two, so a
month that had reached its budget silently cost every introduction typed until the first of the
next month. A failing local model does the same after two tries, but it cannot say beforehand
that it will not answer; the hosted one can.

Through the real supervisor (`chat_world`), the real hosted model class and wire guard, on a
scripted transport. Nothing reaches a network.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic_ai import models

from pa.agents.agent_template import owner_facts_template, skill_learner_template
from pa.agents.hosted_wait import FALLBACK_KEY, WaitReason
from pa.channel.fallback_text import FALLBACK
from pa.channel.skill_confirm import SkillUndos
from tests.integration.hosted_support import Wire, reply_json, reply_text
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    Prepared,
    prepared,
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_compose import chat_world
from tests.integration.test_hosted_role_parity import wired
from tests.integration.test_hosted_waits import CASES
from tests.integration.test_owner_facts_runtime import INTRO, facts_world
from tests.integration.test_skill_learner import GOOD, NAME, REQUESTS

pytestmark = pytest.mark.anyio

# The first line of each role's instructions tells the roles apart on the wire.
FACTS_MARK = owner_facts_template().body.splitlines()[0]
LEARNER_MARK = skill_learner_template().body.splitlines()[0]


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def by_role() -> Wire:
    """The provider, once it answers: the facts for the owner-facts role, a sentence for chat."""

    chats = 0

    def answer(request: Any) -> Any:
        nonlocal chats
        sent = request.content.decode("utf-8")
        if FACTS_MARK in sent:
            return reply_json(INTRO)
        if LEARNER_MARK in sent:
            return reply_json({"skills": [GOOD]})
        chats += 1
        return reply_text(f"Noted ({chats}).")  # distinct words: an exact repeat is re-asked

    return Wire(answer)


def requests_of(wire: Wire, mark: str) -> int:
    return sum(mark in request.content.decode("utf-8") for request in wire.requests)


def facts_marks(world: Any) -> list[Any]:
    """The pass's mark on each reply (`None`: not read yet, so it is still to be read)."""
    rows = world.query("SELECT plan_json FROM conversation_turns WHERE role = 'assistant'")
    return [json.loads(row[0] or "{}").get("owner_facts") for row in rows]


@pytest.mark.parametrize("reason", [WaitReason.NO_KEY, WaitReason.USAGE_FILE])
async def test_a_hosted_wait_holds_the_owner_facts_pass_and_the_message_is_read_when_it_ends(
    tmp_path: Path,
    prepared: Prepared,  # noqa: F811
    reason: WaitReason,
) -> None:
    case = CASES[reason]
    wire = by_role()
    keys: list[str | None] = [None]
    model = case.build(tmp_path, cast(Any, wire), prepared.vt, keys)
    world = facts_world(prepared, wired(model))
    async with running(world.supervisor) as sup:
        (reply,) = await say_and_wait(world, "Hi, I am Sam.")
        assert reply.replace("`", "") == FALLBACK["en"][FALLBACK_KEY[reason]].replace("`", "")
        # Five minutes: two refused tries a minute apart used to give the message up for good.
        await world.vt.run_for(timedelta(minutes=5))
        assert wire.requests == []
        assert facts_marks(world) == [None]
        lines = sup.health.status_lines()
        assert f"owner_facts: waiting for the Claude API: {reason.value}" in lines
        await case.end(tmp_path, prepared.vt, keys)
        await settle(world, lambda: bool(world.query("SELECT 1 FROM owner_notes")), seconds=600)
        assert world.query("SELECT kind, key FROM owner_notes") == [("profile", "name")]
        assert requests_of(wire, FACTS_MARK) == 1  # read once, after the wait
        (mark,) = facts_marks(world)
        assert mark["state"] == "done" and mark["saved"] == 1
    await world.close()


async def test_a_hosted_wait_holds_the_skill_learner_and_it_learns_when_the_wait_ends(
    tmp_path: Path,
    prepared: Prepared,  # noqa: F811
) -> None:
    """The learner never gave a look up, but it started one a minute (a mark written and taken
    back each time) for as long as the model refused. Held, it starts none, and the three
    requests typed during the wait become one skill once a key is stored."""
    reason = WaitReason.NO_KEY
    case = CASES[reason]
    wire = by_role()
    keys: list[str | None] = [None]
    model = case.build(tmp_path, cast(Any, wire), prepared.vt, keys)
    world = chat_world(prepared, wired(model))
    ask = world.parts.ask
    assert ask is not None

    def with_learner(store: Any) -> Any:
        deps = ask(store)
        return None if deps is None else replace(deps, skill_undos=SkillUndos(world.vt.clock))

    world.parts.ask = with_learner
    async with running(world.supervisor) as sup:
        for request in REQUESTS:
            await say_and_wait(world, request)
        await world.vt.run_for(timedelta(minutes=25))
        assert wire.requests == []
        lines = sup.health.status_lines()
        assert f"skill_learner: waiting for the Claude API: {reason.value}" in lines
        await case.end(tmp_path, prepared.vt, keys)
        await settle(world, lambda: bool(world.query("SELECT 1 FROM chat_skills")), seconds=3600)
        assert world.query("SELECT name, version FROM chat_skills") == [(NAME, 1)]
        assert requests_of(wire, LEARNER_MARK) == 1
    await world.close()
