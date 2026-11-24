"""Login codes, sessions and the request rules of the app server (AD-36 sections 2 and 3).

Everything here uses a real `login.json` under `tmp_path`, the real OS lock, the real
`secrets.token_urlsafe` and SHA-256, and an injected clock (no `time.sleep` for any expiry).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.appserver import auth
from pa.appserver.auth import (
    LOGIN_TTL,
    LoginCodes,
    Sessions,
    host_allowed,
    origin_allowed,
    session_cookie,
)
from pa.core.clock import VirtualClock

T0 = datetime(2026, 11, 24, 8, 0, tzinfo=UTC)
PORT = 51234


def codes(tmp_path: Path, clock: VirtualClock | None = None) -> tuple[LoginCodes, VirtualClock]:
    clock = clock or VirtualClock(T0)
    return LoginCodes(tmp_path / "app" / "login.json", clock), clock


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --- a code is single use -----------------------------------------------------------------------


def test_a_minted_code_works_once_and_leaves_no_entry(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()

    assert store.redeem(code) is True
    assert store.redeem(code) is False
    assert not (tmp_path / "app" / "login.json").exists()


def test_two_threads_posting_one_valid_code_give_exactly_one_success(tmp_path: Path) -> None:
    """The check and the delete take the same OS lock as minting, so the race has one winner."""
    store, _ = codes(tmp_path)
    code = store.mint()
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def attempt() -> None:
        barrier.wait()
        results.append(store.redeem(code))

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [False, True]


def test_the_file_holds_the_hash_and_not_the_code(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()
    path = tmp_path / "app" / "login.json"

    raw = path.read_text(encoding="utf-8")
    document = json.loads(raw)

    assert code not in raw
    assert document["sha256"] == sha(code)
    if sys.platform != "win32":  # Windows has no mode bits: the data folder's ACL applies
        assert path.stat().st_mode & 0o077 == 0


def test_a_wrong_code_is_refused_and_does_not_burn_the_real_one(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()

    assert store.redeem("not-the-code") is False
    assert store.redeem(code) is True  # the positive twin: the real code still works


def test_five_wrong_attempts_lock_sign_in_for_fifteen_minutes_then_it_opens(
    tmp_path: Path,
) -> None:
    store, clock = codes(tmp_path)
    code = store.mint()
    for n in range(auth.FAILURE_LIMIT):
        assert store.redeem(f"wrong-{n}") is False

    assert store.redeem(code) is False  # locked: even the real code is refused
    clock.advance(auth.LOCKOUT - timedelta(seconds=1))
    assert store.redeem(code) is False

    fresh = store.mint()  # the first code expired during the lock; a new one works after it
    clock.advance(timedelta(seconds=2))
    assert store.redeem(fresh) is True


def test_attempts_spread_over_more_than_ten_minutes_do_not_lock(tmp_path: Path) -> None:
    store, clock = codes(tmp_path)
    for n in range(auth.FAILURE_LIMIT - 1):
        store.redeem(f"wrong-{n}")
        clock.advance(timedelta(minutes=3))
    code = store.mint()
    store.redeem("one-more")  # the oldest attempts are out of the window by now

    assert store.redeem(code) is True


# --- expiry -------------------------------------------------------------------------------------


def test_the_code_is_valid_just_before_expiry_and_not_at_it(tmp_path: Path) -> None:
    store, clock = codes(tmp_path)
    early, at, late = store.mint(), store.mint(), store.mint()  # only the last is live
    assert store.redeem(early) is False and store.redeem(at) is False

    clock.advance(LOGIN_TTL - timedelta(seconds=1))
    assert store.redeem(late) is True

    again = store.mint()
    clock.advance(LOGIN_TTL)  # exactly expires_at: the boundary is exclusive
    assert store.redeem(again) is False

    last = store.mint()
    clock.advance(LOGIN_TTL + timedelta(seconds=1))
    assert store.redeem(last) is False


def test_a_new_code_replaces_the_old_one(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)
    first = store.mint()
    second = store.mint()

    assert store.redeem(first) is False
    assert store.redeem(second) is True


def test_two_minutes_are_two_minutes_across_the_clocks_going_back(tmp_path: Path) -> None:
    """25 Oct 2026 03:00 -> 02:00 in Brussels. The window is computed in UTC."""
    start = datetime(2026, 10, 25, 0, 59, tzinfo=UTC)  # 02:59 CEST, a minute before the shift
    store, clock = codes(tmp_path, VirtualClock(start))
    code = store.mint()
    clock.advance(timedelta(minutes=1, seconds=59))  # 02:00:59 CET: wall time went backwards

    assert store.redeem(code) is True


@pytest.mark.parametrize(
    "damage",
    [
        b"",
        b"not json",
        b'{"sha256": 5, "expires_at": "2026-11-24T08:01:00.000000Z"}',
        b'{"sha256": "ab", "expires_at": "2026-11-24T08:01:00"}',  # naive time
        b'{"sha256": "ab", "expires_at": "2036-11-24T08:01:00.000000Z"}',  # ten years: tampered
        b'{"sha256": "ab"}',
        b"[]",
    ],
)
def test_a_damaged_or_tampered_file_is_no_code_and_never_a_crash(
    tmp_path: Path, damage: bytes
) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()
    (tmp_path / "app" / "login.json").write_bytes(damage)

    assert store.redeem(code) is False
    assert isinstance(store.mint(), str)  # and the next `john app` replaces it


def test_a_tampered_expiry_cannot_make_a_real_code_long_lived(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()
    path = tmp_path / "app" / "login.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["expires_at"] = "2036-11-24T08:00:00.000000Z"
    path.write_text(json.dumps(document), encoding="utf-8")

    assert store.redeem(code) is False


def test_a_missing_file_and_an_oversized_code_are_refused(tmp_path: Path) -> None:
    store, _ = codes(tmp_path)

    assert store.redeem("anything") is False
    assert store.redeem("x" * 10_000) is False
    assert store.redeem("") is False


def test_two_minting_processes_leave_one_valid_file(tmp_path: Path) -> None:
    clock = VirtualClock(T0)
    path = tmp_path / "app" / "login.json"
    minted: list[str] = []

    def mint() -> None:
        minted.append(LoginCodes(path, clock).mint())

    threads = [threading.Thread(target=mint) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(minted) == 4
    json.loads(path.read_text(encoding="utf-8"))  # a whole document, never a torn one
    live = [c for c in minted if LoginCodes(path, clock).redeem(c)]
    assert len(live) <= 1


# --- sessions -----------------------------------------------------------------------------------


def test_a_session_is_random_and_only_its_hash_is_kept() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    first, second = sessions.open(), sessions.open()

    assert first != second
    assert len(first) >= 43  # 32 random bytes, URL-safe base64
    assert sessions.valid(first) and sessions.valid(second)
    assert first not in repr(vars(sessions)) and second not in repr(vars(sessions))


def test_a_session_slides_with_use_and_ends_after_thirty_idle_days() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    token = sessions.open()

    clock.advance(timedelta(days=29))
    assert sessions.valid(token)  # used on day 29: the idle clock restarts
    clock.advance(timedelta(days=29))
    assert sessions.valid(token)
    clock.advance(auth.SESSION_IDLE + timedelta(seconds=1))
    assert not sessions.valid(token)


def test_closing_a_session_ends_it_and_a_stranger_token_is_never_valid() -> None:
    sessions = Sessions(VirtualClock(T0))
    token = sessions.open()
    sessions.close(token)

    assert not sessions.valid(token)
    assert not sessions.valid("attacker-chosen")
    assert not sessions.valid(None)
    assert not sessions.valid("")
    sessions.close(None)  # logging out with nothing is harmless


def test_the_table_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth, "MAX_SESSIONS", 50)
    sessions = Sessions(VirtualClock(T0))
    tokens = [sessions.open() for _ in range(200)]

    assert len(sessions) == 50
    assert not sessions.valid(tokens[0])  # the oldest went first
    assert sessions.valid(tokens[-1])


# --- Host, Origin, cookie ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "host", [f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"LOCALHOST:{PORT}", f"127.0.0.1:{PORT}"]
)
def test_the_two_loopback_names_with_the_bound_port_pass(host: str) -> None:
    assert host_allowed([host.encode()], PORT)


@pytest.mark.parametrize(
    "host",
    [
        "evil.example:8765",
        "192.168.1.5:8765",
        "127.0.0.1",
        "127.0.0.1:8766",
        f"localhost.evil.example:{PORT}",
        f"127.0.0.1.evil.example:{PORT}",
        f"127.0.0.1:{PORT}@evil.example",
        f"[::1]:{PORT}",
        "",
        f"localhost.:{PORT}",
        f" 127.0.0.1:{PORT}",
        f"127.0.0.1:{PORT} ",
        f"user@127.0.0.1:{PORT}",
        f"127.0.0.1:{PORT}\t",
    ],
)
def test_every_other_host_is_refused(host: str) -> None:
    assert not host_allowed([host.encode()], PORT)


def test_a_missing_or_doubled_host_header_is_refused() -> None:
    good = f"127.0.0.1:{PORT}".encode()

    assert not host_allowed([], PORT)
    assert not host_allowed([good, good], PORT)
    assert not host_allowed([b"\xff\xfe"], PORT)


def test_origin_must_be_the_apps_own_and_null_is_refused() -> None:
    own = f"http://127.0.0.1:{PORT}".encode()
    assert origin_allowed([own], [], PORT)
    assert origin_allowed([f"http://localhost:{PORT}".encode()], [b"cross-site"], PORT)
    for bad in (b"null", b"http://evil.example", f"https://127.0.0.1:{PORT}".encode(), b""):
        assert not origin_allowed([bad], [], PORT)
    assert not origin_allowed([own, own], [], PORT)


def test_without_an_origin_only_a_not_cross_site_request_passes() -> None:
    assert origin_allowed([], [], PORT)
    assert origin_allowed([], [b"same-origin"], PORT)
    assert origin_allowed([], [b"none"], PORT)
    assert not origin_allowed([], [b"cross-site"], PORT)
    assert not origin_allowed([], [b"same-site"], PORT)


def test_exactly_one_session_cookie_is_read() -> None:
    assert session_cookie([b"john_session=abc"]) == "abc"
    assert session_cookie([b"x=1; john_session=abc; y=2"]) == "abc"
    assert session_cookie([]) is None
    assert session_cookie([b"other=1"]) is None
    assert session_cookie([b"john_session=a; john_session=b"]) is None
    assert session_cookie([b"john_session=a", b"john_session=b"]) is None
    assert session_cookie([b"john_session=\xc3\xa9"]) is None  # not ASCII
    assert session_cookie([b'john_session="abc"']) == '"abc"'  # quotes are part of the value


def test_the_error_bodies_are_fixed_and_the_contracts_own() -> None:
    document = json.loads(auth.error_body("signin"))

    assert document == {
        "schema": 1,
        "error": {"category": "permission_denied", "message": "Sign in with john app."},
    }
    assert os.fspath(Path("x"))  # keep the module imports honest in one place
