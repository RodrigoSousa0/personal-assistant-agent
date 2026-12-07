"""Who may talk to the app server (AD-36 sections 2 and 3): login codes, sessions, `Host` and
`Origin` rules and the headers every response carries.

A login code is minted by `john app`, kept on disk only as its SHA-256 for two minutes, and spent
by one `POST /api/v1/session`. A session is a 32-byte bearer token the app keeps in its own
origin's storage and sends as `Authorization: Bearer` (never a cookie: browsers send a cookie for
127.0.0.1 to every port on it). The server keeps only the hash, in memory, so a restart signs the
browser out. Every clock read goes through the injected clock. Nothing here logs a code, a token
or a request.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import secrets
from collections import OrderedDict
from collections.abc import Generator, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pa.connectors.whatsapp import write_private
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.ops.file_lock import LockBusy, exclusive_file_lock

LOGIN_TTL = timedelta(minutes=2)
# A stored expiry further ahead than the lifetime plus this is a tampered file, not a code.
LOGIN_SKEW = timedelta(seconds=30)
SESSION_IDLE = timedelta(days=30)
SESSION_MAX = timedelta(days=90)
# S10: a terminal session is short-lived. Its token lives only in the terminal process, so a longer
# life protects nothing; the limits follow the interface stored when the session opened.
TERMINAL_IDLE = timedelta(hours=12)
TERMINAL_MAX = timedelta(hours=24)
MAX_SESSIONS = 10_000
MAX_CODE_CHARS = 256
LOCK_WAIT_S = 5.0
MAX_BODY_BYTES = 16 * 1024

# The one place the policy of the response headers is written. Compared whole by the tests.
CSP = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", CSP.encode("ascii")),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)
API_PREFIX = "/api"

# The bodies of every error: `kind -> (category, message, reason)`. Fixed sentences: nothing a
# request said is ever echoed. The table is closed; `reason` is one of the contract's closed set
# (`APP-api-v1.md`, "Statuses and reasons") or None where the category says enough.
_ERRORS: dict[str, tuple[str, str, str | None]] = {
    "signin": ("permission_denied", "Sign in with john app.", None),
    "not_found": ("invalid_input", "Not found.", None),
    "method": ("invalid_input", "That is not allowed here.", None),
    "host": ("invalid_input", "Open John AI from its own address.", None),
    "origin": ("permission_denied", "That request did not come from John AI.", None),
    "type": ("invalid_input", "Send JSON.", None),
    "large": ("invalid_input", "That request is too large.", None),
    "starting": ("source_unavailable", "John is starting or stopping.", None),
    "busy": ("source_unavailable", "John could not read that. Try again.", None),
    "failed": ("source_unavailable", "John could not answer that.", None),
    "slow": ("invalid_input", "That request took too long.", None),
    "bad_body": ("invalid_input", "That request is not valid.", None),
    "forgotten": ("invalid_input", "That message was forgotten.", None),
    "secret_shaped": (
        "permission_denied",
        "That text holds a code or a hash, so it was not sent.",
        "secret_shaped",
    ),
    "ambiguous": ("ambiguous", "That message ID was already used for other text.", None),
    "session_rate": ("rate_limited", "Too many requests. Wait a minute.", "session_rate"),
    "hourly_cap": (
        "rate_limited",
        "You asked the most questions an hour allows. Try later.",
        "hourly_cap",
    ),
    "interface_cap": (
        "rate_limited",
        "The app and the terminal asked their share this hour. Telegram can still ask.",
        "interface_cap",
    ),
    "queue_full": (
        "rate_limited",
        "Five questions are already waiting. Wait for an answer first.",
        "queue_full",
    ),
    "no_telegram": ("source_unavailable", "Pair Telegram first: john onboard telegram.", None),
    "telegram_paused": (
        "source_unavailable",
        "The Telegram connection is paused or revoked. Fix it with john telegram status.",
        None,
    ),
    # H1a-2: the local owner connection exists but is not active (a hand-edited database).
    "interface_paused": (
        "source_unavailable",
        "The app and terminal connection is not active. Run john doctor on the computer.",
        None,
    ),
    "recovery": (
        "source_unavailable",
        "John is in recovery. Finish it in the terminal first.",
        "recovery_hold",
    ),
    "connection_moved": (
        "source_unavailable",
        "The Telegram connection just changed. Send it again.",
        None,
    ),
    "no_ask": ("source_unavailable", "John cannot answer questions in this setup.", None),
    "store_busy": ("source_unavailable", "John could not store that. Try again.", None),
    "no_confirmations": (
        "source_unavailable",
        "John cannot hold changes for you in this setup.",
        None,
    ),
    # H1b-C: the confirmation routes and the app confirmation code.
    "lan_read_only": ("permission_denied", "Do this on the computer.", "lan_read_only"),
    "lan_approve": ("permission_denied", "Approve on the computer.", "lan_read_only"),
    "tap_item": (
        "permission_denied",
        "That change is confirmed with a tap, not a code.",
        "tap_item",
    ),
    "already_decided": ("permission_denied", "That was already answered.", "already_decided"),
    "hash_mismatch": (
        "permission_denied",
        "That is not the change the code was asked for. Open it again.",
        "hash_mismatch",
    ),
    "stale": ("stale_revision", "That change is out of date. Read the list again.", None),
    "expired": ("approval_expired", "That change has expired.", None),
    "code_expired": ("approval_expired", "That code has expired. Ask for a new one.", None),
    "code_wrong": ("invalid_input", "That code is not right. Ask for one on the card.", None),
    "too_many_codes": (
        "rate_limited",
        "Too many codes are open. Use one or wait.",
        "too_many_codes",
    ),
    "code_rate": (
        "rate_limited",
        "Too many codes or wrong tries. Wait a few minutes.",
        "code_rate",
    ),
    "not_applied": (
        "ambiguous",
        "That change could not be confirmed as made. Check it before you try again.",
        None,
    ),
    "recovery_hold": (
        "permission_denied",
        "John is in recovery. Finish it in the terminal first.",
        "recovery_hold",
    ),
    # H1b-D: a decision landed after the check, or the approval was replaced meanwhile.
    "superseded_or_decided": (
        "permission_denied",
        "That was already decided or replaced. Open it again.",
        "superseded_or_decided",
    ),
    # APP-4 (AD-39): paired phones.
    "signature": (
        "permission_denied",
        "This phone is not paired. Pair it again.",
        "device_signature",
    ),
    "pair_failed": ("permission_denied", "That pairing did not work. Scan a new code.", None),
    "devices_full": ("invalid_input", "Too many devices are paired: revoke one first.", None),
    "remote_not_ready": (
        "source_unavailable",
        "Tailscale is not ready on this computer. Install it, sign in and enable HTTPS first.",
        None,
    ),
    "remote_failed": ("source_unavailable", "Away-from-home access could not be changed.", None),
    "no_lan": ("source_unavailable", "This computer has no home-network address.", None),
    "lan_down": ("source_unavailable", "John could not listen on the home network.", None),
    # APP-7b (AD-40): the desktop-only setup routes (`APP-7-setup-contract.md`).
    "desktop_only": ("permission_denied", "Do this on the computer.", "desktop_only"),
    "job_not_found": ("invalid_input", "That job is not known here.", "job_not_found"),
    "setup_failed": (
        "permission_denied",
        "John AI did not do that. The terminal command says why.",
        "setup_failed",
    ),
    # The switch to the Claude API needs its key first (AD-34); the app keys on `setup_failed`.
    "claude_key_first": ("permission_denied", "Add your Claude key first.", "setup_failed"),
    "use_setup_route": (
        "invalid_input",
        "That step has its own place in Setup.",
        "use_setup_route",
    ),
    "job_running": (
        "rate_limited",
        "That is already running. Wait for it to finish.",
        "job_running",
    ),
    "restart_job_running": (
        "rate_limited",
        "Wait until the setup job finishes, then restart John AI.",
        "job_running",
    ),
    "restart_after_update": (
        "permission_denied",
        "John AI was updated. Close it and run john run again to use the new version.",
        "setup_failed",
    ),
    "pairing_replace": (
        "permission_denied",
        "John AI is paired with another Telegram account. Replace it in the terminal.",
        "pairing_replace",
    ),
}


def error_messages() -> frozenset[str]:
    """Every sentence the server can answer with: the closed set the terminal may show as the
    server's own words (H2a design 6). A message outside it is replaced by the category's copy."""
    return frozenset(message for _category, message, _reason in _ERRORS.values())


def error_body(kind: str) -> bytes:
    category, message, reason = _ERRORS[kind]
    error = {"category": category, "message": message}
    if reason is not None:
        error["reason"] = reason
    return json.dumps({"schema": 1, "error": error}, separators=(",", ":")).encode("utf-8")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class LoginCodes:
    """The one live login code of `<data dir>/app/login.json`.

    Minting and redeeming take the same operating-system lock, so two posts of one valid code give
    one success. A wrong code never burns a valid one, and nothing counts wrong attempts: the code
    is 256 bits, and a lockout would only let a local program deny the owner a sign-in."""

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._lock_file = path.with_name(path.name + ".lock")
        self._clock = clock

    def mint(self) -> str:
        """A new code, replacing any older one. Raises `OSError` when the file cannot be
        written and `LockBusy` when another writer held the lock for the whole wait."""
        code = secrets.token_urlsafe(32)
        expires = self._clock.now() + LOGIN_TTL
        document = {"v": 1, "sha256": _sha256(code), "expires_at": _utc_text(expires)}
        with exclusive_file_lock(self._lock_file, timeout_s=LOCK_WAIT_S):
            write_private(self._path, json.dumps(document))
        return code

    def redeem(self, code: str) -> bool:
        """True once for the live code; the code is spent with the answer."""
        now = self._clock.now()
        if not code or len(code) > MAX_CODE_CHARS:
            return False
        try:
            with exclusive_file_lock(self._lock_file, timeout_s=LOCK_WAIT_S):
                stored = self._read_live(now)
                matched = stored is not None and hmac.compare_digest(stored, _sha256(code))
                if matched:
                    self._path.unlink(missing_ok=True)
        except (LockBusy, OSError):
            return False
        return matched

    def holds(self, code: str) -> bool:
        """True while this exact code is still the slot's live one, without spending it. The
        terminal asks after it posted the code: a program that is not John never took it from the
        slot, so the answer is False and the terminal sends nothing else (H2a design 4)."""
        now = self._clock.now()
        if not code or len(code) > MAX_CODE_CHARS:
            return False
        try:
            with exclusive_file_lock(self._lock_file, timeout_s=LOCK_WAIT_S):
                stored = self._read_live(now)
                return stored is not None and hmac.compare_digest(stored, _sha256(code))
        except (LockBusy, OSError):
            return True  # cannot tell: never claim the code left the slot

    def _read_live(self, now: datetime) -> str | None:
        """The stored hash while the code is valid; None for no file, damage or expiry. The
        boundary is exclusive: a code is valid while `now < expires_at`."""
        try:
            raw = self._path.read_bytes()
            if len(raw) > MAX_BODY_BYTES:
                return None
            data = json.loads(raw.decode("utf-8"))
            digest = data["sha256"]
            expires = datetime.fromisoformat(data["expires_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(digest, str) or expires.tzinfo is None:
            return None
        if not now < expires.astimezone(UTC) <= now + LOGIN_TTL + LOGIN_SKEW:
            return None
        return digest


class SessionOrigin(StrEnum):
    """Where a request's session stands. `lan` is a paired phone on the network listener, which
    never writes (AD-38 N1) unless the request is signed by that phone, which then stands as
    `loopback` for that one request (AD-39)."""

    LOOPBACK = "loopback"
    LAN = "lan"


@dataclass(frozen=True)
class SessionInfo:
    interface: OwnerInterface
    origin: SessionOrigin


# The session of the one request the guard is serving from a paired device's token (AD-39). Set
# and reset around that request only, so a device's token is never a session of its own and a
# signed write's loopback standing ends with its request.
_REQUEST_SESSION: ContextVar[tuple[str, SessionInfo] | None] = ContextVar(
    "pa_request_session", default=None
)


@contextlib.contextmanager
def request_session(token: str, info: SessionInfo) -> Generator[None, None, None]:
    bound = _REQUEST_SESSION.set((_sha256(token), info))
    try:
        yield
    finally:
        _REQUEST_SESSION.reset(bound)


class Sessions:
    """Signed-in browsers, by the hash of their bearer token. An app token lives 30 days from its
    last use and 90 days in all, whatever its use; a terminal token 12 hours and 24. Each keeps the
    interface and origin it was opened for (the app on loopback unless the opener says so)."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        # (made, last use, what it was opened for)
        self._seen: OrderedDict[str, tuple[datetime, datetime, SessionInfo]] = OrderedDict()

    def open(
        self,
        *,
        interface: OwnerInterface = OwnerInterface.APP,
        origin: SessionOrigin = SessionOrigin.LOOPBACK,
    ) -> str:
        if interface is OwnerInterface.TERMINAL and origin is SessionOrigin.LAN:
            raise ValueError("a terminal session is never a lan session")
        token = secrets.token_urlsafe(32)
        now = self._clock.now()
        self._seen[_sha256(token)] = (now, now, SessionInfo(interface, origin))
        while len(self._seen) > MAX_SESSIONS:
            self._seen.popitem(last=False)  # the one idle the longest
        return token

    def _live(self, token: str | None, *, renew: bool) -> SessionInfo | None:
        if not token or len(token) > MAX_CODE_CHARS:
            return None
        key = _sha256(token)
        bound = _REQUEST_SESSION.get()
        if bound is not None and hmac.compare_digest(bound[0], key):
            return bound[1]
        found = self._seen.get(key)
        if found is None:
            return None
        made, last, info = found
        now = self._clock.now()
        terminal = info.interface is OwnerInterface.TERMINAL
        idle, total = (TERMINAL_IDLE, TERMINAL_MAX) if terminal else (SESSION_IDLE, SESSION_MAX)
        if now - last >= idle or now - made >= total:
            del self._seen[key]
            return None
        if renew:
            self._seen[key] = (made, now, info)
            self._seen.move_to_end(key)
        return info

    def valid(self, token: str | None) -> bool:
        """True while the token is inside both limits; using it renews the idle one."""
        return self._live(token, renew=True) is not None

    def info(self, token: str | None) -> SessionInfo | None:
        """The session's interface and origin while it is live, without renewing the idle limit.
        The origin was set by the server when the session opened, never by a request."""
        return self._live(token, renew=False)

    def close(self, token: str | None) -> None:
        if token:
            self._seen.pop(_sha256(token), None)

    def __len__(self) -> int:
        return len(self._seen)


def _allowed_hosts(port: int, lan_address: str | None = None) -> frozenset[str]:
    if lan_address is not None:
        return frozenset({f"{lan_address}:{port}"})
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def host_allowed(values: Iterable[bytes], port: int, lan_address: str | None = None) -> bool:
    """Exactly one `Host` header, naming the loopback address or `localhost` with the bound port
    (on the network listener: its own address and port, nothing else). Host names are
    case-insensitive; nothing else (no userinfo, dot, space or other port) passes."""
    found = list(values)
    if len(found) != 1:
        return False
    try:
        text = found[0].decode("ascii")
    except UnicodeDecodeError:
        return False
    return text.lower() in _allowed_hosts(port, lan_address)


def origin_allowed(
    origins: list[bytes], fetch_site: list[bytes], port: int, lan_address: str | None = None
) -> bool:
    """The rule for every `/api` request. An `Origin` must be the app's own (`null` is refused).
    `Sec-Fetch-Site`, when present, must be `same-origin` or `none`. A request with neither (curl, a
    same-origin fetch that omits them) passes."""
    if len(origins) > 1 or len(fetch_site) > 1:
        return False
    if origins:
        try:
            text = origins[0].decode("ascii")
        except UnicodeDecodeError:
            return False
        if text.lower() not in {f"http://{host}" for host in _allowed_hosts(port, lan_address)}:
            return False
    return not fetch_site or fetch_site[0].decode("ascii", "replace").lower() in {
        "same-origin",
        "none",
    }


def bearer_token(header_values: Iterable[bytes]) -> str | None:
    """The token of the one `Authorization: Bearer <token>` header; None for none, several or
    another scheme."""
    found = list(header_values)
    if len(found) != 1:
        return None
    try:
        text = found[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    scheme, _, token = text.partition(" ")
    if scheme.lower() != "bearer" or not token or any(c.isspace() for c in token):
        return None
    return token
