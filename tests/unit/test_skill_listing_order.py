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
    built_in = outputs[0].split("Built in\n")[1].split("Written by John AI")[0]
    listed = [
        line.split(" \u00b7 ")[0].strip() for line in built_in.splitlines() if " \u00b7 " in line
    ]
    assert listed == sorted(names)


class _NoChat:
    def chat_skills(self, ctx: object) -> list[object]:
        return []

    def list_versions(self, ctx: object) -> list[object]:
        return []


def test_a_built_in_skill_whose_tool_is_not_set_up_says_so(monkeypatch: Any) -> None:
    """`john sources` shows web search without a key as not usable; the skills list agrees."""
    skills = [
        ShippedSkill(name="flight-search", description="Use when f", body="b", tools=("offers",)),
        ShippedSkill(name="web-search", description="Use when w", body="b", tools=("web_search",)),
    ]
    listing = SkillListing(
        cast(Any, object()),
        cast(Any, object()),
        skills,
        unready_tools=lambda: {"web_search": "not set up"},
    )
    monkeypatch.setattr(listing, "_registry", cast(Any, _NoChat()))
    monkeypatch.setattr("pa.skills.listing.require_owner_channel", lambda ctx: None)
    text = listing.render(cast(TrustedContext, object()))
    assert "  web-search · on, but not set up" in text
    assert "  flight-search · on\n" in text
    detail = listing.detail(cast(TrustedContext, object()), "web-search").text
    assert "Its tool is not set up" in detail


def test_a_built_in_skill_turned_off_in_the_settings_says_so_not_that_a_key_is_missing(
    monkeypatch: Any,
) -> None:
    """With a key stored and PA_WEB_SEARCH=off, "not set up" would send the owner to store a key
    they already have."""
    skills = [
        ShippedSkill(name="web-search", description="Use when w", body="b", tools=("web_search",)),
    ]
    listing = SkillListing(
        cast(Any, object()),
        cast(Any, object()),
        skills,
        unready_tools=lambda: {"web_search": "turned off in .env"},
    )
    monkeypatch.setattr(listing, "_registry", cast(Any, _NoChat()))
    monkeypatch.setattr("pa.skills.listing.require_owner_channel", lambda ctx: None)
    text = listing.render(cast(TrustedContext, object()))
    assert "  web-search · on, but turned off in .env" in text
    assert "not set up" not in text
    detail = listing.detail(cast(TrustedContext, object()), "web-search").text
    assert "Its tool is turned off in .env" in detail


def _overview(web_search: str) -> Any:
    from datetime import UTC, datetime

    from pa.ops.tools_catalog import CatalogInputs, build_overview

    return build_overview(
        CatalogInputs(
            mode="fixture",
            owner="owner_fixture",
            now=datetime(2026, 12, 8, 12, 0, tzinfo=UTC),
            connections=(),
            telegram_paired=False,
            bot_username=None,
            sites=0,
            pages=0,
            web_search=web_search,
            shipped_skills=("flight-search", "web-search"),
            chat_skills=(),
            mcp_tools=(),
        )
    )


def test_the_overview_gives_web_search_turned_off_its_own_reason_and_no_setup_step() -> None:
    off = _overview("off")
    search = next(s for s in off.sources if s.key == "web_search")
    assert (search.code, search.fix) == ("search_off", None)  # a key may well be stored
    assert next(s for s in off.skills if s.name == "web-search").note == "web_off"
    no_key = _overview("no_key")
    assert next(s for s in no_key.skills if s.name == "web-search").note == "no_key"


def test_web_search_without_a_key_is_an_optional_step_not_a_fault() -> None:
    """No key is the owner's choice (declined in onboarding), as `john status` already draws it;
    an unreachable keyring is still a fault."""
    from pa.ops.tools_catalog import Mark

    no_key = next(s for s in _overview("no_key").sources if s.key == "web_search")
    assert no_key.mark is Mark.NONE and no_key.fix == "john onboard web"
    no_keyring = next(s for s in _overview("no_keyring").sources if s.key == "web_search")
    assert no_keyring.mark is Mark.FAIL
