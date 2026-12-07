"""The desktop-only setup routes of the app API (AD-40 rule 2, APP-7b): `/api/v1/setup/*`.

Who may call them is decided twice. The guard (`server.py`) refuses the whole family with a fixed
`403 desktop_only` on the network listener, by the socket the request arrived on and never by a
header, so a phone write that AD-39 lets stand as loopback is refused here too. Each handler then
checks the session again: a loopback `app` session only.

This module decides nothing about the machine. Every step is one call of a `SetupPorts` method,
which the supervisor implements over the CLI's own service functions (`pa.ops.app_setup`); a test
passes fakes, so no route here runs a program or touches the network in a test.

* **Secrets are write-only (rule 3).** `POST secrets/{name}` answers only `{stored: true}`. The
  value is never returned, logged, put in a job, an activity line or an error.
* **Asks first (rule 4).** A change the CLI confirms is held in `SetupHolds` and listed and decided
  through the existing confirmation routes, with the existing one-use app code: `SetupDesk` puts
  the held setup changes beside the confirmation desk's items, so `GET /api/v1/confirmations`
  shows them and `POST /api/v1/confirmations/{id}` decides them. A source disconnect is the desk's
  own `source_disconnect` item, asked for through the desk's service.
* **Long steps are jobs (rule 5).** A job runs on a worker thread; `GET jobs/{id}` polls it, and
  only the session that started it can see it (the WhatsApp QR text is in its status).
"""

from __future__ import annotations

import hmac
import logging
import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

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
)
from pa.appserver.auth import SessionOrigin, Sessions, bearer_token
from pa.appserver.chat import SessionRates
from pa.appserver.codes import session_key
from pa.channel.card_parts import Origin, Part, fixed_part, quoted_part
from pa.channel.held_changes import (
    Answered,
    ConfirmationKind,
    ConfirmWith,
    HeldRow,
    Lookup,
    LookupState,
    Outcome,
    Refusal,
)
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.models import OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.ops.logging import log_activity

if TYPE_CHECKING:
    from pa.appserver.setup_browser import BrowserSetup

_LOG = logging.getLogger(__name__)

SETUP_PREFIX = "/api/v1/setup"
HOLD_TTL = timedelta(minutes=10)
MAX_HOLDS = 20
MAX_TOMBSTONES = 200
MAX_JOBS = 50
MAX_RUNNING = 4
MAX_LINES = 200
MAX_LINE_CHARS = 500
MAX_SECRET_CHARS = 4096
MAX_PATH_CHARS = 1024
MAX_FIELD_CHARS = 200
MAX_ARGS = 32
JOB_PREFIX = "job_"
HOLD_PREFIX = "set_"

# The sections `POST onboarding/{section}` runs (each runs without a terminal), and for every other
# section the setup route that does its work instead (None: the terminal, on purpose).
RUNNABLE_SECTIONS = frozenset({"doctor", "model", "skills"})
SECTION_ROUTES: Mapping[str, str | None] = {
    "settings": None,
    "instance": None,
    "telegram": "secrets/telegram_token",
    "claude": "secrets/claude_key",
    "google": "google/client",
    "sources": "google/client",
    "whatsapp": "whatsapp/pair",
    "web": "secrets/tavily_key",
    "travel": "settings",
    "autostart": "service/install",
    "next": None,
}
SECRET_NAMES = frozenset({"telegram_token", "claude_key", "tavily_key"})
PROVIDERS = frozenset({"local", "anthropic"})  # the contract's words for the model provider
HOSTED_PROVIDER = "anthropic"
LOCAL_PROVIDER = "ollama"  # `local` in the contract, `PA_MODEL_PROVIDER=ollama` in the settings
DISCONNECTABLE = frozenset({"gmail", "calendar", "whatsapp"})
GOOGLE_SOURCES = frozenset({"gmail", "calendar"})

_LOWER = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_CODE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")

# A port's typed refusal is `409 setup_failed`; any other failure a `503`. Fixed sentences only: a
# port's own message is code-written but may name a path or a value the request sent.
_REFUSED = frozenset(
    {
        ErrorCategory.INVALID_INPUT,
        ErrorCategory.AMBIGUOUS,
        ErrorCategory.PERMISSION_DENIED,
        ErrorCategory.STALE_REVISION,
    }
)

Emit = Callable[[str], None]


class SetupPorts(Protocol):
    """What the routes ask of the computer. Every method may block (files, the keyring, a
    program, the network), so the routes call each one in a worker thread or a job. A refusal is a
    `PaError`; nothing a method returns or raises may carry a secret."""

    # onboarding and checks
    def onboarding(self) -> list[dict[str, object]]: ...
    def run_section(self, name: str, emit: Emit) -> int: ...
    def doctor(self, load: bool, emit: Emit) -> dict[str, object]: ...

    # Google
    def google_client(self, path: str) -> str: ...
    def google_consent(self, replace_account: bool, emit: Emit) -> dict[str, object]: ...

    # WhatsApp
    def whatsapp_pair(self, emit: Emit, show_qr: Callable[[str], None]) -> int: ...
    def whatsapp_chats(self) -> list[dict[str, object]]: ...
    def whatsapp_chat(self, chat: str) -> dict[str, object]: ...
    def whatsapp_exclude(self, chat: str, excluded: bool) -> dict[str, object]: ...
    def whatsapp_erase(self, chat: str) -> str: ...

    # Telegram
    def telegram_pairing(self) -> dict[str, object]: ...
    def telegram_request(self, code: str) -> dict[str, object]: ...
    def telegram_approve(self, code: str) -> str: ...

    # secrets and MCP
    def store_secret(self, name: str, value: str) -> None: ...
    def mcp_plan(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> dict[str, object]: ...
    def mcp_add(
        self, name: str, argv: Sequence[str], env: Sequence[str], secret_env: Sequence[str]
    ) -> str: ...

    # settings
    def settings_view(self) -> dict[str, object]: ...
    def set_home_airport(self, code: str) -> str: ...
    def set_provider(self, provider: str) -> bool: ...
    def hosted_disclosure(self) -> list[str]: ...
    def restart(self) -> None: ...

    # sources
    def recheck_mail(self, emit: Emit) -> dict[str, object]: ...
    def disconnect(self, source: str) -> tuple[str, str]: ...
    def disconnect_and_sign_out(self, source: str) -> str: ...

    # the Windows service
    def service_status(self) -> dict[str, object]: ...
    def service_plan(self) -> str: ...
    def service_install(self) -> str: ...
    def service_uninstall(self) -> str: ...

    # backups, update, memory
    def backup_create(self, emit: Emit) -> dict[str, object]: ...
    def backup_verify(self, path: str, emit: Emit) -> dict[str, object]: ...
    def update_check(self) -> dict[str, object]: ...
    def update_apply(self, emit: Emit) -> dict[str, object]: ...
    def memory_export(self) -> str: ...


# --- jobs ---------------------------------------------------------------------------------------


@dataclass
class _Job:
    job_id: str
    kind: str
    owner: str  # the session key that started it; no other session sees it
    state: str  # held, running, done, failed, declined
    created_at: datetime
    expires_at: datetime | None = None  # a held job ends here unless its change is decided
    finished_at: datetime | None = None
    lines: list[str] = field(default_factory=list)
    result: dict[str, object] | None = None
    work: Work | None = None


class JobOutput:
    """What a running job may write: its lines and, for the WhatsApp pairing, the QR text."""

    def __init__(self, jobs: Jobs, job: _Job) -> None:
        self._jobs = jobs
        self._job = job

    def line(self, text: str) -> None:
        self._jobs.note(self._job, line=text)

    def qr(self, text: str) -> None:
        self._jobs.note(self._job, qr=text)


Work = Callable[[JobOutput], dict[str, object]]


class Jobs:
    """The long steps of this server. One job of a kind runs at a time and at most `MAX_RUNNING`
    in all; finished ones are kept (the newest `MAX_JOBS`) so a poll after the end still answers.
    One lock guards the table; a job's thread only appends to its own record under it."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._lock = threading.Lock()
        self._idle = threading.Event()  # set while no job thread is working
        self._idle.set()

    def _busy(self, kind: str) -> bool:
        running = [j for j in self._jobs.values() if j.state in {"running", "held"}]
        return len(running) >= MAX_RUNNING or any(j.kind == kind for j in running)

    def _add(self, job: _Job) -> None:
        self._jobs[job.job_id] = job
        while len(self._jobs) > MAX_JOBS:
            old = next((k for k, j in self._jobs.items() if j.state not in {"running", "held"}))
            del self._jobs[old]

    def start(self, owner: str, kind: str, work: Work) -> str | None:
        """A new running job, or None when one of its kind (or too many) is running."""
        with self._lock:
            self._expire()
            if self._busy(kind):
                return None
            job = _Job(JOB_PREFIX + secrets.token_hex(8), kind, owner, "running", self._clock.now())
            self._add(job)
        self._spawn(job, work)
        return job.job_id

    def reserve(self, owner: str, kind: str, work: Work, until: datetime) -> str | None:
        """A job that waits for its change to be confirmed (`begin`) or declined (`settle`)."""
        with self._lock:
            self._expire()
            if self._busy(kind):
                return None
            job = _Job(
                JOB_PREFIX + secrets.token_hex(8),
                kind,
                owner,
                "held",
                self._clock.now(),
                expires_at=until,
                work=work,
            )
            self._add(job)
            return job.job_id

    def begin(self, job_id: str) -> bool:
        with self._lock:
            self._expire()
            job = self._jobs.get(job_id)
            if job is None or job.state != "held" or job.work is None:
                return False
            job.state, work, job.work = "running", job.work, None
        self._spawn(job, work)
        return True

    def settle(self, job_id: str, state: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.state == "held":
                job.state, job.work, job.finished_at = state, None, self._clock.now()

    def _expire(self) -> None:
        now = self._clock.now()
        for job in self._jobs.values():
            if job.state == "held" and job.expires_at is not None and now >= job.expires_at:
                job.state, job.work, job.finished_at = "expired", None, now

    def _spawn(self, job: _Job, work: Work) -> None:
        thread = threading.Thread(
            target=self._work, args=(job, work), name=f"setup-{job.kind}", daemon=True
        )
        self._idle.clear()
        thread.start()

    def running(self) -> tuple[str, ...]:
        """The kinds of the jobs whose thread is working now (a held job has none yet). A restart
        is refused while any runs, and a stop waits for them (`Supervisor._drain`)."""
        with self._lock:
            return tuple(j.kind for j in self._jobs.values() if j.state == "running")

    def wait(self, timeout_s: float) -> bool:
        """Wait up to `timeout_s` for every running job to finish; True when none is left."""
        return self._idle.wait(max(0.0, timeout_s))

    def note(self, job: _Job, *, line: str | None = None, qr: str | None = None) -> None:
        with self._lock:
            if job.state != "running":
                return  # a QR code or a line after the end is dropped
            if line is not None and len(job.lines) < MAX_LINES:
                job.lines.append(str(line)[:MAX_LINE_CHARS])
            if qr is not None:
                job.result = {"qr": qr[:MAX_LINE_CHARS]}  # the running result: the QR to draw

    def _work(self, job: _Job, work: Work) -> None:
        state, result, failure = "failed", None, None
        try:
            result = work(JobOutput(self, job))
            state = "done" if result.get("ok", True) else "failed"
        except PaError as exc:
            failure = f"It did not work ({exc.category.value})."
        except Exception as exc:  # a job never takes the server down, and its text is not shown
            _LOG.warning("a setup job failed (%s)", type(exc).__name__)
            failure = "It did not work."
        with self._lock:
            # The final result replaces the running one, so a QR code ends with its pairing.
            job.state, job.result = state, result
            if failure is not None and len(job.lines) < MAX_LINES:
                job.lines.append(failure)
            job.finished_at = self._clock.now()
            if not any(j.state == "running" for j in self._jobs.values()):
                self._idle.set()
        log_activity("setup", f"job_{state}", source=job.kind)

    def view(self, owner: str, job_id: str) -> dict[str, object] | None:
        with self._lock:
            self._expire()
            job = self._jobs.get(job_id)
            if job is None or not hmac.compare_digest(job.owner.encode(), owner.encode()):
                return None
            return {
                "schema": 1,
                "job_id": job.job_id,
                "kind": job.kind,
                "state": job.state,
                "detail": "\n".join(job.lines) or None,
                "result": job.result,
            }


# --- held setup changes, decided through the confirmation routes ---------------------------------


class _Proof(Protocol):
    """The proof `pa.appserver.codes` builds when an app code was spent (`InterfaceCodeProof`)."""

    @property
    def subject(self) -> str: ...
    @property
    def digest(self) -> str: ...
    @property
    def interface(self) -> OwnerInterface: ...
    @property
    def via(self) -> Any: ...


@dataclass(frozen=True, slots=True)
class _Hold:
    item_id: str
    digest: str
    preview: tuple[Part, ...]
    expires_at: datetime
    apply: Callable[[], str]
    owner: str  # the session key that asked: a signed phone write is a session of its own
    job: str | None = None


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


class SetupHolds:
    """Setup changes waiting for the owner's code. Each holds the exact change (its digest is the
    canonical hash of its kind and arguments) and the function that makes it; a newer identical
    request replaces the older one. Decided once: the item is removed under the lock before it is
    applied, and a tombstone answers a second decision with `already_decided`."""

    def __init__(self, clock: Clock, jobs: Jobs | None = None) -> None:
        self._clock = clock
        self._jobs = jobs
        self._items: OrderedDict[str, _Hold] = OrderedDict()
        self._decided: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def hold(
        self,
        owner: str,
        kind: str,
        arguments: Mapping[str, object],
        preview: Sequence[Part],
        apply: Callable[[], str],
        job: str | None = None,
    ) -> tuple[str, str]:
        digest = payload_hash({"kind": kind, "arguments": dict(arguments)})
        now = self._clock.now()
        with self._lock:
            for old_id, old in list(self._items.items()):
                if _same(old.digest, digest) or old.expires_at <= now:
                    del self._items[old_id]
                    if old.job is not None and self._jobs is not None:
                        self._jobs.settle(old.job, "declined")
            while len(self._items) >= MAX_HOLDS:
                _, dropped = self._items.popitem(last=False)
                if dropped.job is not None and self._jobs is not None:
                    self._jobs.settle(dropped.job, "declined")
            item_id = HOLD_PREFIX + secrets.token_hex(8)
            self._items[item_id] = _Hold(
                item_id, digest, tuple(preview), now + HOLD_TTL, apply, owner, job
            )
        log_activity("setup", "held", source=kind)
        return item_id, digest

    def _find(self, item_id: str, owner: str) -> _Hold | None:
        return next(
            (h for k, h in self._items.items() if _same(k, item_id) and _same(h.owner, owner)),
            None,
        )

    def lookup(self, item_id: str, now: datetime, owner: str) -> Lookup:
        with self._lock:
            found = self._find(item_id, owner)
            if found is None and any(_same(k, item_id) for k in self._decided):
                return Lookup(LookupState.DECIDED, ConfirmationKind.COMMAND)
        if found is None:
            return Lookup(LookupState.UNKNOWN)
        if found.expires_at <= now:
            return Lookup(
                LookupState.EXPIRED, ConfirmationKind.COMMAND, expires_at=found.expires_at
            )
        return Lookup(
            LookupState.LIVE,
            ConfirmationKind.COMMAND,
            ConfirmWith.CODE,
            found.digest,
            found.expires_at,
        )

    def items(self, now: datetime, owner: str) -> tuple[HeldRow, ...]:
        with self._lock:
            live = [h for h in self._items.values() if h.expires_at > now and _same(h.owner, owner)]
        return tuple(
            HeldRow(
                id=h.item_id,
                kind=ConfirmationKind.COMMAND,
                confirm_with=ConfirmWith.CODE,
                asked_in=OwnerInterface.APP,
                turn_id=None,
                task_id=None,
                preview=h.preview,
                digest=h.digest,
                expires_at=h.expires_at,
            )
            for h in live
        )

    def answer(
        self,
        item_id: str,
        *,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        proof: _Proof | None,
        now: datetime,
        owner: str,
    ) -> Answered | Refusal:
        """Decide one held change: a Yes needs the proof of a spent app code for this item, this
        digest and this interface. A change that fails after it was taken is `not_applied`, never
        a success."""
        found = self.lookup(item_id, now, owner)
        match found.state:
            case LookupState.UNKNOWN:
                return Refusal.UNKNOWN
            case LookupState.DECIDED:
                return Refusal.ALREADY_DECIDED
            case LookupState.EXPIRED:
                return Refusal.EXPIRED
            case LookupState.LIVE:
                pass
        if not _same(found.digest, digest):
            return Refusal.STALE
        if approve and (
            proof is None
            or getattr(proof.via, "value", None) != "code"
            or not _same(proof.subject, item_id)
            or not _same(proof.digest, digest)
            or proof.interface is not interface
        ):
            return Refusal.NEEDS_CODE
        with self._lock:
            taken = self._find(item_id, owner)
            if taken is None or not _same(taken.digest, digest):
                return Refusal.ALREADY_DECIDED
            del self._items[taken.item_id]
            self._decided[taken.item_id] = "yes" if approve else "no"
            while len(self._decided) > MAX_TOMBSTONES:
                self._decided.popitem(last=False)
        if not approve:
            if taken.job is not None and self._jobs is not None:
                self._jobs.settle(taken.job, "declined")
            log_activity("setup", "declined")
            return Answered(Outcome.DECLINED, "Nothing was changed.")
        try:
            line = taken.apply()
        except Exception as exc:  # taken but not made: never a Yes
            _LOG.warning("a held setup change was not applied (%s)", type(exc).__name__)
            log_activity("setup", "not_applied")
            return Refusal.NOT_APPLIED
        log_activity("setup", "applied")
        return Answered(Outcome.DONE, line)


class _Desk(Protocol):
    def items(self, ctx: TrustedContext, now: datetime) -> tuple[HeldRow, ...]: ...
    def for_code(
        self, ctx: TrustedContext, item_id: str, digest: str, now: datetime
    ) -> Lookup | Refusal: ...
    def lookup(self, ctx: TrustedContext, item_id: str, now: datetime) -> Lookup: ...
    def answer(
        self,
        ctx: TrustedContext,
        item_id: str,
        *,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        proof: Any,
        now: datetime,
    ) -> Answered | Refusal: ...


class SetupDesk:
    """The confirmation desk with the held setup changes beside its own items: what the
    confirmation routes list and decide. A setup item ID (`set_...`) goes to `SetupHolds`; every
    other ID to the desk, unchanged."""

    def __init__(self, holds: SetupHolds, desk: _Desk, session: str = "") -> None:
        self._holds = holds
        self._desk = desk
        self._session = session

    def for_session(self, key: str) -> SetupDesk:
        """The desk as one session sees it: a held setup change is visible to, and decided by,
        only the session that asked for it (a paired phone's signed write is never that one)."""
        return SetupDesk(self._holds, self._desk, key)

    def items(self, ctx: TrustedContext, now: datetime) -> tuple[HeldRow, ...]:
        return (*self._desk.items(ctx, now), *self._holds.items(now, self._session))

    def lookup(self, ctx: TrustedContext, item_id: str, now: datetime) -> Lookup:
        if item_id.startswith(HOLD_PREFIX):
            return self._holds.lookup(item_id, now, self._session)
        return self._desk.lookup(ctx, item_id, now)

    def for_code(
        self, ctx: TrustedContext, item_id: str, digest: str, now: datetime
    ) -> Lookup | Refusal:
        if not item_id.startswith(HOLD_PREFIX):
            return self._desk.for_code(ctx, item_id, digest, now)
        found = self._holds.lookup(item_id, now, self._session)
        match found.state:
            case LookupState.UNKNOWN:
                return Refusal.UNKNOWN
            case LookupState.DECIDED:
                return Refusal.ALREADY_DECIDED
            case LookupState.EXPIRED:
                return Refusal.EXPIRED
            case LookupState.LIVE:
                pass
        return found if _same(found.digest, digest) else Refusal.STALE

    def answer(
        self,
        ctx: TrustedContext,
        item_id: str,
        *,
        digest: str,
        approve: bool,
        interface: OwnerInterface,
        proof: Any,
        now: datetime,
    ) -> Answered | Refusal:
        if item_id.startswith(HOLD_PREFIX):
            return self._holds.answer(
                item_id,
                digest=digest,
                approve=approve,
                interface=interface,
                proof=proof,
                now=now,
                owner=self._session,
            )
        return self._desk.answer(
            ctx, item_id, digest=digest, approve=approve, interface=interface, proof=proof, now=now
        )


# --- the routes ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SetupDeps:
    """What the setup routes need. `holds` is also the one `SetupDesk` wraps, so a change held here
    is decided by the confirmation routes; without a desk (`confirmable=False` at wiring) a change
    that must be confirmed answers `no_confirmations`."""

    ports: SetupPorts
    clock: Clock
    jobs: Jobs
    holds: SetupHolds
    browser: BrowserSetup | None = None  # the watched sites (AD-42); None: their routes are off


def setup_deps(ports: SetupPorts, clock: Clock, browser: BrowserSetup | None = None) -> SetupDeps:
    jobs = Jobs(clock)
    return SetupDeps(
        ports=ports, clock=clock, jobs=jobs, holds=SetupHolds(clock, jobs), browser=browser
    )


def _fields(
    raw: bytes, required: frozenset[str] = frozenset(), optional: frozenset[str] = frozenset()
) -> dict[str, object] | None:
    """The body when it is one JSON object with every required field and nothing unknown."""
    document = load_object(raw)
    if document is None or not required <= set(document) <= required | optional:
        return None
    return document


def _text(value: object, limit: int = MAX_FIELD_CHARS) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        return None
    return value


def _strings(value: object, limit: int) -> list[str] | None:
    if not isinstance(value, list) or len(value) > limit:
        return None
    out = [_text(item, MAX_PATH_CHARS) for item in value]
    return None if any(item is None for item in out) else [item for item in out if item]


def _env_lines(value: object) -> list[str] | None:
    """`{NAME: value}` as the `NAME=value` lines `john mcp add --env` takes, else None."""
    if not isinstance(value, dict) or len(value) > MAX_ARGS:
        return None
    lines = [f"{k}={v}" for k, v in value.items() if _text(k, 64) and isinstance(v, str)]
    if len(lines) != len(value) or not all(_text(line, MAX_PATH_CHARS) for line in lines):
        return None
    return lines


def secret_name_ok(name: str) -> bool:
    """`telegram_token`, `claude_key`, `tavily_key` or `mcp:<server>:<VAR>` (server: lower-case
    letters, digits, `_` and `-`; variable: upper-case letters, digits and `_`, not starting with a
    digit)."""
    if name in SECRET_NAMES:
        return True
    head, _, rest = name.partition(":")
    server, _, variable = rest.partition(":")
    return (
        head == "mcp"
        and 0 < len(server) <= 40
        and set(server) <= _LOWER
        and 0 < len(variable) <= 64
        and set(variable) <= _UPPER
        and not variable[0].isdigit()
    )


def _is_share(path: str) -> bool:
    """A network share (`\\\\host\\x`, `//host/x`): opening it would send the PC's credentials to
    a host the owner never named here."""
    return path.startswith(("\\\\", "//"))


def _confirmation(item_id: str) -> Response:
    """`202 {confirmation_id}`: the app opens the existing card for it. A confirmed update's job
    is not named: the app reads `GET update` again after the card."""
    return json_response(202, json_document({"schema": 1, "confirmation_id": item_id}))


def _job(job_id: str) -> Response:
    return json_response(202, json_document({"schema": 1, "job_id": job_id}))


def _ok(body: Mapping[str, object]) -> Response:
    return json_response(200, json_document({"schema": 1, **body}))


def _word(provider: object) -> str:
    """The contract's word for a `PA_MODEL_PROVIDER` value."""
    return "anthropic" if provider == HOSTED_PROVIDER else "local"


def _flag(body: Mapping[str, object], name: str) -> bool | None:
    """An optional boolean field: its value, False when absent, None when it is not a boolean."""
    value = body.get(name, False)
    return value if isinstance(value, bool) else None


@dataclass(frozen=True, slots=True)
class SetupGate:
    """The checks every setup route makes: a loopback app session, its budget, the body's shape,
    and a port call in a worker thread with typed failures as fixed refusals. Shared with the
    browser routes (`pa.appserver.setup_browser`)."""

    sessions: Sessions
    rates: SessionRates
    blocking: BlockingRunner
    clock: Clock

    def desktop(self, request: Request) -> str | Response:
        """The session key of a loopback app session, else the fixed refusal. The guard already
        refused the network listener; this is the second check, on the session."""
        token = bearer_token(header_values(request.scope, b"authorization"))
        info = self.sessions.info(token)
        if token is None or info is None:
            return error_response(401, "signin")
        if info.origin is not SessionOrigin.LOOPBACK or info.interface is not OwnerInterface.APP:
            return error_response(403, "desktop_only")
        return session_key(token)

    async def posted(
        self,
        request: Request,
        required: frozenset[str] = frozenset(),
        optional: frozenset[str] = frozenset(),
    ) -> tuple[str, dict[str, object]] | Response:
        """The session key and the body of a `POST`, after the session, its budget and the body's
        shape. A route with no fields takes an empty body or `{}`."""
        found = self.desktop(request)
        if isinstance(found, Response):
            return found
        token = bearer_token(header_values(request.scope, b"authorization")) or ""
        if self.rates.exceeded(token, self.clock.now()):
            return error_response(429, "session_rate")
        raw = await request.body()
        if not raw.strip() and not required:
            return found, {}
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind != "application/json":
            return error_response(415, "type")
        body = _fields(raw, required, optional)
        if body is None:
            return error_response(400, "bad_body")
        return found, body

    async def call(self, fn: Callable[[], Any]) -> Any:
        """One port call in a worker thread; a typed failure becomes a fixed refusal."""
        try:
            return await self.blocking(fn)
        except PaError as exc:
            if exc.category in _REFUSED:
                return error_response(409, "setup_failed")
            return error_response(503, "failed")
        except Exception as exc:
            _LOG.warning("a setup step failed (%s)", type(exc).__name__)
            return error_response(503, "failed")


def setup_routes(
    *,
    deps: SetupDeps | None,
    sessions: Sessions,
    blocking: BlockingRunner,
    rates: SessionRates,
    confirmable: bool,
) -> list[Route]:
    """The routes, or none without `deps` (no setup in this process)."""
    if deps is None:
        return []
    from pa.appserver.setup_browser import browser_routes  # it imports this module

    d, ports = deps, deps.ports

    gate = SetupGate(sessions, rates, blocking, d.clock)
    desktop, posted, call = gate.desktop, gate.posted, gate.call
    # An update replaces the files on disk; this process keeps the old modules, so it must not
    # restart itself in place afterwards. `last_check` answers while the update's git runs.
    updated = [False]
    last_check: list[dict[str, object]] = []

    def start_job(owner: str, kind: str, work: Work) -> Response:
        started = d.jobs.start(owner, kind, work)
        if started is None:
            return error_response(409, "job_running")
        log_activity("setup", "job_started", source=kind)
        return _job(started)

    def hold(
        owner: str,
        kind: str,
        arguments: Mapping[str, object],
        preview: Sequence[Part],
        apply: Callable[[], str],
        job: str | None = None,
    ) -> Response:
        item_id, _ = d.holds.hold(owner, kind, arguments, preview, apply, job)
        return _confirmation(item_id)

    # --- onboarding, doctor, jobs ---

    async def onboarding(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        rows = await call(ports.onboarding)
        if isinstance(rows, Response):
            return rows
        sections: list[dict[str, object]] = []
        waiting = False  # an earlier required section is not done: later ones are blocked
        for row in rows:
            name = str(row.get("name"))
            done = bool(row.get("done"))
            state = "done" if done else "blocked" if waiting else "todo"
            sections.append(
                {
                    "name": name,
                    "title": row.get("title") or name,
                    "state": state,
                    "next": None if done else row.get("next_action"),
                    "run": name in RUNNABLE_SECTIONS,
                    "route": SECTION_ROUTES.get(name),
                }
            )
            waiting = waiting or (not done and bool(row.get("required")) and name != "next")
        return _ok({"sections": sections})

    async def run_section(request: Request) -> Response:
        section: str = request.path_params["section"]
        started = await posted(request)
        if isinstance(started, Response):
            return started
        owner, _ = started
        if section not in RUNNABLE_SECTIONS and section not in SECTION_ROUTES:
            return error_response(404, "not_found")
        if section not in RUNNABLE_SECTIONS:
            return error_response(409, "use_setup_route")

        def work(out: JobOutput) -> dict[str, object]:
            code = ports.run_section(section, out.line)
            return {"ok": code == 0, "exit": code}

        return start_job(owner, f"onboard_{section}", work)

    async def doctor(request: Request) -> Response:
        started = await posted(request, optional=frozenset({"load"}))
        if isinstance(started, Response):
            return started
        owner, body = started
        load = _flag(body, "load")
        if load is None:
            return error_response(400, "bad_body")
        return start_job(owner, "doctor", lambda out: ports.doctor(load, out.line))

    async def job(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        job_id: str = request.path_params["job_id"]
        view = d.jobs.view(found, job_id) if id_ok(job_id) else None
        if view is None:
            return error_response(404, "job_not_found")
        return json_response(200, json_document(view))

    # --- Google ---

    async def google_client(request: Request) -> Response:
        started = await posted(request, frozenset({"path"}))
        if isinstance(started, Response):
            return started
        path = _text(started[1]["path"], MAX_PATH_CHARS)
        if path is None or _is_share(path):
            return error_response(400, "bad_body")
        tail = await call(lambda: ports.google_client(path))
        if isinstance(tail, Response):
            return tail
        log_activity("setup", "google_client")
        return _ok({"stored": True})

    async def google_consent(request: Request) -> Response:
        started = await posted(request, optional=frozenset({"replace_account"}))
        if isinstance(started, Response):
            return started
        owner, body = started
        replace = _flag(body, "replace_account")
        if replace is None:
            return error_response(400, "bad_body")
        return start_job(
            owner, "google_consent", lambda out: ports.google_consent(replace, out.line)
        )

    # --- WhatsApp ---

    async def whatsapp_pair(request: Request) -> Response:
        started = await posted(request)
        if isinstance(started, Response):
            return started

        def work(out: JobOutput) -> dict[str, object]:
            code = ports.whatsapp_pair(out.line, out.qr)
            return {"ok": code == 0, "linked": code == 0}

        return start_job(started[0], "whatsapp_pair", work)

    async def whatsapp_chats(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        rows = await call(ports.whatsapp_chats)
        return rows if isinstance(rows, Response) else _ok({"chats": rows})

    async def whatsapp_chat(request: Request) -> Response:
        chat: str = request.path_params["chat"]
        started = await posted(request, frozenset({"excluded"}), frozenset({"forget"}))
        if isinstance(started, Response):
            return started
        if not id_ok(chat):
            return error_response(404, "not_found")
        body = started[1]
        excluded, forget = body["excluded"], _flag(body, "forget")
        if not isinstance(excluded, bool) or forget is None or (forget and not excluded):
            return error_response(400, "bad_body")
        if not forget:
            row = await call(lambda: ports.whatsapp_exclude(chat, excluded))
            return row if isinstance(row, Response) else _ok({"excluded": excluded})
        if not confirmable:
            return error_response(503, "no_confirmations")
        row = await call(lambda: ports.whatsapp_chat(chat))
        if isinstance(row, Response):
            return row
        shown = str(row.get("id", chat)) + (f" ({row['name']})" if row.get("name") else "")
        preview = [
            fixed_part("Stop reading this WhatsApp chat and erase what was read from it: "),
            quoted_part(shown, Origin.THIRD_PARTY),
        ]
        ref = str(row.get("id", chat))
        return hold(
            started[0], "whatsapp_erase", {"chat": ref}, preview, lambda: ports.whatsapp_erase(ref)
        )

    # --- Telegram ---

    async def telegram_pairing(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        listing = await call(ports.telegram_pairing)
        return listing if isinstance(listing, Response) else _ok(listing)

    async def telegram_approve(request: Request) -> Response:
        code = request.path_params["code"].strip().upper()
        started = await posted(request, optional=frozenset({"replace"}))
        if isinstance(started, Response):
            return started
        if not 0 < len(code) <= 12 or not set(code) <= _CODE:
            return error_response(404, "not_found")
        replace = _flag(started[1], "replace")
        if replace is None:
            return error_response(400, "bad_body")
        if not confirmable:
            return error_response(503, "no_confirmations")
        found = await call(lambda: ports.telegram_request(code))
        if isinstance(found, Response):
            return found
        if replace or found.get("bound_other"):
            # The running assistant keeps the owner it read at start: replacing one is the
            # terminal's, with `john run` stopped (`john pairing approve <code> --replace`).
            return error_response(409, "pairing_replace")
        preview = [
            fixed_part("Let this Telegram account control John AI: "),
            quoted_part(str(found.get("name", "")), Origin.THIRD_PARTY),
            fixed_part(" through " + str(found.get("bot") or "your bot")),
        ]
        return hold(
            started[0],
            "telegram_approve",
            {"code": code},
            preview,
            lambda: ports.telegram_approve(code),
        )

    # --- secrets and MCP ---

    def replace_claude_key(owner: str, value: str) -> Response:
        """Replacing a key that bills the owner is a held change. The new value lives only in this
        closure (never in the card, the digest or a log) until it is stored; then it is dropped."""
        cell = [value]

        def apply() -> str:
            try:
                ports.store_secret("claude_key", cell[0])
            finally:
                cell.clear()
            return "The Claude key was replaced."

        preview = [fixed_part("Replace the stored Claude key with the one you just typed.")]
        return hold(owner, "claude_key_replace", {}, preview, apply)

    async def store_secret(request: Request) -> Response:
        name: str = request.path_params["name"]
        started = await posted(request, frozenset({"value"}))
        if isinstance(started, Response):
            return started
        if not secret_name_ok(name):
            return error_response(404, "not_found")
        value = started[1]["value"]
        if not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_SECRET_CHARS:
            return error_response(400, "bad_body")
        clean = value.strip()
        if name == "claude_key":
            current = await call(ports.settings_view)
            if isinstance(current, Response):
                return current
            if current.get("claude_key_stored") is True:
                if not confirmable:
                    return error_response(503, "no_confirmations")
                return replace_claude_key(started[0], clean)
        stored = await call(lambda: ports.store_secret(name, clean))
        if isinstance(stored, Response):
            return stored
        log_activity("setup", "secret_stored", source=name.split(":", 1)[0])
        return _ok({"stored": True})

    async def mcp_add(request: Request) -> Response:
        started = await posted(
            request, frozenset({"name", "command"}), frozenset({"env", "secret_env"})
        )
        if isinstance(started, Response):
            return started
        body = started[1]
        name = _text(body["name"], 40)
        argv = _strings(body["command"], MAX_ARGS)
        env = _env_lines(body.get("env", {}))
        secret_env = _strings(body.get("secret_env", []), MAX_ARGS)
        if name is None or not argv or env is None or secret_env is None:
            return error_response(400, "bad_body")
        if not confirmable:
            return error_response(503, "no_confirmations")
        plan = await call(lambda: ports.mcp_plan(name, argv, env, secret_env))
        if isinstance(plan, Response):
            return plan
        preview = [
            fixed_part(f"Add the MCP server {name}. John AI will start this program: "),
            quoted_part(str(plan.get("command", "")), Origin.OWNER),
            fixed_part(" in the folder "),
            quoted_part(str(plan.get("folder", "")), Origin.OWNER),
        ]
        if env:
            preview += [fixed_part(" with the settings "), quoted_part(" ".join(env), Origin.OWNER)]
        if secret_env:
            preview.append(fixed_part(" and the stored secrets " + ", ".join(secret_env)))
        if plan.get("unpinned"):
            preview.append(fixed_part(". It can change without John AI noticing (no version)"))
        preview.append(fixed_part(". It runs with your Windows account's rights."))
        arguments = {"name": name, "command": argv, "env": env, "secret_env": secret_env}
        return hold(
            started[0],
            "mcp_add",
            arguments,
            preview,
            lambda: ports.mcp_add(name, argv, env, secret_env),
        )

    # --- settings ---

    async def get_settings(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        current = await call(ports.settings_view)
        if isinstance(current, Response):
            return current
        disclosure = await call(ports.hosted_disclosure)
        if isinstance(disclosure, Response):
            return disclosure
        saved, active = _word(current.get("provider")), _word(current.get("active_provider"))
        return _ok(
            {
                "home_airport": current.get("home_airport"),
                "provider": saved,
                "active_provider": active,
                "restart_needed": saved != active,
                "model": current.get("model"),
                "claude_key_stored": current.get("claude_key_stored") is True,
                "hosted_disclosure": "\n\n".join(disclosure),
            }
        )

    async def post_settings(request: Request) -> Response:
        started = await posted(request, optional=frozenset({"home_airport", "provider"}))
        if isinstance(started, Response):
            return started
        body = started[1]
        if not body:
            return error_response(400, "bad_body")
        code: str | None = None
        if "home_airport" in body:
            code = _text(body["home_airport"], 4)
            if code is None or not set(code.upper()) <= _CODE:
                return error_response(400, "bad_body")
        provider = body.get("provider")
        if provider is not None and provider not in PROVIDERS:
            return error_response(400, "bad_body")
        if provider == HOSTED_PROVIDER and not confirmable:
            return error_response(503, "no_confirmations")
        if code is not None:
            airport = code.upper()
            done = await call(lambda: ports.set_home_airport(airport))
            if isinstance(done, Response):
                return done
        restart = False
        if provider == "local":  # back to the local model only narrows: no code
            done = await call(lambda: ports.set_provider(LOCAL_PROVIDER))
            if isinstance(done, Response):
                return done
            restart = bool(done)
        if provider != HOSTED_PROVIDER:
            # `restart_needed` only when the saved provider waits for a restart (APP-7c).
            return _ok({"saved": True, "restart_needed": True} if restart else {"saved": True})
        current = await call(ports.settings_view)
        if isinstance(current, Response):
            return current
        if current.get("claude_key_stored") is not True:
            return error_response(409, "claude_key_first")
        disclosure = await call(ports.hosted_disclosure)
        if isinstance(disclosure, Response):
            return disclosure
        preview = [fixed_part(paragraph + " ") for paragraph in disclosure]
        preview.append(fixed_part("Switch John AI's model to the Claude API."))

        def switch() -> str:
            # A running turn keeps its model: the switch takes effect at the restart (AD-34).
            if ports.set_provider(HOSTED_PROVIDER):
                return "Saved. Restart John AI to use the Claude API."
            return "Saved. John AI already uses the Claude API."

        return hold(started[0], "model_provider", {"provider": HOSTED_PROVIDER}, preview, switch)

    async def restart(request: Request) -> Response:
        started = await posted(request)
        if isinstance(started, Response):
            return started
        if updated[0]:
            return error_response(409, "restart_after_update")
        if not confirmable:
            return error_response(503, "no_confirmations")
        preview = [
            fixed_part(
                "Restart John AI now. Work in progress gets its grace period, then John AI stops "
                "and starts again with the saved settings. This app stays signed in."
            )
        ]

        def apply() -> str:
            if updated[0]:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "john was updated")
            if d.jobs.running():  # one started after the preview: taken, but not made
                raise PaError(ErrorCategory.PERMISSION_DENIED, "a setup job is running")
            ports.restart()
            return "John AI is restarting."

        if d.jobs.running():
            # Its thread would be cut off by the stop and its work (a backup, a browser sign-in)
            # left half done, so the owner waits for it first.
            return error_response(409, "restart_job_running")

        return hold(started[0], "restart", {}, preview, apply)

    # --- sources ---

    async def recheck_mail(request: Request) -> Response:
        started = await posted(request)
        if isinstance(started, Response):
            return started
        return start_job(started[0], "recheck_mail", lambda out: ports.recheck_mail(out.line))

    async def disconnect(request: Request) -> Response:
        source: str = request.path_params["source"]
        started = await posted(request, optional=frozenset({"remove_google_signin"}))
        if isinstance(started, Response):
            return started
        if source not in DISCONNECTABLE:
            return error_response(404, "not_found")
        remove = _flag(started[1], "remove_google_signin")
        if remove is None or (remove and source not in GOOGLE_SOURCES):
            return error_response(400, "bad_body")
        if not confirmable:
            return error_response(503, "no_confirmations")
        if not remove:
            # The desk's own `source_disconnect` item: the same one `/tools disconnect` makes.
            proposed = await call(lambda: ports.disconnect(source))
            return proposed if isinstance(proposed, Response) else _confirmation(proposed[0])
        preview = [
            fixed_part("Disconnect "),
            fixed_part("Gmail" if source == "gmail" else "Google Calendar"),
            fixed_part(
                ", and remove the stored Google sign-in once Gmail and Google Calendar are both "
                "disconnected. Connecting again needs the browser."
            ),
        ]
        return hold(
            started[0],
            "disconnect_signin",
            {"source": source},
            preview,
            lambda: ports.disconnect_and_sign_out(source),
        )

    # --- the Windows service ---

    async def service(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        status = await call(ports.service_status)
        return status if isinstance(status, Response) else _ok(status)

    async def service_change(request: Request) -> Response:
        action: str = request.path_params["action"]
        started = await posted(request)
        if isinstance(started, Response):
            return started
        if action not in {"install", "uninstall"}:
            return error_response(404, "not_found")
        if not confirmable:
            return error_response(503, "no_confirmations")
        if action == "uninstall":
            preview = [fixed_part("Stop starting John AI when you sign in to Windows.")]
            return hold(started[0], "service_uninstall", {}, preview, ports.service_uninstall)
        command = await call(ports.service_plan)
        if isinstance(command, Response):
            return command
        preview = [
            fixed_part(
                "Start John AI about 30 seconds after you sign in to Windows, as you (never as "
                "administrator, no password stored), with: "
            ),
            quoted_part(command, Origin.OWNER),
        ]
        return hold(
            started[0], "service_install", {"command": command}, preview, ports.service_install
        )

    # --- backups, update, memory ---

    async def backup(request: Request) -> Response:
        started = await posted(request)
        if isinstance(started, Response):
            return started
        return start_job(started[0], "backup", lambda out: ports.backup_create(out.line))

    async def backup_verify(request: Request) -> Response:
        started = await posted(request, frozenset({"path"}))
        if isinstance(started, Response):
            return started
        path = _text(started[1]["path"], MAX_PATH_CHARS)
        if path is None or _is_share(path):
            return error_response(400, "bad_body")
        return start_job(
            started[0], "backup_verify", lambda out: ports.backup_verify(path, out.line)
        )

    async def update_check(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        if "update" in d.jobs.running():  # a second git beside the update's fetch can lock it
            if not last_check:
                return error_response(409, "job_running")
            result = last_check[0]
        else:
            result = await call(ports.update_check)
            if isinstance(result, Response):
                return result
            last_check[:] = [result]
        return _ok({"current": result.get("current"), "available": result.get("available")})

    def applied(result: dict[str, object]) -> dict[str, object]:
        if result.get("updated"):
            updated[0] = True
        return result

    async def update(request: Request) -> Response:
        started = await posted(request)
        if isinstance(started, Response):
            return started
        owner = started[0]
        if not confirmable:
            return error_response(503, "no_confirmations")
        plan = await call(ports.update_check)
        if isinstance(plan, Response):
            return plan
        if not plan.get("ok", True) or not plan.get("available"):
            return error_response(409, "setup_failed")  # refused, or nothing newer to install
        job_id = d.jobs.reserve(
            owner,
            "update",
            lambda out: applied(ports.update_apply(out.line)),
            d.clock.now() + HOLD_TTL,
        )
        if job_id is None:
            return error_response(409, "job_running")
        preview = [
            fixed_part("Update John AI to the newest version of the branch it follows: "),
            quoted_part(str(plan.get("branch") or ""), Origin.OWNER),
            fixed_part(f", from {plan.get('current')} to {plan.get('available')}. "),
            fixed_part("Restart John AI afterwards to finish."),
        ]

        def apply() -> str:
            if not d.jobs.begin(job_id):
                raise PaError(ErrorCategory.STALE_REVISION, "the update job is gone")
            return "The update has started."

        return hold(
            started[0], "update", {"available": plan.get("available")}, preview, apply, job_id
        )

    async def memory_export(request: Request) -> Response:
        found = desktop(request)
        if isinstance(found, Response):
            return found
        text = await call(ports.memory_export)
        if isinstance(text, Response):
            return text
        log_activity("setup", "memory_export")
        return Response(
            text.encode("utf-8"),
            status_code=200,
            media_type="text/markdown; charset=utf-8",
            headers={"content-disposition": 'attachment; filename="john-ai-memory.md"'},
        )

    p = SETUP_PREFIX
    return [
        Route(f"{p}/onboarding", onboarding, methods=["GET"]),
        Route(f"{p}/onboarding/{{section}}", run_section, methods=["POST"]),
        Route(f"{p}/doctor", doctor, methods=["POST"]),
        Route(f"{p}/jobs/{{job_id}}", job, methods=["GET"]),
        Route(f"{p}/google/client", google_client, methods=["POST"]),
        Route(f"{p}/google/consent", google_consent, methods=["POST"]),
        Route(f"{p}/whatsapp/pair", whatsapp_pair, methods=["POST"]),
        Route(f"{p}/whatsapp/chats", whatsapp_chats, methods=["GET"]),
        Route(f"{p}/whatsapp/chats/{{chat}}", whatsapp_chat, methods=["POST"]),
        Route(f"{p}/telegram/pairing", telegram_pairing, methods=["GET"]),
        Route(f"{p}/telegram/pairing/{{code}}", telegram_approve, methods=["POST"]),
        Route(f"{p}/secrets/{{name}}", store_secret, methods=["POST"]),
        Route(f"{p}/mcp", mcp_add, methods=["POST"]),
        Route(f"{p}/settings", get_settings, methods=["GET"]),
        Route(f"{p}/settings", post_settings, methods=["POST"]),
        Route(f"{p}/sources/recheck-mail", recheck_mail, methods=["POST"]),
        Route(f"{p}/sources/{{source}}/disconnect", disconnect, methods=["POST"]),
        Route(f"{p}/service", service, methods=["GET"]),
        Route(f"{p}/service/{{action}}", service_change, methods=["POST"]),
        Route(f"{p}/backup", backup, methods=["POST"]),
        Route(f"{p}/backup/verify", backup_verify, methods=["POST"]),
        Route(f"{p}/update", update_check, methods=["GET"]),
        Route(f"{p}/update", update, methods=["POST"]),
        Route(f"{p}/memory/export", memory_export, methods=["GET"]),
        Route(f"{p}/restart", restart, methods=["POST"]),
        *browser_routes(d, gate, confirmable=confirmable),
    ]


__all__ = [
    "SETUP_PREFIX",
    "Jobs",
    "SetupDeps",
    "SetupDesk",
    "SetupGate",
    "SetupHolds",
    "SetupPorts",
    "secret_name_ok",
    "setup_deps",
    "setup_routes",
]
