"""Paired phones (APP-4a, AD-39): the shared test vector, pairing, the signature check and the
address the network listener may bind. Synthetic values only; the keyring is in memory."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.integration.telegram_support import MemoryBackend

from pa.appserver.devices import (
    KEY_PREFIX,
    MAX_NONCES,
    PAIR_LOCK_AFTER,
    Devices,
    b64url,
    b64url_bytes,
    device_key,
    pair_proof,
    signature,
)
from pa.appserver.server import LanListener, _file, bind_listener, is_rfc1918, private_address  # pyright: ignore[reportPrivateUsage]  # the response helper is the unit under test
from pa.core.clock import VirtualClock
from pa.ops.secrets import SecretStore

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)

# --- the vector both builders pin (docs/slices/APP-4-paired-phone.md) --------------------------

VECTOR_SECRET = bytes([0x01]) * 32
VECTOR_CODE = "ABC123"
VECTOR_TIME = "2026-12-05T10:00:00Z"
VECTOR_NONCE = "AAAAAAAAAAAAAAAAAAAAAA"
VECTOR_BODY = b'{"text":"hello"}'
VECTOR_KEY = "q0cqI3XmUYqAw_h9NzBqhPY2y3m89asxTjAtHPGabd8"  # pragma: allowlist secret
VECTOR_KEY_HEX = (
    "ab472a2375e6518a80c3f87d37306a84f636cb79bcf5ab314e302d1cf19a6ddf"  # pragma: allowlist secret
)
VECTOR_PROOF = "KhG1C0DLVF7TAVD9lnBiAtMc39AdMkOJRA5m3OOeZOQ"  # pragma: allowlist secret
VECTOR_SIGNATURE = "WpY_fq82bJXpB7JdW0QaJoxb_lJTEXlUrOgji1HYkHY"  # pragma: allowlist secret


def test_the_shared_vector_gives_the_pinned_key_proof_and_signature() -> None:
    key = device_key(VECTOR_SECRET)
    assert key.hex() == VECTOR_KEY_HEX  # the value the phone app's test pins (APP-4b)
    assert b64url(key) == VECTOR_KEY
    assert b64url(pair_proof(key, VECTOR_CODE, "Kitchen phone")) == VECTOR_PROOF
    sig = signature(key, "POST", "/api/v1/chat/turns", VECTOR_TIME, VECTOR_NONCE, VECTOR_BODY)
    assert b64url(sig) == VECTOR_SIGNATURE


def test_the_vector_matches_the_formulas_written_out_by_hand() -> None:
    """AD-39's formulas with nothing from the module, so a change to a helper cannot move both."""
    key = hmac.new(VECTOR_SECRET, b"john-device-key-v1", hashlib.sha256).digest()
    proof = hmac.new(key, b"pair:ABC123\nKitchen phone", hashlib.sha256).digest()
    text = (
        "POST\n/api/v1/chat/turns\n2026-12-05T10:00:00Z\nAAAAAAAAAAAAAAAAAAAAAA\n"
        + hashlib.sha256(VECTOR_BODY).hexdigest()
    )
    sig = hmac.new(key, text.encode(), hashlib.sha256).digest()

    def enc(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    assert (enc(key), enc(proof), enc(sig)) == (VECTOR_KEY, VECTOR_PROOF, VECTOR_SIGNATURE)


def test_b64url_takes_exact_sizes_with_or_without_padding_and_nothing_else() -> None:
    raw = bytes(range(32))
    assert b64url_bytes(b64url(raw), 32) == raw
    assert b64url_bytes(b64url(raw) + "=", 32) == raw
    assert b64url_bytes(VECTOR_NONCE, 16) == bytes(16)
    for bad in [b64url(raw)[:-1], b64url(raw) + "A", "+" * 43, "/" * 43, "", None, 7]:
        assert b64url_bytes(bad, 32) is None
    assert b64url_bytes(b64url(raw), 16) is None


# --- the address the network listener binds ----------------------------------------------------


@pytest.mark.parametrize(
    "address", ["192.168.1.20", "10.0.0.5", "172.16.0.1", "172.31.255.254", "192.168.0.1"]
)
def test_rfc1918_addresses_pass(address: str) -> None:
    assert is_rfc1918(address)


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0",  # noqa: S104 - the wildcard is what this test proves refused
        "127.0.0.1",
        "8.8.8.8",
        "172.32.0.1",
        "169.254.1.1",
        "100.64.0.1",
        "::",
        "::1",
        "fd00::1",
        "",
        "192.168.1.20 ",
        "192.168.001.020",
        "localhost",
    ],
)
def test_wildcard_public_loopback_and_odd_addresses_never_pass(address: str) -> None:
    assert not is_rfc1918(address)


WILDCARDS_AND_PUBLIC = ["0.0.0.0", "", "8.8.8.8", "::", "172.32.0.1", "fd00::1"]  # noqa: S104 - refused


@pytest.mark.parametrize("address", WILDCARDS_AND_PUBLIC)
def test_the_listener_never_binds_a_wildcard_or_public_address(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound: list[object] = []
    monkeypatch.setattr(socket.socket, "bind", lambda self, where: bound.append(where))
    with pytest.raises(ValueError):
        bind_listener(address, 48770)
    assert bound == []


def test_the_address_prefers_the_default_route_then_home_wifi_ranges() -> None:
    assert private_address(lambda: "10.1.2.3", lambda: ["192.168.1.9"]) == "10.1.2.3"
    # A public route address is never taken; the host's own private address is.
    assert private_address(lambda: "8.8.8.8", lambda: ["172.20.0.1", "192.168.1.9"]) == (
        "192.168.1.9"
    )
    assert private_address(lambda: None, lambda: ["172.20.0.1", "10.0.0.7"]) == "10.0.0.7"


def test_no_private_address_means_no_listener() -> None:
    assert private_address(lambda: None, list) is None
    only_public = ["127.0.0.1", "8.8.4.4", "::1"]
    assert private_address(lambda: "0.0.0.0", lambda: only_public) is None  # noqa: S104 - refused


# --- pairing -----------------------------------------------------------------------------------


def make(tmp_path: Path) -> tuple[Devices, VirtualClock, MemoryBackend]:
    clock = VirtualClock(T0)
    backend = MemoryBackend()
    return Devices(tmp_path / "app" / "devices.json", SecretStore(backend), clock), clock, backend


def proof_for(secret: str, code: str, label: str = "Phone") -> str:
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    return b64url(pair_proof(device_key(raw), code, label))


def pair(devices: Devices, label: str = "Test phone") -> tuple[str, str, bytes]:
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    paired = devices.pair(code, label, proof_for(secret, code, label))
    assert paired is not None
    raw = b64url_bytes(secret, 32)
    assert raw is not None
    return paired[0], paired[1], device_key(raw)


def test_pairing_happy_path_stores_the_key_in_the_keyring_and_only_a_hash_on_disk(
    tmp_path: Path,
) -> None:
    devices, _, backend = make(tmp_path)
    device_id, token, key = pair(devices)

    assert device_id.startswith("dev_") and len(token) >= 43
    stored = backend.values[("personal-assistant-agent", KEY_PREFIX + device_id)]
    assert b64url_bytes(stored, 32) == key
    text = (tmp_path / "app" / "devices.json").read_text(encoding="utf-8")
    assert token not in text and b64url(key) not in text and key.hex() not in text
    entry = json.loads(text)["devices"][0]
    assert set(entry) == {"id", "label", "token_sha256", "paired_at", "last_seen", "network"}
    assert entry["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert devices.authenticate(token) == device_id
    listed = devices.listing()
    assert listed == [
        {"id": device_id, "label": "Test phone", "paired_at": "2026-12-05T10:00:00Z",
         "last_seen_at": "2026-12-05T10:00:00Z"}
    ]  # fmt: skip
    # A restart reads the device back from the file and the key from the keyring.
    again = Devices(devices.path, devices.secrets, devices.clock)
    assert again.authenticate(token) == device_id


def test_a_code_is_one_use(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    assert devices.pair(code, "Phone A", proof_for(secret, code, "Phone A")) is not None
    assert devices.pair(code, "Phone B", proof_for(secret, code, "Phone B")) is None
    assert len(devices) == 1


def test_a_code_expires_after_five_minutes(tmp_path: Path) -> None:
    devices, clock, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, expires = started
    assert expires == T0 + timedelta(minutes=5)
    clock.advance(timedelta(minutes=5))
    assert devices.pair(code, "Phone", proof_for(secret, code, "Phone")) is None
    assert len(devices) == 0


def test_a_wrong_proof_or_code_is_refused(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    other = b64url(bytes([0x02]) * 32)
    assert devices.pair(code, "Phone", proof_for(other, code, "Phone")) is None  # not this secret
    assert (
        devices.pair("ZZZZZZ", "Phone", proof_for(secret, "ZZZZZZ", "Phone")) is None
    )  # not this code
    assert devices.pair(code, "Phone", secret) is None  # the secret itself is not a proof
    assert devices.pair(code, "", proof_for(secret, code, "")) is None  # no label
    assert len(devices) == 0
    assert (
        devices.pair(code, "Phone", proof_for(secret, code, "Phone")) is not None
    )  # four failures


@pytest.mark.parametrize("label", ["x" * 41, "bad\nlabel", " padded", "tab\there"])
def test_a_label_too_long_or_with_control_characters_is_refused(tmp_path: Path, label: str) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    assert devices.pair(code, label, proof_for(secret, code, label)) is None


def test_five_misses_burn_the_live_code_only(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    for _ in range(PAIR_LOCK_AFTER * 2):  # no live code: misses are not counted
        assert devices.pair("ZZZ999", "Phone", "A" * 43) is None
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    for _ in range(PAIR_LOCK_AFTER):
        assert devices.pair(code, "Phone", "A" * 43) is None
    # The burned code no longer pairs, even with the right proof; a new code works at once.
    assert devices.pair(code, "Phone", proof_for(secret, code, "Phone")) is None
    assert not devices.pairing_live()
    pair(devices)


def test_revoke_deletes_the_key_before_the_list_is_saved(tmp_path: Path) -> None:
    """A failed save may leave the device listed after a restart, but never able to sign."""
    devices, _, backend = make(tmp_path)
    device_id, _, _ = pair(devices)

    def fail() -> None:
        raise OSError("disk full")

    devices._save = fail  # pyright: ignore[reportPrivateUsage]  # the fault seam
    with pytest.raises(OSError):
        devices.revoke(device_id)
    assert ("personal-assistant-agent", KEY_PREFIX + device_id) not in backend.values


def test_revoke_forgets_the_token_hash_and_the_key_at_once(tmp_path: Path) -> None:
    devices, _, backend = make(tmp_path)
    device_id, token, _ = pair(devices)
    assert devices.revoke(device_id)
    assert devices.authenticate(token) is None
    assert ("personal-assistant-agent", KEY_PREFIX + device_id) not in backend.values
    assert device_id not in (tmp_path / "app" / "devices.json").read_text(encoding="utf-8")
    assert not devices.revoke(device_id)


def test_a_damaged_device_file_pairs_nobody(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    _, token, _ = pair(devices)
    devices.path.write_text("{not json", encoding="utf-8")
    assert Devices(devices.path, devices.secrets, devices.clock).authenticate(token) is None


# --- signed writes -----------------------------------------------------------------------------

PATH = "/api/v1/chat/messages"
BODY = b'{"text":"hello"}'


def headers(device_id: str, key: bytes, *, time: str, nonce: str, body: bytes = BODY,
            method: str = "POST", path: str = PATH) -> dict[bytes, list[bytes]]:  # fmt: skip
    sig = b64url(signature(key, method, path, time, nonce, body))
    return {
        b"x-john-device": [device_id.encode()],
        b"x-john-time": [time.encode()],
        b"x-john-nonce": [nonce.encode()],
        b"x-john-signature": [sig.encode()],
    }


def nonce(n: int) -> str:
    return b64url(n.to_bytes(16, "big"))


def test_a_good_signature_verifies_once_and_its_nonce_is_refused_after(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    device_id, _, key = pair(devices)
    since = T0 - timedelta(minutes=1)
    signed = headers(device_id, key, time=VECTOR_TIME, nonce=nonce(1))

    assert devices.verify(device_id, "POST", PATH, signed, BODY, since)
    assert not devices.verify(device_id, "POST", PATH, signed, BODY, since)  # replayed


def test_a_bad_signature_is_refused_and_does_not_burn_the_nonce(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    device_id, _, key = pair(devices)
    since = T0 - timedelta(minutes=1)
    good = headers(device_id, key, time=VECTOR_TIME, nonce=nonce(2))
    for changed in [
        {**good, b"x-john-signature": [b64url(bytes(32)).encode()]},
        {**good, b"x-john-signature": [b"not base64"]},
        {**good, b"x-john-nonce": [nonce(3).encode()]},  # signed with another nonce
        {k: v for k, v in good.items() if k != b"x-john-nonce"},
        {**good, b"x-john-time": [b"2026-12-05T10:00:01Z"]},
    ]:
        assert not devices.verify(device_id, "POST", PATH, changed, BODY, since)
    assert not devices.verify(device_id, "POST", PATH, good, b'{"text":"other"}', since)
    assert not devices.verify(device_id, "DELETE", PATH, good, BODY, since)
    assert not devices.verify(device_id, "POST", "/api/v1/other", good, BODY, since)
    assert devices.verify(device_id, "POST", PATH, good, BODY, since)  # still unspent


def test_a_stale_or_future_time_or_one_before_the_listener_started_is_refused(
    tmp_path: Path,
) -> None:
    devices, _, _ = make(tmp_path)
    device_id, _, key = pair(devices)
    since = T0 - timedelta(minutes=10)
    for moment in ["2026-12-05T09:57:59Z", "2026-12-05T10:02:01Z", "2026-12-05T10:00:00",
                   "2026-12-05T11:00:00+01:00", "yesterday"]:  # fmt: skip
        signed = headers(device_id, key, time=moment, nonce=nonce(4))
        assert not devices.verify(device_id, "POST", PATH, signed, BODY, since), moment
    edge = headers(device_id, key, time="2026-12-05T09:58:00Z", nonce=nonce(5))
    assert devices.verify(device_id, "POST", PATH, edge, BODY, since)  # exactly 120 s
    late_start = T0 - timedelta(seconds=30)
    early = headers(device_id, key, time="2026-12-05T09:59:00Z", nonce=nonce(6))
    assert not devices.verify(device_id, "POST", PATH, early, BODY, late_start)
    assert not devices.verify(device_id, "POST", PATH, early, BODY, None)


def test_another_devices_signature_is_refused(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    mine, _, _ = pair(devices, "Mine")
    other, _, other_key = pair(devices, "Other")
    since = T0 - timedelta(minutes=1)
    # The other phone's own good signature, sent with my token: the device must match the token.
    theirs = headers(other, other_key, time=VECTOR_TIME, nonce=nonce(7))
    assert not devices.verify(mine, "POST", PATH, theirs, BODY, since)
    # Claiming to be me, signed with the other phone's key.
    forged = headers(mine, other_key, time=VECTOR_TIME, nonce=nonce(8))
    assert not devices.verify(mine, "POST", PATH, forged, BODY, since)


def test_a_revoked_device_cannot_sign(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    device_id, _, key = pair(devices)
    devices.revoke(device_id)
    signed = headers(device_id, key, time=VECTOR_TIME, nonce=nonce(9))
    assert not devices.verify(device_id, "POST", PATH, signed, BODY, T0 - timedelta(minutes=1))


def test_nonces_are_remembered_ten_minutes_and_a_full_set_refuses_rather_than_evicts(
    tmp_path: Path,
) -> None:
    devices, clock, _ = make(tmp_path)
    device_id, _, key = pair(devices)
    since = T0 - timedelta(minutes=1)
    for n in range(MAX_NONCES):
        signed = headers(device_id, key, time=VECTOR_TIME, nonce=nonce(1000 + n))
        assert devices.verify(device_id, "POST", PATH, signed, BODY, since)
    extra = headers(device_id, key, time=VECTOR_TIME, nonce=nonce(5000))
    assert not devices.verify(device_id, "POST", PATH, extra, BODY, since)
    clock.advance(timedelta(minutes=10))
    later = "2026-12-05T10:10:00Z"
    fresh = headers(device_id, key, time=later, nonce=nonce(5000))
    assert devices.verify(device_id, "POST", PATH, fresh, BODY, since)


# --- networks, cancel and the listener's address ------------------------------------------------


def test_each_phone_remembers_its_network_and_a_legacy_phone_allows_any(tmp_path: Path) -> None:
    devices, clock, backend = make(tmp_path)
    for label, network in (("Home phone", "192.168.1.9"), ("Campus phone", "10.0.0.7")):
        started = devices.start_pairing()
        assert started is not None
        code, secret, _ = started
        assert devices.pair(code, label, proof_for(secret, code, label), network) is not None
    assert devices.networks() == frozenset({"192.168.1.9", "10.0.0.7"})
    again = Devices(devices.path, SecretStore(backend), clock)  # read back from the file
    assert again.networks() == frozenset({"192.168.1.9", "10.0.0.7"})
    pair(again)  # paired with no address, as before addresses were kept
    assert again.networks() is None


def test_a_cancelled_code_no_longer_pairs(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    devices.cancel_pairing()
    assert not devices.pairing_live()
    assert devices.pair(code, "Phone", proof_for(secret, code, "Phone")) is None


def test_misses_against_an_old_code_do_not_count_against_a_new_one(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    for _ in range(PAIR_LOCK_AFTER - 1):
        assert devices.pair(started[0], "Phone", "A" * 43) is None
    fresh = devices.start_pairing()
    assert fresh is not None
    code, secret, _ = fresh
    for _ in range(PAIR_LOCK_AFTER - 1):
        assert devices.pair(code, "Phone", "A" * 43) is None
    assert devices.pair(code, "Phone", proof_for(secret, code, "Phone")) is not None


def test_a_proof_made_for_one_label_cannot_pair_another(tmp_path: Path) -> None:
    devices, _, _ = make(tmp_path)
    started = devices.start_pairing()
    assert started is not None
    code, secret, _ = started
    assert devices.pair(code, "Attacker", proof_for(secret, code, "Kitchen phone")) is None
    assert devices.pair(code, "Kitchen phone", proof_for(secret, code, "Kitchen phone"))


def test_the_listener_picks_the_address_again_and_only_on_allowed_networks() -> None:
    current = ["192.168.1.9"]
    lan = LanListener(
        port=8765, clock=VirtualClock(T0), shutdown_grace_s=1.0, pick=lambda: current[0]
    )
    assert lan.open(allowed=frozenset({"10.0.0.7"})) is None  # a network no phone paired on
    assert lan.address is None
    assert lan.open(allowed=frozenset({"192.168.1.9"})) == "192.168.1.9"
    lan.started_at = T0
    current[0] = "10.0.0.7"  # the laptop moved from home to campus
    assert lan.open() == "10.0.0.7"
    assert lan._move_to == "10.0.0.7"  # pyright: ignore[reportPrivateUsage]  # run moves to it
    assert lan.started_at is None  # signatures wait for the new address
    current[0] = "192.168.1.9"  # and back before the move happened
    assert lan.open() == "192.168.1.9"
    assert lan._move_to == "192.168.1.9"  # pyright: ignore[reportPrivateUsage]


def test_the_page_is_never_cached_but_hashed_assets_may_be(tmp_path: Path) -> None:
    page, asset = tmp_path / "index.html", tmp_path / "app-1a2b.js"
    page.write_text("<!doctype html>", encoding="utf-8")
    asset.write_text("", encoding="utf-8")
    assert _file(page).headers["cache-control"] == "no-cache"
    assert "cache-control" not in _file(asset).headers
