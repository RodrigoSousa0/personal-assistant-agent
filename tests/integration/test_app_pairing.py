"""The paired phone over HTTP (APP-4a, AD-39): pairing routes, the network listener's guard, signed
writes on the app's real routes, revoke and the listener's lifecycle.

The network listener is the same Starlette app reached on another socket: a `TestClient` whose
base URL is the listener's address puts that address in `scope["server"]`, as uvicorn does for a
request accepted on that socket. Synthetic values only; the keyring is in memory.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx2 as httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

import pa.appserver.server as server_module
from pa.appserver.api import utc_text
from pa.appserver.auth import LoginCodes, SessionOrigin
from pa.appserver.devices import (
    Devices,
    b64url,
    b64url_bytes,
    device_key,
    devices_file,
    pair_proof,
    signature,
)
from pa.appserver.server import LanListener, create_app
from pa.core.clock import VirtualClock
from pa.ops.logging import ACTIVITY_LOGGER
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.ops.secrets import SecretStore
from pa.ops.sources import SourceRegistry
from tests.integration.d6_support import OWNER
from tests.integration.telegram_support import MemoryBackend
from tests.integration.test_approval_routes import ARig, exact, state, wire
from tests.integration.test_appserver_api import settings_for
from tests.integration.test_confirmation_routes import BASE, CODE, PORT, make

LAN = "192.168.1.20"
LAN_BASE = f"http://{LAN}:{PORT}"
CHAT = "/api/v1/chat/messages"


@dataclass
class Phone:
    client: TestClient
    device_id: str
    token: str
    key: bytes


class SignReads(httpx.Auth):
    """Signs a phone's GET and HEAD as the app does (AD-39: reads are signed too); writes are left
    to `signed`, so the tests that send an unsigned write still can."""

    def __init__(self, device_id: str, key: bytes, clock: VirtualClock) -> None:
        self.device_id, self.key, self.clock = device_id, key, clock

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if request.method in {"GET", "HEAD"} and "X-John-Signature" not in request.headers:
            moment = utc_text(self.clock.now())
            once = b64url(secrets.token_bytes(16))
            path = request.url.raw_path.decode("latin-1")
            sig = signature(self.key, request.method, path, moment, once, request.content)
            request.headers.update(
                {
                    "X-John-Device": self.device_id,
                    "X-John-Time": moment,
                    "X-John-Nonce": once,
                    "X-John-Signature": b64url(sig),
                }
            )
        yield request


def sign_reads(client: TestClient, device_id: str, key: bytes, clock: VirtualClock) -> TestClient:
    client.auth = SignReads(device_id, key, clock)
    return client


@dataclass
class PRig:
    arig: ARig
    devices: Devices
    lan: LanListener
    backend: MemoryBackend
    app: Starlette

    @property
    def clock(self) -> VirtualClock:
        return self.arig.clock

    def desk(self) -> TestClient:
        client = TestClient(self.app, base_url=BASE, raise_server_exceptions=False)
        client.headers["Authorization"] = f"Bearer {self.arig.sessions.open()}"
        return client

    def lan_client(self, token: str | None = None) -> TestClient:
        client = TestClient(self.app, base_url=LAN_BASE, raise_server_exceptions=False)
        if token is not None:
            client.headers["Authorization"] = f"Bearer {token}"
        return client

    def start(self) -> tuple[str, str]:
        response = self.desk().post("/api/v1/devices/pairing")
        assert response.status_code == 200, response.text
        fragment = parse_qs(urlsplit(response.json()["url"]).fragment)
        return fragment["c"][0], fragment["s"][0]

    def pair(self, label: str = "Test phone") -> Phone:
        code, secret = self.start()
        raw = b64url_bytes(secret, 32)
        assert raw is not None
        key = device_key(raw)
        proof = b64url(pair_proof(key, code, label))
        response = self.lan_client().post(
            "/api/v1/pair", json={"code": code, "label": label, "proof": proof}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        client = sign_reads(self.lan_client(body["token"]), body["device_id"], key, self.clock)
        return Phone(client, body["device_id"], body["token"], key)


def make_phone_rig(tmp_path: Path) -> PRig:
    base = make(tmp_path)
    approve = wire(base)
    backend = MemoryBackend()
    devices = Devices(tmp_path / "app" / "devices.json", SecretStore(backend), base.clock)
    lan = LanListener(port=PORT, clock=base.clock, shutdown_grace_s=1.0, pick=lambda: LAN)
    lan.started_at = base.clock.now() - timedelta(minutes=1)  # as if its socket were bound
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
    )
    return PRig(ARig(base, approve), devices, lan, backend, app)


@pytest.fixture
def prig(tmp_path: Path) -> Iterator[PRig]:
    rig = make_phone_rig(tmp_path)
    yield rig
    rig.arig.store.close()


def signed(
    rig: PRig,
    phone: Phone,
    path: str,
    document: dict[str, Any],
    *,
    key: bytes | None = None,
    device_id: str | None = None,
    time: str | None = None,
    nonce: str | None = None,
    sign_path: str | None = None,
) -> Any:
    body = json.dumps(document).encode("utf-8")
    moment = time or utc_text(rig.clock.now())
    once = nonce or b64url(secrets.token_bytes(16))
    sig = signature(key or phone.key, "POST", sign_path or path, moment, once, body)
    return phone.client.post(
        path,
        content=body,
        headers={
            "content-type": "application/json",
            "X-John-Device": device_id or phone.device_id,
            "X-John-Time": moment,
            "X-John-Nonce": once,
            "X-John-Signature": b64url(sig),
        },
    )


def chat_line(text: str) -> dict[str, Any]:
    return {"client_id": "0d9c7e4a-1b2c-4d3e-8f90-123456789abc", "text": text, "language": None}


def error_reason(response: Any) -> tuple[int, str | None]:
    error = response.json()["error"]
    return response.status_code, error.get("reason") or error["category"]


@pytest.fixture
def activity(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    caplog.set_level(logging.DEBUG)
    return lambda: [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]


# --- pairing -----------------------------------------------------------------------------------


def test_pairing_over_http_shows_the_token_once_and_never_the_key(prig: PRig) -> None:
    desk = prig.desk()
    started = desk.post("/api/v1/devices/pairing")
    assert started.status_code == 200
    body = started.json()
    assert set(body) == {"schema", "url", "expires_at"}
    url = urlsplit(body["url"])
    assert (url.scheme, url.netloc, url.path) == ("http", f"{LAN}:{PORT}", "/pair")
    assert body["expires_at"] == utc_text(prig.clock.now() + timedelta(minutes=5))

    fragment = parse_qs(url.fragment)
    code, secret = fragment["c"][0], fragment["s"][0]
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    key = device_key(raw)
    paired = prig.lan_client().post(
        "/api/v1/pair",
        json={
            "code": code,
            "label": "Test phone",
            "proof": b64url(pair_proof(key, code, "Test phone")),
        },
    )
    assert paired.status_code == 200, paired.text
    assert set(paired.json()) == {"schema", "device_id", "token"}
    token, device_id = paired.json()["token"], paired.json()["device_id"]

    phone = sign_reads(prig.lan_client(token), device_id, key, prig.clock)
    me = phone.get("/api/v1/me")
    assert me.status_code == 200 and me.json()["origin"] == "lan"
    later = [
        me,
        phone.get("/api/v1/today"),
        desk.get("/api/v1/devices"),
        signed(prig, Phone(phone, device_id, token, key), CHAT, chat_line("/pause conn_x")),
    ]
    listed = later[2].json()
    assert listed["listening"] is True
    assert [set(d) for d in listed["devices"]] == [{"id", "label", "paired_at", "last_seen_at"}]
    for response in later:
        text = response.text
        assert token not in text and b64url(key) not in text and key.hex() not in text
        assert secret not in text


def test_a_spent_or_expired_code_does_not_pair_over_http(prig: PRig) -> None:
    code, secret = prig.start()
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    proof = b64url(pair_proof(device_key(raw), code, "A"))
    lan = prig.lan_client()
    assert lan.post("/api/v1/pair", json={"code": code, "label": "A", "proof": proof}).is_success
    again = lan.post("/api/v1/pair", json={"code": code, "label": "B", "proof": proof})
    assert error_reason(again) == (401, "permission_denied")

    code, secret = prig.start()
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    prig.clock.advance(timedelta(minutes=5))
    late = lan.post(
        "/api/v1/pair",
        json={"code": code, "label": "C", "proof": b64url(pair_proof(device_key(raw), code, "C"))},
    )
    assert error_reason(late) == (401, "permission_denied")
    assert len(prig.devices) == 1


def test_five_misses_burn_the_live_code_and_never_lock_the_owner_out(prig: PRig) -> None:
    """Guessing cannot succeed without the QR secret, so misses only burn the live code: someone
    on the Wi-Fi cannot keep the owner from pairing (security review, 5 Dec)."""
    prig.pair()  # a paired phone keeps the network listener open
    lan = prig.lan_client()
    miss = {"code": "ZZZ999", "label": "X", "proof": "A" * 43}
    for _ in range(7):  # misses with no live code count for nothing
        assert lan.post("/api/v1/pair", json=miss).status_code == 401
    code, _ = prig.start()
    miss["code"] = code
    answers = [lan.post("/api/v1/pair", json=miss).status_code for _ in range(5)]
    assert answers == [401] * 5
    assert prig.desk().post("/api/v1/devices/pairing").status_code == 200  # a new code at once
    prig.pair()


def test_pairing_refuses_when_this_pc_has_no_private_address(prig: PRig) -> None:
    prig.lan._pick = lambda: None  # pyright: ignore[reportPrivateUsage]  # the test seam
    prig.lan.address = None
    response = prig.desk().post("/api/v1/devices/pairing")
    assert error_reason(response) == (503, "source_unavailable")
    assert response.json()["error"]["message"] == "This computer has no home-network address."


def test_device_management_and_pairing_stay_on_loopback(prig: PRig) -> None:
    phone = prig.pair()
    for method, path in [
        ("POST", "/api/v1/devices/pairing"),
        ("GET", "/api/v1/devices"),
        ("DELETE", f"/api/v1/devices/{phone.device_id}"),
        ("POST", "/api/v1/session"),
        ("DELETE", "/api/v1/session"),
    ]:
        response = phone.client.request(method, path)
        assert response.status_code == 404, (method, path)
    # On loopback, pairing is not served, and a `lan` session cannot manage devices.
    desk = prig.desk()
    assert desk.post("/api/v1/pair", json={}).status_code == 404
    lan_session = TestClient(prig.app, base_url=BASE, raise_server_exceptions=False)
    lan_session.headers["Authorization"] = (
        f"Bearer {prig.arig.sessions.open(origin=SessionOrigin.LAN)}"
    )
    assert lan_session.post("/api/v1/devices/pairing").status_code == 403
    assert lan_session.get("/api/v1/devices").status_code == 403
    assert lan_session.delete(f"/api/v1/devices/{phone.device_id}").status_code == 403
    assert len(prig.devices) == 1


def test_the_network_listener_takes_device_tokens_only_and_its_own_host_and_origin(
    prig: PRig,
) -> None:
    phone = prig.pair()
    desk_token = prig.arig.sessions.open()
    # A desktop session is never valid on the network, and a device token never on loopback.
    assert prig.lan_client(desk_token).get("/api/v1/me").status_code == 401
    loop = TestClient(prig.app, base_url=BASE, raise_server_exceptions=False)
    loop.headers["Authorization"] = f"Bearer {phone.token}"
    assert loop.get("/api/v1/me").status_code == 401
    # The Host must name the listener's own address; loopback names do not pass on its socket.
    for host in [f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"{LAN}:1", "evil.example"]:
        assert phone.client.get("/api/v1/me", headers={"Host": host}).status_code == 421, host
    assert phone.client.get("/api/v1/me", headers={"Origin": BASE}).status_code == 403
    assert phone.client.get("/api/v1/me", headers={"Origin": LAN_BASE}).status_code == 200
    # A socket the server does not know is refused, whatever the Host says.
    stranger = TestClient(prig.app, base_url=f"http://192.168.1.99:{PORT}")
    assert stranger.get("/", headers={"Host": f"{LAN}:{PORT}"}).status_code == 421
    # With the listener closed, its address is no longer one of this server's.
    prig.lan.address = None
    assert phone.client.get("/api/v1/me").status_code == 421


def test_the_pairing_page_and_the_app_are_served_on_the_network_listener(prig: PRig) -> None:
    assert prig.lan_client().get("/pair").status_code == 421  # not listening yet
    prig.lan.open()
    page = prig.lan_client().get("/pair")
    assert page.status_code in {200, 404}  # the built page, or none in a checkout without it
    assert page.headers["content-security-policy"].startswith("default-src 'self'")
    assert "access-control-allow-origin" not in page.headers


# --- signed writes -----------------------------------------------------------------------------


def turn_count(rig: PRig) -> int:
    with rig.arig.store.db.reader() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM conversation_turns").fetchone()[0])


def test_an_unsigned_lan_post_gets_the_fixed_401_and_stores_nothing(prig: PRig) -> None:
    phone = prig.pair()
    prop = exact(prig.arig)
    turns = turn_count(prig)
    posts = [
        (CHAT, chat_line("When is my dentist appointment?")),  # a chat turn (a question)
        (CHAT, chat_line("/tasks")),  # a read-only command
        (CHAT, chat_line("/pause conn_x")),  # a write command
        ("/api/v1/confirmations/cnf_x/code", {"digest": "0" * 64}),
        ("/api/v1/confirmations/cnf_x", {"digest": "0" * 64, "answer": "yes"}),
        (f"/api/v1/approvals/{prop.id}/code", {"payload_hash": prop.digest}),
        (f"/api/v1/approvals/{prop.id}", {"payload_hash": prop.digest, "code": CODE}),
        (f"/api/v1/approvals/{prop.id}/deny", {"payload_hash": prop.digest}),
    ]
    for path, document in posts:
        response = phone.client.post(path, json=document)
        assert response.status_code == 401, path
        assert response.json()["error"] == {
            "category": "permission_denied",
            "message": "This phone is not paired. Pair it again.",
            "reason": "device_signature",
        }, path
    assert phone.client.delete(f"/api/v1/devices/{phone.device_id}").status_code == 404
    assert turn_count(prig) == turns
    assert state(prig.arig, prop) == "awaiting_approval"
    # Reads still need only the token.
    assert phone.client.get("/api/v1/today").status_code == 200


def test_a_signed_write_acts_as_a_loopback_write_and_records_the_device(
    prig: PRig, activity: Callable[[], list[str]]
) -> None:
    phone = prig.pair()
    response = signed(prig, phone, CHAT, chat_line("/pause conn_x"))
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "command"  # past the N1 refusal, to the command path
    assert f"area=app code=device_write ref={phone.device_id}" in activity()
    # The standing lasts for that request only: the next unsigned write is refused again.
    other_id = "1d9c7e4a-1b2c-4d3e-8f90-123456789abc"
    after = phone.client.post(CHAT, json=chat_line("/pause conn_y") | {"client_id": other_id})
    assert after.status_code == 401
    assert phone.client.get("/api/v1/me").json()["origin"] == "lan"


def test_bad_signatures_get_the_fixed_401(prig: PRig) -> None:
    phone = prig.pair()
    other = prig.pair("Other phone")
    line = chat_line("/pause conn_x")
    stale = utc_text(prig.clock.now() - timedelta(seconds=121))
    before_start = utc_text(prig.lan.started_at - timedelta(seconds=1))  # type: ignore[operator]
    cases = {
        "bad signature": signed(prig, phone, CHAT, line, key=bytes(32)),
        "stale time": signed(prig, phone, CHAT, line, time=stale),
        "before the listener started": signed(prig, phone, CHAT, line, time=before_start),
        "other device's signature": signed(
            prig, phone, CHAT, line, key=other.key, device_id=other.device_id
        ),
        "signed for another path": signed(prig, phone, CHAT, line, sign_path="/api/v1/x"),
    }
    for name, response in cases.items():
        assert response.status_code == 401, name
        assert response.json() == {
            "schema": 1,
            "error": {
                "category": "permission_denied",
                "message": "This phone is not paired. Pair it again.",
                "reason": "device_signature",
            },
        }, name


def test_a_replayed_nonce_is_refused(prig: PRig) -> None:
    phone = prig.pair()
    once = b64url(secrets.token_bytes(16))
    first = signed(prig, phone, CHAT, chat_line("/pause conn_x"), nonce=once)
    assert first.status_code == 200
    again = signed(prig, phone, CHAT, chat_line("/pause conn_x"), nonce=once)
    assert again.status_code == 401


def test_a_revoked_device_is_refused_and_the_last_revoke_closes_the_listener(prig: PRig) -> None:
    phone = prig.pair()
    second = prig.pair("Second phone")
    desk = prig.desk()
    prig.lan.open()

    assert desk.delete(f"/api/v1/devices/{phone.device_id}").status_code == 204
    assert phone.client.get("/api/v1/me").status_code == 401
    assert signed(prig, phone, CHAT, chat_line("/pause conn_x")).status_code == 401
    assert prig.lan._wanted  # pyright: ignore[reportPrivateUsage]  # one device is left

    assert desk.delete(f"/api/v1/devices/{second.device_id}").status_code == 204
    assert not prig.lan._wanted  # pyright: ignore[reportPrivateUsage]
    assert desk.delete(f"/api/v1/devices/{second.device_id}").status_code == 404
    assert prig.backend.values == {}


def test_an_approval_from_the_phone_still_needs_its_one_use_code(prig: PRig) -> None:
    phone = prig.pair()
    prop = exact(prig.arig)
    path = f"/api/v1/approvals/{prop.id}"

    no_code = signed(prig, phone, path, {"payload_hash": prop.digest, "code": "AAAAAA"})
    assert no_code.status_code == 400 and state(prig.arig, prop) == "awaiting_approval"
    asked = signed(prig, phone, f"{path}/code", {"payload_hash": prop.digest})
    assert asked.status_code == 200, asked.text
    assert asked.json()["code"].replace("-", "") == CODE
    approved = signed(prig, phone, path, {"payload_hash": prop.digest, "code": CODE})
    assert approved.status_code == 200, approved.text
    assert state(prig.arig, prop) == "ready"
    spent = signed(prig, phone, path, {"payload_hash": prop.digest, "code": CODE})
    assert spent.status_code != 200 or spent.json().get("repeated") is True


# --- the listener's lifecycle ------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_listener_serves_its_private_address_while_wanted_and_stops_on_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: list[str] = []
    stopped: list[str] = []

    async def fake_serve(app: Any, *, host: str, stop: anyio.Event, report: Any, **_: Any) -> None:
        served.append(host)
        report(None)
        await stop.wait()
        stopped.append(host)

    monkeypatch.setattr(server_module, "serve_app", fake_serve)
    clock = VirtualClock(utc_now())
    devices = Devices(tmp_path / "devices.json", SecretStore(MemoryBackend()), clock)
    lan = LanListener(port=PORT, clock=clock, shutdown_grace_s=1.0, pick=lambda: LAN)
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(lan.run, prig_app_stub, stop)
        assert lan.open() == LAN
        assert await lan.wait_listening(2.0)
        assert served == [LAN] and lan.started_at == clock.now()
        lan.close()
        for _ in range(50):
            if stopped:
                break
            await anyio.sleep(0.02)
        assert stopped == [LAN] and lan.address is None and lan.started_at is None
        # An unused pairing code closes it at its expiry when no device was paired.
        lan.open()
        assert await lan.wait_listening(2.0)
        lan.close_after(clock.now() + timedelta(seconds=30), devices)
        clock.advance(timedelta(seconds=31))  # the watcher wakes at the code's expiry
        for _ in range(100):
            if len(stopped) == 2:
                break
            await anyio.sleep(0.02)
        assert stopped == [LAN, LAN]
        stop.set()


@pytest.mark.anyio
async def test_john_run_opens_the_listener_at_start_when_a_phone_is_paired(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: list[str] = []

    async def fake_serve(app: Any, *, stop: anyio.Event, report: Any, host: str = "127.0.0.1",
                         **_: Any) -> None:  # fmt: skip
        served.append(host)
        report(None)
        await stop.wait()

    monkeypatch.setattr(server_module, "serve_app", fake_serve)
    monkeypatch.setattr(server_module, "private_address", lambda: LAN)
    rig = make_phone_rig(tmp_path / "rig")
    try:
        settings = settings_for(tmp_path)
        store = SecretStore(MemoryBackend())
        paired = Devices(devices_file(settings.data_dir), store, rig.clock)
        started = paired.start_pairing()
        assert started is not None
        raw = b64url_bytes(started[1], 32)
        assert raw is not None
        assert paired.pair(
            started[0], "Phone", b64url(pair_proof(device_key(raw), started[0], "Phone"))
        )
        parts = RuntimeParts(registry=SourceRegistry(settings), clock=rig.clock, secrets=store)
        sup = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "pa.db")
        sup._store = rig.arig.store  # pyright: ignore[reportPrivateUsage]  # what `_start` does
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup._app_server)  # pyright: ignore[reportPrivateUsage]
            for _ in range(100):
                if len(served) == 2:
                    break
                await anyio.sleep(0.02)
            assert sorted(served) == ["127.0.0.1", LAN]
            sup._stop.set()  # pyright: ignore[reportPrivateUsage]
    finally:
        rig.arig.store.close()


@pytest.mark.anyio
async def test_the_listening_file_names_the_phone_address_only_while_the_listener_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SF-c's "On your phone" link is built from `lan_address` in `listening.json`: present while
    the phone listener serves, gone once it closes, never written after the file was removed."""
    import json

    from pa.appserver.files import listening_file

    async def fake_serve(app: Any, *, stop: anyio.Event, report: Any, host: str = "127.0.0.1",
                         **_: Any) -> None:  # fmt: skip
        report(None)
        await stop.wait()

    monkeypatch.setattr(server_module, "serve_app", fake_serve)
    monkeypatch.setattr(server_module, "private_address", lambda: LAN)
    rig = make_phone_rig(tmp_path / "rig")
    try:
        settings = settings_for(tmp_path)
        store = SecretStore(MemoryBackend())
        paired = Devices(devices_file(settings.data_dir), store, rig.clock)
        started = paired.start_pairing()
        assert started is not None
        raw = b64url_bytes(started[1], 32)
        assert raw is not None
        assert paired.pair(
            started[0], "Phone", b64url(pair_proof(device_key(raw), started[0], "Phone"))
        )
        parts = RuntimeParts(registry=SourceRegistry(settings), clock=rig.clock, secrets=store)
        sup = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "pa.db")
        sup._store = rig.arig.store  # pyright: ignore[reportPrivateUsage]  # what `_start` does
        marker = listening_file(settings.data_dir)

        def recorded() -> dict[str, Any] | None:
            try:
                return json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None

        async with anyio.create_task_group() as tg:
            tg.start_soon(sup._app_server)  # pyright: ignore[reportPrivateUsage]
            for _ in range(100):
                if (recorded() or {}).get("lan_address") == LAN:
                    break
                await anyio.sleep(0.02)
            assert (recorded() or {}).get("lan_address") == LAN
            lan = sup._lan[0]  # pyright: ignore[reportPrivateUsage]
            assert lan is not None
            lan.close()
            for _ in range(100):
                found = recorded()
                if found is not None and "lan_address" not in found:
                    break
                await anyio.sleep(0.02)
            found = recorded()
            assert found is not None and "lan_address" not in found
            sup._stop.set()  # pyright: ignore[reportPrivateUsage]
        assert not marker.exists()
        sup._lan_address_changed(LAN)  # pyright: ignore[reportPrivateUsage]  # a late report
        assert not marker.exists()
    finally:
        rig.arig.store.close()


def test_fixture_mode_keeps_device_keys_in_memory_not_the_credential_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.ops.runtime as runtime_module

    def no_keyring() -> SecretStore:
        raise AssertionError("fixture mode opened the Credential Manager")

    monkeypatch.setattr(runtime_module, "open_windows_secret_store", no_keyring)
    rig = make_phone_rig(tmp_path / "rig")
    try:
        settings = settings_for(tmp_path)  # fixture mode
        parts = RuntimeParts(registry=SourceRegistry(settings), clock=rig.clock)
        sup = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "pa.db")
        sup._store = rig.arig.store  # pyright: ignore[reportPrivateUsage]  # what `_start` does
        sup._build_app()  # pyright: ignore[reportPrivateUsage]
        lan, devices = sup._lan  # pyright: ignore[reportPrivateUsage]
        assert lan is not None and devices is not None
        assert devices.path == devices_file(settings.data_dir)
        assert repr(devices.secrets).endswith("backend=MemorySecrets)")
    finally:
        rig.arig.store.close()


@pytest.mark.anyio
async def test_john_run_without_a_paired_phone_does_not_listen_on_the_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: list[str] = []

    async def fake_serve(app: Any, *, stop: anyio.Event, report: Any, host: str = "127.0.0.1",
                         **_: Any) -> None:  # fmt: skip
        served.append(host)
        report(None)
        await stop.wait()

    monkeypatch.setattr(server_module, "serve_app", fake_serve)
    monkeypatch.setattr(server_module, "private_address", lambda: LAN)
    rig = make_phone_rig(tmp_path / "rig")
    try:
        settings = settings_for(tmp_path)
        parts = RuntimeParts(
            registry=SourceRegistry(settings), clock=rig.clock, secrets=SecretStore(MemoryBackend())
        )
        sup = Supervisor(settings, parts, owner=OWNER, db_path=tmp_path / "pa.db")
        sup._store = rig.arig.store  # pyright: ignore[reportPrivateUsage]  # what `_start` does
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup._app_server)  # pyright: ignore[reportPrivateUsage]
            for _ in range(50):
                if served:
                    break
                await anyio.sleep(0.02)
            await anyio.sleep(0.1)
            assert served == ["127.0.0.1"]
            sup._stop.set()  # pyright: ignore[reportPrivateUsage]
    finally:
        rig.arig.store.close()


async def prig_app_stub(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("the fake server never calls the app")


def utc_now() -> datetime:
    return datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


def test_closing_the_qr_ends_the_code_and_the_listener_when_no_phone_is_paired(
    prig: PRig,
) -> None:
    code, secret = prig.start()
    desk = prig.desk()
    assert desk.get("/api/v1/devices").json()["address"] == LAN
    assert prig.lan_client().delete("/api/v1/devices/pairing").status_code == 404  # hidden
    assert desk.delete("/api/v1/devices/pairing").status_code == 204
    assert not prig.lan._wanted  # pyright: ignore[reportPrivateUsage]
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    proof = b64url(pair_proof(device_key(raw), code, "Late phone"))
    late = {"code": code, "label": "Late phone", "proof": proof}
    assert prig.lan_client().post("/api/v1/pair", json=late).status_code == 401

    prig.pair()  # with a phone paired, closing a new code keeps the listener for it
    prig.start()
    assert desk.delete("/api/v1/devices/pairing").status_code == 204
    assert prig.lan._wanted  # pyright: ignore[reportPrivateUsage]
