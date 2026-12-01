"""D7.6e: the `/workflows` slash grammar. Structure only: the router reads no wording, and a name
is one token that the service matches exactly."""

from __future__ import annotations

import pytest

from pa.channel.owner_router import _WORKFLOWS_GRAMMAR, WorkflowsAction


def parse(text: str) -> tuple[WorkflowsAction, str] | None:
    for kind, pattern in _WORKFLOWS_GRAMMAR:
        matched = pattern.fullmatch(text)
        if matched is not None:
            return kind, matched.groupdict().get("argument") or ""
    return None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/workflows", (WorkflowsAction.LIST, "")),
        ("/workflows all", (WorkflowsAction.ALL, "")),
        ("/workflows what-is-on", (WorkflowsAction.DETAIL, "what-is-on")),
        ("/workflows aw_one", (WorkflowsAction.DETAIL, "aw_one")),
        ("/workflows off what-is-on", (WorkflowsAction.OFF, "what-is-on")),
        ("/workflows on what-is-on", (WorkflowsAction.ON, "what-is-on")),
        ("/workflows delete what-is-on", (WorkflowsAction.DELETE, "what-is-on")),
        ("/workflows pin what-is-on", (WorkflowsAction.PIN, "what-is-on")),
        ("/workflows unpin what-is-on", (WorkflowsAction.UNPIN, "what-is-on")),
    ],
)
def test_the_grammar_accepts_exactly_these_lines(
    text: str, expected: tuple[WorkflowsAction, str]
) -> None:
    assert parse(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "/workflows off",  # a verb without its name is malformed, not the detail of "off"
        "/workflows on",
        "/workflows delete",
        "/workflows pin",
        "/workflows unpin",
        "/workflows off a b",  # one token only
        "/workflows off a\n/workflows delete b",  # one line only
        "/workflows  off a",
        "/Workflows",
        "/workflows eval run",
    ],
)
def test_the_grammar_refuses_malformed_lines(text: str) -> None:
    assert parse(text) is None


def test_a_name_that_starts_like_a_verb_is_a_name() -> None:
    assert parse("/workflows delete-all") == (WorkflowsAction.DETAIL, "delete-all")
    assert parse("/workflows online") == (WorkflowsAction.DETAIL, "online")


def test_a_url_or_owner_argument_is_not_a_name() -> None:
    for text in ("/workflows https://example.test/x", "/workflows owner=owner_b", "/workflows a/b"):
        assert parse(text) is None


def test_the_service_verbs_are_the_routers_verbs() -> None:
    from pa.action_workflows.commands_service import Verb

    assert {v.value for v in Verb} == {a.value for a in WorkflowsAction}
