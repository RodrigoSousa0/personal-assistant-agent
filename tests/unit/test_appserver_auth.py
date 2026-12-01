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
    SessionOrigin,
    Sessions,
    bearer_token,
    host_allowed,
    origin_allowed,
)
from pa.core.clock import VirtualClock
from pa.core.models import OwnerInterface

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


def test_nothing_counts_wrong_attempts_so_a_flood_never_locks_the_real_code(
    tmp_path: Path,
) -> None:
    store, _ = codes(tmp_path)
    code = store.mint()
    for n in range(50):
        assert store.redeem(f"wrong-{n}") is False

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


def test_a_session_slides_with_use_ends_after_thirty_idle_days_and_after_ninety_in_all() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    token = sessions.open()

    clock.advance(timedelta(days=29))
    assert sessions.valid(token)  # used on day 29: the idle clock restarts
    clock.advance(timedelta(days=29))
    assert sessions.valid(token)  # day 58
    clock.advance(timedelta(days=29))
    assert sessions.valid(token)  # day 87
    clock.advance(timedelta(days=4))
    assert not sessions.valid(token)  # day 91: used every time, but 90 days is the end

    idle = sessions.open()
    clock.advance(auth.SESSION_IDLE + timedelta(seconds=1))
    assert not sessions.valid(idle)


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
    assert origin_allowed([f"http://localhost:{PORT}".encode()], [b"same-origin"], PORT)
    assert not origin_allowed([own], [b"same-site"], PORT)  # a good Origin cannot excuse the fetch
    for bad in (b"null", b"http://evil.example", f"https://127.0.0.1:{PORT}".encode(), b""):
        assert not origin_allowed([bad], [], PORT)
    assert not origin_allowed([own, own], [], PORT)


def test_without_an_origin_only_a_same_origin_or_unmarked_request_passes() -> None:
    assert origin_allowed([], [], PORT)
    assert origin_allowed([], [b"same-origin"], PORT)
    assert origin_allowed([], [b"none"], PORT)
    assert not origin_allowed([], [b"cross-site"], PORT)
    assert not origin_allowed([], [b"same-site"], PORT)


def test_exactly_one_bearer_token_is_read() -> None:
    assert bearer_token([b"Bearer abc"]) == "abc"
    assert bearer_token([b"bearer abc"]) == "abc"
    assert bearer_token([]) is None
    assert bearer_token([b"Basic abc"]) is None
    assert bearer_token([b"Bearer"]) is None
    assert bearer_token([b"Bearer "]) is None
    assert bearer_token([b"Bearer a b"]) is None
    assert (
        bearer_token(
            [
                b"Bearer abc ",
            ]
        )
        is None
    )
    assert bearer_token([b"Bearer a", b"Bearer b"]) is None
    assert bearer_token(["Bearer é".encode()]) is None  # not ASCII


def test_the_error_bodies_are_fixed_and_the_contracts_own() -> None:
    document = json.loads(auth.error_body("signin"))

    assert document == {
        "schema": 1,
        "error": {"category": "permission_denied", "message": "Sign in with john app."},
    }
    assert os.fspath(Path("x"))  # keep the module imports honest in one place


# --- A5: a session keeps its interface and origin -----------------------------------------------


def test_a5_open_records_app_loopback_by_default_and_the_given_pair_otherwise() -> None:
    sessions = Sessions(VirtualClock(T0))
    plain = sessions.open()
    terminal = sessions.open(interface=OwnerInterface.TERMINAL)
    lan = sessions.open(origin=SessionOrigin.LAN)

    info = sessions.info(plain)
    assert info is not None
    assert (info.interface, info.origin) == (OwnerInterface.APP, SessionOrigin.LOOPBACK)
    info = sessions.info(terminal)
    assert info is not None and info.interface is OwnerInterface.TERMINAL
    info = sessions.info(lan)
    assert info is not None and info.origin is SessionOrigin.LAN
    assert {o.value for o in SessionOrigin} == {"loopback", "lan"}


def test_a5_info_is_none_after_close_expiry_or_for_a_stranger_and_does_not_renew() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    token = sessions.open()

    clock.advance(timedelta(days=29))
    assert sessions.info(token) is not None  # a look, not a use
    clock.advance(timedelta(days=2))
    assert sessions.info(token) is None  # 31 idle days: it did not renew on day 29
    assert not sessions.valid(token)

    other = sessions.open()
    sessions.close(other)
    assert sessions.info(other) is None
    assert sessions.info("attacker-chosen") is None
    assert sessions.info(None) is None


# --- H2a A2: two login slots that never spoil each other ----------------------------------------


def slots(tmp_path: Path, clock: VirtualClock) -> tuple[LoginCodes, LoginCodes]:
    from pa.appserver.files import login_file, terminal_login_file

    return (
        LoginCodes(login_file(tmp_path), clock),
        LoginCodes(terminal_login_file(tmp_path), clock),
    )


@pytest.mark.parametrize("app_first", [True, False])
def test_a2_minting_in_one_slot_never_spoils_the_other_in_either_order(
    tmp_path: Path, app_first: bool
) -> None:
    clock = VirtualClock(T0)
    app_slot, terminal_slot = slots(tmp_path, clock)
    first, second = (app_slot, terminal_slot) if app_first else (terminal_slot, app_slot)
    code_one = first.mint()
    code_two = second.mint()

    assert first.redeem(code_two) is False  # a code is not found in the other slot
    assert second.redeem(code_one) is False
    assert first.redeem(code_one) is True
    assert second.redeem(code_two) is True


def test_a2_the_terminal_slot_keeps_the_app_one_rules(tmp_path: Path) -> None:
    clock = VirtualClock(T0)
    _, terminal_slot = slots(tmp_path, clock)
    code = terminal_slot.mint()

    assert terminal_slot.redeem("wrong") is False  # a wrong code burns no live code
    clock.advance(timedelta(seconds=119))
    assert terminal_slot.holds(code) is True  # valid at 1:59
    clock.advance(timedelta(seconds=1))
    assert terminal_slot.redeem(code) is False  # refused at 2:00
    document = json.loads((tmp_path / "app" / "login-terminal.json").read_text(encoding="utf-8"))
    assert set(document) == {"v", "sha256", "expires_at"} and code not in json.dumps(document)


def test_a2_holds_tells_a_posted_code_from_one_still_in_the_slot(tmp_path: Path) -> None:
    _, terminal_slot = slots(tmp_path, VirtualClock(T0))
    code = terminal_slot.mint()

    assert terminal_slot.holds(code) is True and terminal_slot.holds("other") is False
    assert terminal_slot.holds("") is False and terminal_slot.holds("x" * 300) is False
    assert terminal_slot.redeem(code) is True
    assert terminal_slot.holds(code) is False  # it left the slot: John took it


# --- H2a A3 and A4: the terminal's session limits (S10) -----------------------------------------


def test_a3_a_terminal_session_is_gone_at_twelve_idle_hours_and_an_app_one_is_not() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    terminal = sessions.open(interface=OwnerInterface.TERMINAL)
    app = sessions.open()

    clock.advance(timedelta(hours=12) - timedelta(seconds=1))
    assert sessions.info(terminal) is not None  # 11:59:59 live
    clock.advance(timedelta(seconds=1))
    assert sessions.info(terminal) is None  # 12:00:00 gone
    assert not sessions.valid(terminal)
    assert sessions.valid(app) and len(sessions) == 1


def test_a3_using_a_terminal_session_renews_the_idle_limit_only() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    token = sessions.open(interface=OwnerInterface.TERMINAL)

    clock.advance(timedelta(hours=11))
    assert sessions.valid(token)
    clock.advance(timedelta(hours=11))
    assert sessions.valid(token)  # 22 h in all, 11 h idle: live


def test_a4_a_terminal_session_used_every_six_hours_ends_at_twenty_four_in_all() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    token = sessions.open(interface=OwnerInterface.TERMINAL)
    app = sessions.open()

    for _ in range(3):
        clock.advance(timedelta(hours=6))
        assert sessions.valid(token) and sessions.valid(app)
    clock.advance(timedelta(hours=6) - timedelta(seconds=1))
    assert sessions.info(token) is not None  # T+23:59:59
    clock.advance(timedelta(seconds=1))
    assert sessions.info(token) is None  # T+24:00:00: nothing renews the total
    assert sessions.valid(app)  # the app keeps its 30 and 90 days
    assert (auth.TERMINAL_IDLE.total_seconds(), auth.TERMINAL_MAX.total_seconds()) == (
        12 * 3600,
        24 * 3600,
    )
    assert (auth.SESSION_IDLE.days, auth.SESSION_MAX.days) == (30, 90)


def test_a4_the_limits_follow_the_interface_stored_at_open_not_a_later_call() -> None:
    clock = VirtualClock(T0)
    sessions = Sessions(clock)
    app = sessions.open(interface=OwnerInterface.APP)
    clock.advance(timedelta(hours=25))

    assert sessions.valid(app)  # opened as app: no terminal limit applies


def test_a5_a_terminal_session_never_meets_lan() -> None:
    sessions = Sessions(VirtualClock(T0))
    with pytest.raises(ValueError):
        sessions.open(interface=OwnerInterface.TERMINAL, origin=SessionOrigin.LAN)


def test_a5_every_terminal_open_in_the_server_package_passes_loopback() -> None:
    """Structural: a session opened with an `interface` always names its `origin`, and the
    sign-in route names `LOOPBACK` (it is the loopback listener)."""
    import ast

    root = Path(__file__).resolve().parents[2] / "src" / "pa" / "appserver"
    opens = 0
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "open"):
                continue
            if not any(k.arg == "interface" for k in node.keywords):
                continue
            opens += 1
            origin = next((k for k in node.keywords if k.arg == "origin"), None)
            assert origin is not None, f"{path.name}:{node.lineno} opens without an origin"
    api_text = (root / "api.py").read_text(encoding="utf-8")
    assert "origin = SessionOrigin.LOOPBACK" in api_text
    assert opens >= 1


def test_the_servers_own_sentences_are_a_closed_set_the_terminal_may_show() -> None:
    messages = auth.error_messages()

    assert "Sign in with john app." in messages and "That was already answered." in messages
    assert all(isinstance(m, str) and m for m in messages)
    assert "attacker words" not in messages
