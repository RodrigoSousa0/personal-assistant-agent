"""Audit2-11: the pack gives way to a long owner message, so a full pack plus a 2,000-character
message is not refused before the model call."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pa.agents.chat_context import PACK_BUDGET, Pack, fenced
from pa.agents.tokens import estimate_tokens
from tests.integration.chat_support import Call, ChatRig, Script, make_rig

pytestmark = pytest.mark.anyio

PT = (
    "Amanhã de manhã lembra-me de ligar ao canalizador sobre a torneira da cozinha e muda a"
    " consulta do dentista para sexta à tarde. "
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def _full_pack(rig: ChatRig, seen: list[int | None]) -> None:
    """A pack that fills whatever budget it is given (the reader's own ceiling by default)."""

    def build(ctx: Any, state: Any, message: str, budget: int | None = None, **_: Any) -> Pack:
        seen.append(budget)
        target = PACK_BUDGET if budget is None else min(PACK_BUDGET, budget)
        lines: list[str] = []
        while estimate_tokens(fenced(state.fence, "context", lines) + "\n") < target - 20:
            lines.append(f"- agenda line {len(lines)}: planning sync 09:30-10:00")
        text = fenced(state.fence, "context", lines)
        return Pack(text, estimate_tokens(text + "\n"), (), ())

    rig.env.context.build = build  # type: ignore[method-assign]


async def test_long_message_with_full_pack_is_answered(rig: ChatRig) -> None:
    seen: list[int | None] = []
    _full_pack(rig, seen)
    script = Script([Call("search", {"q": "tasks", "scope": "tasks"}), "ok"])
    result = await rig.turn(script, (PT * 30)[:2000])
    assert seen[0] is not None and seen[0] < PACK_BUDGET
    assert result.outcome == "answered"
    assert script.calls == 2
