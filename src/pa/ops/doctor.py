"""Environment doctor: `pa doctor` checks the local setup before any agent run.

The model checks enforce architecture rule H-1: the agent model must run with the
context size it was built for, fully on the GPU, without other models resident.
A model can silently fall back to a 4k context or partial CPU offload, so this is
checked against the running server rather than assumed.
"""

from __future__ import annotations

import ipaddress
import re
import sqlite3
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from pa.connectors.google_auth import (
    GRANTED_SCOPES_KEY,
    REFRESH_TOKEN_KEY,
    calendar_writes_granted,
    scopes_of,
)
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PROVIDER,
    ConnectionState,
    RuntimeMode,
)
from pa.core.results import PaError
from pa.ops.config import (
    HOSTED_KEY_NAME,
    HOSTED_MODEL_HOST,
    ModelProvider,
    RetrievalProfile,
    Settings,
)
from pa.ops.engine import owner_timezone_profile, sqlite_profile
from pa.ops.install import (
    InstallHost,
    InstallIssue,
    inspect_install,
    install_command,
    owner_command,
)
from pa.ops.secrets import SecretStore, secret_store_platform
from pa.ops.service import ServiceError, ServiceHost, read_status
from pa.ops.setup_steps import fix_copy
from pa.ops.storage import AdmissionCheckName, StorageGuard, find_repo_root

LOAD_TIMEOUT_S = 180.0
REQUEST_TIMEOUT_S = 10.0


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: Status
    detail: str
    # What to do about a failure or warning, filled in by `attach_fixes`. Lines are separated by
    # "\n"; text between backticks is a command to type (rendered by `john doctor`).
    fix: str | None = None


def check_python() -> Check:
    major, minor, micro = sys.version_info[:3]
    status = Status.OK if (major, minor) == (3, 12) else Status.FAIL
    return Check("python", status, f"{major}.{minor}.{micro} (project pins 3.12)")


def check_token_calibration(settings: Settings, *, reset: bool = False) -> Check:
    """The token estimator's persisted factors (AD-30 section 4): 1.0 each unless the machine
    learned that a script costs more than the starting weights say. Counts only; `reset` deletes
    the file, which is the way back from a calibration that went too high."""
    from pa.agents.tokens import Calibration, calibration_file

    path = calibration_file(settings.data_dir)
    stored = Calibration()
    stored.bind(path)
    if reset:
        removed = stored.forget_stored()
        return Check(
            "token calibration",
            Status.OK,
            "reset to the starting weights" if removed else "already at the starting weights",
        )
    raised = {name: value for name, value in stored.snapshot().items() if value > 1.0}
    if not raised:
        return Check("token calibration", Status.OK, "starting weights (every factor 1.0)")
    shown = ", ".join(f"{name} {value:.2f}" for name, value in sorted(raised.items()))
    return Check(
        "token calibration",
        Status.WARN,
        f"estimates raised by calibration: {shown}",
        "Prompts estimate larger than the starting weights say.\n"
        "`john doctor --reset-calibration` goes back to them.",
    )


def check_timezone() -> Check:
    tz = owner_timezone_profile()
    if not tz.available:
        return Check(
            "time zone",
            Status.FAIL,
            f"{tz.key} not found ({tz.source}); reinstalling John AI restores the time-zone data",
        )
    if not tz.dst_transition_ok:
        return Check(
            "time zone", Status.FAIL, f"{tz.key} has wrong 25 Oct 2026 DST data ({tz.source})"
        )
    return Check("time zone", Status.OK, f"{tz.key}, 25 Oct 2026 DST change correct ({tz.source})")


def check_sqlite() -> Check:
    db = sqlite_profile()
    missing = [
        name
        for name, present in (("FTS5", db.fts5), ("WAL", db.wal), ("foreign keys", db.foreign_keys))
        if not present
    ]
    if missing:
        return Check("sqlite", Status.FAIL, f"{db.version} lacks {', '.join(missing)}")
    if not db.wal_reset_fix:
        return Check(
            "sqlite",
            Status.WARN,
            f"{db.version} lacks the WAL-reset fix (3.51.3+, 3.50.7, 3.44.6): "
            "synthetic data only until the engine is replaced",
        )
    return Check("sqlite", Status.OK, f"{db.version}, FTS5, WAL, foreign keys, WAL-reset fix")


def check_data_dir(settings: Settings, repo_root: Path | None) -> Check:
    data_dir = settings.data_dir.expanduser().resolve()
    if repo_root is not None:
        root = repo_root.resolve()
        if data_dir == root or root in data_dir.parents:
            return Check(
                "data dir",
                Status.FAIL,
                f"{data_dir} is inside the repository; personal data must stay outside it",
            )
    return Check("data dir", Status.OK, str(data_dir))


def display_url(url: str) -> str:
    """The address as an owner may see it: scheme, host and port, never the userinfo a URL in the
    settings may carry (the `user:password@` part before the host)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"  # an IPv6 literal keeps its brackets
    try:
        port = parts.port
    except ValueError:
        port = None
    shown = f"{host}:{port}" if port is not None else host
    return f"{parts.scheme}://{shown}{parts.path}" if host else "(no address)"


def scrub_url(text: str, url: str) -> str:
    """`text` with the userinfo of `url` removed, for an error text that quotes the address."""
    userinfo = urlsplit(url).netloc.rpartition("@")[0]
    return text.replace(f"{userinfo}@", "") if userinfo else text


def check_ollama_host(settings: Settings) -> Check:
    host = urlsplit(settings.ollama_url).hostname or ""
    shown = display_url(settings.ollama_url)
    hosted = settings.model_provider is ModelProvider.ANTHROPIC
    if host == "localhost":
        loopback = True
    else:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if loopback:
        return Check("ollama host", Status.OK, f"{shown} (loopback)")
    # With the Claude API the prompts already go to api.anthropic.com; what an Ollama on another
    # machine would receive is the text of a search, so that is what the sentence names.
    consequence = (
        "search text must not leave this computer"
        if hosted
        else "personal data must not leave the machine"
    )
    return Check("ollama host", Status.FAIL, f"{shown} is not loopback; {consequence}")


# The lexical copies of the context database. Each is an external-content FTS5 table over a
# canonical table, so it is disposable: `rebuild` re-derives it from what the content table holds
# (erased text is already gone from there). `conversation_turns_fts` exists only once the
# conversation store does.
FTS_TABLES = ("evidence_fts", "retrieval_chunks_fts", "conversation_turns_fts")


def _fts_drift(conn: sqlite3.Connection, table: str) -> str | None:
    """None when the index agrees with its content table, else a content-free reason."""
    try:
        # rank=1 also compares the index with the content table; the plain form only checks
        # the index against itself. The table name comes from FTS_TABLES, never from input.
        conn.execute(f"INSERT INTO {table}({table}, rank) VALUES('integrity-check', 1)")
    except sqlite3.DatabaseError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise
        return "index and its content table disagree"
    return None


def check_schema(db_path: Path | None) -> Check | None:
    """Is the database behind this code (John AI was updated, the running copy not restarted)?

    Reads the version through the raw `connect()`, which never migrates; the upgrade belongs to
    `john run` (DR1c). None when there is no database or it cannot be read (the next checks say
    so); a failure carries the restart sentence as its fix."""
    if db_path is None or not db_path.is_file():
        return None
    from pa.db.connection import (
        SUPPORTED_SCHEMA_VERSION,
        UPDATE_RESTART_TEXT,
        connect,
        schema_version,
    )

    try:
        conn = connect(db_path)
        try:
            found = schema_version(conn)
        finally:
            conn.close()
    except (PaError, sqlite3.Error):
        return None
    if 0 < found < SUPPORTED_SCHEMA_VERSION:
        return Check(
            "database upgrade",
            Status.FAIL,
            "the database is older than this version of John AI",
            UPDATE_RESTART_TEXT,
        )
    return Check("database upgrade", Status.OK, "the database is up to date")


def check_backups(settings: Settings) -> Check:
    """Can John AI take the backup an upgrade needs (the folder is outside the repository and
    writable) and is the newest sidecar readable? `UPDATE_BACKUP_TEXT` sends the owner here."""
    from pa.ops.backup import BackupRecord, ensure_outside_repository, list_backups, sidecar_path

    try:
        folder = ensure_outside_repository(settings.data_dir / "backups")
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".doctor-write-test"
        probe.write_bytes(b"x")
        probe.unlink()
        found = list_backups(folder)
        if found:
            BackupRecord.from_json(sidecar_path(found[-1]).read_text(encoding="utf-8"))
    except PaError as exc:
        return Check("backups", Status.FAIL, exc.failure.message)
    except (OSError, ValueError) as exc:
        return Check("backups", Status.FAIL, f"the backups folder cannot be used ({exc})")
    return Check("backups", Status.OK, f"{len(found)} backup(s); the folder is writable")


LOCAL_OWNER_FIX = (
    "John AI cannot change that row itself. Stop `john run`, restore the database from the latest "
    "backup, and the row is made again at the next question."
)


def check_local_owner(db_path: Path | None) -> Check:
    """The local owner connection (H1a-2): the identity every app and terminal question is stored
    on. Absent is fine (code creates it at the first question); present it must be the active
    `local_owner` row, or the app and the terminal cannot ask. Whether Telegram is paired is only
    information here, never a failure: an owner may live without it. Reads rows only."""
    name = "app and terminal"
    if db_path is None or not db_path.is_file():
        return Check(name, Status.SKIP, "no database yet")
    from pa.db.connection import connect

    try:
        conn = connect(db_path)
        try:
            rows = conn.execute(
                "SELECT connection_id, provider, state FROM connections"
                " WHERE connection_id = ? OR provider IN (?, 'telegram')",
                (LOCAL_OWNER_CONNECTION_ID, LOCAL_OWNER_PROVIDER),
            ).fetchall()
        finally:
            conn.close()
    except (PaError, sqlite3.Error):
        return Check(name, Status.WARN, "database busy; not checked (is `john run` active?)")
    active = ConnectionState.ACTIVE.value
    paired = any(r["provider"] == "telegram" and r["state"] == active for r in rows)
    telegram = "Telegram: paired" if paired else "Telegram: not paired"
    local = [r for r in rows if r["connection_id"] == LOCAL_OWNER_CONNECTION_ID]
    others = [r for r in rows if r["provider"] == LOCAL_OWNER_PROVIDER and r not in local]
    if not local and not others:
        return Check(
            name, Status.OK, f"app and terminal can ask (set up at the first question); {telegram}"
        )
    if others or not local:
        return Check(
            name,
            Status.FAIL,
            f"another connection uses the local owner provider; {telegram}",
            LOCAL_OWNER_FIX,
        )
    row = local[0]
    if row["provider"] != LOCAL_OWNER_PROVIDER:
        return Check(
            name,
            Status.FAIL,
            f"the local owner connection id belongs to another provider; {telegram}",
            LOCAL_OWNER_FIX,
        )
    if row["state"] != active:
        return Check(
            name,
            Status.FAIL,
            f"the local owner connection is {row['state']}, so the app and terminal cannot ask; "
            f"{telegram}",
            LOCAL_OWNER_FIX,
        )
    return Check(name, Status.OK, f"app and terminal can ask; {telegram}")


def check_fts(db_path: Path | None, *, fix: bool = False) -> list[Check]:
    """FTS5 integrity of the lexical indexes, with `fix` rebuilding a drifted one.

    A drifted index silently loses or invents search hits, and erased text could stay findable
    through it, so a disagreement is a failure with its repair named. The repair never detaches a
    trigger or skips an index: it rebuilds the copy from its content table under the instance
    lock, so it is refused while `pa run` owns the database.
    """
    if db_path is None or not db_path.is_file():
        return [Check("search indexes", Status.SKIP, "no database yet")]
    from pa.db.connection import connect

    try:
        conn = connect(db_path)
    except (PaError, sqlite3.Error) as exc:
        return [Check("search indexes", Status.FAIL, f"cannot open the database: {exc}")]
    checks: list[Check] = []
    try:
        present = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if row[0] in FTS_TABLES
        }
        for table in (t for t in FTS_TABLES if t in present):
            name = f"index {table}"
            try:
                reason = _fts_drift(conn, table)
            except sqlite3.OperationalError:
                checks.append(
                    Check(name, Status.WARN, "database busy; not checked (is `john run` active?)")
                )
                continue
            if reason is None:
                checks.append(Check(name, Status.OK, "consistent"))
            elif not fix:
                checks.append(
                    Check(name, Status.FAIL, f"{reason}; run `john doctor --fix` to rebuild it")
                )
            else:
                checks.append(_rebuild(conn, db_path, table))
    finally:
        conn.close()
    return checks or [Check("search indexes", Status.SKIP, "no full-text index in this database")]


def _rebuild(conn: sqlite3.Connection, db_path: Path, table: str) -> Check:
    from pa.ops.backup import instance_lock

    name = f"index {table}"
    try:
        with instance_lock(db_path):
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(f"INSERT INTO {table}({table}) VALUES('rebuild')")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            repaired = _fts_drift(conn, table) is None
    except PaError as exc:
        return Check(name, Status.FAIL, exc.failure.message)
    except sqlite3.Error as exc:
        return Check(name, Status.FAIL, f"rebuild failed: {exc}")
    if repaired:
        return Check(name, Status.OK, "rebuilt from its content table")
    return Check(name, Status.FAIL, "still inconsistent after a rebuild")


FIXTURE_NOT_NEEDED = "not needed in fixture mode"
# Off Windows the checks still pass in fixture mode, but `john onboard instance` keeps the erasure
# key in the Windows Credential Manager, so the row says so instead of promising nothing is needed.
FIXTURE_OFF_WINDOWS = (
    "not read in fixture mode; creating an instance needs the Windows Credential Manager"
)


def check_mcp_servers(db_path: Path | None) -> Check | None:
    """Each MCP server the owner added: is its program (and script) still the file that was
    confirmed? None when there is no database or no server. A changed or missing file is a
    warning, not a failure: the server simply does not start until `john mcp review`. Reads the
    registry only; nothing is started."""
    if db_path is None or not db_path.is_file():
        return None
    from pa.db.connection import connect
    from pa.mcp_client.launch import pins_match

    try:
        conn = connect(db_path)
        try:
            rows = conn.execute(
                "SELECT name, program, program_sha256, script_path, script_sha256, state"
                " FROM mcp_servers ORDER BY name"
            ).fetchall()
        finally:
            conn.close()
    except (PaError, sqlite3.Error):
        return None
    if not rows:
        return None
    bad = [
        r["name"]
        for r in rows
        if r["state"] != "ready"
        or not pins_match(r["program"], r["program_sha256"], r["script_path"], r["script_sha256"])
    ]
    if bad:
        return Check(
            "MCP servers",
            Status.WARN,
            f"{', '.join(bad)}: the program changed or is missing; it does not start until "
            "you review it",
            f"`john mcp review {bad[0]}`",
        )
    return Check("MCP servers", Status.OK, f"{len(rows)} added by you; each program unchanged")


def check_calendar_changes(secrets: SecretStore) -> Check:
    """Can John AI change the calendar, when the owner asks and then approves (D4.15)?

    A WARN (never a FAIL): reading works without it, so the assistant is usable, and the one thing
    to do is a consent. Only the stored scopes are read; no token and no request."""
    try:
        if secrets.get(REFRESH_TOKEN_KEY) is None:
            return Check("calendar changes", Status.SKIP, "no Google consent yet")
        granted = scopes_of(secrets.get(GRANTED_SCOPES_KEY)) or set()
    except PaError:
        return Check("calendar changes", Status.SKIP, "the secret store could not be read")
    if calendar_writes_granted(granted):
        return Check("calendar changes", Status.OK, "enabled")
    return Check("calendar changes", Status.WARN, "needs consent")


def check_home_airport(settings: Settings) -> Check | None:
    """A configured home airport that flight search cannot start from. A WARN, with the command
    that fixes it; no row at all while the setting is fine or unset."""
    problem = settings.home_airport_problem
    if problem is None:
        return None
    return Check("home airport", Status.WARN, problem)


def check_autostart(host: ServiceHost | None = None) -> Check | None:
    """Is John AI set to start when you sign in (D11.3c)? Windows only: elsewhere there is nothing
    to check, so there is no row. Not installed is a choice, not a problem, so it is a skip (never
    a warning); only an installed task that cannot work is a warning. One read-only
    `schtasks /Query`, no account name and no path in the detail."""
    host = host or ServiceHost()
    if not host.supported:
        return None
    try:
        status = read_status(host)
    except ServiceError:
        return Check("autostart", Status.SKIP, "could not be read")
    if not status.installed:
        return Check("autostart", Status.SKIP, "not installed")
    if status.ours is not True:
        # A task of that name that John AI did not create (or whose definition could not be
        # recognised) is never reported as a working autostart, and is never touched.
        return Check(
            "autostart",
            Status.WARN,
            "a task named John AI is there, but John AI did not create it",
            "Rename or remove that task in the Windows Task Scheduler. John AI will not touch it.\n"
            "Then run `john service install`.",
        )
    if status.enabled is False:
        return Check("autostart", Status.WARN, "installed, but turned off")
    if status.target_exists is False:
        return Check("autostart", Status.WARN, "installed, but the program it starts is missing")
    return Check("autostart", Status.OK, "installed")


def check_installed(host: InstallHost | None = None) -> Check:
    """Is `john` the command the installer put on this computer (D11.5)? `john` on the PATH is the
    installer's shim, the environment runs Python 3.12, `install.json` exists, and the installed
    copy is the commit the checkout is at. Always a warning, never a failure: a checkout run with
    a developer's own tools is a legitimate way to run John AI, it just cannot update itself.
    One fix line, the installer to run (or `john update` when the checkout moved on)."""
    host = host or InstallHost()
    installer = install_command(windows=host.windows)
    health = inspect_install(host)
    name = "installed command"
    rerun = f"Run `{installer}` from the folder you cloned."
    short = (health.installed or "")[:7]
    match health.issue:
        case None:
            return Check(name, Status.OK, f"installed from {short or 'a checkout'}")
        case InstallIssue.NOT_INSTALLED:
            return Check(
                name,
                Status.WARN,
                "john was not set up by the installer, so it cannot update",
                rerun,
            )
        case InstallIssue.SHIM_MISSING:
            return Check(name, Status.WARN, "the john command file is missing", rerun)
        case InstallIssue.NOT_ON_PATH:
            return Check(
                name,
                Status.WARN,
                "john is not on your PATH in this window",
                f"Open a new terminal window: the PATH only changes in new ones.\n"
                f"If john is still not found, run `{installer}`.",
            )
        case InstallIssue.OTHER_JOHN:
            return Check(name, Status.WARN, "the john on your PATH is not the installed one", rerun)
        case InstallIssue.WRONG_PYTHON:
            return Check(
                name,
                Status.WARN,
                f"John AI's environment uses Python {health.python or 'of another version'}, "
                "not 3.12",
                rerun,
            )
        case InstallIssue.SOURCE_GONE:
            return Check(
                name,
                Status.WARN,
                "the folder John AI was installed from is gone",
                f"Clone John AI again, then run `{installer}` there.",
            )
        case InstallIssue.BEHIND_SOURCE:
            return Check(
                name,
                Status.WARN,
                f"installed from {short}, but the folder is at {(health.source or '')[:7]}",
                f"Run `{owner_command('update')}` to install the version you have.",
            )
    raise AssertionError(health.issue)  # pragma: no cover - the cases above are every issue


def check_mode(settings: Settings) -> Check:
    if settings.mode is RuntimeMode.FIXTURE:
        return Check(
            "mode",
            Status.OK,
            f"fixture (synthetic data only, database under {settings.fixture_dir})",
        )
    return Check("mode", Status.OK, "personal (admitted only if the checks below pass)")


def check_admission(settings: Settings, guard: StorageGuard) -> list[Check]:
    """Mode, secret store and storage checks. Fixture mode runs no probe and opens no secret."""
    mode = check_mode(settings)
    if settings.mode is RuntimeMode.FIXTURE:
        return [
            mode,
            Check(
                "secret store",
                Status.OK,
                FIXTURE_NOT_NEEDED if secret_store_platform() else FIXTURE_OFF_WINDOWS,
            ),
            Check("storage", Status.OK, FIXTURE_NOT_NEEDED),
        ]
    report = guard.admit(settings)
    secret = report.get(AdmissionCheckName.SECRET_STORE)
    secret_check = Check(
        "secret store",
        Status.OK if secret.passed else Status.FAIL,
        secret.reason,
    )
    others = [c for c in report.checks if c.name is not AdmissionCheckName.SECRET_STORE]
    bad = [c for c in others if not c.passed]
    if bad:
        detail = "; ".join(f"{c.name}: {c.reason}" for c in bad)
        storage = Check("storage", Status.FAIL, detail)
    else:
        storage = Check("storage", Status.OK, "all storage checks passed")
    return [mode, secret_check, storage]


# One remedy per storage check, so the fix names what actually failed (a too-old SQLite is not a
# disk-encryption problem). Lower case without a full stop: `john onboard` adds ", then run ...".
STORAGE_REMEDIES: dict[AdmissionCheckName, str] = {
    AdmissionCheckName.DATA_DIR: "set PA_DATA_DIR to a folder outside the repository",
    AdmissionCheckName.SQLITE_ENGINE: "install a newer Python 3.12 (its SQLite is too old), then "
    "run {installer} again",
    AdmissionCheckName.VOLUME_ENCRYPTION: "turn on BitLocker or Windows device encryption, or set "
    "PA_DATA_DIR to a folder on an encrypted drive",
    AdmissionCheckName.DIRECTORY_ACCESS: "keep the data folder readable by your account only "
    "(docs/setup.md section 9), or set PA_DATA_DIR to a new folder",
    AdmissionCheckName.RETENTION_SMOKE: "run the check again; if it keeps failing, the database "
    "engine cannot erase message text, so do not use personal mode on this computer",
}


def storage_remedy(failed: Iterable[AdmissionCheckName]) -> str:
    installer = install_command(windows=sys.platform == "win32")
    return "; ".join(STORAGE_REMEDIES[name].format(installer=installer) for name in failed)


def storage_remedy_for(detail: str) -> str:
    """The remedy for a storage row's "<check>: <reason>; ..." detail; encryption when the
    detail names no known check, as before the checks were told apart."""
    named = [n for n in AdmissionCheckName if f"{n.value}:" in detail]
    return storage_remedy(named or [AdmissionCheckName.VOLUME_ENCRYPTION])


def parse_num_ctx(parameters: str) -> int | None:
    """Read `num_ctx` from the parameter block that /api/show returns."""
    for line in parameters.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "num_ctx":
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def _model_checks(settings: Settings, show: dict[str, Any]) -> list[Check]:
    checks: list[Check] = []
    num_ctx = parse_num_ctx(str(show.get("parameters", "")))
    if num_ctx == settings.agent_num_ctx:
        checks.append(Check("model num_ctx", Status.OK, f"{num_ctx} (Modelfile)"))
    else:
        checks.append(
            Check(
                "model num_ctx",
                Status.FAIL,
                f"Modelfile sets {num_ctx}, expected {settings.agent_num_ctx}; "
                f"rebuild: ollama create {settings.agent_model} -f models/Modelfile",
            )
        )
    capabilities = [str(c) for c in show.get("capabilities", [])]
    if "tools" in capabilities:
        note = "tools"
        if "thinking" in capabilities:
            note += "; thinks by default, so set thinking per agent role"
        checks.append(Check("model capabilities", Status.OK, note))
    else:
        checks.append(Check("model capabilities", Status.FAIL, f"no tool calling: {capabilities}"))
    return checks


def _loaded_checks(settings: Settings, client: httpx.Client) -> list[Check]:
    client.post(
        "/api/generate",
        json={"model": settings.agent_model, "prompt": "", "keep_alive": "5m"},
        timeout=LOAD_TIMEOUT_S,
    ).raise_for_status()
    running = client.get("/api/ps").raise_for_status().json().get("models", [])
    entry = next((m for m in running if m.get("name") == settings.agent_model), None)
    if entry is None:
        return [Check("loaded model", Status.FAIL, "model did not appear in /api/ps after loading")]

    checks: list[Check] = []
    context = entry.get("context_length")
    if context == settings.agent_num_ctx:
        checks.append(Check("loaded context", Status.OK, str(context)))
    else:
        checks.append(
            Check(
                "loaded context",
                Status.FAIL,
                f"running with {context}, expected {settings.agent_num_ctx}",
            )
        )

    size = int(entry.get("size", 0))
    vram = int(entry.get("size_vram", 0))
    share = vram / size if size else 0.0
    if share >= 1.0:
        checks.append(Check("gpu placement", Status.OK, f"100% GPU, {size / 1e9:.1f} GB"))
    else:
        checks.append(
            Check(
                "gpu placement",
                Status.FAIL,
                f"{share:.0%} GPU; CPU offload slows every run (free VRAM or lower num_ctx)",
            )
        )

    others = sorted(str(m.get("name")) for m in running if m.get("name") != settings.agent_model)
    if others:
        checks.append(
            Check(
                "resident models",
                Status.WARN,
                f"also loaded: {', '.join(others)}; keep one model on an 8 GB GPU",
            )
        )
    else:
        checks.append(Check("resident models", Status.OK, "agent model only"))
    return checks


def check_ollama_server(settings: Settings, client: httpx.Client) -> Check:
    try:
        version = client.get("/api/version").raise_for_status().json()["version"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        shown = display_url(settings.ollama_url)
        detail = scrub_url(str(exc), settings.ollama_url)
        return Check("ollama server", Status.FAIL, f"not reachable at {shown}: {detail}")
    return Check("ollama server", Status.OK, f"version {version}")


def check_ollama(settings: Settings, client: httpx.Client, *, load: bool) -> list[Check]:
    server = check_ollama_server(settings, client)
    if server.status is Status.FAIL:
        return [server]
    checks = [server]

    try:
        response = client.post("/api/show", json={"model": settings.agent_model})
        if response.status_code == 404:
            checks.append(
                Check(
                    "agent model",
                    Status.FAIL,
                    f"{settings.agent_model} not found; "
                    f"run: ollama create {settings.agent_model} -f models/Modelfile",
                )
            )
            return checks
        show = response.raise_for_status().json()
    except (httpx.HTTPError, ValueError) as exc:
        checks.append(Check("agent model", Status.FAIL, f"/api/show failed: {exc}"))
        return checks
    checks.append(Check("agent model", Status.OK, settings.agent_model))
    checks.extend(_model_checks(settings, show))

    if not load:
        checks.append(
            Check(
                "loaded context", Status.SKIP, "run `john doctor --load` to check the running model"
            )
        )
        return checks
    try:
        checks.extend(_loaded_checks(settings, client))
    except (httpx.HTTPError, ValueError) as exc:
        checks.append(Check("loaded model", Status.FAIL, f"loading failed: {exc}"))
    return checks


# --- the hosted provider (AD-34) ----------------------------------------------------------------

NOT_APPLICABLE_HOSTED = "not applicable: the Claude API runs the model"
# The checks about the local model. With the hosted provider they have nothing to look at.
LOCAL_MODEL_CHECKS = (
    "agent model",
    "model num_ctx",
    "model capabilities",
    "loaded context",
)

# AD-34 section 3.4, in words for the owner. The rule itself is the installed model profile
# (`unsupported_model_reason`); this only says what it comes to today.
ADMITTED_MODELS = (
    "Admitted: Haiku 5.5, Opus 5, Sonnet 5 and the 4.x models. "
    "Not admitted: Opus 5.5, Sonnet 5.5 and the Fable models."
)
HOSTED_ONBOARD = owner_command("onboard", "claude")


def format_usd_nano(nano: int) -> str:
    """US dollars from nano-dollars: two decimals, and an amount under one cent in four decimals
    (rounded up, like the estimate itself) so a few calls do not read as "$0.00"."""
    from pa.agents.hosted_usage import NANO_PER_CENT

    if nano <= 0:
        return "$0.00"
    if nano < NANO_PER_CENT:
        ten_thousandths = -(-nano // (NANO_PER_CENT // 100))  # 1/10,000 dollar, rounded up
        return f"$0.{ten_thousandths:04d}"
    cents = -(-nano // NANO_PER_CENT)
    return f"${cents // 100:,}.{cents % 100:02d}"


def stored_hosted_key(secrets: SecretStore | None) -> bool | None:
    """Is a key stored for the Claude API? None when the secret store cannot be read. The key
    itself is only compared with None, never kept."""
    if secrets is None:
        return None
    try:
        return secrets.get(HOSTED_KEY_NAME) is not None
    except PaError:
        return None


def hosted_model_problem(model: str) -> str | None:
    """Why the hosted model class would refuse this model ID, or None. The class is imported
    here, and only here, because importing it loads the provider's SDK."""
    from pa.agents.hosted_llm import unsupported_model_reason

    return unsupported_model_reason(model)


def check_hosted_model(settings: Settings, secrets: SecretStore | None) -> Check:
    """One check for the Claude API: the provider, the host and the model, and whether the key is
    stored and the model is one the harness can run. It makes no request: a key is not tested
    here, because a test would be a billable call (the first real call tells)."""
    where = f"provider anthropic, host {HOSTED_MODEL_HOST}, model {settings.claude_model}"
    problems: list[str] = []
    fixes: list[str] = []
    key = stored_hosted_key(secrets)
    if key is None:
        problems.append("the stored key could not be read")
        fixes.append("`john doctor` checks the secret store.")
    elif not key:
        problems.append("no key is stored")
        fixes.append(f"`{HOSTED_ONBOARD}` stores one.")
    reason = hosted_model_problem(settings.claude_model)
    if reason is not None:
        problems.append(f"this model cannot be used: {reason}")
        fixes.append(
            "Set PA_CLAUDE_MODEL to an admitted model such as claude-haiku-5-5. " + ADMITTED_MODELS
        )
    if problems:
        return Check(
            "hosted model", Status.FAIL, f"{where}: {'; '.join(problems)}", "\n".join(fixes)
        )
    return Check(
        "hosted model",
        Status.OK,
        f"{where}; key stored (not tested: this check sends nothing to the provider)",
    )


def check_hosted_usage(settings: Settings) -> Check | None:
    """The usage file the hosted model keeps. None while it is fine (the numbers are on
    `john status`); a damaged file is a failure because every call is refused until the owner
    deletes it. Read-only."""
    from pa.agents.hosted_usage import USAGE_FILE, month_summary
    from pa.core.clock import SystemClock

    summary = month_summary(
        settings.data_dir, SystemClock(), settings.claude_monthly_budget_usd_cents
    )
    if not summary.damaged:
        return None
    return Check(
        "hosted usage",
        Status.FAIL,
        f"{USAGE_FILE} in the data folder is unreadable, so every call is refused",
        f"Delete {USAGE_FILE} in the data folder to start this month's count again.",
    )


def hosted_not_applicable() -> list[Check]:
    return [Check(name, Status.SKIP, NOT_APPLICABLE_HOSTED) for name in LOCAL_MODEL_CHECKS]


LEXICAL_SKIP = "not needed: search is lexical (PA_RETRIEVAL_PROFILE=lexical)"
NOT_LOOPBACK_SKIP = "not asked: the Ollama address is not on this computer"


def _hosted_checks(
    settings: Settings,
    secrets: SecretStore | None,
    client: httpx.Client | None,
    *,
    skipped: str = LEXICAL_SKIP,
) -> list[Check]:
    """The model checks with the hosted provider: the Claude API check, the local-model checks as
    not applicable, and the search model (Ollama) only where the owner chose hybrid search. A
    lexical search needs no Ollama, so there is nothing to ask it and nothing to fail."""
    checks = [check_hosted_model(settings, secrets)]
    usage = check_hosted_usage(settings)
    if usage is not None:
        checks.append(usage)
    checks.extend(hosted_not_applicable())
    if client is None:
        checks.append(Check("ollama server", Status.SKIP, skipped))
    else:
        checks.append(check_ollama_server(settings, client))
    return checks


def run_checks(
    settings: Settings,
    *,
    load: bool = False,
    repo_root: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    guard: StorageGuard | None = None,
    db_path: Path | None = None,
    fix: bool = False,
    secrets: SecretStore | None = None,
    service: ServiceHost | None = None,
    install: InstallHost | None = None,
    reset_calibration: bool = False,
) -> list[Check]:
    root = repo_root or find_repo_root()
    checks = [
        check_python(),
        check_timezone(),
        check_sqlite(),
        check_data_dir(settings, root),
    ]
    admission = check_admission(settings, guard or StorageGuard.production(repo_root=root))
    checks.extend(admission)
    if any(c.status is Status.FAIL for c in admission):
        # The data directory was not admitted: do not open (or rebuild) a database on it.
        checks.append(Check("search indexes", Status.SKIP, "storage not admitted; not opened"))
    else:
        if db_path is None:
            from pa.ops.runtime import database_path

            db_path = database_path(settings)
        schema = check_schema(db_path)
        if schema is not None:
            checks.append(schema)
        checks.extend(check_fts(db_path, fix=fix))
        checks.append(check_local_owner(db_path))
        checks.append(check_backups(settings))
        mcp = check_mcp_servers(db_path)
        if mcp is not None:
            checks.append(mcp)
    if secrets is not None:
        checks.append(check_calendar_changes(secrets))
    checks.append(check_token_calibration(settings, reset=reset_calibration))
    airport = check_home_airport(settings)
    if airport is not None:
        checks.append(airport)
    autostart = check_autostart(service)
    if autostart is not None:
        checks.append(autostart)
    checks.append(check_installed(install))
    host = check_ollama_host(settings)
    checks.append(host)
    hosted = settings.model_provider is ModelProvider.ANTHROPIC
    lexical = settings.retrieval_profile is not RetrievalProfile.HYBRID
    if hosted and (host.status is Status.FAIL or lexical):
        # A refused address is its own row above. With hybrid search it is also why the server
        # was not asked, and saying "search is lexical" there would be false.
        why = LEXICAL_SKIP if lexical else NOT_LOOPBACK_SKIP
        checks.extend(_hosted_checks(settings, secrets, None, skipped=why))
        return attach_fixes(checks, settings)
    if host.status is Status.FAIL:
        return attach_fixes(checks, settings)
    # trust_env=False like every other client here: a proxy variable must not carry a request
    # meant for the loopback Ollama to another host.
    with httpx.Client(
        base_url=settings.ollama_url,
        timeout=REQUEST_TIMEOUT_S,
        transport=transport,
        trust_env=False,
    ) as client:
        if hosted:
            checks.extend(_hosted_checks(settings, secrets, client))
        else:
            checks.extend(check_ollama(settings, client, load=load))
    return attach_fixes(checks, settings)


def has_failures(checks: list[Check]) -> bool:
    return any(c.status is Status.FAIL for c in checks)


def format_report(checks: list[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = [f"[{c.status.value:>4}] {c.name:<{width}}  {c.detail}" for c in checks]
    failed = sum(c.status is Status.FAIL for c in checks)
    lines.append("")
    lines.append(f"{failed} failing check(s)" if failed else "environment ready")
    return "\n".join(lines)


# --- remedies (D11.2, comparison item 10) -----------------------------------------------------

BASE_MODEL = "qwen3.5:4b"  # the FROM line of models/Modelfile

_CREATE = "`ollama create {model} -f models/Modelfile`"
_FIXES: dict[str, str] = {
    "home airport": f"Run {fix_copy('travel')}: it asks for an airport John AI can search from.",
    "python": "John AI needs Python 3.12. Run `{installer}` again: it finds or installs it.",
    "time zone": "Run `{installer}` again: it reinstalls the time-zone data.",
    "sqlite": "Install a newer Python 3.12 (this one's SQLite is too old), then run `{installer}` "
    "again.",
    "data dir": "Set PA_DATA_DIR in your settings file to a folder outside the repository.",
    "secret store": (
        "Sign in as a normal Windows user. The Credential Manager must store and read back a "
        "secret."
    ),
    "calendar changes": (
        "Run `john google consent` and allow calendar changes. Until then John AI can still read "
        "your calendar."
    ),
    "autostart": "`john service install` sets it up again.",
    "ollama host": "Set PA_OLLAMA_URL to a local address such as http://127.0.0.1:11434.",
    "ollama server": "Start the Ollama app.",
    "agent model": "`ollama pull " + BASE_MODEL + "`\n" + _CREATE,
    "model num_ctx": _CREATE,
    "model capabilities": "Rebuild the model: " + _CREATE,
    "loaded model": "Start the Ollama app, then run `john doctor --load` again.",
    "loaded context": "Stop the model so it reloads with the right context: `ollama stop {model}`",
    "gpu placement": "Close other programs that use the GPU, then run `ollama stop {model}`",
    "resident models": "{others}",
}


def attach_fixes(checks: list[Check], settings: Settings) -> list[Check]:
    """Give every failing or warning check its fix, with the real model name filled in."""
    out: list[Check] = []
    for check in checks:
        template = _FIXES.get(check.name)
        if check.name == "storage":
            remedy = storage_remedy_for(check.detail)
            template = f"{remedy[:1].upper()}{remedy[1:]}."
        if (
            check.status in {Status.FAIL, Status.WARN}
            and template is not None
            and check.fix is None
        ):
            fix = template.format(
                model=settings.agent_model,
                others=_stop_lines(check.detail),
                installer=install_command(windows=sys.platform == "win32"),
            )
            check = Check(check.name, check.status, check.detail, fix)
        out.append(check)
    return out


def _stop_lines(detail: str) -> str:
    """One `ollama stop <name>` line per model named in "also loaded: a, b; keep one ...";
    the names come from the local Ollama and are kept only if they look like model names."""
    listed = detail.partition("also loaded:")[2].partition(";")[0]
    names = [n.strip() for n in listed.split(",") if re.fullmatch(r"[\w.:/-]{1,80}", n.strip())]
    return "\n".join(f"`ollama stop {n}`" for n in names) or "`ollama ps` lists them."


def numbered_issues(checks: list[Check]) -> list[tuple[int, Check]]:
    """The failing checks, numbered from 1 in the order they ran, so `john doctor` can say
    "fix the first one"."""
    return list(enumerate((c for c in checks if c.status is Status.FAIL), start=1))


def checks_to_json(checks: list[Check]) -> dict[str, object]:
    """The same structures as the text report, for `john doctor --json` (schema 1). Details are
    paths, versions and addresses: no message text and no secret."""
    issues = {c.name: n for n, c in numbered_issues(checks)}
    return {
        "schema": 1,
        "ok": not has_failures(checks),
        "problems": len(issues),
        "checks": [
            {
                "name": c.name,
                "status": c.status.value,
                "detail": c.detail,
                "fix": [] if c.fix is None else c.fix.replace("`", "").split("\n"),
                "number": issues.get(c.name),
            }
            for c in checks
        ],
    }
