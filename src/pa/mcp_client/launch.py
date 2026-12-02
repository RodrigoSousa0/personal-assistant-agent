"""The launch gate: what the owner typed becomes one pinned command, or a refusal (AD-29 5.2.2).

Only the owner adds a server, and only from the shell, so the argv arrives already split the way
the owner typed it. This module never builds a shell string and never runs anything: it judges the
argv (shells, inline code, a program that does not exist), resolves the program to an absolute
path, pins the SHA-256 of the program and of the first script file named in the arguments, and
builds the child's environment. The model never reaches it; it has no capability to choose a
program, a path or a URL.

A refusal is a code (`LaunchRefusal.code`) and the word that caused it. The sentences the owner
reads are written once, in `pa.mcp_client.commands`, so a test can pin the exact copy.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from pa.core.results import ErrorCategory, PaError

__all__ = [
    "FORBIDDEN_ENV_PREFIXES",
    "INLINE_CODE_FLAGS",
    "SHELLS",
    "LaunchPlan",
    "LaunchRefusal",
    "check_env_name",
    "check_server_name",
    "child_environment",
    "file_sha256",
    "pins_match",
    "plan_launch",
]

NAME_RULE = re.compile(r"[a-z][a-z0-9-]{1,23}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
# A name that looks like a secret may not go through `--env`, which stores plain text.
SECRET_LOOKING = re.compile(r"TOKEN|SECRET|PASSWORD|KEY", re.IGNORECASE)

SHELLS = frozenset({"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "dash", "wsl"})
SCRIPT_SUFFIXES = frozenset({".bat", ".cmd", ".ps1"})
# The file whose hash is pinned is the first argument with one of these suffixes, not the first
# file of any kind (`--env-file cfg.env` is a file, and not the code).
CODE_SUFFIXES = frozenset({".py", ".js", ".mjs", ".ts"})
# Compared case-insensitively: PowerShell spells its flags in any case.
INLINE_CODE_FLAGS = frozenset({"-c", "-e", "--eval", "-command", "-encodedcommand", "/c", "/k"})
# Also matched by prefix, because the code may be attached to the flag: `-cprint(1)`, `-enc x`,
# `--eval=...`. A single-dash flag starting with c or e is refused (so is Java's `-cp`); the
# slash forms stay exact, since `/config` is an ordinary absolute path on Unix.
# Launchers that fetch code each time they start. `pipx` only does it for `run`.
DOWNLOADING_LAUNCHERS = frozenset({"npx", "uvx", "bunx"})
_PINNED_VERSION = re.compile(r".+(?:@|==)\d+(?:\.\d+)+(?:[-+.][0-9A-Za-z.+-]*)?")

# Names the child never gets from the owner, however they are spelled: John AI's own settings,
# proxies, certificate overrides and the credentials of the services it talks to.
FORBIDDEN_ENV_PREFIXES = ("PA_", "JOHN_", "OLLAMA", "GOOGLE", "TELEGRAM", "WHATSAPP", "TAVILY")
FORBIDDEN_ENV_NAMES = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "FTP_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "GIT_SSL_CAINFO",
        "PATH",
        "PATHEXT",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "NODE_OPTIONS",
        # Loader and startup hooks of the interpreters: code that runs before the server's own.
        "NODE_PATH",
        "PYTHONUSERBASE",
        "PYTHONINSPECT",
        "JAVA_TOOL_OPTIONS",
        "RUBYOPT",
        "PERL5OPT",
        "PERL5LIB",
        "CLASSPATH",
        "BASH_ENV",
        "COMSPEC",
    }
)


class LaunchRefusal(Exception):
    """The launch was refused. `code` is one of: `shell`, `inline_code`, `script_target`,
    `not_found`, `cwd_program`, `empty`. `word` is the program or flag involved (typed by the
    owner)."""

    def __init__(self, code: str, word: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.word = word


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    """The pinned launch: everything that is shown back to the owner and stored."""

    program: str  # absolute path
    args: tuple[str, ...]  # a script argument is stored as an absolute path
    program_sha256: str
    script_path: str | None
    script_sha256: str | None
    unpinned_launcher: str | None  # `npx`, `uvx` ... without an exact version, else None


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 16), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


# Words `john mcp` and `/mcp` use as verbs, and the built-in server's names: a server with one of
# them as its name could not be shown or switched by name.
RESERVED_NAMES = frozenset(
    [
        "add",
        "enable",
        "disable",
        "on",
        "off",
        "review",
        "try",
        "forget",
        "context",
        "pa-context-v1",
        # Chat skills that ship with John AI: `skill view <name>` would read the shipped one, so a
        # server of that name could never be offered in the chat (D11.7f).
        "web-search",
        "flight-search",
    ]
)


def check_server_name(name: str) -> bool:
    return NAME_RULE.fullmatch(name) is not None and name not in RESERVED_NAMES


def check_env_name(name: str) -> bool:
    return ENV_NAME.fullmatch(name) is not None


def forbidden_env_name(name: str) -> bool:
    upper = name.upper()
    return (
        upper in FORBIDDEN_ENV_NAMES
        or upper.endswith("_PROXY")
        or upper.startswith(("LD_", "DYLD_"))
        or any(upper.startswith(prefix) for prefix in FORBIDDEN_ENV_PREFIXES)
    )


def _stem(program: str) -> str:
    """`C:\\Windows\\System32\\cmd.EXE` and `/bin/bash` give `cmd` and `bash`. Both separators:
    a Windows path is a plain string on any platform."""
    return PureWindowsPath(program.replace("/", "\\")).stem.lower()


def _suffix(value: str) -> str:
    return PureWindowsPath(value.replace("/", "\\")).suffix.lower()


def _inline_flag(arg: str) -> bool:
    low = arg.lower()
    return (
        low in INLINE_CODE_FLAGS
        or low.startswith("--eval")
        or (low.startswith(("-c", "-e")) and not low.startswith("--"))
    )


def _unpinned(stem: str, args: Sequence[str], script: str | None) -> str | None:
    """The program when code runs that its own hash does not cover: a launcher that downloads
    without an exact version, `uv run` / `--with` (dependencies resolved at start), or any
    program with arguments but no code file to pin (`python -m pkg`)."""
    if stem == "pipx":
        if "run" not in args:
            return None
    elif stem not in DOWNLOADING_LAUNCHERS:
        if stem == "uv":
            return stem if "run" in args or "--with" in args else None
        return stem if script is None and args else None
    return (
        None if any(_PINNED_VERSION.fullmatch(a) for a in args if not a.startswith("-")) else stem
    )


def plan_launch(
    argv: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> LaunchPlan:
    """Judge the typed argv and pin it, or raise `LaunchRefusal`. Nothing is started.

    The first existing argument with a code suffix is the script (`python server.py`): its SHA-256
    is pinned. Every existing-file argument is stored absolute, because the child runs in its own
    folder and a relative path would name another file there than the one that was hashed."""
    if not argv or not argv[0]:
        raise LaunchRefusal("empty")
    typed, *args = argv
    stem = _stem(typed)
    if stem in SHELLS:
        raise LaunchRefusal("shell", stem)
    for arg in args:
        if _inline_flag(arg):
            raise LaunchRefusal("inline_code", arg)
        if not arg.startswith("-") and _stem(arg) in SHELLS:
            raise LaunchRefusal("shell", _stem(arg))  # `conhost.exe powershell.exe ...`
    if _suffix(typed) in SCRIPT_SUFFIXES:
        raise LaunchRefusal("script_target", typed)
    found = which(typed)
    if (
        found is not None
        and "/" not in typed
        and "\\" not in typed
        and Path(found).absolute().parent == Path.cwd().absolute()
    ):
        # Windows looks in the current folder first: a planted `python.exe` there would win.
        raise LaunchRefusal("cwd_program", typed)
    if found is not None and _suffix(found) in SCRIPT_SUFFIXES:
        # `which("npx")` answers `npx.CMD` on Windows: a shell script by its resolved name.
        raise LaunchRefusal("script_target", found)
    if found is None or not Path(found).is_file():
        raise LaunchRefusal("not_found", typed)
    program = str(Path(found).absolute())

    script: str | None = None
    stored: list[str] = []
    for arg in args:
        if not arg.startswith("-") and Path(arg).is_file():
            if _suffix(arg) in SCRIPT_SUFFIXES:
                raise LaunchRefusal("script_target", arg)
            absolute = str(Path(arg).absolute())
            if script is None and _suffix(arg) in CODE_SUFFIXES:
                script = absolute
            stored.append(absolute)
        else:
            stored.append(arg)
    return LaunchPlan(
        program=program,
        args=tuple(stored),
        program_sha256=file_sha256(program),
        script_path=script,
        script_sha256=None if script is None else file_sha256(script),
        unpinned_launcher=_unpinned(stem, args, script),
    )


def pins_match(
    program: str, program_sha256: str, script_path: str | None, script_sha256: str | None
) -> bool:
    """True while the program (and its script) are the files the owner confirmed. A file that
    cannot be read counts as changed: nothing starts on a guess."""
    try:
        if file_sha256(program) != program_sha256:
            return False
        if script_path is not None and file_sha256(script_path) != script_sha256:
            return False
    except OSError:
        return False
    return True


def child_environment(plain: Mapping[str, str], secrets: Mapping[str, str]) -> dict[str, str]:
    """What is added to the SDK's default inherited list (`DEFAULT_INHERITED_ENV_VARS`, which the
    SDK itself merges under this): `PYTHONUTF8=1`, the owner's named values and the secrets read
    from the keyring. A forbidden name is refused here as well as at `add`, so a database row
    edited by hand cannot smuggle one in."""
    env: dict[str, str] = {"PYTHONUTF8": "1"}
    for name, value in {**plain, **secrets}.items():
        if not check_env_name(name) or forbidden_env_name(name):
            raise PaError(ErrorCategory.INVALID_INPUT, "an environment name is not allowed")
        env[name] = value
    return env
