"""Who may talk to the app server (AD-36 sections 2 and 3): login codes, sessions, `Host` and
`Origin` rules and the headers every response carries.

A login code is minted by `john app`, kept on disk only as its SHA-256 for two minutes, and spent
by one `POST /api/v1/session`. A session is 32 random bytes in an HttpOnly cookie; the server
keeps only the hash, in memory, so a restart signs the browser out. Every clock read goes through
the injected clock. Nothing here logs a code, a cookie or a request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections import OrderedDict, deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.connectors.whatsapp import write_private
from pa.core.clock import Clock
from pa.ops.file_lock import LockBusy, exclusive_file_lock

COOKIE_NAME = "john_session"
LOGIN_TTL = timedelta(minutes=2)
# A stored expiry further ahead than the lifetime plus this is a tampered file, not a code.
LOGIN_SKEW = timedelta(seconds=30)
SESSION_IDLE = timedelta(days=30)
MAX_SESSIONS = 10_000
MAX_CODE_CHARS = 256
FAILURE_LIMIT = 5
FAILURE_WINDOW = timedelta(minutes=10)
LOCKOUT = timedelta(minutes=15)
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

# The bodies of every error. Fixed sentences: nothing a request said is ever echoed.
_ERRORS: dict[str, tuple[str, str]] = {
    "signin": ("permission_denied", "Sign in with john app."),
    "not_found": ("invalid_input", "Not found."),
    "method": ("invalid_input", "That is not allowed here."),
    "host": ("invalid_input", "Open John AI from its own address."),
    "origin": ("permission_denied", "That request did not come from John AI."),
    "type": ("invalid_input", "Send JSON."),
    "large": ("invalid_input", "That request is too large."),
    "starting": ("source_unavailable", "John is starting or stopping."),
    "busy": ("source_unavailable", "John could not read that. Try again."),
    "failed": ("source_unavailable", "John could not answer that."),
}


def error_body(kind: str) -> bytes:
    category, message = _ERRORS[kind]
    document = {"schema": 1, "error": {"category": category, "message": message}}
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class LoginCodes:
    """The one live login code of `<data dir>/app/login.json`.

    Minting and redeeming take the same operating-system lock, so two posts of one valid code give
    one success. A wrong code never burns a valid one; five wrong attempts in ten minutes lock
    redeeming for fifteen (the lock answers like any other wrong code)."""

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._lock_file = path.with_name(path.name + ".lock")
        self._clock = clock
        self._failures: deque[datetime] = deque()
        self._locked_until: datetime | None = None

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
        if self._locked(now) or not code or len(code) > MAX_CODE_CHARS:
            return False
        try:
            with exclusive_file_lock(self._lock_file, timeout_s=LOCK_WAIT_S):
                stored = self._read_live(now)
                matched = stored is not None and hmac.compare_digest(stored, _sha256(code))
                if matched:
                    self._path.unlink(missing_ok=True)
        except (LockBusy, OSError):
            return False
        if not matched:
            self._fail(now)
        return matched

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

    def _locked(self, now: datetime) -> bool:
        if self._locked_until is None:
            return False
        if now < self._locked_until:
            return True
        self._locked_until = None
        self._failures.clear()
        return False

    def _fail(self, now: datetime) -> None:
        self._failures.append(now)
        while self._failures and now - self._failures[0] > FAILURE_WINDOW:
            self._failures.popleft()
        if len(self._failures) >= FAILURE_LIMIT:
            self._locked_until = now + LOCKOUT


class Sessions:
    """Signed-in browsers: the hash of each cookie value and when it was last used."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._seen: OrderedDict[str, datetime] = OrderedDict()

    def open(self) -> str:
        token = secrets.token_urlsafe(32)
        self._seen[_sha256(token)] = self._clock.now()
        while len(self._seen) > MAX_SESSIONS:
            self._seen.popitem(last=False)  # the one idle the longest
        return token

    def valid(self, token: str | None) -> bool:
        """True while the session was used within the idle limit; using it renews it."""
        if not token or len(token) > MAX_CODE_CHARS:
            return False
        key = _sha256(token)
        last = self._seen.get(key)
        if last is None:
            return False
        now = self._clock.now()
        if now - last >= SESSION_IDLE:
            del self._seen[key]
            return False
        self._seen[key] = now
        self._seen.move_to_end(key)
        return True

    def close(self, token: str | None) -> None:
        if token:
            self._seen.pop(_sha256(token), None)

    def __len__(self) -> int:
        return len(self._seen)


def _allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def host_allowed(values: Iterable[bytes], port: int) -> bool:
    """Exactly one `Host` header, naming the loopback address or `localhost` with the bound port.
    Host names are case-insensitive; nothing else (no userinfo, dot, space or other port) passes."""
    found = list(values)
    if len(found) != 1:
        return False
    try:
        text = found[0].decode("ascii")
    except UnicodeDecodeError:
        return False
    return text.lower() in _allowed_hosts(port)


def origin_allowed(origins: list[bytes], fetch_site: list[bytes], port: int) -> bool:
    """The rule for the two session writes. An `Origin` must be the app's own, `null` included
    in what is refused. Without one (curl, a same-origin fetch that omits it), the request is
    allowed only when the browser did not mark it cross-site."""
    if len(origins) > 1 or len(fetch_site) > 1:
        return False
    if origins:
        try:
            text = origins[0].decode("ascii")
        except UnicodeDecodeError:
            return False
        return text.lower() in {f"http://{host}" for host in _allowed_hosts(port)}
    if not fetch_site:
        return True
    try:
        return fetch_site[0].decode("ascii").lower() in {"same-origin", "none"}
    except UnicodeDecodeError:
        return False


def session_cookie(header_values: Iterable[bytes]) -> str | None:
    """The one `john_session` value of the `Cookie` headers; None for none or for several (a
    request that carries two cannot be told apart from an injected one)."""
    values: list[str] = []
    for raw in header_values:
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            return None
        for part in text.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                values.append(value)
    return values[0] if len(values) == 1 else None
