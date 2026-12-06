"""SEC-250 F5: the notice voice may rewrite the wording of a notice and nothing else.

A voice that also changes another argument (the template, here) would make the owner approve and
the gateway send a notice that code never wrote, so the code text is used instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.core.models import ActionPayload
from tests.integration.d6_support import World, build_world, notice_payload


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def propose_with_voice(w: World, **changes: str) -> ActionPayload:
    original = notice_payload(w, "Code wrote this")

    def voice(payload: ActionPayload) -> object:
        def speak() -> ActionPayload:
            arguments = {**payload.arguments, **changes}
            return payload.model_copy(update={"arguments": arguments})

        return speak

    w.store.notice_voice = voice  # type: ignore[assignment]  # a duck-typed voice for the test
    proposed = w.actions.propose(w.ctx, original, intent_key="voice:1", now=w.clock.now())
    return proposed.proposal.payload


def test_a_voice_that_only_rewrites_the_text_is_used(w: World) -> None:
    assert propose_with_voice(w, text="In the voice's words").arguments["text"] == (
        "In the voice's words"
    )


def test_a_voice_that_changes_another_argument_falls_back_to_the_code_text(w: World) -> None:
    stored = propose_with_voice(w, text="In the voice's words", template="reminder")
    assert stored.arguments["text"] == "Code wrote this"
    assert stored.arguments["template"] == "custom"
