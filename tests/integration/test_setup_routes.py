"""The desktop-only setup routes (APP-7b, AD-40, `docs/slices/APP-7-setup-contract.md`) over HTTP,
with fake ports.

The ports stand for the CLI's service functions (`pa.ops.app_setup`); here they only record what
they were asked, so no route runs a program, opens the keyring or touches the network. The network
listener is the same app reached on the listener's address (`scope["server"]`), as in
`test_app_pairing.py`. Synthetic values only.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, SessionOrigin
from pa.appserver.devices import Devices, b64url, b64url_bytes, device_key, pair_proof
from pa.appserver.server import LanListener, create_app
from pa.appserver.setup import SetupDeps, secret_name_ok, setup_deps
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore
from tests.integration.telegram_support import MemoryBackend
from tests.integration.test_app_pairing import LAN, LAN_BASE, Phone, sign_reads, signed
from tests.integration.test_confirmation_routes import (
    BASE,
    OWNER_ID,
    PORT,
    Rig,
    connect_gmail,
    make,
)

SECRET = "sk-test-0123456789abcdefSYNTHETIC"  # pragma: allowlist secret  (a synthetic value)
S = "/api/v1/setup"
CHAT_REF = "chat_" + "ab" * 32


@dataclass
class FakePorts:
    """Every `SetupPorts` method, recording its calls. `gate` holds a job until it is set."""

    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    gate: threading.Event | None = None
    secrets: dict[str, str] = field(default_factory=dict)
    fail: dict[str, PaError] = field(default_factory=dict)
    bound_other: bool = False
    available: str | None = "b2c3d4e"
    desk_item: tuple[str, str] = ("cnf_x", "disconnect:gmail")
    provider: str = "ollama"  # the saved one
    active: str = "ollama"  # the running one
    claude_key: bool = True

    def _note(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if name in self.fail:
            raise self.fail[name]

    def called(self, name: str) -> list[tuple[Any, ...]]:
        return [args for called, args in self.calls if called == name]

    def onboarding(self) -> list[dict[str, object]]:
        self._note("onboarding")
        return [
            {"name": "doctor", "title": "Checks", "done": True, "required": True},
            {"name": "instance", "title": "Your data", "done": False, "required": True,
             "next_action": "john onboard instance"},
            {"name": "telegram", "title": "Telegram", "done": False, "required": True,
             "next_action": "john onboard telegram"},
        ]  # fmt: skip

    def run_section(self, name: str, emit: Callable[[str], None]) -> int:
        self._note("run_section", name)
        emit(f"{name}: done")
        return 0

    def doctor(self, load: bool, emit: Callable[[str], None]) -> dict[str, object]:
        self._note("doctor", load)
        if self.gate is not None:
            self.gate.wait(5)
        return {"ok": True, "checks": [{"name": "python", "ok": True, "detail": "3.12"}]}

    def google_client(self, path: str) -> str:
        self._note("google_client", path)
        return "abc123"

    def google_consent(
        self, replace_account: bool, emit: Callable[[str], None]
    ) -> dict[str, object]:
        self._note("google_consent", replace_account)
        emit("opening your browser")
        return {"ok": True, "account": "o***@e***.org"}

    def whatsapp_pair(self, emit: Callable[[str], None], show_qr: Callable[[str], None]) -> int:
        self._note("whatsapp_pair")
        show_qr("2@SYNTHETIC-QR-PAYLOAD")
        if self.gate is not None:
            self.gate.wait(5)
        emit("paired")
        return 0

    def whatsapp_chats(self) -> list[dict[str, object]]:
        self._note("whatsapp_chats")
        return [{"id": CHAT_REF, "name": None, "kind": "group", "excluded": False}]

    def whatsapp_chat(self, chat: str) -> dict[str, object]:
        self._note("whatsapp_chat", chat)
        return {"id": chat, "name": "Group A", "kind": "group", "excluded": False}

    def whatsapp_exclude(self, chat: str, excluded: bool) -> dict[str, object]:
        self._note("whatsapp_exclude", chat, excluded)
        return {"id": chat, "name": None, "kind": "group", "excluded": excluded}

    def whatsapp_erase(self, chat: str) -> str:
        self._note("whatsapp_erase", chat)
        return "erased"

    def telegram_pairing(self) -> dict[str, object]:
        self._note("telegram_pairing")
        return {"requests": [], "paired": None}

    def telegram_request(self, code: str) -> dict[str, object]:
        self._note("telegram_request", code)
        return {"name": "*****1234", "bot": "@test_bot", "bound_other": self.bound_other}

    def telegram_approve(self, code: str) -> str:
        self._note("telegram_approve", code)
        return "Paired."

    def store_secret(self, name: str, value: str) -> None:
        self._note("store_secret", name)  # the value is never recorded with the call
        self.secrets[name] = value

    def mcp_plan(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> dict[str, object]:
        self._note("mcp_plan", name, tuple(argv))
        return {"command": " ".join(argv), "folder": "C:/mcp/" + name, "unpinned": False}

    def mcp_add(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> str:
        self._note("mcp_add", name, tuple(argv), tuple(env), tuple(secret_env))
        return f"Added {name}."

    def settings_view(self) -> dict[str, object]:
        self._note("settings_view")
        return {
            "home_airport": "BRU",
            "provider": self.provider,
            "active_provider": self.active,
            "model": "pa-qwen3.5-4b:8k",
            "claude_key_stored": self.claude_key,
        }

    def set_home_airport(self, code: str) -> str:
        self._note("set_home_airport", code)
        return "saved"

    def set_provider(self, provider: str) -> bool:
        self._note("set_provider", provider)
        self.provider = provider
        return provider != self.active

    def restart(self) -> None:
        self._note("restart")

    def hosted_disclosure(self) -> list[str]:
        return ["Every prompt is sent to the hosted model.", "Set a spend limit."]

    def recheck_mail(self, emit: Callable[[str], None]) -> dict[str, object]:
        self._note("recheck_mail")
        return {"ok": True, "removed": 3}

    def disconnect(self, source: str) -> tuple[str, str]:
        self._note("disconnect", source)
        return self.desk_item

    def disconnect_and_sign_out(self, source: str) -> str:
        self._note("disconnect_and_sign_out", source)
        return "disconnected"

    def service_status(self) -> dict[str, object]:
        self._note("service_status")
        return {"installed": False, "state": None}

    def service_plan(self) -> str:
        return "C:/JohnAI/john.exe run"

    def service_install(self) -> str:
        self._note("service_install")
        return "installed"

    def service_uninstall(self) -> str:
        self._note("service_uninstall")
        return "removed"

    def backup_create(self, emit: Callable[[str], None]) -> dict[str, object]:
        self._note("backup_create")
        return {"ok": True, "path": "C:/data/backups/x.db", "verified": True}

    def backup_verify(self, path: str, emit: Callable[[str], None]) -> dict[str, object]:
        self._note("backup_verify", path)
        return {"ok": True, "detail": "verified"}

    def update_check(self) -> dict[str, object]:
        self._note("update_check")
        return {"ok": True, "branch": "main", "current": "a1b2c3d", "available": self.available}

    def update_apply(self, emit: Callable[[str], None]) -> dict[str, object]:
        self._note("update_apply")
        if self.gate is not None:
            self.gate.wait(5)
        return {"ok": True, "updated": True}

    def memory_export(self) -> str:
        self._note("memory_export")
        return "# John AI memory export\n"


@dataclass
class SRig:
    base: Rig
    ports: FakePorts
    setup: SetupDeps
    app: Starlette
    devices: Devices
    lan: LanListener

    @property
    def clock(self) -> Any:
        return self.base.clock

    def client(
        self,
        interface: OwnerInterface = OwnerInterface.APP,
        origin: SessionOrigin = SessionOrigin.LOOPBACK,
    ) -> TestClient:
        client = TestClient(self.app, base_url=BASE, raise_server_exceptions=False)
        token = self.base.sessions.open(interface=interface, origin=origin)
        client.headers["Authorization"] = f"Bearer {token}"
        return client

    def phone(self) -> Phone:
        started = self.client().post("/api/v1/devices/pairing")
        assert started.status_code == 200, started.text
        fragment = dict(p.split("=", 1) for p in started.json()["url"].split("#", 1)[1].split("&"))
        raw = b64url_bytes(fragment["s"], 32)
        assert raw is not None
        key = device_key(raw)
        proof = b64url(pair_proof(key, fragment["c"], "Test phone"))
        lan = TestClient(self.app, base_url=LAN_BASE, raise_server_exceptions=False)
        paired = lan.post(
            "/api/v1/pair", json={"code": fragment["c"], "label": "Test phone", "proof": proof}
        )
        assert paired.status_code == 200, paired.text
        body = paired.json()
        lan.headers["Authorization"] = f"Bearer {body['token']}"
        sign_reads(lan, body["device_id"], key, self.base.clock)
        return Phone(lan, body["device_id"], body["token"], key)


def make_setup_rig(tmp: Path) -> SRig:
    base = make(tmp)
    ports = FakePorts()
    setup = setup_deps(ports, base.clock)
    devices = Devices(tmp / "app" / "devices.json", SecretStore(MemoryBackend()), base.clock)
    lan = LanListener(port=PORT, clock=base.clock, shutdown_grace_s=1.0, pick=lambda: LAN)
    lan.started_at = base.clock.now() - timedelta(minutes=1)  # as if its socket were bound
    app = create_app(
        deps=base.view,
        logins=LoginCodes(tmp / "app" / "login.json", base.clock),
        sessions=base.sessions,
        port=PORT,
        chat=base.cdeps,
        confirm=base.confirm,
        devices=devices,
        lan=lan,
        setup=setup,
    )
    return SRig(base, ports, setup, app, devices, lan)


@pytest.fixture
def srig(tmp_path: Path) -> Iterator[SRig]:
    rig = make_setup_rig(tmp_path)
    yield rig
    rig.base.store.close()


def reason(response: Any) -> tuple[int, str]:
    error = response.json()["error"]
    return response.status_code, error.get("reason") or error["category"]


def wait_job(client: TestClient, job_id: str, *, until: Callable[[dict[str, Any]], bool]) -> Any:
    # A deadline, not a poll count: the Edge-backed site read took longer than 100 x 50 ms on a
    # loaded Windows CI runner (run 48281394409), with nothing wrong in the job.
    view: Any = None
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        view = client.get(f"{S}/jobs/{job_id}")
        assert view.status_code == 200, view.text
        if until(view.json()):
            return view.json()
        time.sleep(0.05)
    pytest.fail(f"job {job_id} never got there: {view.json() if view else None}")


def final(client: TestClient, job_id: str) -> Any:
    return wait_job(client, job_id, until=lambda v: v["state"] not in {"running", "held"})


def card(client: TestClient, item_id: str) -> dict[str, Any]:
    (found,) = [
        i for i in client.get("/api/v1/confirmations").json()["items"] if i["id"] == item_id
    ]
    return found


def decide(client: TestClient, item_id: str, verdict: str = "yes", *, code: bool = True) -> Any:
    digest = card(client, item_id)["digest"]
    body: dict[str, Any] = {"answer": verdict, "digest": digest}
    if code:
        asked = client.post(f"/api/v1/confirmations/{item_id}/code", json={"digest": digest})
        assert asked.status_code == 200, asked.text
        body["code"] = asked.json()["code"]
    return client.post(f"/api/v1/confirmations/{item_id}", json=body)


# --- the gate -------------------------------------------------------------------------------------


GET_ROUTES = [
    "onboarding",
    "jobs/job_x",
    "whatsapp/chats",
    "telegram/pairing",
    "settings",
    "service",
    "update",
    "memory/export",
]
POST_ROUTES = [
    "onboarding/doctor",
    "doctor",
    "google/client",
    "google/consent",
    "whatsapp/pair",
    f"whatsapp/chats/{CHAT_REF}",
    "telegram/pairing/ABC234",
    "secrets/claude_key",
    "mcp",
    "settings",
    "sources/recheck-mail",
    "sources/gmail/disconnect",
    "service/install",
    "service/uninstall",
    "backup",
    "backup/verify",
    "update",
    "restart",
]


def test_the_route_table_is_the_contract_plus_the_onboarding_run(srig: SRig) -> None:
    table = {
        (route.path.removeprefix(S + "/"), method)  # type: ignore[attr-defined]  # a Route
        for route in srig.app.routes
        if getattr(route, "path", "").startswith(S)
        for method in (route.methods or set()) - {"HEAD"}  # type: ignore[attr-defined]  # a Route
    }
    assert table == {
        ("onboarding", "GET"),
        ("onboarding/{section}", "POST"),  # APP-7 brief; not in the pinned contract
        ("doctor", "POST"),
        ("jobs/{job_id}", "GET"),
        ("google/client", "POST"),
        ("google/consent", "POST"),
        ("whatsapp/pair", "POST"),
        ("whatsapp/chats", "GET"),
        ("whatsapp/chats/{chat}", "POST"),
        ("telegram/pairing", "GET"),
        ("telegram/pairing/{code}", "POST"),
        ("secrets/{name}", "POST"),
        ("mcp", "POST"),
        ("settings", "GET"),
        ("settings", "POST"),
        ("sources/recheck-mail", "POST"),
        ("sources/{source}/disconnect", "POST"),
        ("service", "GET"),
        ("service/{action}", "POST"),
        ("backup", "POST"),
        ("backup/verify", "POST"),
        ("update", "GET"),
        ("update", "POST"),
        ("memory/export", "GET"),
        ("restart", "POST"),  # the provider switch's restart (AD-34: no live swap)
    }


@pytest.mark.parametrize("path", GET_ROUTES)
def test_a_lan_read_is_refused_desktop_only_before_any_port_call(srig: SRig, path: str) -> None:
    phone = srig.phone()
    response = phone.client.get(f"{S}/{path}")
    assert reason(response) == (403, "desktop_only")
    assert srig.ports.calls == []


@pytest.mark.parametrize("path", POST_ROUTES)
def test_a_signed_phone_write_is_refused_desktop_only(srig: SRig, path: str) -> None:
    phone = srig.phone()
    # `signed` reads only the rig's clock; the signature is good, so AD-39 would let it stand.
    response = signed(srig, phone, f"{S}/{path}", {"value": SECRET})  # type: ignore[arg-type]  # duck-typed rig
    assert reason(response) == (403, "desktop_only")
    assert srig.ports.calls == [] and srig.ports.secrets == {}


def test_a_lan_request_without_any_token_is_refused_desktop_only_too(srig: SRig) -> None:
    srig.phone()  # the network listener is open
    anonymous = TestClient(srig.app, base_url=LAN_BASE, raise_server_exceptions=False)
    assert reason(anonymous.get(f"{S}/onboarding")) == (403, "desktop_only")
    posted = anonymous.post(f"{S}/secrets/claude_key", json={"value": SECRET})
    assert reason(posted) == (403, "desktop_only")


@pytest.mark.parametrize("path", GET_ROUTES)
def test_a_missing_session_is_refused_on_loopback(srig: SRig, path: str) -> None:
    client = TestClient(srig.app, base_url=BASE, raise_server_exceptions=False)
    assert client.get(f"{S}/{path}").status_code == 401
    assert srig.ports.calls == []


def test_a_terminal_session_and_a_lan_session_on_loopback_are_desktop_only(srig: SRig) -> None:
    for client in (srig.client(OwnerInterface.TERMINAL), srig.client(origin=SessionOrigin.LAN)):
        assert reason(client.get(f"{S}/onboarding")) == (403, "desktop_only")
        posted = client.post(f"{S}/secrets/claude_key", json={"value": SECRET})
        assert reason(posted) == (403, "desktop_only")
    assert srig.ports.calls == []


def test_the_same_signed_phone_write_passes_on_its_own_routes(srig: SRig) -> None:
    """The refusal is the setup family's alone: the phone's signed chat write is not refused."""
    phone = srig.phone()
    line = {
        "client_id": "0d9c7e4a-1b2c-4d3e-8f90-123456789abc",
        "text": "/status",
        "language": None,
    }
    response = signed(srig, phone, "/api/v1/chat/messages", line)  # type: ignore[arg-type]  # duck-typed rig
    assert response.status_code not in {401, 403}, response.text


# --- secrets ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["telegram_token", "claude_key", "tavily_key", "mcp:files:API_KEY"]
)
def test_a_secret_is_stored_and_never_appears_in_a_response_a_log_or_an_activity_line(
    srig: SRig, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    caplog.set_level(logging.DEBUG)
    srig.ports.claude_key = False  # a first key is stored at once; replacing one is held
    client = srig.client()
    response = client.post(f"{S}/secrets/{name}", json={"value": f"  {SECRET}  "})
    assert response.status_code == 200
    assert response.json() == {"schema": 1, "stored": True}
    assert srig.ports.secrets == {name: SECRET}  # trimmed, stored once

    seen = [response.text]
    seen += [client.get(f"{S}/{path}").text for path in GET_ROUTES]
    seen += [client.get("/api/v1/confirmations").text]
    logged = [r.getMessage() for r in caplog.records] + [str(r.args) for r in caplog.records]
    assert not any(SECRET in text for text in seen + logged)
    assert any("code=secret_stored" in line for line in logged)


def test_replacing_a_stored_claude_key_is_held_and_the_value_stays_out_of_the_card(
    srig: SRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = srig.client()
    held = client.post(f"{S}/secrets/claude_key", json={"value": SECRET})
    assert held.status_code == 202 and SECRET not in held.text
    item_id = held.json()["confirmation_id"]
    assert srig.ports.called("store_secret") == [] and srig.ports.secrets == {}
    shown = client.get("/api/v1/confirmations")
    assert SECRET not in shown.text and item_id in shown.text
    assert decide(client, item_id, "no", code=False).json()["outcome"] == "declined"
    assert srig.ports.secrets == {}  # a No stores nothing
    again = client.post(f"{S}/secrets/claude_key", json={"value": SECRET}).json()
    assert decide(client, again["confirmation_id"]).json()["outcome"] == "done"
    assert srig.ports.secrets == {"claude_key": SECRET}
    assert not any(SECRET in r.getMessage() for r in caplog.records)


def test_a_refused_secret_echoes_nothing(srig: SRig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    srig.ports.claude_key = False
    srig.ports.fail["store_secret"] = PaError(ErrorCategory.INVALID_INPUT, "that is not a key")
    response = srig.client().post(f"{S}/secrets/claude_key", json={"value": SECRET})
    assert reason(response) == (409, "setup_failed")
    assert SECRET not in response.text
    assert not any(SECRET in r.getMessage() for r in caplog.records)


def test_secret_names_and_bodies_are_checked_before_the_store(srig: SRig) -> None:
    client = srig.client()
    for name in ("password", "mcp:Files:KEY", "mcp:files:lower", "mcp:files:1KEY", "mcp::KEY"):
        assert not secret_name_ok(name)
        assert client.post(f"{S}/secrets/{name}", json={"value": SECRET}).status_code == 404
    assert client.post(f"{S}/secrets/claude_key", json={"value": ""}).status_code == 400
    assert client.post(f"{S}/secrets/claude_key", json={"value": 7}).status_code == 400
    extra = {"value": SECRET, "echo": True}
    assert client.post(f"{S}/secrets/claude_key", json=extra).status_code == 400
    assert client.post(f"{S}/secrets/claude_key").status_code == 415
    assert srig.ports.secrets == {}


# --- confirmed routes ----------------------------------------------------------------------------


def _confirmed_cases() -> list[tuple[str, dict[str, Any], str]]:
    return [
        ("mcp", {"name": "files", "command": ["C:/tools/files.exe", "--root", "C:/x"]}, "mcp_add"),
        ("service/install", {}, "service_install"),
        ("service/uninstall", {}, "service_uninstall"),
        ("settings", {"provider": "anthropic"}, "set_provider"),
        ("telegram/pairing/ABC234", {"replace": False}, "telegram_approve"),
        (f"whatsapp/chats/{CHAT_REF}", {"excluded": True, "forget": True}, "whatsapp_erase"),
        ("sources/gmail/disconnect", {"remove_google_signin": True}, "disconnect_and_sign_out"),
        ("restart", {}, "restart"),
    ]


@pytest.mark.parametrize(("path", "body", "port"), _confirmed_cases())
def test_each_confirmed_route_holds_the_change_and_runs_it_only_with_the_code(
    srig: SRig, path: str, body: dict[str, Any], port: str
) -> None:
    client = srig.client()
    response = client.post(f"{S}/{path}", json=body)
    assert response.status_code == 202, response.text
    assert set(response.json()) == {"schema", "confirmation_id"}
    item_id = response.json()["confirmation_id"]
    assert srig.ports.called(port) == []

    shown = card(client, item_id)
    assert (shown["kind"], shown["confirm_with"]) == ("command", "code")
    assert shown["preview"]  # the exact change, in code-written parts

    assert reason(decide(client, item_id, code=False)) == (400, "invalid_input")
    assert srig.ports.called(port) == []
    stale = client.post(
        f"/api/v1/confirmations/{item_id}/code", json={"digest": "sha256:" + "0" * 64}
    )
    assert stale.status_code == 409

    done = decide(client, item_id)
    assert done.status_code == 200, done.text
    assert done.json()["outcome"] == "done"
    assert len(srig.ports.called(port)) == 1
    again = client.post(
        f"/api/v1/confirmations/{item_id}", json={"answer": "yes", "digest": shown["digest"]}
    )
    assert again.json()["repeated"] is True  # the same session repeating: the first outcome
    assert len(srig.ports.called(port)) == 1


def test_a_no_runs_nothing(srig: SRig) -> None:
    client = srig.client()
    item_id = client.post(f"{S}/service/install").json()["confirmation_id"]
    assert decide(client, item_id, "no", code=False).json()["outcome"] == "declined"
    assert srig.ports.called("service_install") == []


def test_the_mcp_card_shows_the_exact_command_and_the_secret_names(srig: SRig) -> None:
    client = srig.client()
    body = {
        "name": "files",
        "command": ["C:/tools/files.exe", "--root", "C:/x"],
        "env": {"ROOT": "C:/x"},
        "secret_env": ["API_KEY"],
    }
    item_id = client.post(f"{S}/mcp", json=body).json()["confirmation_id"]
    text = "".join(part["text"] for part in card(client, item_id)["preview"])
    assert "C:/tools/files.exe --root C:/x" in text and "API_KEY" in text and "ROOT=C:/x" in text
    assert "--yes" not in text
    assert decide(client, item_id).status_code == 200
    assert srig.ports.called("mcp_add") == [
        ("files", ("C:/tools/files.exe", "--root", "C:/x"), ("ROOT=C:/x",), ("API_KEY",))
    ]
    bad_env = {"name": "files", "command": ["x.exe"], "env": {"ROOT": 3}}
    assert client.post(f"{S}/mcp", json=bad_env).status_code == 400


def test_settings_read_save_and_the_hosted_switch_with_its_disclosure(srig: SRig) -> None:
    client = srig.client()
    current = client.get(f"{S}/settings").json()
    assert current == {
        "schema": 1,
        "home_airport": "BRU",
        "provider": "local",
        "active_provider": "local",
        "restart_needed": False,
        "model": "pa-qwen3.5-4b:8k",
        "claude_key_stored": True,
        "hosted_disclosure": "Every prompt is sent to the hosted model.\n\nSet a spend limit.",
    }
    switched = client.post(f"{S}/settings", json={"provider": "anthropic", "home_airport": "lis"})
    assert switched.status_code == 202
    assert srig.ports.called("set_home_airport") == [("LIS",)]  # saved at once
    assert srig.ports.called("set_provider") == []  # held
    item_id = switched.json()["confirmation_id"]
    text = "".join(p["text"] for p in card(client, item_id)["preview"])
    assert "hosted model" in text
    done = decide(client, item_id)
    assert done.json()["outcome"] == "done", done.text
    after = client.get(f"{S}/settings").json()
    assert (after["provider"], after["active_provider"], after["restart_needed"]) == (
        "anthropic",
        "local",
        True,
    )
    back = client.post(f"{S}/settings", json={"provider": "local"})
    assert back.json() == {"schema": 1, "saved": True}  # back to what runs: no restart
    assert srig.ports.called("set_provider") == [("anthropic",), ("ollama",)]
    assert client.post(f"{S}/settings", json={"provider": "ollama"}).status_code == 400
    assert client.post(f"{S}/settings", json={}).status_code == 400


def test_back_to_local_while_the_claude_api_runs_says_a_restart_is_needed(srig: SRig) -> None:
    srig.ports.active = srig.ports.provider = "anthropic"
    client = srig.client()
    back = client.post(f"{S}/settings", json={"provider": "local"})
    assert back.json() == {"schema": 1, "saved": True, "restart_needed": True}
    assert client.get(f"{S}/settings").json()["restart_needed"] is True


def test_the_hosted_switch_without_a_stored_claude_key_is_refused_and_not_held(
    srig: SRig,
) -> None:
    srig.ports.claude_key = False
    client = srig.client()
    assert client.get(f"{S}/settings").json()["claude_key_stored"] is False
    refused = client.post(f"{S}/settings", json={"provider": "anthropic"})
    assert reason(refused) == (409, "setup_failed")
    assert refused.json()["error"]["message"] == "Add your Claude key first."
    assert client.get("/api/v1/confirmations").json()["items"] == []
    assert srig.ports.called("set_provider") == []


def test_the_restart_is_held_and_runs_once_with_the_code(srig: SRig) -> None:
    client = srig.client()
    item_id = client.post(f"{S}/restart").json()["confirmation_id"]
    assert srig.ports.called("restart") == []
    assert decide(client, item_id).json()["outcome"] == "done"
    assert srig.ports.called("restart") == [()]


def test_a_signed_phone_can_neither_see_nor_code_nor_decide_a_setup_hold(srig: SRig) -> None:
    """A signed phone write stands as a loopback app session; only the session that asked for the
    change may see or decide it."""
    desktop = srig.client()
    phone = srig.phone()
    item_id = desktop.post(f"{S}/restart").json()["confirmation_id"]
    digest = card(desktop, item_id)["digest"]
    listed = phone.client.get("/api/v1/confirmations").json()["items"]
    assert item_id not in [i["id"] for i in listed]
    path = f"/api/v1/confirmations/{item_id}"
    asked = signed(srig, phone, f"{path}/code", {"digest": digest})  # type: ignore[arg-type]  # duck-typed rig
    assert asked.status_code == 404
    no = signed(srig, phone, path, {"answer": "no", "digest": digest})  # type: ignore[arg-type]  # duck-typed rig
    assert no.status_code == 404
    yes = signed(srig, phone, path, {"answer": "yes", "digest": digest, "code": "ABCDEF"})  # type: ignore[arg-type]  # duck-typed rig
    assert yes.status_code != 200
    assert srig.ports.called("restart") == []
    assert decide(desktop, item_id).json()["outcome"] == "done"  # the desktop still can
    assert srig.ports.called("restart") == [()]


def test_a_telegram_replacement_is_refused_and_not_held(srig: SRig) -> None:
    client = srig.client()
    refused = client.post(f"{S}/telegram/pairing/ABC234", json={"replace": True})
    assert reason(refused) == (409, "pairing_replace")
    srig.ports.bound_other = True
    refused = client.post(f"{S}/telegram/pairing/ABC234", json={"replace": False})
    assert reason(refused) == (409, "pairing_replace")
    assert client.get("/api/v1/confirmations").json()["items"] == []
    assert srig.ports.called("telegram_approve") == []


def test_a_plain_disconnect_is_the_desks_own_item_decided_with_the_code(srig: SRig) -> None:
    """The real `ToolsService` book: the route answers the desk's `source_disconnect` item."""
    base = srig.base

    def disconnect(source: str) -> tuple[str, str]:
        from pa.memory.conversation import APP_CHAT_ID
        from pa.ops.source_admin import binding_for

        binding = binding_for(OWNER_ID, "cli", APP_CHAT_ID)
        issued, _ = base.tools.actions.request(base.chat.ctx, source, binding)
        return issued.item_id, f"disconnect:{source}"

    connect_gmail(base)
    srig.ports.disconnect = disconnect  # type: ignore[method-assign]  # the real book
    client = srig.client()
    response = client.post(f"{S}/sources/gmail/disconnect", json={"remove_google_signin": False})
    assert response.status_code == 202
    item_id = response.json()["confirmation_id"]
    assert (card(client, item_id)["kind"], card(client, item_id)["confirm_with"]) == (
        "source_disconnect",
        "code",
    )
    assert decide(client, item_id).json()["outcome"] == "done"
    assert base.store.connections.list_connections(base.chat.ctx)[-1].state.value == "revoked"


def test_disconnect_bodies_and_sources_are_checked(srig: SRig) -> None:
    client = srig.client()
    assert client.post(f"{S}/sources/outlook/disconnect").status_code == 404
    signout = {"remove_google_signin": True}
    assert client.post(f"{S}/sources/whatsapp/disconnect", json=signout).status_code == 400
    assert srig.ports.calls == []


def test_without_a_desk_a_confirmed_route_says_so_and_holds_nothing(tmp_path: Path) -> None:
    base = make(tmp_path)
    app = create_app(
        deps=base.view,
        logins=LoginCodes(tmp_path / "app" / "login.json", base.clock),
        sessions=base.sessions,
        port=PORT,
        chat=base.cdeps,
        setup=setup_deps(FakePorts(claude_key=False), base.clock),
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {base.sessions.open()}"
    assert reason(client.post(f"{S}/service/install")) == (503, "source_unavailable")
    assert client.post(f"{S}/secrets/claude_key", json={"value": SECRET}).status_code == 200
    base.store.close()


# --- jobs --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "body", "port", "result"),
    [
        ("doctor", None, "doctor", {"checks"}),
        ("onboarding/doctor", None, "run_section", {"exit"}),
        ("google/consent", {"replace_account": False}, "google_consent", {"account"}),
        ("whatsapp/pair", None, "whatsapp_pair", {"linked"}),
        ("sources/recheck-mail", None, "recheck_mail", {"removed"}),
        ("backup", None, "backup_create", {"path", "verified"}),
        ("backup/verify", {"path": "C:/data/backups/x.db"}, "backup_verify", {"ok", "detail"}),
    ],
)
def test_each_job_route_returns_a_job_that_reaches_a_final_state(
    srig: SRig, path: str, body: dict[str, Any] | None, port: str, result: set[str]
) -> None:
    client = srig.client()
    response = client.post(f"{S}/{path}", json=body) if body else client.post(f"{S}/{path}")
    assert response.status_code == 202, response.text
    assert set(response.json()) == {"schema", "job_id"}
    view = final(client, response.json()["job_id"])
    assert set(view) == {"schema", "job_id", "kind", "state", "detail", "result"}
    assert view["state"] == "done", view
    assert result <= set(view["result"])
    assert len(srig.ports.called(port)) == 1


def test_a_job_is_seen_only_by_the_session_that_started_it(srig: SRig) -> None:
    owner, other = srig.client(), srig.client()
    job_id = owner.post(f"{S}/doctor", json={}).json()["job_id"]
    final(owner, job_id)
    assert reason(other.get(f"{S}/jobs/{job_id}")) == (404, "job_not_found")
    assert reason(owner.get(f"{S}/jobs/job_unknown")) == (404, "job_not_found")


def test_the_whatsapp_qr_is_the_running_result_and_one_pairing_runs_at_a_time(srig: SRig) -> None:
    srig.ports.gate = threading.Event()
    client = srig.client()
    job_id = client.post(f"{S}/whatsapp/pair").json()["job_id"]
    waiting = wait_job(client, job_id, until=lambda v: v["result"] is not None)
    assert waiting["state"] == "running"
    assert waiting["result"] == {"qr": "2@SYNTHETIC-QR-PAYLOAD"}
    assert reason(client.post(f"{S}/whatsapp/pair")) == (409, "job_running")
    srig.ports.gate.set()
    done = final(client, job_id)
    assert done["state"] == "done" and done["detail"] == "paired"
    assert "qr" not in done["result"] and done["result"]["linked"] is True


def test_a_failing_job_ends_failed_and_says_only_its_category(srig: SRig) -> None:
    srig.ports.fail["backup_create"] = PaError(ErrorCategory.INVALID_INPUT, "C:/private/path")
    client = srig.client()
    view = final(client, client.post(f"{S}/backup").json()["job_id"])
    assert (view["state"], view["result"]) == ("failed", None)
    assert view["detail"] == "It did not work (invalid_input)."
    assert "private" not in json.dumps(view)


def test_the_update_is_confirmed_and_then_a_job(srig: SRig) -> None:
    client = srig.client()
    checked = client.get(f"{S}/update").json()
    assert checked == {"schema": 1, "current": "a1b2c3d", "available": "b2c3d4e"}
    response = client.post(f"{S}/update")
    assert response.status_code == 202
    assert set(response.json()) == {"schema", "confirmation_id"}  # the app re-reads the check
    item_id = response.json()["confirmation_id"]
    assert srig.ports.called("update_apply") == []
    assert decide(client, item_id).json()["outcome"] == "done"
    again = None
    for _ in range(100):  # the update runs as a job after the card; once it ends, a new one holds
        again = client.post(f"{S}/update")
        if again.status_code == 202:
            break
        time.sleep(0.05)
    assert again is not None and again.status_code == 202
    assert len(srig.ports.called("update_apply")) == 1


def _run_update(srig: SRig, client: Any) -> None:
    item_id = client.post(f"{S}/update").json()["confirmation_id"]
    assert decide(client, item_id).json()["outcome"] == "done"
    for _ in range(100):  # the job thread has taken the port call
        if srig.ports.called("update_apply"):
            return
        time.sleep(0.05)


def test_a_check_during_a_running_update_does_not_run_git(srig: SRig) -> None:
    client = srig.client()
    client.get(f"{S}/update")  # one check, so there is a last known answer
    srig.ports.gate = threading.Event()
    _run_update(srig, client)
    checks = len(srig.ports.called("update_check"))
    during = client.get(f"{S}/update")
    assert len(srig.ports.called("update_check")) == checks  # git was not asked again
    assert during.json() == {"schema": 1, "current": "a1b2c3d", "available": "b2c3d4e"}
    srig.ports.gate.set()


def test_a_check_during_a_running_update_without_an_earlier_answer_is_busy(srig: SRig) -> None:
    client = srig.client()
    srig.ports.gate = threading.Event()
    _run_update(srig, client)
    assert reason(client.get(f"{S}/update")) == (409, "job_running")
    srig.ports.gate.set()


def test_the_restart_is_refused_after_a_successful_update_only(srig: SRig) -> None:
    client = srig.client()
    assert client.post(f"{S}/restart").status_code == 202  # no update yet: held as before
    _run_update(srig, client)
    for _ in range(100):  # the job settles
        if not srig.setup.jobs.running():
            break
        time.sleep(0.05)
    refused = client.post(f"{S}/restart")
    assert reason(refused) == (409, "setup_failed")
    assert "john run" in refused.json()["error"]["message"]


def test_a_declined_expired_or_needless_update_never_runs(srig: SRig) -> None:
    client = srig.client()
    first = client.post(f"{S}/update").json()
    decide(client, first["confirmation_id"], "no", code=False)
    second = client.post(f"{S}/update")  # the declined one no longer holds the update's place
    assert second.status_code == 202
    srig.base.clock.advance(timedelta(minutes=11))  # its card expires unanswered
    assert client.post(f"{S}/update").status_code == 202  # the expired one neither
    srig.ports.available = None
    assert reason(client.post(f"{S}/update")) == (409, "setup_failed")
    assert srig.ports.called("update_apply") == []


# --- reads and the rest ------------------------------------------------------------------------


def test_onboarding_rows_have_the_contract_shape_and_later_steps_are_blocked(srig: SRig) -> None:
    client = srig.client()
    rows = client.get(f"{S}/onboarding").json()["sections"]
    shaped = [tuple(r[k] for k in ("name", "title", "state", "next")) for r in rows]
    assert shaped == [
        ("doctor", "Checks", "done", None),
        ("instance", "Your data", "todo", "john onboard instance"),
        ("telegram", "Telegram", "blocked", "john onboard telegram"),
    ]
    assert reason(client.post(f"{S}/onboarding/telegram")) == (409, "use_setup_route")
    assert client.post(f"{S}/onboarding/nope").status_code == 404
    assert srig.ports.called("run_section") == []


def test_chats_list_exclude_at_once_and_forget_needs_excluded(srig: SRig) -> None:
    client = srig.client()
    assert client.get(f"{S}/whatsapp/chats").json()["chats"][0]["kind"] == "group"
    excluded = client.post(f"{S}/whatsapp/chats/{CHAT_REF}", json={"excluded": True})
    assert excluded.json() == {"schema": 1, "excluded": True}
    assert srig.ports.called("whatsapp_exclude") == [(CHAT_REF, True)]
    contradicting = {"excluded": False, "forget": True}
    assert client.post(f"{S}/whatsapp/chats/{CHAT_REF}", json=contradicting).status_code == 400
    assert client.post(f"{S}/whatsapp/chats/bad%20id", json={"excluded": True}).status_code == 404


def test_the_memory_export_is_a_markdown_download(srig: SRig) -> None:
    export = srig.client().get(f"{S}/memory/export")
    assert export.status_code == 200
    assert export.headers["content-disposition"].startswith("attachment;")
    assert export.headers["content-type"].startswith("text/markdown")
    assert export.text.startswith("# John AI memory export")


def test_google_client_answers_only_stored(srig: SRig) -> None:
    response = srig.client().post(f"{S}/google/client", json={"path": "C:/Downloads/client.json"})
    assert response.json() == {"schema": 1, "stored": True}
    assert srig.ports.called("google_client") == [("C:/Downloads/client.json",)]


@pytest.mark.parametrize("route", ["google/client", "backup/verify"])
@pytest.mark.parametrize("path", ["\\\\host\\share\\x.json", "//host/share/x.json"])
def test_a_network_share_path_is_refused_before_any_port_call(
    srig: SRig, route: str, path: str
) -> None:
    response = srig.client().post(f"{S}/{route}", json={"path": path})
    assert response.status_code == 400
    assert srig.ports.calls == []


def test_service_and_pairing_reads(srig: SRig) -> None:
    client = srig.client()
    assert client.get(f"{S}/service").json() == {"schema": 1, "installed": False, "state": None}
    assert client.get(f"{S}/telegram/pairing").json() == {
        "schema": 1,
        "requests": [],
        "paired": None,
    }


def test_setup_posts_share_the_session_budget(srig: SRig) -> None:
    client = srig.client()
    codes = [client.post(f"{S}/settings", json={"home_airport": "BRU"}) for _ in range(21)]
    assert [c.status_code for c in codes[:20]] == [200] * 20
    assert reason(codes[20]) == (429, "session_rate")


# --- the restart the provider switch needs (AD-34: no live swap) --------------------------------


@pytest.mark.anyio
async def test_a_restart_asked_from_a_worker_thread_stops_the_supervisor_and_keeps_the_sessions(
    tmp_path: Path,
) -> None:
    import anyio
    import anyio.to_thread

    from pa.appserver.auth import Sessions
    from pa.core.ids import OwnerId
    from pa.ops.runtime import Supervisor
    from tests.integration.test_appserver_api import free_port, started, supervisor_rig

    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port)
    kept = Sessions(rig.parts.clock)
    token = kept.open()
    sup = Supervisor(
        rig.settings, rig.parts, owner=OwnerId(OWNER_ID), db_path=rig.db, app_sessions=kept
    )
    with pytest.raises(PaError):  # not running: nothing to restart
        sup.request_restart()
    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup.run)
            await started(sup, port)
            # A confirmed setup change runs in a worker thread, as this one does.
            await anyio.to_thread.run_sync(sup.request_restart)
    assert sup.restart_requested is True
    assert sup.app_sessions is kept and kept.valid(token)  # the app stays signed in


def test_john_run_starts_again_from_the_saved_settings_after_an_app_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    import pa.app as app_module
    from pa.ops.config import ModelProvider
    from tests.integration.test_appserver_api import settings_for

    env = tmp_path / ".env"
    env.write_text("PA_MODEL_PROVIDER=anthropic\n", encoding="utf-8")
    monkeypatch.delenv("PA_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(app_module, "env_search_paths", lambda: (env, env))
    monkeypatch.setattr(app_module, "_runtime_parts", lambda settings, owner: (object(), None))
    served: list[tuple[ModelProvider, object]] = []
    kept = object()

    async def serve(
        args: Any, settings: Any, owner: Any, parts: Any, close: Any, sessions: Any
    ) -> tuple[bool, object]:
        served.append((settings.model_provider, sessions))
        return len(served) == 1, kept  # the first run asks for a restart, the second stops

    monkeypatch.setattr(app_module, "_serve_runtime", serve)
    args = argparse.Namespace(owner="owner-1", db=None)
    assert app_module._run_runtime(args, settings_for(tmp_path)) == 0  # pyright: ignore[reportPrivateUsage]
    assert served == [(ModelProvider.OLLAMA, None), (ModelProvider.ANTHROPIC, kept)]


@pytest.mark.anyio
async def test_a_stop_signal_after_a_restart_request_cancels_the_restart(tmp_path: Path) -> None:
    import anyio
    import anyio.to_thread

    from pa.core.ids import OwnerId
    from pa.ops.runtime import Supervisor
    from tests.integration.test_appserver_api import free_port, started, supervisor_rig

    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port)
    sup = Supervisor(rig.settings, rig.parts, owner=OwnerId(OWNER_ID), db_path=rig.db)
    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup.run)
            await started(sup, port)
            await anyio.to_thread.run_sync(sup.request_restart)
            sup.request_stop()  # Ctrl-C or SIGTERM during the grace period
    assert sup.restart_requested is False


def test_john_run_stops_with_one_typed_line_when_the_saved_settings_no_longer_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    import pa.app as app_module
    from tests.integration.test_appserver_api import settings_for

    env = tmp_path / ".env"
    env.write_text("PA_APP_PORT=not-a-port\n", encoding="utf-8")
    monkeypatch.delenv("PA_APP_PORT", raising=False)
    monkeypatch.setattr(app_module, "env_search_paths", lambda: (env, env))
    monkeypatch.setattr(app_module, "_runtime_parts", lambda settings, owner: (object(), None))

    async def serve(*_: Any) -> tuple[bool, object]:
        return True, object()  # asks for a restart

    monkeypatch.setattr(app_module, "_serve_runtime", serve)
    args = argparse.Namespace(owner="owner-1", db=None)
    assert app_module._run_runtime(args, settings_for(tmp_path)) == 1  # pyright: ignore[reportPrivateUsage]
    out = capsys.readouterr().out
    assert "invalid_input" in out and "not-a-port" not in out
    assert "Traceback" not in out


# --- AUDIT-REL R2: setup jobs and the restart -------------------------------------------------


def test_a_restart_is_refused_while_a_setup_job_runs_and_allowed_after_it(srig: SRig) -> None:
    from pa.appserver.auth import error_messages

    srig.ports.gate = threading.Event()
    client = srig.client()
    job_id = client.post(f"{S}/whatsapp/pair").json()["job_id"]
    wait_job(client, job_id, until=lambda v: v["result"] is not None)  # its thread is working
    refused = client.post(f"{S}/restart")
    assert reason(refused) == (409, "job_running")
    message = refused.json()["error"]["message"]
    assert message == "Wait until the setup job finishes, then restart John AI."
    assert message in error_messages()  # a sentence the terminal may show as it is
    assert srig.ports.called("restart") == []
    srig.ports.gate.set()
    final(client, job_id)
    item_id = client.post(f"{S}/restart").json()["confirmation_id"]
    assert decide(client, item_id).json()["outcome"] == "done"
    assert srig.ports.called("restart") == [()]


def test_a_restart_confirmed_while_a_job_started_meanwhile_is_not_applied(srig: SRig) -> None:
    srig.ports.gate = threading.Event()
    client = srig.client()
    item_id = client.post(f"{S}/restart").json()["confirmation_id"]
    job_id = client.post(f"{S}/whatsapp/pair").json()["job_id"]
    wait_job(client, job_id, until=lambda v: v["result"] is not None)
    answered = decide(client, item_id)
    assert reason(answered) == (409, "ambiguous")  # `not_applied`: taken, never a success
    assert answered.json()["error"]["message"].startswith("That change could not be confirmed")
    assert srig.ports.called("restart") == []
    srig.ports.gate.set()
    final(client, job_id)


def test_jobs_report_the_running_ones_and_wait_for_them_within_a_bound(srig: SRig) -> None:
    from pa.appserver.setup import Jobs

    gate = threading.Event()
    jobs = Jobs(srig.clock)
    assert jobs.start("owner", "backup", lambda out: {"ok": gate.wait(5)}) is not None
    assert jobs.running() == ("backup",)
    assert jobs.wait(0.05) is False  # still working: the bound is kept
    gate.set()
    assert jobs.wait(5) is True and jobs.running() == ()


@pytest.mark.anyio
async def test_the_supervisor_drain_waits_for_a_running_setup_job(tmp_path: Path) -> None:
    from pa.appserver.setup import Jobs
    from pa.core.ids import OwnerId
    from pa.ops.runtime import Supervisor
    from tests.integration.test_appserver_api import supervisor_rig

    # The suite's grace (0.3 s) equals the job's sleep, so a loaded machine lost the race; the
    # drain is what is tested here, not the length of the grace.
    rig = supervisor_rig(tmp_path, run_shutdown_grace_s=5.0)
    sup = Supervisor(rig.settings, rig.parts, owner=OwnerId(OWNER_ID), db_path=rig.db)
    finished = threading.Event()

    def work(out: Any) -> dict[str, object]:
        time.sleep(0.3)
        finished.set()
        return {"ok": True}

    jobs = Jobs(rig.parts.clock)
    sup._setup_jobs = jobs  # pyright: ignore[reportPrivateUsage]  # what `_setup_deps` records
    sup._idle.set()  # pyright: ignore[reportPrivateUsage]  # no supervisor task is working
    assert jobs.start("owner", "backup", work) is not None
    await sup._drain()  # pyright: ignore[reportPrivateUsage]
    assert finished.is_set() and jobs.running() == ()
