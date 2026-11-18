"""D4.19b: the hosted model class takes the lenient owner-facts schema. One bad item among three
is dropped by code; the other two are saved; exactly one request goes out and nothing retries."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_ai import models
from tests.integration.chat_support import ChatRig, make_rig
from tests.integration.hosted_support import Wire, hosted, reply_json
from tests.integration.test_hosted_role_parity import wired
from tests.integration.test_owner_facts import facts, lines, owner_turn, run_pass

from pa.memory.notes import NoteKind

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


async def test_hosted_one_bad_item_among_three_saves_two_with_one_request(
    tmp_path: Path, rig: ChatRig
) -> None:
    await owner_turn(rig, "I am Sam, I study design and I like tea.")
    wire = Wire(
        reply_json(
            facts(
                ("profile", "name", "The owner's name is Sam"),
                ("note", "preference", "Likes tea " + "x" * 400),
                ("profile", "study", "The owner studies design"),
            )
        )
    )
    done = await run_pass(rig, wired(hosted(tmp_path, wire, clock=rig.clock)))
    assert done.worked and done.saved == 2 and done.skipped == 1
    assert len(wire.requests) == 1  # no retry after the bad item
    assert lines(rig, NoteKind.PROFILE) == ["The owner's name is Sam", "The owner studies design"]
    schema = wire.bodies()[0]["output_config"]["format"]["schema"]
    assert "items" in schema["properties"]  # the request carries the typed `items` schema
    item = next(iter(schema["$defs"].values()))
    assert set(item["properties"]) == {"kind", "key", "text"}
