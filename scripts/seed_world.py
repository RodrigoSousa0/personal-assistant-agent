"""Seed a synthetic test world and serve the real John AI app over it (developer tool, DEV-SEED).

    uv run python scripts/seed_world.py <work_dir> [--port N]

An empty (or new) `<work_dir>` is seeded first with `tests/support/seed_world.py` (about ten
weeks of invented history ending now); a seeded one is reopened with fresh pending approvals.
Then the app is served the way the runtime serves it: loopback through `serve_app`, the
home-network listener through `LanListener.run` (it opens only while a phone pairs or is paired).
Secrets live in memory, never in the Windows keyring. The clock follows real time, so a real
phone's signatures are checked against it. Approved calendar writes go to the fake calendar on
the next pass, every few seconds. Nothing here reads personal data or calls a model.
"""

from __future__ import annotations

import argparse
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path

import anyio
import anyio.to_thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the repo root, for `tests.support`

from tests.integration.telegram_support import MemoryBackend
from tests.support.seed_world import (
    WA,
    app_parts,
    dispatch_ready,
    heartbeat,
    is_seeded,
    reopen,
    seed,
)

from pa.appserver.auth import LoginCodes
from pa.appserver.devices import PAIRING_PATH, Devices
from pa.appserver.server import LanListener, create_app, serve_app
from pa.ops.secrets import SecretStore

DISPATCH_EVERY_S = 3
HEARTBEAT_EVERY_S = 300


def say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def main(work: Path, port: int) -> None:
    now = datetime.now(UTC)
    if is_seeded(work):
        world = reopen(work, now)
        say(f"Reopened the seeded world in {work}")
    else:
        say(f"Seeding a synthetic world in {work} ...")
        world = await seed(work, now)
    clock = world.clock
    parts = app_parts(world)
    (work / "app").mkdir(parents=True, exist_ok=True)
    logins = LoginCodes(work / "app" / "login.json", clock)
    devices = Devices(work / "app" / "devices.json", SecretStore(MemoryBackend()), clock)
    lan = LanListener(port=port, clock=clock, shutdown_grace_s=1.0)
    app = create_app(
        deps=parts.view,
        logins=logins,
        sessions=parts.sessions,
        port=port,
        chat=parts.chat,
        confirm=parts.confirm,
        approve=parts.approve,
        devices=devices,
        lan=lan,
    )
    (work / "desk-token.txt").write_text(parts.sessions.open(), encoding="utf-8")
    base = f"http://127.0.0.1:{port}"
    say(f"App:          {base}/")
    say(f"Sign in once: {base}/#login={logins.mint()}")
    say(f"Desk token:   {work / 'desk-token.txt'} (Authorization: Bearer <token>)")
    say(
        "Pair a phone: sign in on this PC, open More and choose Pair a phone (it calls "
        f"POST {PAIRING_PATH}); the phone must be on the same Wi-Fi, port {port}."
    )
    say("Approvals live 10 minutes (policy); restart the script for fresh ones.")
    say("Stop with Ctrl+C.")
    stop = anyio.Event()

    async def follow_real_time() -> None:
        ticks = 0
        while True:
            await anyio.sleep(1)
            gap = datetime.now(UTC) - clock.now()
            if gap.total_seconds() > 0:
                clock.advance(gap)
            ticks += 1
            if ticks % DISPATCH_EVERY_S == 0:
                await anyio.to_thread.run_sync(dispatch_ready, world.store, world.calendar, clock)
            if ticks % HEARTBEAT_EVERY_S == 0:
                await heartbeat(world.store, clock, WA)

    def report(detail: str | None) -> None:
        say(f"loopback: {detail or 'listening'}")

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(follow_real_time)
            tg.start_soon(lan.run, app, stop)
            await serve_app(app, port=port, shutdown_grace_s=1.0, stop=stop, report=report)
            tg.cancel_scope.cancel()
    finally:
        world.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Seed a synthetic world and serve the real app over it."
    )
    parser.add_argument("work_dir", type=Path)
    parser.add_argument("--port", type=int, default=0, help="default: a free port")
    args = parser.parse_args()
    anyio.run(main, args.work_dir.resolve(), args.port or free_port())
