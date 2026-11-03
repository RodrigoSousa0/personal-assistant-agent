"""The `/skills` listing is ordered by name, whatever order the shipped skills arrive in."""

from __future__ import annotations

from typing import Any, cast

from pa.agents.shipped_skills import ShippedSkill
from pa.core.models import TrustedContext
from pa.skills.listing import SkillListing


def _skill(name: str) -> ShippedSkill:
    return ShippedSkill(name=name, description=f"Use when {name}", body="b", tools=())


def test_a_reversed_directory_order_gives_the_same_listing(monkeypatch: Any) -> None:
    names = ["flight-search", "web-search", "calendar"]
    outputs = []
    for order in (names, list(reversed(names))):
        listing = SkillListing(cast(Any, object()), cast(Any, object()), [_skill(n) for n in order])
        monkeypatch.setattr(listing, "_registry", cast(Any, _NoChat()))
        monkeypatch.setattr("pa.skills.listing.require_owner_channel", lambda ctx: None)
        outputs.append(listing.render(cast(TrustedContext, object())))
    assert outputs[0] == outputs[1]
    lines = outputs[0].splitlines()[1:4]
    assert [line.split(":")[0] for line in lines] == sorted(names)


class _NoChat:
    def chat_skills(self, ctx: object) -> list[object]:
        return []
