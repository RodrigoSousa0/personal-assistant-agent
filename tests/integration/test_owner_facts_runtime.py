"""D4.17f item 1 through `pa run`: the owner introduces themselves in Telegram, the reply goes out
first, and the facts are read afterwards in idle time under the model lock. The scripted model
plays both the chat agent (a plain text reply, no tool call) and the owner-facts role."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    Prepared,
    prepared,
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_compose import chat_world

pytestmark = pytest.mark.anyio

INTRO = {"items": [{"kind": "profile", "key": "name", "text": "The owner's name is Sam Example"}]}


class Mixed:
    """One scripted model for both roles; it records, for each owner-facts call, how many replies
    the owner had already received."""

    def __init__(self) -> None:
        self.facts_prompts: list[str] = []
        self.replies_seen_at_facts: list[int] = []
        self.chat_calls = 0
        self.world: Any = None

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if "# Owner facts" in (info.instructions or ""):
                prompt = "\n".join(
                    str(getattr(p, "content", ""))
                    for m in messages
                    for p in m.parts
                    if getattr(p, "part_kind", "") == "user-prompt"
                )
                self.facts_prompts.append(prompt)
                self.replies_seen_at_facts.append(len(self.world.replies()))
                return ModelResponse(parts=[TextPart(json.dumps(INTRO))])
            self.chat_calls += 1
            return ModelResponse(parts=[TextPart("Nice to meet you, Sam.")])

        return FunctionModel(
            respond,
            model_name="synthetic-mixed",
            profile={"supports_json_schema_output": True, "supports_thinking": True},
        )


def facts_world(prepared: Prepared, mixed: Mixed) -> Any:  # noqa: F811
    world = chat_world(prepared, mixed)  # type: ignore[arg-type]  # duck-typed: has `.model`
    mixed.world = world
    ask = world.parts.ask
    assert ask is not None

    def with_facts(store: Any) -> Any:
        deps = ask(store)
        return None if deps is None else replace(deps, owner_facts=True)

    world.parts.ask = with_facts
    return world


async def test_the_reply_goes_out_first_and_the_facts_are_saved_afterwards(
    prepared: Prepared,  # noqa: F811
) -> None:
    mixed = Mixed()
    world = facts_world(prepared, mixed)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, "Hi, I am Sam.")
        await settle(world, lambda: bool(world.query("SELECT 1 FROM owner_notes")))
    assert reply == "Nice to meet you, Sam."
    assert mixed.chat_calls == 1 and len(mixed.facts_prompts) == 1
    assert mixed.replies_seen_at_facts == [1]  # the owner already had the reply
    assert (
        "Hi, I am Sam." in mixed.facts_prompts[0]
        and "Nice to meet you" not in mixed.facts_prompts[0]
    )
    notes = world.query("SELECT kind, key, text, source FROM owner_notes")
    assert notes == [("profile", "name", "The owner's name is Sam Example", "model_from_message")]
    (plan,) = [
        json.loads(r[0])
        for r in world.query("SELECT plan_json FROM conversation_turns WHERE role = 'assistant'")
    ]
    assert plan["owner_facts"]["state"] == "done" and plan["owner_facts"]["saved"] == 1
    assert plan["tools"] == 0
    await world.close()


async def test_without_the_switch_no_facts_call_is_made(prepared: Prepared) -> None:  # noqa: F811
    """Fixture runs and the older scripted-model tests are unchanged: the pass is opt-in."""
    mixed = Mixed()
    world = chat_world(prepared, mixed)  # type: ignore[arg-type]
    mixed.world = world
    async with running(world.supervisor):
        await say_and_wait(world, "Hi, I am Sam.")
        await settle(world, lambda: False, seconds=20)
    assert mixed.facts_prompts == [] and world.query("SELECT 1 FROM owner_notes") == []
    await world.close()
