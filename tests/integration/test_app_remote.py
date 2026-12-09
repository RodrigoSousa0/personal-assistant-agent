"""The app away from home through the owner's tailnet (APP-8, AD-41).

Fakes only: no tailscale binary, no network. The remote listener is the same Starlette app reached
on another loopback port: a `TestClient` whose base URL carries the remote port puts it in
`scope["server"]`, as uvicorn does for a request accepted on that socket.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
import pytest
from starlette.testclient import TestClient

import pa.appserver.server as server_module
from pa.appserver.auth import LoginCodes
from pa.appserver.devices import (
    Devices,
    b64url,
    b64url_bytes,
    device_key,
    pair_proof,
)
from pa.appserver.remote import RemoteControl
from pa.appserver.server import LanListener, RemoteListener, create_app
from pa.appserver.setup import setup_deps
from pa.core.models import RuntimeMode
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.ops.secrets import SecretStore
from pa.ops.sources import SourceRegistry
from pa.ops.tailscale import (
    Ran,
    command_text,
    read_status,
    serve_off_args,
    serve_on_args,
    serve_safe,
    turn_off,
    turn_on,
)
from tests.integration.d6_support import OWNER
from tests.integration.telegram_support import MemoryBackend
from tests.integration.test_app_pairing import (
    CHAT,
    LAN,
    Phone,
    PRig,
    chat_line,
    error_reason,
    make_phone_rig,
    sign_reads,
    signed,
)
from tests.integration.test_approval_routes import ARig, wire
from tests.integration.test_appserver_api import settings_for
from tests.integration.test_confirmation_routes import BASE, PORT, make
from tests.integration.test_setup_routes import FakePorts, card, decide

RPORT = PORT + 1
NAME = "desk-pc.tail1a2b3c.ts.net"
REMOTE_BASE = f"http://127.0.0.1:{RPORT}"

# A real-shaped `tailscale status --json` of a signed-in PC with HTTPS certificates enabled.
READY = {
    "Version": "1.80.0-t1234",
    "BackendState": "Running",
    "Self": {"HostName": "desk-pc", "DNSName": "desk-pc.tail1a2b3c.ts.net.", "Online": True},
    "CurrentTailnet": {"Name": "owner@example.test", "MagicDNSEnabled": True},
    "CertDomains": ["desk-pc.tail1a2b3c.ts.net"],
    "Health": [],
}


@dataclass
class FakeTailscale:
    status: dict[str, object] | None = field(default_factory=lambda: dict(READY))
    installed: bool = True
    serve_code: int = 0
    serve: dict[str, Any] = field(default_factory=dict)  # `tailscale serve status --json`
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def __call__(self, args: tuple[str, ...]) -> Ran:
        self.calls.append(args)
        if not self.installed:
            return Ran(127, "")
        if args == ("status", "--json"):
            return Ran(0, json.dumps(self.status))
        if args == ("serve", "status", "--json"):
            return Ran(0, json.dumps(self.serve))
        if self.serve_code == 0:  # a forward that worked is what the next status shows
            self.serve = ours(RPORT) if args[:2] == ("serve", "--bg") else {}
        return Ran(self.serve_code, "")


def ours(port: int) -> dict[str, Any]:
    """`tailscale serve status --json` of exactly this app's forward."""
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}},
    }


# --- status and commands -----------------------------------------------------------------------


def test_status_of_a_ready_pc_names_the_machine_without_the_trailing_dot() -> None:
    status = read_status(FakeTailscale())
    assert (status.installed, status.signed_in, status.https_enabled) == (True, True, True)
    assert status.name == NAME
    assert status.ready


def test_status_says_what_is_missing() -> None:
    assert not read_status(FakeTailscale(installed=False)).installed
    login = read_status(FakeTailscale(status={**READY, "BackendState": "NeedsLogin"}))
    assert login.installed and not login.signed_in and not login.ready
    no_certs = read_status(FakeTailscale(status={**READY, "CertDomains": []}))
    assert no_certs.signed_in and not no_certs.https_enabled and not no_certs.ready
    other = read_status(FakeTailscale(status={**READY, "CertDomains": ["elsewhere.ts.net"]}))
    assert not other.https_enabled


def test_a_damaged_or_hostile_status_is_not_ready() -> None:
    assert not read_status(lambda _a: Ran(0, "not json")).ready
    assert not read_status(lambda _a: Ran(0, "[]")).ready
    hostile = {**READY, "Self": {"DNSName": "evil.example/../x."}, "CertDomains": ["x"]}
    assert read_status(FakeTailscale(status=hostile)).name is None


def test_on_and_off_run_only_the_fixed_commands() -> None:
    ran = FakeTailscale()
    assert turn_on(ran, RPORT) and turn_off(ran, RPORT)
    assert [c for c in ran.calls if c[:2] != ("serve", "status")] == [
        ("serve", "--bg", "--https=443", f"http://127.0.0.1:{RPORT}"),
        ("serve", "--https=443", "off"),
    ]
    assert command_text(serve_on_args(RPORT)) == (
        f"tailscale serve --bg --https=443 http://127.0.0.1:{RPORT}"
    )
    assert not turn_on(FakeTailscale(serve_code=1), RPORT)


# --- the rig -----------------------------------------------------------------------------------


@dataclass
class RRig:
    prig: PRig
    ran: FakeTailscale
    control: RemoteControl

    def remote_client(self, token: str | None = None, **headers: str) -> TestClient:
        client = TestClient(
            self.prig.app,
            base_url=REMOTE_BASE,
            raise_server_exceptions=False,
            headers={"host": NAME, **headers},
        )
        if token is not None:
            client.headers["Authorization"] = f"Bearer {token}"
        return client

    def turn_on(self) -> None:
        desk = self.prig.desk()
        held = desk.post("/api/v1/setup/remote/on")
        assert held.status_code == 202, held.text
        done = decide(desk, held.json()["confirmation_id"])
        assert done.status_code == 200 and done.json()["outcome"] == "done", done.text
        self.control.listener.started_at = self.prig.clock.now() - timedelta(minutes=1)

    def pair(self) -> Phone:
        started = self.prig.desk().post("/api/v1/devices/pairing")
        assert started.status_code == 200, started.text
        fragment = parse_qs(urlsplit(started.json()["url"]).fragment)
        code, secret = fragment["c"][0], fragment["s"][0]
        raw = b64url_bytes(secret, 32)
        assert raw is not None
        key = device_key(raw)
        proof = b64url(pair_proof(key, code, "Away phone"))
        response = self.remote_client(Origin=f"https://{NAME}").post(
            "/api/v1/pair", json={"code": code, "label": "Away phone", "proof": proof}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        client = self.remote_client(body["token"], Origin=f"https://{NAME}")
        sign_reads(client, body["device_id"], key, self.prig.clock)
        return Phone(client, body["device_id"], body["token"], key)


@pytest.fixture
def rrig(tmp_path: Path) -> Iterator[RRig]:
    base = make(tmp_path)
    approve = wire(base)
    devices = Devices(tmp_path / "app" / "devices.json", SecretStore(MemoryBackend()), base.clock)
    lan = LanListener(port=PORT, clock=base.clock, shutdown_grace_s=1.0, pick=lambda: LAN)
    lan.started_at = base.clock.now() - timedelta(minutes=1)
    listener = RemoteListener(port=RPORT, clock=base.clock, shutdown_grace_s=1.0)
    ran = FakeTailscale()
    control = RemoteControl(listener, base.clock, tmp_path / "app" / "remote.json", ran)
    app = create_app(
        deps=base.view,
        logins=LoginCodes(tmp_path / "app" / "login.json", base.clock),
        sessions=base.sessions,
        port=PORT,
        chat=base.cdeps,
        confirm=base.confirm,
        approve=approve,
        devices=devices,
        lan=lan,
        remote=control,
        setup=setup_deps(FakePorts(), base.clock),
    )
    prig = PRig(ARig(base, approve), devices, lan, MemoryBackend(), app)
    yield RRig(prig, ran, control)
    base.store.close()


# --- the desktop switch ------------------------------------------------------------------------


def test_turning_on_shows_the_exact_command_and_runs_it_once_on_confirmation(rrig: RRig) -> None:
    desk = rrig.prig.desk()
    assert desk.get("/api/v1/setup/remote").json()["on"] is False
    held = desk.post("/api/v1/setup/remote/on")
    assert held.status_code == 202
    key = held.json()["confirmation_id"]
    shown = card(desk, key)  # in the confirmations list, with the fixed command as its preview
    assert shown["kind"] == "command" and shown["confirm_with"] == "code"
    command = f"tailscale serve --bg --https=443 http://127.0.0.1:{RPORT}"
    assert [p["text"] for p in shown["preview"]][-1] == command
    assert serve_on_args(RPORT) not in rrig.ran.calls  # nothing ran before the confirmation
    assert decide(desk, key, code=False).status_code == 400  # a Yes needs the one-use code
    assert serve_on_args(RPORT) not in rrig.ran.calls
    assert decide(desk, key).json()["outcome"] == "done"
    again = decide_again(desk, key, shown["digest"])
    assert again.status_code == 409  # one use
    assert rrig.ran.calls.count(serve_on_args(RPORT)) == 1
    status = desk.get("/api/v1/setup/remote").json()
    assert status["on"] is True and status["name"] == NAME
    assert rrig.control.wanted()


def decide_again(desk: TestClient, key: str, digest: str) -> Any:
    return desk.post(f"/api/v1/confirmations/{key}", json={"answer": "no", "digest": digest})


def test_turning_off_closes_the_listener_and_removes_the_forward(rrig: RRig) -> None:
    rrig.turn_on()
    desk = rrig.prig.desk()
    held = desk.post("/api/v1/setup/remote/off")
    shown = card(desk, held.json()["confirmation_id"])
    assert [p["text"] for p in shown["preview"]][-1] == "tailscale serve --https=443 off"
    done = decide(desk, held.json()["confirmation_id"])
    assert done.json()["outcome"] == "done"
    assert serve_off_args() in rrig.ran.calls
    assert not rrig.control.listener.active and not rrig.control.wanted()


def test_turning_on_is_refused_while_the_pc_is_not_ready(rrig: RRig) -> None:
    rrig.ran.status = {**READY, "BackendState": "NeedsLogin"}
    desk = rrig.prig.desk()
    refused = desk.post("/api/v1/setup/remote/on")
    assert refused.status_code == 409
    assert desk.get("/api/v1/confirmations").json()["items"] == []
    assert all(call == ("status", "--json") for call in rrig.ran.calls)


def test_a_failed_command_leaves_remote_access_off(rrig: RRig) -> None:
    rrig.ran.serve_code = 1
    desk = rrig.prig.desk()
    key = desk.post("/api/v1/setup/remote/on").json()["confirmation_id"]
    assert decide(desk, key).status_code == 409  # not_applied, never a Yes
    assert not rrig.control.listener.active and not rrig.control.wanted()


def test_the_confirm_route_is_gone(rrig: RRig) -> None:
    desk = rrig.prig.desk()
    assert desk.post("/api/v1/setup/remote/confirm", json={}).status_code in {404, 405}
    assert serve_on_args(RPORT) not in rrig.ran.calls


def test_a_funnel_or_a_foreign_443_handler_refuses_turning_on(rrig: RRig) -> None:
    desk = rrig.prig.desk()
    funnel = {**ours(RPORT), "AllowFunnel": {f"{NAME}:443": True}}
    foreign = {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}}}
    extra = ours(RPORT)
    extra["Web"][f"{NAME}:443"]["Handlers"]["/other"] = {"Path": "C:/private"}
    for state in (funnel, foreign, extra):
        rrig.ran.serve = state
        assert desk.post("/api/v1/setup/remote/on").status_code == 409
    assert not any(c[:2] == ("serve", "--bg") for c in rrig.ran.calls)
    assert desk.get("/api/v1/confirmations").json()["items"] == []
    rrig.ran.serve = {**ours(RPORT), "AllowFunnel": {f"{NAME}:443": False}}  # off is not a funnel
    assert desk.post("/api/v1/setup/remote/on").status_code == 202


def test_a_funnel_that_appears_after_the_hold_stops_the_run(rrig: RRig) -> None:
    desk = rrig.prig.desk()
    key = desk.post("/api/v1/setup/remote/on").json()["confirmation_id"]
    rrig.ran.serve = {"AllowFunnel": {f"{NAME}:443": True}}
    assert decide(desk, key).status_code == 409
    assert not any(c[:2] == ("serve", "--bg") for c in rrig.ran.calls)
    assert not rrig.control.listener.active


def test_a_damaged_serve_status_is_not_safe(rrig: RRig) -> None:
    assert not serve_safe(
        lambda a: Ran(0, "not json") if a[:2] == ("serve", "status") else Ran(0, ""), RPORT
    )
    assert not serve_safe(lambda _a: Ran(1, ""), RPORT)
    assert serve_safe(lambda _a: Ran(0, "{}"), RPORT)


def test_turning_off_runs_only_when_the_443_handler_is_ours(rrig: RRig) -> None:
    foreign = {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}}}
    rrig.ran.serve = foreign
    assert turn_off(rrig.ran, RPORT)  # nothing of ours to remove: done, and nothing was run
    assert serve_off_args() not in rrig.ran.calls
    rrig.ran.serve = ours(RPORT)
    assert turn_off(rrig.ran, RPORT)
    assert serve_off_args() in rrig.ran.calls


def test_a_remote_flag_is_not_restored_over_a_funnel(rrig: RRig) -> None:
    rrig.turn_on()
    rrig.control.listener.close()
    rrig.ran.serve = {**ours(RPORT), "AllowFunnel": {f"{NAME}:443": True}}
    assert not rrig.control.restore()
    assert not rrig.control.listener.active


def test_the_status_route_runs_the_program_at_most_once_in_ten_seconds(rrig: RRig) -> None:
    desk = rrig.prig.desk()
    for _ in range(5):
        assert desk.get("/api/v1/setup/remote").status_code == 200
    assert rrig.ran.calls.count(("status", "--json")) == 1
    rrig.prig.clock.advance(timedelta(seconds=11))
    desk.get("/api/v1/setup/remote")
    assert rrig.ran.calls.count(("status", "--json")) == 2


def test_the_switch_is_for_the_desktop_session_only(rrig: RRig) -> None:
    anonymous = TestClient(rrig.prig.app, base_url=BASE, raise_server_exceptions=False)
    assert anonymous.get("/api/v1/setup/remote").status_code == 401
    rrig.prig.lan.address = LAN  # the home listener is open
    assert (
        rrig.prig.lan_client().post("/api/v1/setup/remote/on").status_code == 403
    )  # AD-40: setup is desktop_only


def test_a_remote_flag_left_on_listens_again_at_start(rrig: RRig) -> None:
    rrig.turn_on()
    rrig.control.listener.close()
    rrig.control.listener.name = None
    assert rrig.control.restore()
    assert rrig.control.listener.active
    rrig.ran.status = {**READY, "BackendState": "Stopped"}
    rrig.control.listener.close()
    assert not rrig.control.restore()  # Tailscale no longer says it is ready


# --- the remote listener -----------------------------------------------------------------------


def test_the_pairing_code_names_the_tailnet_address_while_remote_is_on(rrig: RRig) -> None:
    at_home = rrig.prig.desk().post("/api/v1/devices/pairing").json()["url"]
    assert at_home.startswith(f"http://{LAN}:{PORT}/pair#")
    rrig.turn_on()
    away = rrig.prig.desk().post("/api/v1/devices/pairing").json()["url"]
    assert away.startswith(f"https://{NAME}/pair#c=")


def test_the_phone_listeners_serve_what_chrome_needs_to_install_the_app(rrig: RRig) -> None:
    """Chrome installs from the page a QR code opens when it finds a manifest with a name, a
    standalone display, a start URL in scope and real 192 and 512 PNG icons; since Chrome 108 on
    Android no service worker is needed. Both phone listeners serve all of it before pairing, with
    no token. Only the tailnet one is HTTPS, the secure context installing needs; on the home
    network's plain HTTP the same files give the home-screen shortcut its name and icon."""
    rrig.turn_on()
    rrig.prig.lan.open()
    for client in (rrig.remote_client(), rrig.prig.lan_client()):
        assert 'rel="manifest" href="/manifest.webmanifest"' in client.get("/pair").text
        response = client.get("/manifest.webmanifest")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/manifest+json"
        manifest = response.json()
        assert manifest["name"] and manifest["display"] == "standalone"
        assert manifest.get("prefer_related_applications") is not True
        assert manifest["scope"] == "/" and manifest["start_url"].startswith("/")
        sizes: set[str] = set()
        for icon in (i for i in manifest["icons"] if i["type"] == "image/png"):
            served = client.get(icon["src"])
            assert served.status_code == 200 and served.headers["content-type"] == "image/png"
            assert served.content[:8] == b"\x89PNG\r\n\x1a\n"
            width, height = struct.unpack(">II", served.content[16:24])  # the IHDR chunk
            assert icon["sizes"] == f"{width}x{height}", icon["src"]
            sizes.add(icon["sizes"])
        assert {"192x192", "512x512"} <= sizes


def test_a_phone_paired_over_the_tailnet_reads_and_signs_writes(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    assert phone.client.get("/api/v1/today").status_code == 200
    assert phone.client.get("/api/v1/me").json()["origin"] == "lan"
    written = signed(rrig.prig, phone, CHAT, chat_line("/pause conn_x"))
    assert written.status_code == 200, written.text


def test_a_phone_over_the_tailnet_can_neither_see_nor_code_nor_decide_a_setup_hold(
    rrig: RRig,
) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    desk = rrig.prig.desk()
    item_id = desk.post("/api/v1/setup/restart").json()["confirmation_id"]
    digest = next(
        i["digest"] for i in desk.get("/api/v1/confirmations").json()["items"] if i["id"] == item_id
    )
    listed = phone.client.get("/api/v1/confirmations")
    assert listed.status_code == 200
    assert item_id not in [i["id"] for i in listed.json()["items"]]
    path = f"/api/v1/confirmations/{item_id}"
    assert signed(rrig.prig, phone, f"{path}/code", {"digest": digest}).status_code == 404
    no = signed(rrig.prig, phone, path, {"answer": "no", "digest": digest})
    assert no.status_code == 404
    live = [i["id"] for i in desk.get("/api/v1/confirmations").json()["items"]]
    assert item_id in live  # still waiting for the desktop


def test_the_remote_listener_refuses_unsigned_writes(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    refused = phone.client.post(CHAT, json=chat_line("/pause conn_x"))
    assert error_reason(refused) == (401, "device_signature")
    assert phone.client.get("/api/v1/today").status_code == 200


def test_the_remote_listener_never_serves_setup_devices_or_sign_in(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    for method, path in (
        ("GET", "/api/v1/setup/remote"),
        ("POST", "/api/v1/setup/remote/on"),
        ("GET", "/api/v1/devices"),
        ("POST", "/api/v1/devices/pairing"),
        ("DELETE", f"/api/v1/devices/{phone.device_id}"),
        ("POST", "/api/v1/session"),
    ):
        response = phone.client.request(method, path, json={})
        # Setup answers the fixed `desktop_only` (AD-40 rule 2); the rest is not there at all.
        expected = 403 if path.startswith("/api/v1/setup") else 404
        assert response.status_code == expected, (method, path)
    # A signed write does not lift that either.
    assert signed(rrig.prig, phone, "/api/v1/setup/remote/on", {}).status_code == 403
    assert rrig.ran.calls.count(serve_on_args(RPORT)) == 1  # only the desktop's own turn-on


def test_a_desktop_token_is_not_accepted_on_the_remote_listener(rrig: RRig) -> None:
    rrig.turn_on()
    token = rrig.prig.arig.sessions.open()
    client = rrig.remote_client(token)
    assert client.get("/api/v1/today").status_code == 401
    assert client.get("/api/v1/me").status_code == 401


def test_the_remote_listener_accepts_only_the_tailnet_host_and_origin(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    token = phone.token
    for host in ("evil.example", f"127.0.0.1:{RPORT}", "localhost", f"{NAME}.evil.example"):
        bad = rrig.remote_client(token)
        bad.headers["host"] = host
        assert bad.get("/api/v1/today").status_code == 421, host
    foreign = rrig.remote_client(token, Origin="https://evil.example")
    assert foreign.get("/api/v1/today").status_code == 403
    plain = rrig.remote_client(token, Origin=f"http://{NAME}")
    assert plain.get("/api/v1/today").status_code == 403
    assert (
        sign_reads(
            rrig.remote_client(token, Origin=f"https://{NAME}"),
            phone.device_id,
            phone.key,
            rrig.prig.clock,
        )
        .get("/api/v1/today")
        .status_code
        == 200
    )


def test_with_no_tailnet_name_the_remote_listener_answers_nothing(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    rrig.control.listener.name = None
    assert phone.client.get("/api/v1/today").status_code == 421


def test_the_tailnet_name_is_not_a_host_of_the_desktop_or_home_listeners(rrig: RRig) -> None:
    rrig.turn_on()
    phone = rrig.pair()
    on_loopback = TestClient(
        rrig.prig.app, base_url=BASE, headers={"host": NAME}, raise_server_exceptions=False
    )
    assert on_loopback.get("/api/v1/today").status_code == 421
    home = rrig.prig.lan_client(phone.token)
    home.headers["host"] = NAME
    assert home.get("/api/v1/today").status_code == 421


# --- the runtime ------------------------------------------------------------------------------


def _supervisor(tmp_path: Path, rig: PRig) -> Supervisor:
    settings = settings_for(tmp_path)
    parts = RuntimeParts(
        registry=SourceRegistry(settings),
        clock=rig.clock,
        secrets=SecretStore(MemoryBackend()),
    )
    sup = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "pa.db")
    sup._store = rig.arig.store  # pyright: ignore[reportPrivateUsage]  # what `_start` does
    return sup


def test_the_runtime_builds_the_remote_listener_on_the_app_port_plus_one(tmp_path: Path) -> None:
    rig = make_phone_rig(tmp_path / "rig")
    try:
        sup = _supervisor(tmp_path, rig)
        sup._build_app()  # pyright: ignore[reportPrivateUsage]
        remote = sup._remote  # pyright: ignore[reportPrivateUsage]
        assert remote is not None
        assert remote.listener.port == sup._settings.app_port + 1  # pyright: ignore[reportPrivateUsage]
        assert not remote.listener.active
    finally:
        rig.arig.store.close()


def test_personal_mode_builds_the_app_with_the_wifi_announcer(tmp_path: Path) -> None:
    """Every other build here runs in fixture mode, where no announcer is made. In personal mode
    the announcer's class was imported for type checks only, so `john run` logged `the app
    could not be set up (NameError)` and served no app at all (clean install, personal mode)."""
    from pa.appserver.discovery import Announcer

    rig = make_phone_rig(tmp_path / "rig")
    try:
        sup = _supervisor(tmp_path, rig)
        settings = sup._settings  # pyright: ignore[reportPrivateUsage]
        sup._settings = settings.model_copy(update={"mode": RuntimeMode.PERSONAL})  # pyright: ignore[reportPrivateUsage]
        sup._build_app()  # pyright: ignore[reportPrivateUsage]
        lan, _devices = sup._lan  # pyright: ignore[reportPrivateUsage]
        assert lan is not None
        assert isinstance(lan._announcer, Announcer)  # pyright: ignore[reportPrivateUsage]
    finally:
        rig.arig.store.close()


@pytest.mark.anyio
async def test_remote_access_left_on_listens_on_loopback_at_start_and_off_listens_nowhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pa.ops.runtime as runtime_module

    served: list[tuple[str, int]] = []

    async def fake_serve(
        app: Any, *, stop: anyio.Event, report: Any, port: int, host: str = "127.0.0.1", **_: Any
    ) -> None:
        served.append((host, port))
        report(None)
        await stop.wait()

    monkeypatch.setattr(server_module, "serve_app", fake_serve)
    monkeypatch.setattr(runtime_module, "system_runner", FakeTailscale())
    rig = make_phone_rig(tmp_path / "rig")
    try:
        sup = _supervisor(tmp_path, rig)
        app_port = sup._settings.app_port  # pyright: ignore[reportPrivateUsage]

        async def run_until(expected: int) -> list[tuple[str, int]]:
            served.clear()
            found: list[tuple[str, int]] = []
            sup._stop = anyio.Event()  # pyright: ignore[reportPrivateUsage]
            async with anyio.create_task_group() as tg:
                tg.start_soon(sup._app_server)  # pyright: ignore[reportPrivateUsage]
                for _ in range(50):
                    if len(served) >= expected:
                        break
                    await anyio.sleep(0.02)
                await anyio.sleep(0.1)
                found = list(served)
                sup._stop.set()  # pyright: ignore[reportPrivateUsage]
            return found

        assert await run_until(1) == [("127.0.0.1", app_port)]  # off: only the desktop's socket
        state = sup._settings.data_dir / "app" / "remote.json"  # pyright: ignore[reportPrivateUsage]
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text('{"on": true}', encoding="utf-8")
        found = await run_until(2)
        assert ("127.0.0.1", app_port + 1) in found
        assert all(host == "127.0.0.1" for host, _ in found)  # never a network address
    finally:
        rig.arig.store.close()
