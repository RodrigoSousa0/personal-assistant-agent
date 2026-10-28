"""Environment doctor: `pa doctor` checks the local setup before any agent run.

The model checks enforce architecture rule H-1: the agent model must run with the
context size it was built for, fully on the GPU, without other models resident.
A model can silently fall back to a 4k context or partial CPU offload, so this is
checked against the running server rather than assumed.
"""

from __future__ import annotations

import ipaddress
import re
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from pa.core.models import RuntimeMode
from pa.ops.config import Settings
from pa.ops.engine import owner_timezone_profile, sqlite_profile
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


def check_timezone() -> Check:
    tz = owner_timezone_profile()
    if not tz.available:
        return Check(
            "time zone",
            Status.FAIL,
            f"{tz.key} not found ({tz.source}); run `uv sync` to install tzdata",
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


def check_ollama_host(settings: Settings) -> Check:
    host = urlsplit(settings.ollama_url).hostname or ""
    if host == "localhost":
        loopback = True
    else:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if loopback:
        return Check("ollama host", Status.OK, f"{settings.ollama_url} (loopback)")
    return Check(
        "ollama host",
        Status.FAIL,
        f"{settings.ollama_url} is not loopback; personal data must not leave the machine",
    )


FIXTURE_NOT_NEEDED = "not needed in fixture mode"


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
            Check("secret store", Status.OK, FIXTURE_NOT_NEEDED),
            Check("storage", Status.OK, FIXTURE_NOT_NEEDED),
        ]
    report = guard.admit(settings)
    secret = report.get(AdmissionCheckName.SECRET_STORE)
    secret_check = Check(
        "secret store",
        Status.OK if secret.passed else Status.FAIL,
        secret.reason if secret.passed else f"secret store: {secret.reason}",
    )
    others = [c for c in report.checks if c.name is not AdmissionCheckName.SECRET_STORE]
    bad = [c for c in others if not c.passed]
    if bad:
        storage = Check("storage", Status.FAIL, "; ".join(f"{c.name}: {c.reason}" for c in bad))
    else:
        storage = Check("storage", Status.OK, "all storage checks passed")
    return [mode, secret_check, storage]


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


def check_ollama(settings: Settings, client: httpx.Client, *, load: bool) -> list[Check]:
    try:
        version = client.get("/api/version").raise_for_status().json()["version"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return [
            Check("ollama server", Status.FAIL, f"not reachable at {settings.ollama_url}: {exc}")
        ]
    checks = [Check("ollama server", Status.OK, f"version {version}")]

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
                "loaded context", Status.SKIP, "run `pa doctor --load` to check the running model"
            )
        )
        return checks
    try:
        checks.extend(_loaded_checks(settings, client))
    except (httpx.HTTPError, ValueError) as exc:
        checks.append(Check("loaded model", Status.FAIL, f"loading failed: {exc}"))
    return checks


def run_checks(
    settings: Settings,
    *,
    load: bool = False,
    repo_root: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    guard: StorageGuard | None = None,
) -> list[Check]:
    root = repo_root or find_repo_root()
    checks = [
        check_python(),
        check_timezone(),
        check_sqlite(),
        check_data_dir(settings, root),
    ]
    checks.extend(check_admission(settings, guard or StorageGuard.production(repo_root=root)))
    host = check_ollama_host(settings)
    checks.append(host)
    if host.status is Status.FAIL:
        return attach_fixes(checks, settings)
    with httpx.Client(
        base_url=settings.ollama_url, timeout=REQUEST_TIMEOUT_S, transport=transport
    ) as client:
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
    "python": "`uv python install 3.12`\n`uv sync --locked`",
    "time zone": "`uv sync --locked` installs the time-zone data.",
    "sqlite": "Use the Python that uv installs: `uv python install 3.12`",
    "data dir": "Set PA_DATA_DIR in your settings file to a folder outside the repository.",
    "secret store": (
        "Sign in as a normal Windows user. The Credential Manager must store and read back a "
        "secret."
    ),
    "storage": (
        "Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR to a folder on an "
        "encrypted drive."
    ),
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
        if check.status in {Status.FAIL, Status.WARN} and template is not None:
            fix = template.format(model=settings.agent_model, others=_stop_lines(check.detail))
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
