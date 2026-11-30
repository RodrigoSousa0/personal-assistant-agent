"""H2a: the terminal as a client of the running harness (AD-38 R7).

Part A (server): the terminal login slot, the labels of a session, the S10 limits. Later parts
drive the real `pa.cli.harness_client` against the real app routes over an in-process transport,
and a few over real loopback sockets (a squatter, a refused connection). Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, Sessions
from pa.appserver.files import login_file, terminal_login_file
from pa.appserver.server import create_app
from pa.core.models import OwnerInterface
from tests.integration.test_confirmation_routes import (
    PORT,
    Rig,
    ask_code,
    hold_site,
    make,
)

BASE = f"http://127.0.0.1:{PORT}"
TERMINAL = OwnerInterface.TERMINAL


class Harness:
    """The confirmation rig's server with the two login slots wired, as `Supervisor._build_app`
    wires them."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        data = rig.tmp / "data"
        self.app_slot = LoginCodes(login_file(data), rig.clock)
        self.terminal_slot = LoginCodes(terminal_login_file(data), rig.clock)
        self.sessions: Sessions = rig.sessions
        self.app: Starlette = create_app(
            deps=rig.view,
            logins=self.app_slot,
            terminal_logins=self.terminal_slot,
            sessions=rig.sessions,
            port=PORT,
            chat=rig.cdeps,
            confirm=rig.confirm,
        )

    def web(self) -> TestClient:
        return TestClient(self.app, base_url=BASE, raise_server_exceptions=False)

    def sign_in(self, code: str, **extra: Any) -> Any:
        return self.web().post("/api/v1/session", json={"code": code, **extra})


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = make(tmp_path)
    yield made
    made.store.close()


@pytest.fixture
def harness(rig: Rig) -> Harness:
    return Harness(rig)


# --- A1: the slot that holds the code sets the interface -----------------------------------------


def test_a1_a_terminal_slot_code_signs_in_as_terminal_loopback_and_me_agrees(
    harness: Harness,
) -> None:
    answer = harness.sign_in(harness.terminal_slot.mint())

    assert answer.status_code == 200
    body = answer.json()
    assert body["interface"] == "terminal" and body["origin"] == "loopback"
    me = harness.web().get("/api/v1/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json()["interface"] == "terminal" and me.json()["origin"] == "loopback"


def test_a1_an_app_slot_code_signs_in_as_app(harness: Harness) -> None:
    body = harness.sign_in(harness.app_slot.mint()).json()

    assert (body["interface"], body["origin"]) == ("app", "loopback")
    me = harness.web().get("/api/v1/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json()["interface"] == "app"


@pytest.mark.parametrize("slot", ["app_slot", "terminal_slot"])
def test_a1_body_fields_interface_slot_and_origin_change_nothing(
    harness: Harness, slot: str
) -> None:
    """A label from a request field is the defect: the slot decides, whatever the body says."""
    expected = "app" if slot == "app_slot" else "terminal"
    lie = "terminal" if expected == "app" else "app"
    code = getattr(harness, slot).mint()

    body = harness.sign_in(code, interface=lie, slot=lie, origin="lan").json()

    assert body["interface"] == expected and body["origin"] == "loopback"
    info = harness.sessions.info(body["token"])
    assert info is not None and info.interface.value == expected and info.origin.value == "loopback"


def test_a1_a_wrong_code_is_401_and_burns_no_live_code_in_either_slot(harness: Harness) -> None:
    app_code = harness.app_slot.mint()
    terminal_code = harness.terminal_slot.mint()

    assert harness.sign_in("not-a-code").status_code == 401
    assert harness.sign_in(app_code).json()["interface"] == "app"
    assert harness.sign_in(terminal_code).json()["interface"] == "terminal"
    assert harness.sign_in(terminal_code).status_code == 401  # once


# --- A6: sign-out; a terminal turn is the terminal's ---------------------------------------


def test_a6_sign_out_ends_the_token_and_forgets_its_codes_and_answers(harness: Harness) -> None:
    rig = harness.rig
    token = harness.sign_in(harness.terminal_slot.mint()).json()["token"]
    web = harness.web()
    web.headers["Authorization"] = f"Bearer {token}"
    item = hold_site(rig)
    assert ask_code(web, item).status_code == 200
    from pa.appserver.codes import session_key

    assert rig.codes.live(session_key(token)) == 1

    assert web.delete("/api/v1/session").status_code == 204
    assert web.get("/api/v1/me").status_code == 401
    assert rig.codes.live(session_key(token)) == 0


def test_a6_a_terminal_turn_is_the_terminals_and_an_app_turn_is_the_apps(
    harness: Harness,
) -> None:
    """The interface of a turn comes from the session's slot, through the stored resource
    (`CLI_CHAT_ID` or `APP_CHAT_ID`); the reply is never sent to Telegram (R2)."""
    for slot, expected, client_id in (
        (harness.terminal_slot, "terminal", "a0000000-0000-4000-8000-000000000001"),
        (harness.app_slot, "app", "b0000000-0000-4000-8000-000000000001"),
    ):
        token = harness.sign_in(slot.mint()).json()["token"]
        web = harness.web()
        web.headers["Authorization"] = f"Bearer {token}"
        posted = web.post(
            "/api/v1/chat/messages",
            json={"client_id": client_id, "text": "What is on today?", "language": "en"},
        )
        assert posted.status_code == 202, posted.text
        read = web.get(f"/api/v1/chat/turns/{posted.json()['turn_id']}").json()
        assert read["interface"] == expected
