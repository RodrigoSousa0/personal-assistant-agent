"""The browser setup routes (BROWSER-1, `docs/slices/BROWSER-contract.md`).

Desktop-only like every setup route: a phone on the network listener, signed or not, gets
`403 desktop_only`. Adding and removing a site are held until the owner confirms them with the
one-use app code; removing deletes the site's browser profile folder. The read job replays the
synthetic Canvas-like page in fixture mode (installed Edge, intercepted, no network).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes
from pa.appserver.server import create_app
from pa.appserver.setup import setup_deps
from pa.appserver.setup_browser import BrowserSetup
from pa.browser.fixtures.sites import LEHO_HOST
from pa.browser.sites import BrowserSites, fixture_browsers
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from tests.integration.test_app_pairing import signed
from tests.integration.test_confirmation_routes import OWNER_ID, PORT
from tests.integration.test_setup_routes import (
    FakePorts,
    S,
    SRig,
    decide,
    final,
    make_setup_rig,
    reason,
)
from tests.integration.workflow_support import EDGE_AVAILABLE

B = f"{S}/browser"
ADD = {"name": "Leho", "host": LEHO_HOST, "family": "course_deadlines"}


class BRig:
    def __init__(self, tmp: Path) -> None:
        rig: SRig = make_setup_rig(tmp)
        self.rig = rig
        ctx = issue_trusted_context(OwnerId(OWNER_ID), TrustedChannel.CLI, RuntimeMode.FIXTURE)
        self.ctx = ctx
        data = tmp / "data"
        self.sites = BrowserSites(
            rig.base.store, rig.clock, data, browsers=fixture_browsers(data, rig.clock)
        )
        rig.setup = setup_deps(FakePorts(), rig.clock, BrowserSetup(self.sites, ctx))
        rig.app = create_app(
            deps=rig.base.view,
            logins=LoginCodes(tmp / "app" / "login.json", rig.clock),
            sessions=rig.base.sessions,
            port=PORT,
            chat=rig.base.cdeps,
            confirm=rig.base.confirm,
            devices=rig.devices,
            lan=rig.lan,
            setup=rig.setup,
        )

    def client(self) -> TestClient:
        return self.rig.client()

    def add(self, client: TestClient) -> str:
        held = client.post(f"{B}/sites", json=ADD)
        assert held.status_code == 202, held.text
        assert decide(client, held.json()["confirmation_id"]).status_code == 200
        (site,) = client.get(B).json()["sites"]
        return site["id"]


@pytest.fixture
def brig(tmp_path: Path) -> Iterator[BRig]:
    made = BRig(tmp_path)
    yield made
    made.rig.base.store.close()


ROUTES = [
    ("get", B),
    ("post", f"{B}/sites"),
    ("post", f"{B}/sites/site_0123456789abcdef/sign-in"),
    ("post", f"{B}/sites/site_0123456789abcdef/watch"),
    ("post", f"{B}/sites/site_0123456789abcdef/read"),
    ("delete", f"{B}/sites/site_0123456789abcdef"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_a_phone_on_the_network_listener_is_refused_desktop_only(
    brig: BRig, method: str, path: str
) -> None:
    phone = brig.rig.phone()
    response = getattr(phone.client, method)(path)
    assert reason(response) == (403, "desktop_only")


@pytest.mark.parametrize("path", [p for m, p in ROUTES if m == "post"])
def test_a_signed_phone_write_is_refused_desktop_only(brig: BRig, path: str) -> None:
    phone = brig.rig.phone()
    response = signed(brig.rig, phone, path, ADD)  # type: ignore[arg-type]  # duck-typed rig
    assert reason(response) == (403, "desktop_only")
    assert brig.sites.list(brig.ctx) == ()


def test_adding_a_site_is_held_until_the_code_and_the_card_shows_the_host(brig: BRig) -> None:
    client = brig.client()
    held = client.post(f"{B}/sites", json={**ADD, "asset_hosts": ["cdn.fixture.invalid"]})
    assert held.status_code == 202
    item = held.json()["confirmation_id"]
    shown = " ".join(str(part) for part in _card(client, item)["preview"])
    assert LEHO_HOST in shown and "cdn.fixture.invalid" in shown and "To Do" in shown
    assert client.get(B).json()["sites"] == []  # nothing yet

    assert reason(decide(client, item, code=False)) == (400, "invalid_input")  # no code
    assert client.get(B).json()["sites"] == []

    assert decide(client, item).status_code == 200
    (site,) = client.get(B).json()["sites"]
    assert site["name"] == "Leho" and site["approved"] is True
    assert site["watching"] is False and site["signed_in"] is None
    assert site["state"] == "never_read" and site["items"] == 0 and site["last_read_at"] is None


@pytest.mark.parametrize(
    "body",
    [
        {**ADD, "host": "10.0.0.7"},
        {**ADD, "host": "leho.example.be/login"},
        {**ADD, "family": "flights"},
        {**ADD, "asset_hosts": ["a.x.invalid", "b.x.invalid", "c.x.invalid", "d.x.invalid"]},
        {"name": "Leho", "host": LEHO_HOST},
    ],
)
def test_a_bad_site_is_refused_and_not_held(brig: BRig, body: dict[str, Any]) -> None:
    client = brig.client()
    assert reason(client.post(f"{B}/sites", json=body)) == (400, "invalid_input")
    assert client.get("/api/v1/confirmations").json()["items"] == []


def test_watch_switches_the_source_on_and_off(brig: BRig) -> None:
    client = brig.client()
    site_id = brig.add(client)
    on = client.post(f"{B}/sites/{site_id}/watch", json={"on": True})
    assert on.status_code == 200 and on.json()["watching"] is True
    assert client.get(B).json()["sites"][0]["watching"] is True
    assert client.post(f"{B}/sites/{site_id}/watch", json={"on": False}).json()["watching"] is False
    assert reason(client.post(f"{B}/sites/{site_id}/watch", json={"on": "yes"})) == (
        400,
        "invalid_input",
    )
    assert reason(client.post(f"{B}/sites/site_ffffffffffffffff/watch", json={"on": True})) == (
        404,
        "invalid_input",
    )


def test_removing_a_site_needs_the_code_and_deletes_its_profile_folder(brig: BRig) -> None:
    client = brig.client()
    site_id = brig.add(client)
    profile = brig.sites.profile(site_id)
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("synthetic", encoding="utf-8")

    held = client.delete(f"{B}/sites/{site_id}")
    assert held.status_code == 202
    item = held.json()["confirmation_id"]
    assert reason(decide(client, item, code=False)) == (400, "invalid_input")  # no code
    assert profile.exists()

    assert decide(client, item).status_code == 200
    assert not profile.exists()
    assert client.get(B).json()["sites"] == []


def test_sign_in_in_fixture_mode_is_a_job_that_ends_signed_in(brig: BRig) -> None:
    client = brig.client()
    site_id = brig.add(client)
    started = client.post(f"{B}/sites/{site_id}/sign-in")
    assert started.status_code == 202
    view = final(client, started.json()["job_id"])
    assert view["state"] == "done" and view["result"] == {"signed_in": True}


@pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge unavailable")
def test_read_is_a_job_whose_result_is_the_item_count_and_state(brig: BRig) -> None:
    client = brig.client()
    site_id = brig.add(client)
    started = client.post(f"{B}/sites/{site_id}/read")
    assert started.status_code == 202
    view = final(client, started.json()["job_id"])
    assert view["state"] == "done", view
    assert view["result"] == {"items": 3, "state": "ok"}
    (site,) = client.get(B).json()["sites"]
    assert site["items"] == 3 and site["signed_in"] is True and site["last_read_at"]


def _card(client: TestClient, item_id: str) -> dict[str, Any]:
    (found,) = [
        i for i in client.get("/api/v1/confirmations").json()["items"] if i["id"] == item_id
    ]
    return found
