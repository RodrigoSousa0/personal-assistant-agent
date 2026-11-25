"""A turn's interface is derived from its stored resource (AD-38 R1, H0).

The terminal and the app store their turns under fixed resources; Telegram under its control chat's
numeric ID. H1a routes a reply by this derivation, so a wrong answer here sends an app or terminal
reply to Telegram, or a Telegram reply nowhere.
"""

from __future__ import annotations

import json

import pytest

from pa.core.models import OwnerInterface, TrustedChannel
from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID, interface_of


def test_the_three_interfaces_and_their_wire_values() -> None:
    # The API contract (docs/slices/APP-api-v1.md, AD-38 H0) freezes these strings.
    assert [i.value for i in OwnerInterface] == ["telegram", "terminal", "app"]
    assert json.dumps({"interface": OwnerInterface.APP}) == '{"interface": "app"}'


def test_the_terminal_resource_is_the_terminal() -> None:
    assert interface_of(CLI_CHAT_ID) is OwnerInterface.TERMINAL


def test_the_app_resource_is_the_app() -> None:
    assert interface_of(APP_CHAT_ID) is OwnerInterface.APP


@pytest.mark.parametrize("chat_id", ["123456789", "-1001234567890"])
def test_a_telegram_control_chat_is_telegram(chat_id: str) -> None:
    assert interface_of(chat_id) is OwnerInterface.TELEGRAM


@pytest.mark.parametrize(
    "resource",
    ["", "whatsapp-family", "john-app2", "JOHN-APP", " john-cli", "john-cli\n", "john"],
)
def test_an_unknown_or_near_miss_resource_is_telegram(resource: str) -> None:
    # Exact match only: the fixed resources are written by code, so a near miss is not one of them.
    assert interface_of(resource) is OwnerInterface.TELEGRAM


def test_the_fixed_resources_cannot_be_a_telegram_chat() -> None:
    # Telegram chat IDs are integers; a numeric fixed resource could collide with a real chat.
    assert APP_CHAT_ID != CLI_CHAT_ID
    for resource in (APP_CHAT_ID, CLI_CHAT_ID):
        with pytest.raises(ValueError):
            int(resource)


def test_an_interface_is_not_a_trust_level() -> None:
    # The app and the terminal act as TrustedChannel.CLI; no interface value names a channel.
    trusted = {c.value for c in TrustedChannel}
    assert not trusted & {i.value for i in OwnerInterface}
