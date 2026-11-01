"""D5.7 fix round: which robots.txt group is the crawler's, offline."""

from __future__ import annotations

import pytest

from pa.web.fetch import USER_AGENT
from pa.web.robots import PRODUCT_TOKENS, parse_robots


def test_the_sent_user_agent_starts_with_the_longest_product_token() -> None:
    assert USER_AGENT.split("/", 1)[0].lower() == PRODUCT_TOKENS[0]


@pytest.mark.parametrize(
    "agent", ["JohnAI-reference", "johnai-reference", "JOHNAI-REFERENCE", "JohnAI", "johnai"]
)
def test_a_group_for_either_product_token_applies(agent: str) -> None:
    rules = parse_robots(f"User-agent: *\nAllow: /\n\nUser-agent: {agent}\nDisallow: /\n")

    assert not rules.allowed("/docs/a")


def test_the_longer_token_wins_over_the_shorter_and_over_the_wildcard() -> None:
    text = (
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: JohnAI\nDisallow: /a\n\n"
        "User-agent: JohnAI-reference\nDisallow: /b\n"
    )
    rules = parse_robots(text)

    assert rules.allowed("/a") and not rules.allowed("/b")


def test_without_a_group_for_the_product_the_wildcard_group_applies() -> None:
    rules = parse_robots("User-agent: OtherBot\nDisallow: /\n\nUser-agent: *\nDisallow: /x\n")

    assert rules.allowed("/y") and not rules.allowed("/x")
