"""Real-phone end-to-end test of the paired phone (AD-39): a developer script, not the suite.

    uv run python scripts/phone_e2e.py --adb <path to adb> --serial <device serial>

It serves the real app on loopback and the real home-network listener from the integration-test
world (synthetic data, in-memory secrets, never the keyring or personal data, real-time clock),
opens the pairing link on the phone over adb, drives the phone's Chrome (DevTools over adb, else
`uiautomator` taps) to pair and send one chat message, then checks the server side: device listed,
read works, signed write stored, unsigned write with the token refused, revoke cuts the phone off
and closes the listener. Screenshots of every step go to a temp folder. The PC and the phone must
share a Wi-Fi network, and the phone's Chrome must be the default browser (or pass --package).

Nothing here prints the pairing link's fragment, the device token or the key.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
TOKEN_KEY = "john_session_token"  # noqa: S105 - a storage key name; the app's localStorage key (app/src/api/client.ts)
CHAT = "/api/v1/chat/messages"
READ = "/api/v1/chat/turns?limit=1"  # a device-token GET the LAN listener answers
QUESTION = "When is my dentist appointment?"  # a question is stored on arrival; no model runs here


# --- pure parts (unit-tested) ------------------------------------------------------------------


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Hide the pairing fragment and any known secret from text that is about to be printed."""
    text = re.sub(r"(/pair)#\S*", r"\1#<redacted>", text)
    text = re.sub(r"\b([cs])=[A-Za-z0-9_-]{6,}", r"\1=<redacted>", text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


@dataclass(frozen=True)
class Node:
    text: str
    desc: str
    cls: str
    center: tuple[int, int]


_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_dump(xml_text: str) -> list[Node]:
    """The nodes of a `uiautomator dump` that have a usable bounding box."""
    nodes: list[Node] = []

    for el in ET.fromstring(xml_text).iter("node"):  # noqa: S314
        m = _BOUNDS.fullmatch(el.get("bounds", ""))
        if m is None:
            continue
        x1, y1, x2, y2 = (int(g) for g in m.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        nodes.append(
            Node(
                el.get("text", ""),
                el.get("content-desc", ""),
                el.get("class", ""),
                ((x1 + x2) // 2, (y1 + y2) // 2),
            )
        )
    return nodes


def find_node(nodes: list[Node], *, name: str | None = None, edit: bool = False) -> Node | None:
    """The first edit field (`edit`) or the first node whose text or description is `name`."""
    for n in nodes:
        if edit and n.cls.endswith("EditText"):
            return n
        if name is not None and name.lower() in (n.text.lower(), n.desc.lower()):
            return n
    return None


@dataclass
class Step:
    name: str
    status: str  # PASS, FAIL or SKIP
    detail: str = ""
    shot: Path | None = None


@dataclass
class Report:
    steps: list[Step] = field(default_factory=list)
    secrets: tuple[str, ...] = ()

    @property
    def failed(self) -> bool:
        return any(s.status == "FAIL" for s in self.steps)

    def render(self) -> str:
        lines = ["phone e2e report"]
        for s in self.steps:
            tail = f" - {s.detail}" if s.detail else ""
            shot = f" [{s.shot}]" if s.shot else ""
            lines.append(redact(f"  {s.status:4} {s.name}{tail}{shot}", self.secrets))
        lines.append("RESULT: " + ("FAIL" if self.failed else "PASS"))
        return "\n".join(lines)


# --- the rig (runs in a subprocess: `--serve <dir>`) --------------------------------------------


async def serve(work: Path, port: int) -> None:
    """The integration tests' phone world on real time, until the parent kills it."""
    from datetime import UTC, datetime

    import anyio
    from tests.integration import test_approval_routes as approvals
    from tests.integration import test_confirmation_routes as confirmations
    from tests.integration.telegram_support import MemoryBackend

    from pa.appserver.auth import LoginCodes
    from pa.appserver.devices import Devices
    from pa.appserver.server import LanListener, create_app, serve_app
    from pa.ops.secrets import SecretStore

    # The rig modules read their port from a module global: point it at a free one, so a
    # stale rig or another program never answers for this run.
    approvals.PORT = confirmations.PORT = PORT = port
    base = confirmations.make(work)
    clock = base.clock
    clock.advance(datetime.now(UTC) - clock.now())  # a real phone signs with real time
    devices = Devices(work / "app" / "devices.json", SecretStore(MemoryBackend()), clock)
    lan = LanListener(port=PORT, clock=clock, shutdown_grace_s=1.0)
    app = create_app(
        deps=base.view,
        logins=LoginCodes(work / "app" / "login.json", clock),
        sessions=base.sessions,
        port=PORT,
        chat=base.cdeps,
        confirm=base.confirm,
        approve=approvals.wire(base),
        devices=devices,
        lan=lan,
    )
    (work / "desk-token.txt").write_text(base.sessions.open(), encoding="utf-8")
    stop = anyio.Event()

    async def tick() -> None:
        while True:
            await anyio.sleep(1)
            gap = datetime.now(UTC) - clock.now()
            if gap.total_seconds() > 0:
                clock.advance(gap)

    async with anyio.create_task_group() as tg:
        tg.start_soon(tick)
        tg.start_soon(lan.run, app, stop)
        await serve_app(app, port=PORT, shutdown_grace_s=1.0, stop=stop, report=lambda _d: None)
        tg.cancel_scope.cancel()


# --- adb and the phone's browser ----------------------------------------------------------------


class Adb:
    def __init__(self, adb: str, serial: str | None) -> None:
        self.base = [adb, *(["-s", serial] if serial else [])]

    def run(self, *args: str, timeout: float = 30) -> bytes:
        done = subprocess.run(  # noqa: S603 - fixed argv: our adb binary and our own arguments
            [*self.base, *args], capture_output=True, timeout=timeout, check=False
        )
        if done.returncode != 0:
            # stderr only: the arguments (which may hold the pairing link) are never echoed.
            raise RuntimeError(
                f"adb {args[0]} failed: {done.stderr.decode(errors='replace')[:200]}"
            )
        return done.stdout

    def open_url(self, url: str, package: str | None) -> None:
        pkg = f" -p {package}" if package else ""
        self.run("shell", f"am start -a android.intent.action.VIEW{pkg} -d {shlex.quote(url)}")

    def screenshot(self, path: Path) -> None:
        path.write_bytes(self.run("exec-out", "screencap", "-p"))


@dataclass(frozen=True)
class Target:
    css: str  # for DevTools
    name: str  # text or description, for uiautomator
    edit: bool = False


LABEL = Target("input[maxlength='40']", "Name of this phone", edit=True)
PAIR = Target("form button[type=submit]", "Pair")
CHAT_BOX = Target("textarea", "Message John", edit=True)
SEND = Target("form button[type=submit]", "Send")


class Cdp:
    """Chrome DevTools through `adb forward`; reads the page and runs fetches as the page."""

    def __init__(self, adb: Adb, origin: str) -> None:
        import httpx
        from websockets.sync.client import connect

        port = adb.run("forward", "tcp:0", "localabstract:chrome_devtools_remote").decode().strip()
        self.adb, self.port, self.origin = adb, port, origin
        self.ws: Any = None
        self._next = 0
        deadline = time.monotonic() + 20
        while self.ws is None:
            try:
                tabs = httpx.get(f"http://127.0.0.1:{port}/json", timeout=3).json()
                page = next(t for t in tabs if t["type"] == "page" and t["url"].startswith(origin))
                self.ws = connect(page["webSocketDebuggerUrl"], max_size=2**24)
            except (StopIteration, httpx.HTTPError, OSError, KeyError):
                if time.monotonic() > deadline:
                    raise RuntimeError("no Chrome tab on the pairing page via DevTools") from None
                time.sleep(0.5)

    def _call(self, method: str, **params: Any) -> Any:
        self._next += 1
        self.ws.send(json.dumps({"id": self._next, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv(timeout=30))
            if msg.get("id") == self._next:
                if "error" in msg:
                    raise RuntimeError(f"DevTools {method}: {msg['error'].get('message')}")
                return msg["result"]

    def js(self, expression: str) -> Any:
        r = self._call(
            "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True
        )
        if "exceptionDetails" in r:
            raise RuntimeError("page script failed")
        return r["result"].get("value")

    def fill(self, t: Target, text: str) -> None:
        ok = self.js(
            "((s,v)=>{const e=document.querySelector(s);if(!e)return false;e.focus();"
            "const p=e.tagName==='TEXTAREA'?HTMLTextAreaElement:HTMLInputElement;"
            "Object.getOwnPropertyDescriptor(p.prototype,'value').set.call(e,v);"
            "e.dispatchEvent(new Event('input',{bubbles:true}));return true})"
            f"({json.dumps(t.css)},{json.dumps(text)})"
        )
        if not ok:
            raise RuntimeError(f"field not found: {t.name}")

    def click(self, t: Target) -> None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:  # React enables the button after the input event
            if self.js(
                f"((e)=>{{if(!e||e.disabled)return false;e.click();return true}})"
                f"(document.querySelector({json.dumps(t.css)}))"
            ):
                return
            time.sleep(0.2)
        raise RuntimeError(f"button not available: {t.name}")

    def goto(self, url: str) -> None:
        self._call("Page.navigate", url=url)
        time.sleep(1.5)

    def token(self) -> str | None:
        value = self.js(f"localStorage.getItem({json.dumps(TOKEN_KEY)})")
        return value if isinstance(value, str) and value else None

    def read_status(self, path: str) -> int:
        """The status of a GET made by the page itself with the stored token."""
        return int(
            self.js(
                f"fetch({json.dumps(path)},{{headers:{{Authorization:'Bearer '"
                f"+localStorage.getItem({json.dumps(TOKEN_KEY)})}}}}).then(r=>r.status)"
            )
        )


class Uia:
    """The fallback: `uiautomator dump` to find a node, `input` to tap and type."""

    def __init__(self, adb: Adb, package: str | None) -> None:
        self.adb, self.package = adb, package

    def _nodes(self) -> list[Node]:
        self.adb.run("shell", "uiautomator dump /sdcard/pa_e2e.xml")
        return parse_dump(self.adb.run("exec-out", "cat", "/sdcard/pa_e2e.xml").decode())

    def _tap(self, t: Target) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            node = find_node(self._nodes(), name=t.name, edit=t.edit)
            if node is not None:
                self.adb.run("shell", f"input tap {node.center[0]} {node.center[1]}")
                return
            time.sleep(1)
        raise RuntimeError(f"not on the phone's screen: {t.name}")

    def fill(self, t: Target, text: str) -> None:
        self._tap(t)
        self.adb.run("shell", "input text " + shlex.quote(text.replace(" ", "%s")))

    def click(self, t: Target) -> None:
        # BACK closes the soft keyboard only when it is up; otherwise Chrome would go back a page.
        if "mInputShown=true" in self.adb.run("shell", "dumpsys input_method").decode(
            errors="replace"
        ):
            self.adb.run("shell", "input keyevent KEYCODE_BACK")
        self._tap(t)

    def goto(self, url: str) -> None:
        self.adb.open_url(url, self.package)
        time.sleep(2)


# --- the run ------------------------------------------------------------------------------------


def wait_for(check: Callable[[], bool], seconds: float, every: float = 0.3) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(every)
    return check()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("", 0))
        return int(s.getsockname()[1])


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def stop_tree(proc: subprocess.Popen[bytes]) -> None:
    """Stop the rig and its children (the venv's python.exe on Windows is a launcher shim)."""
    if sys.platform == "win32":
        taskkill = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "taskkill.exe"
        subprocess.run(  # noqa: S603 - fixed argv with our own child's pid
            [str(taskkill), "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False
        )
    else:
        proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def run(args: argparse.Namespace, out: Path, report: Report) -> None:
    import httpx

    adb = Adb(args.adb or "adb", args.serial)
    shots = out / "shots"
    shots.mkdir()
    count = 0

    def step(name: str, ok: bool, detail: str = "", *, shot: bool = True) -> bool:
        nonlocal count
        path: Path | None = None
        if shot:
            count += 1
            path = shots / f"{count:02d}-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}.png"
            try:
                adb.screenshot(path)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                path = None
        report.steps.append(Step(name, "PASS" if ok else "FAIL", detail, path))
        return ok

    def skip(name: str, why: str) -> None:
        report.steps.append(Step(name, "SKIP", why))

    desk_port = free_port()
    rig = subprocess.Popen(  # noqa: S603 - our own interpreter and script
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--serve",
            str(out / "world"),
            "--port",
            str(desk_port),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        token_file = out / "world" / "desk-token.txt"
        if not wait_for(lambda: token_file.exists() and port_open("127.0.0.1", desk_port), 60):
            step("rig starts", False, "the loopback server did not come up", shot=False)
            return
        desk = httpx.Client(
            base_url=f"http://127.0.0.1:{desk_port}",
            headers={"Authorization": "Bearer " + token_file.read_text(encoding="utf-8")},
            timeout=10,
        )
        step("rig starts", True, f"loopback port {desk_port}", shot=False)

        started = desk.post("/api/v1/devices/pairing")
        if not step("pairing starts", started.status_code == 200, f"HTTP {started.status_code}"):
            return
        link = started.json()["url"]
        split = urlsplit(link)
        lan_host, lan_port = split.hostname or "", split.port or 0
        origin = f"http://{lan_host}:{lan_port}"
        lan = httpx.Client(base_url=origin, timeout=10)
        if not step(
            "listener reachable from this PC",
            wait_for(lambda: port_open(lan_host, lan_port), 10),
            origin,
            shot=False,
        ):
            return

        adb.open_url(link, args.package)
        time.sleep(2)
        try:
            driver: Cdp | Uia = Cdp(adb, origin)
            how = "Chrome DevTools"
        except Exception as error:  # DevTools is optional: fall back to taps
            driver, how = Uia(adb, args.package), f"uiautomator ({type(error).__name__})"
        step("pairing link opened on the phone", True, f"driving via {how}")

        driver.fill(LABEL, "E2E phone")
        driver.click(PAIR)
        listed = wait_for(
            lambda: any(
                d["label"] == "E2E phone" for d in desk.get("/api/v1/devices").json()["devices"]
            ),
            20,
        )
        step("phone pairs and the device is listed", listed)
        if not listed:
            return
        device_id = desk.get("/api/v1/devices").json()["devices"][0]["id"]

        def turns() -> int:
            return len(desk.get("/api/v1/chat/turns", params={"limit": 50}).json()["turns"])

        before = turns()
        driver.goto(f"{origin}/#/chat")
        driver.fill(CHAT_BOX, QUESTION)
        driver.click(SEND)
        step("signed write from the phone is stored", wait_for(lambda: turns() > before, 20))

        token = driver.token() if isinstance(driver, Cdp) else None
        if token is None:
            skip("read with the device token", "needs DevTools to read the token")
            skip("unsigned write with the token is refused", "needs DevTools to read the token")
        else:
            report.secrets = (token,)
            bearer = {"Authorization": f"Bearer {token}"}
            read = lan.get(READ, headers=bearer)
            step(
                "read with the device token works",
                read.status_code == 200,
                f"HTTP {read.status_code}",
                shot=False,
            )
            after = turns()
            bad = lan.post(
                CHAT,
                headers=bearer,
                json={
                    "client_id": "0d9c7e4a-1b2c-4d3e-8f90-123456789abc",
                    "text": QUESTION,
                    "language": None,
                },
            )
            reason = bad.json().get("error", {}).get("reason") if bad.status_code == 401 else None
            step(
                "unsigned write with the token is refused (401) and stores nothing",
                bad.status_code == 401 and reason == "device_signature" and turns() == after,
                f"HTTP {bad.status_code}",
                shot=False,
            )

        gone = desk.delete(f"/api/v1/devices/{device_id}")
        step(
            "revoke from the desktop",
            gone.status_code == 204,
            f"HTTP {gone.status_code}",
            shot=False,
        )
        if isinstance(driver, Cdp):
            try:
                status = driver.read_status(READ)
            except Exception:  # the listener may already be closed: a refused fetch fails too
                status = 0
            step("phone's next request fails after revoke", status in (0, 401), f"status {status}")
        else:
            driver.goto(f"{origin}/#/chat")
            skip("phone's next request fails after revoke", "needs DevTools; see the screenshot")
        step(
            "revoke closes the listener",
            wait_for(lambda: not port_open(lan_host, lan_port), 15)
            and desk.get("/api/v1/devices").json()["listening"] is False,
            shot=False,
        )
    finally:
        stop_tree(rig)
        with contextlib.suppress(RuntimeError, OSError, subprocess.TimeoutExpired):
            adb.run("forward", "--remove-all")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--adb", help="path to adb (default: adb on PATH)")
    ap.add_argument("--serial", help="device serial (default: the only device)")
    ap.add_argument(
        "--package", help="browser package for the VIEW intent, e.g. com.android.chrome"
    )
    ap.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--port", type=int, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.serve is not None:
        import anyio

        sys.path.insert(0, str(ROOT))
        anyio.run(serve, args.serve, args.port)
        return 0
    out = Path(tempfile.mkdtemp(prefix="phone-e2e-"))
    report = Report()
    try:
        run(args, out, report)
    except Exception as error:  # a crash is a failure with a reason, never a silent pass
        report.steps.append(Step("run completed", "FAIL", f"{type(error).__name__}: {error}"[:200]))
    sys.stdout.write(report.render() + "\nfiles: " + str(out) + "\n")
    return 1 if report.failed or not report.steps else 0


if __name__ == "__main__":
    raise SystemExit(main())
