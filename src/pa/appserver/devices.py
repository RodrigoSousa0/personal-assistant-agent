"""Paired phones (AD-39): the device list, the pairing code, the signature check and their routes.

The device list is `<data dir>/app/devices.json`: ID, label, the SHA-256 of the device token and the
paired and last-seen times, never a key or a token. Each device's signing key is in the secret store
(the keyring; the in-memory store in fixture mode and tests) under `app-device-key-<id>`.

Pairing lives in memory: one live code and its 32-byte secret for five minutes, spent by the first
good `POST /api/v1/pair`; five failed attempts burn the code (the owner makes a new one). The
phone derives the key from the secret in the QR code's fragment and sends only a proof, so the key
never crosses the network; the secret is forgotten once paired.

Encodings both sides share: the secret, key, proof, signature and nonce are base64url without
padding (padding is accepted); the signed text is `METHOD\\npath\\ntime\\nnonce\\nsha256(body) as
lower-case hex`, UTF-8, where `path` is the request path as sent, with `?query` when there is one.
Nothing here logs a code, secret, key, token, nonce or signature.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import (
    BlockingRunner,
    error_response,
    header_values,
    id_ok,
    json_document,
    json_response,
    load_object,
    utc_text,
)
from pa.appserver.auth import SessionOrigin, Sessions, bearer_token
from pa.appserver.codes import new_code
from pa.connectors.whatsapp import write_private
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.core.results import PaError
from pa.ops.logging import log_activity

if TYPE_CHECKING:
    from pa.appserver.server import LanListener, RemoteListener

_LOG = logging.getLogger(__name__)

KEY_LABEL = b"john-device-key-v1"
PAIR_TTL = timedelta(minutes=5)
PAIR_LOCK_AFTER = 5
SIGN_SKEW = timedelta(seconds=120)
NONCE_TTL = timedelta(minutes=10)
# 20 POSTs a minute per session (S8) for ten minutes is 200: a full set is refused, never evicted.
MAX_NONCES = 1000
MAX_DEVICES = 20
MAX_LABEL_CHARS = 40
SEEN_EVERY = timedelta(minutes=5)  # last-seen is written at most this often
KEY_PREFIX = "app-device-key-"
PAIRING_PATH = "/api/v1/devices/pairing"
PAIR_PATH = "/api/v1/pair"
SIGNED_HEADERS = (b"x-john-device", b"x-john-time", b"x-john-nonce", b"x-john-signature")


class KeyStore(Protocol):
    """The secret store the supervisor hands in (`pa.ops.secrets.SecretStore`); this package
    never opens a keyring itself (AD-38 E4)."""

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


def devices_file(data_dir: Path) -> Path:
    return data_dir / "app" / "devices.json"


# --- the formulas of AD-39 items 2 and 4 -------------------------------------------------------


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_bytes(text: object, size: int) -> bytes | None:
    """Exactly `size` bytes from base64url text (padding optional), else None."""
    if not isinstance(text, str):
        return None
    bare = text.rstrip("=")
    if len(bare) != -(-size * 4 // 3) or len(text) - len(bare) > 2 or not set(bare) <= _B64URL:
        return None
    try:
        raw = base64.b64decode(bare + "=" * (-len(bare) % 4), altchars=b"-_", validate=True)
    except ValueError:
        return None
    return raw if len(raw) == size else None


def device_key(secret: bytes) -> bytes:
    return hmac.new(secret, KEY_LABEL, hashlib.sha256).digest()


def pair_proof(key: bytes, code: str, label: str) -> bytes:
    """The label is inside the proof, so a proof seen on the Wi-Fi cannot pair another name."""
    return hmac.new(key, f"pair:{code}\n{label}".encode(), hashlib.sha256).digest()


def signature(key: bytes, method: str, path: str, time: str, nonce: str, body: bytes) -> bytes:
    text = "\n".join((method, path, time, nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _label_ok(label: object) -> bool:
    return (
        isinstance(label, str)
        and 0 < len(label) <= MAX_LABEL_CHARS
        and label == label.strip()
        # The zero-width joiner builds emoji such as "👩‍💻"; every other format or control
        # character (bidi overrides included) is still refused.
        and all(ch.isprintable() or ch == "‍" for ch in label)
    )


@dataclass
class _Device:
    device_id: str
    label: str
    token_sha256: str
    paired_at: datetime
    last_seen: datetime | None
    written_seen: datetime | None = None
    network: str | None = None  # the PC's private address when this phone paired


@dataclass
class _Pairing:
    code: str = field(repr=False)
    secret: bytes = field(repr=False)
    expires: datetime = field()


class MemorySecrets:
    """A keyring backend in memory, for fixture mode (AD-39 item 2): a phone paired in a fixture
    run signs nothing after a restart, and no key reaches the Credential Manager."""

    def __init__(self) -> None:
        self._values: dict[tuple[str, str], str] = {}

    def __repr__(self) -> str:
        return "MemorySecrets()"

    def get_password(self, service: str, username: str) -> str | None:
        return self._values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self._values.pop((service, username), None)


@dataclass
class Devices:
    """The paired devices of this data folder, and the one live pairing. Every method may block
    (the file, the keyring), so callers on the event loop run them in a worker thread; one lock
    makes them safe there."""

    path: Path
    secrets: KeyStore
    clock: Clock
    _devices: dict[str, _Device] = field(default_factory=dict)
    _keys: dict[str, bytes] = field(default_factory=dict)
    _nonces: dict[str, dict[str, datetime]] = field(default_factory=dict)
    _pairing: _Pairing | None = None
    _failures: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self._devices = self._load()

    def __repr__(self) -> str:
        return f"Devices(count={len(self._devices)})"

    # --- the list on disk ---

    def _load(self) -> dict[str, _Device]:
        """The devices in the file; none for no file or a damaged one (fail closed: nobody signs
        in with a token the server cannot read back)."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            found: dict[str, _Device] = {}
            for item in data["devices"]:
                seen = item["last_seen"]
                device = _Device(
                    str(item["id"]),
                    str(item["label"]),
                    str(item["token_sha256"]),
                    datetime.fromisoformat(item["paired_at"]).astimezone(UTC),
                    None if seen is None else datetime.fromisoformat(seen).astimezone(UTC),
                    network=item.get("network"),
                )
                device.written_seen = device.last_seen
                found[device.device_id] = device
            return found
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError):
            _LOG.warning("the device list could not be read; no device is paired")
            return {}

    def _save(self) -> None:
        devices = [
            {
                "id": d.device_id,
                "label": d.label,
                "token_sha256": d.token_sha256,
                "paired_at": utc_text(d.paired_at),
                "last_seen": None if d.last_seen is None else utc_text(d.last_seen),
                "network": d.network,
            }
            for d in self._devices.values()
        ]
        write_private(self.path, json.dumps({"v": 1, "devices": devices}))
        for d in self._devices.values():
            d.written_seen = d.last_seen

    def listing(self) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "id": d.device_id,
                    "label": d.label,
                    "paired_at": utc_text(d.paired_at),
                    "last_seen_at": None if d.last_seen is None else utc_text(d.last_seen),
                }
                for d in self._devices.values()
            ]

    def __len__(self) -> int:
        return len(self._devices)

    def networks(self) -> frozenset[str] | None:
        """The PC addresses phones paired on, so start-up listens only on a known network (home,
        campus); None when a phone paired before addresses were kept, which allows any."""
        with self._lock:
            found = [d.network for d in self._devices.values()]
        return None if None in found else frozenset(n for n in found if n is not None)

    def cancel_pairing(self) -> None:
        with self._lock:
            self._pairing = None
            self._failures = 0

    def revoke(self, device_id: str) -> bool:
        """Forget the device at once: its token hash, key and nonces. False when unknown."""
        with self._lock:
            if device_id not in self._devices:
                return False
            # The key goes first: if the save below fails, the device may still read after a
            # restart, but it can never sign again.
            try:
                self.secrets.delete(KEY_PREFIX + device_id)
            except PaError:
                _LOG.warning("a revoked device's key could not be deleted from the keyring")
            self._keys.pop(device_id, None)
            self._nonces.pop(device_id, None)
            del self._devices[device_id]
            self._save()
            return True

    # --- pairing ---

    def start_pairing(self) -> tuple[str, str, datetime] | None:
        """A new code and secret (base64url), replacing any live one; None when the list is
        full."""
        with self._lock:
            if len(self._devices) >= MAX_DEVICES:
                return None
            pairing = _Pairing(new_code(), secrets.token_bytes(32), self.clock.now() + PAIR_TTL)
            self._pairing = pairing
            self._failures = 0  # misses against an older code never count against this one
            return pairing.code, b64url(pairing.secret), pairing.expires

    def pairing_live(self) -> bool:
        pairing = self._pairing
        return pairing is not None and self.clock.now() < pairing.expires

    def pair(
        self, code: object, label: object, proof: object, network: str | None = None
    ) -> tuple[str, str] | None:
        """`(device ID, token)` for the live code and a proof made with its secret; None for
        anything else, which counts against the live code (five misses burn it)."""
        with self._lock:
            now = self.clock.now()
            pairing = self._pairing
            given = b64url_bytes(proof, 32)
            good = (
                pairing is not None
                and now < pairing.expires
                and isinstance(code, str)
                and _label_ok(label)
                and given is not None
                and hmac.compare_digest(code.encode("utf-8"), pairing.code.encode("utf-8"))
                and hmac.compare_digest(
                    given, pair_proof(device_key(pairing.secret), code, str(label))
                )
                and len(self._devices) < MAX_DEVICES
            )
            if not good or pairing is None or not isinstance(label, str):
                # Misses count only against a live code, and the limit burns that code alone:
                # guessing cannot succeed without the QR secret, so a longer lock would only let
                # anyone on the Wi-Fi keep the owner from pairing.
                if pairing is not None and now < pairing.expires:
                    self._failures += 1
                    if self._failures >= PAIR_LOCK_AFTER:
                        self._failures = 0
                        self._pairing = None
                        log_activity("app", "pairing_code_burned")
                return None
            self._pairing = None  # one use, and the secret is forgotten
            self._failures = 0
            key = device_key(pairing.secret)
            device_id = "dev_" + secrets.token_hex(8)
            token = secrets.token_urlsafe(32)
            self.secrets.set(KEY_PREFIX + device_id, b64url(key))
            self._devices[device_id] = _Device(
                device_id, label, _sha256(token), now, None, network=network
            )
            try:
                self._save()
            except OSError:
                del self._devices[device_id]
                self.secrets.delete(KEY_PREFIX + device_id)
                raise
            self._keys[device_id] = key
            log_activity("app", "device_paired", ref=device_id)
            return device_id, token

    # --- requests from a paired device ---

    def authenticate(self, token: str | None) -> str | None:
        """The device whose token this is, else None. Renews its last-seen time."""
        if not token or len(token) > 256:
            return None
        digest = _sha256(token)
        with self._lock:
            found = next(
                (d for d in self._devices.values() if hmac.compare_digest(d.token_sha256, digest)),
                None,
            )
            if found is None:
                return None
            now = self.clock.now()
            found.last_seen = now
            if found.written_seen is None or now - found.written_seen >= SEEN_EVERY:
                try:
                    self._save()
                except OSError:
                    _LOG.warning("a device's last-seen time could not be written")
            return found.device_id

    def _key(self, device_id: str) -> bytes | None:
        key = self._keys.get(device_id)
        if key is None:
            try:
                key = b64url_bytes(self.secrets.get(KEY_PREFIX + device_id), 32)
            except PaError:
                return None
            if key is not None:
                self._keys[device_id] = key
        return key

    def verify(
        self,
        device_id: str,
        method: str,
        path: str,
        headers: Mapping[bytes, list[bytes]],
        body: bytes,
        listening_since: datetime | None,
        *,
        remember: bool = True,
    ) -> bool:
        """AD-39 item 4 for one request of `device_id` (the bearer token's device). The nonce is
        remembered only after the signature is good, so a forged request cannot burn one, and only
        when `remember` (a write): a read keeps no nonce."""
        values: list[str] = []
        for name in SIGNED_HEADERS:
            found = headers.get(name, [])
            if len(found) != 1:
                return False
            try:
                values.append(found[0].decode("ascii"))
            except UnicodeDecodeError:
                return False
        claimed, time_text, nonce, sent = values
        given = b64url_bytes(sent, 32)
        if given is None or b64url_bytes(nonce, 16) is None or len(time_text) > 40:
            return False
        if not hmac.compare_digest(claimed.encode("ascii"), device_id.encode("ascii")):
            return False
        try:
            moment = datetime.fromisoformat(time_text)
        except ValueError:
            return False
        if moment.tzinfo is None or moment.utcoffset() != timedelta(0):
            return False
        now = self.clock.now()
        if abs(moment - now) > SIGN_SKEW:
            return False
        if listening_since is None or moment < listening_since:
            return False
        with self._lock:
            if device_id not in self._devices:
                return False
            key = self._key(device_id)
            if key is None:
                return False
            expected = signature(key, method, path, time_text, nonce, body)
            if not hmac.compare_digest(given, expected):
                return False
            seen = self._nonces.setdefault(device_id, {})
            for old in [n for n, until in seen.items() if until <= now]:
                del seen[old]
            if nonce.rstrip("=") in seen:
                return False
            if not remember:
                return True
            if len(seen) >= MAX_NONCES:
                return False
            seen[nonce.rstrip("=")] = now + NONCE_TTL
        return True


# --- the routes ---------------------------------------------------------------------------------


def device_routes(
    *,
    devices: Devices | None,
    lan: LanListener | None,
    sessions: Sessions,
    blocking: BlockingRunner,
    port: int,
    remote: RemoteListener | None = None,
) -> list[Route]:
    """Pairing and device management (loopback only; the guard keeps them off the network
    listener), and `POST /api/v1/pair` (the network listener only)."""
    if devices is None or lan is None:
        return []

    def loopback_app(request: Request) -> bool:
        info = sessions.info(bearer_token(header_values(request.scope, b"authorization")))
        return (
            info is not None
            and info.origin is SessionOrigin.LOOPBACK
            and info.interface is OwnerInterface.APP
        )

    async def start(request: Request) -> Response:
        if not loopback_app(request):
            return error_response(403, "lan_read_only")
        started = await blocking(devices.start_pairing)
        if started is None:
            return error_response(409, "devices_full")
        code, secret, expires = started
        if remote is not None and remote.active and remote.name is not None:
            # AD-41: the code names the tailnet address, so a phone paired once works everywhere.
            if not await remote.wait_listening():
                return error_response(503, "lan_down")
            url = f"https://{remote.name}/pair#c={code}&s={secret}"
            body = {"schema": 1, "url": url, "expires_at": utc_text(expires)}
            return json_response(200, json_document(body))
        address = lan.open()
        if address is None:
            return error_response(503, "no_lan")
        if not await lan.wait_listening():
            return error_response(503, "lan_down")
        url = f"http://{address}:{port}/pair#c={code}&s={secret}"
        lan.close_after(expires, devices)
        body = {"schema": 1, "url": url, "expires_at": utc_text(expires)}
        return json_response(200, json_document(body))

    async def listing(request: Request) -> Response:
        if not loopback_app(request):
            return error_response(403, "lan_read_only")
        found = await blocking(devices.listing)
        address = lan.address
        body = {"schema": 1, "devices": found, "listening": address is not None, "address": address}
        return json_response(200, json_document(body))

    async def revoke(request: Request) -> Response:
        if not loopback_app(request):
            return error_response(403, "lan_read_only")
        device_id: str = request.path_params["device_id"]
        if not id_ok(device_id):
            return error_response(404, "not_found")
        if not await blocking(lambda: devices.revoke(device_id)):
            return error_response(404, "not_found")
        log_activity("app", "device_revoked", ref=device_id)
        if len(devices) == 0 and not devices.pairing_live():
            lan.close()
        return Response(status_code=204)

    async def cancel(request: Request) -> Response:
        """The owner closed the QR: the code stops working now, not in five minutes."""
        if not loopback_app(request):
            return error_response(403, "lan_read_only")
        await blocking(devices.cancel_pairing)
        if len(devices) == 0:
            lan.close()
        return Response(status_code=204)

    async def pair(request: Request) -> Response:
        document = load_object(await request.body()) or {}
        server = request.scope.get("server")
        network = str(server[0]) if server else None  # the address this phone reached
        paired = await blocking(
            lambda: devices.pair(
                document.get("code"), document.get("label"), document.get("proof"), network
            )
        )
        if paired is None:
            return error_response(401, "pair_failed")
        device_id, token = paired
        # The token leaves the server here, once; only its hash is kept.
        body = {"schema": 1, "device_id": device_id, "token": token}
        return json_response(200, json_document(body))

    return [
        Route(PAIRING_PATH, start, methods=["POST"]),
        Route(PAIRING_PATH, cancel, methods=["DELETE"]),
        Route("/api/v1/devices", listing, methods=["GET"]),
        Route("/api/v1/devices/{device_id}", revoke, methods=["DELETE"]),
        Route(PAIR_PATH, pair, methods=["POST"]),
    ]


__all__ = [
    "KEY_LABEL",
    "PAIRING_PATH",
    "PAIR_PATH",
    "Devices",
    "KeyStore",
    "MemorySecrets",
    "b64url",
    "b64url_bytes",
    "device_key",
    "device_routes",
    "devices_file",
    "pair_proof",
    "signature",
]
