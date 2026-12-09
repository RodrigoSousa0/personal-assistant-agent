"""The app server is loopback-only and owner-blind, with one write (AD-36, AD-38 H1a, H1b).

It reads, and its one store write is `ConversationLog.record_interface_question`, called from the
chat route that stores a question (every other change goes through the supervisor). The
confirmation routes (H1b-C) write nothing themselves: they call the desk
(`pa.channel.held_changes`), which lives outside the package because it writes, and the code store
(`pa.appserver.codes`), which holds codes in memory.

Structural checks over `src/pa/appserver/`: the route table is exactly the contract and every
route is behind the guard; the modules import no model, provider, shell or browser code; owner
identity, time and secrets come in through the injected handles; and no SQL of the app selects
an approval's payload, preview or nonce. A new route or module that breaks one of these fails here
before it has a reviewer. Path and `Host` checks may use string logic; no check here or there
reads natural language.
"""

from __future__ import annotations

import ast
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, Sessions
from pa.appserver.server import create_app
from pa.core import models as core_models
from pa.core.clock import VirtualClock

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "pa" / "appserver"
MODULES = {p.name: p for p in sorted(PACKAGE.glob("*.py"))}
PORT = 48765

READS = {
    "/api/v1/me",
    "/api/v1/status",
    "/api/v1/today",
    "/api/v1/tasks",
    "/api/v1/tasks/{task_id}",
    "/api/v1/tasks/{task_id}/trail",
    "/api/v1/inbox",
    "/api/v1/memory",
    "/api/v1/agents",
    "/api/v1/sources",
}
CHAT = {
    "/api/v1/chat/messages": {"POST"},
    "/api/v1/chat/turns": {"GET"},
    "/api/v1/chat/turns/{turn_id}": {"GET"},
}
# H1b-C and H1b-D: the confirmation routes and the approval routes.
CONFIRM = {
    "/api/v1/confirmations": {"GET"},
    "/api/v1/confirmations/{id}/code": {"POST"},
    "/api/v1/confirmations/{id}": {"POST"},
    "/api/v1/approvals/{action_id}": {"GET", "POST"},
    "/api/v1/approvals/{action_id}/code": {"POST"},
    "/api/v1/approvals/{action_id}/deny": {"POST"},
}


def parse(name: str) -> ast.Module:
    return ast.parse(MODULES[name].read_text(encoding="utf-8"))


def imported(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found |= {f"{node.module}.{a.name}" for a in node.names}
    return found


def build_app() -> object:
    clock = VirtualClock(datetime(2026, 11, 24, tzinfo=UTC))
    return create_app(
        deps=None,  # type: ignore[arg-type]  # routes are only listed and refused here
        logins=LoginCodes(Path("login.json"), clock),
        sessions=Sessions(clock),
        port=PORT,
    )


# --- X1: the route table is the contract, and the guard covers every route -----------------------


def test_the_route_table_is_exactly_the_documented_reads_the_session_and_the_static_catch_all() -> (
    None
):
    app = build_app()
    table: dict[str, set[str]] = {}
    for route in app.routes:  # type: ignore[attr-defined]
        assert isinstance(route, Route)
        table.setdefault(route.path, set()).update((route.methods or set()) - {"HEAD"})

    assert set(table) == READS | set(CHAT) | set(CONFIRM) | {"/api/v1/session", "/{path:path}"}
    for path in READS:
        assert table[path] == {"GET"}, path
    for path, methods in (CHAT | CONFIRM).items():
        assert table[path] == methods, path
    assert table["/api/v1/session"] == {"POST", "DELETE"}
    assert table["/{path:path}"] == {"GET"}  # the static files and the client routes


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_every_api_route_and_method_without_a_cookie_is_refused_by_the_guard(method: str) -> None:
    client = TestClient(
        build_app(),  # type: ignore[arg-type]
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )
    session_writes = {("POST", "/api/v1/session"), ("DELETE", "/api/v1/session")}
    for path in sorted(READS | set(CHAT) | set(CONFIRM) | {"/api/v1/session", "/api/v1/nope"}):
        concrete = (
            path.replace("{task_id}", "obl_x")
            .replace("{turn_id}", "turn_1")
            .replace("{id}", "cnf_x")
            .replace("{action_id}", "act_x")
        )
        response = client.request(method, concrete)
        if (method, concrete) in session_writes:
            assert response.status_code in {204, 401, 415}, (method, concrete)
        else:
            assert response.status_code == 401, (method, concrete)  # never a route, a 405 or a 200
            wrong_host = client.request(method, concrete, headers={"Host": "evil.example"})
            assert wrong_host.status_code == 421, (method, concrete)


def test_only_the_session_routes_and_the_chat_post_accept_anything_but_get() -> None:
    app = build_app()
    writers = {
        route.path
        for route in app.routes  # type: ignore[attr-defined]
        if isinstance(route, Route) and (route.methods or set()) - {"GET", "HEAD"}
    }

    assert writers == {
        "/api/v1/session",
        "/api/v1/chat/messages",
        "/api/v1/confirmations/{id}/code",
        "/api/v1/confirmations/{id}",
        "/api/v1/approvals/{action_id}",
        "/api/v1/approvals/{action_id}/code",
        "/api/v1/approvals/{action_id}/deny",
    }


# --- structure of the package --------------------------------------------------------------------

FORBIDDEN_IMPORTS = (
    "pydantic_ai",
    "httpx",
    "requests",
    "subprocess",
    "webbrowser",
    "keyring",
    "pickle",
    "yaml",
    "re",
    "pa.actions",
    "pa.ops.secrets",
    "pa.mcp_client",
    "pa.web",
    "pa.browser",
    "pa.workflows",
)
# Allowed exceptions, each with its reason.
ALLOWED = {
    "pa.connectors.whatsapp": "auth.py: `write_private`, the data folder's private-file helper",
    "pa.agents.fact_keys": "views.py: the name of the saved-language key, no model code",
    "pa.agents.prepared_offers": "views.py: `stored_offers`, a read of stored options, no model",
}


# Modules that may import `socket`, each with its reason.
SOCKET_USERS = {
    "server.py": "binds the one loopback listening socket",
    "discovery.py": "the host name and the packed IPv4 address of the mDNS record, no socket",
}

# Third-party packages beyond the web stack, each allowed in one named file only.
THIRD_PARTY_BY_FILE = {
    "zeroconf": "discovery.py",  # the mDNS announcement of the phone listener (AD-36)
}


# A forbidden module may still be imported for one named symbol, in one named file, and for
# nothing else (AD-38 E4): the exception is keyed by (file, module) and lists the symbols.
SYMBOL_EXCEPTIONS: dict[tuple[str, str], frozenset[str]] = {
    ("codes.py", "pa.actions.approvals"): frozenset({"InterfaceCodeProof", "ProofVia"}),
    ("approve.py", "pa.actions.approvals"): frozenset({"ApprovalService"}),
}


def import_pairs(tree: ast.Module) -> list[tuple[str, str | None]]:
    """Every import as (module, symbol): `import x.y` is ("x.y", None), `from x import a` is
    ("x", "a")."""
    pairs: list[tuple[str, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            pairs += [(a.name, None) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            pairs += [(node.module, a.name) for a in node.names]
    return pairs


def test_the_package_imports_no_model_provider_shell_browser_or_secret_code() -> None:
    for name, path in MODULES.items():
        bad = [
            (module, symbol)
            for module, symbol in import_pairs(parse(name))
            if any(module == f or module.startswith(f + ".") for f in FORBIDDEN_IMPORTS)
            and (symbol is None or symbol not in SYMBOL_EXCEPTIONS.get((name, module), ()))
        ]
        assert not bad, f"{name} imports {bad}"
        for module in imported(parse(name)):
            if module.startswith(("pa.agents", "pa.connectors")):
                assert module in ALLOWED or any(module.startswith(a + ".") for a in ALLOWED), (
                    f"{name} imports {module}, which {path.name} may not"
                )
        if name not in SOCKET_USERS:
            assert "socket" not in imported(parse(name)), name
        elif name == "discovery.py":
            # Names and address packing only: the one listening socket stays in server.py.
            used = {
                node.attr
                for node in ast.walk(parse(name))
                if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "socket"
            }
            assert used <= {"gethostname", "inet_aton"}, used


# Every `pa.*` module the package may import, so a new import fails until it is added on purpose
# (AD-38 E4). `pa.core.*` and the package's own modules are allowed whole.
ALLOWED_PA = {
    "pa.actions.approvals",  # codes.py: the proof types; approve.py: `ApprovalService` only
    "pa.agents.fact_keys",
    "pa.agents.prepared_offers",  # views.py: `stored_offers`, a read of the stored flight options
    "pa.channel.api_lines",
    "pa.channel.briefing",
    "pa.channel.card_parts",  # setup.py: the fixed and quoted parts of a held setup change's card
    "pa.channel.commands",
    "pa.channel.held_changes",  # confirm.py: the desk, which lists and decides held changes
    "pa.channel.interface_approvals",  # approve.py: the reads and card of an exact approval
    "pa.channel.owner_text",
    "pa.channel.previews",
    "pa.cli",
    "pa.cli.views",
    "pa.connectors.whatsapp",
    "pa.db.codec",
    "pa.db.store",
    "pa.memory.agenda",
    "pa.memory.conversation",
    "pa.memory.digest",
    "pa.memory.evidence",
    "pa.memory.facts",  # views.py: `FactService.query` only, the current value of a fact slot
    "pa.memory.note_refs",
    "pa.memory.notes",
    "pa.memory.source_labels",  # views.py: where a note, fact or digest line came from
    "pa.obligations.service",
    "pa.obligations.trail",
    "pa.ops.config",
    "pa.ops.file_lock",
    "pa.ops.logging",  # codes.py: `log_activity`, one content-free line per refused code
    "pa.ops.memory_view",
    "pa.ops.run_status",
    # remote.py (AD-41): the fixed command builders and the status parser; the runner that runs
    # the program is injected by the supervisor, so the app server starts no process itself.
    "pa.ops.tailscale",
    "pa.ops.tools_catalog",
    "pa.skills.registry",
}


def test_the_package_imports_only_the_pa_modules_on_the_positive_list() -> None:
    for name in MODULES:
        for module, _ in import_pairs(parse(name)):
            if module != "pa" and not module.startswith("pa."):
                continue
            allowed = (
                module == "pa"  # the package's own version string
                or module in ALLOWED_PA
                or module.startswith("pa.core.")
                or module == "pa.appserver"
                or module.startswith("pa.appserver.")
            )
            assert allowed, f"{name} imports {module}, which the package may not"


def names_called(tree: ast.Module) -> set[str]:
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                called.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                called.add(node.func.id)
    return called


MUTATING = {
    "approve_exact_by_code",
    "deny_exact_here",
    "answer_confirmation_here",
    "take",
    "approve",
    "dispatch",
    "submit",
    "send_message",
    "enqueue",
    "schedule",
    "begin_immediate",
    "transaction",
    "eval",
    "exec",
    "system",
    "Popen",
    "run",
    "getenv",
}


# The named exceptions: the one module that may call each decision method (H1b-D adds approve.py).
MUTATING_EXCEPTIONS: dict[str, set[str]] = {
    "approve.py": {"approve_exact_by_code", "deny_exact_here"},
    # H1c: the chat route reaches the command runner through its port, once (checked below).
    "chat.py": {"run"},
}


def test_no_module_calls_a_mutating_verb_a_writer_or_dynamic_code() -> None:
    for name in MODULES:
        tree = parse(name)
        found = names_called(tree) & MUTATING - MUTATING_EXCEPTIONS.get(name, set())
        assert not found, f"{name}: {found}"
        attributes = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert "writer" not in attributes, f"{name} reaches the store's writer"
        assert "environ" not in attributes, f"{name} reads the environment (settings are injected)"


def test_every_clock_read_goes_through_the_injected_clock() -> None:
    forbidden = {
        ("datetime", "now"),
        ("datetime", "utcnow"),
        ("time", "time"),
        ("time", "monotonic"),
    }
    for name in (
        "auth.py",
        "views.py",
        "api.py",
        "server.py",
        "chat.py",
        "codes.py",
        "confirm.py",
        "approve.py",
        "files.py",
        "setup.py",
    ):
        for node in ast.walk(parse(name)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and (node.func.value.id, node.func.attr) in forbidden
            ):
                pytest.fail(f"{name} reads the system clock at line {node.lineno}")


def test_secrets_are_compared_by_hash_in_constant_time_never_with_equals() -> None:
    tree = parse("auth.py")
    assert "compare_digest" in names_called(tree)
    sensitive = {"code", "token", "stored", "digest", "cookie"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(
            isinstance(o, ast.Eq | ast.NotEq) for o in node.ops
        ):
            operands = [node.left, *node.comparators]
            ids = {n.id for o in operands for n in ast.walk(o) if isinstance(n, ast.Name)}
            assert not ids & sensitive, f"== on {ids & sensitive} at line {node.lineno}"


def test_every_code_digest_and_token_in_the_confirmation_modules_is_compared_in_constant_time() -> (
    None
):
    """`codes.py`, `confirm.py` and `approve.py`: no `==` or `!=` on any name that holds `digest`,
    `code` or `token`, and `compare_digest` is how they are compared."""
    words = ("digest", "code", "token", "nonce", "hash")
    for name in ("codes.py", "confirm.py", "approve.py"):
        if name not in MODULES:
            continue
        tree = parse(name)
        assert "compare_digest" in names_called(tree), name
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and any(
                isinstance(o, ast.Eq | ast.NotEq) for o in node.ops
            ):
                names = {
                    n.id
                    for operand in [node.left, *node.comparators]
                    for n in ast.walk(operand)
                    if isinstance(n, ast.Name)
                } | {
                    n.attr
                    for operand in [node.left, *node.comparators]
                    for n in ast.walk(operand)
                    if isinstance(n, ast.Attribute)
                }
                held = {n for n in names if any(w in n.lower() for w in words) and not n.isupper()}
                assert not held, f"{name}:{node.lineno} compares {held} with == or !="


def calls_of() -> dict[str, list[str]]:
    """Where, in `src/pa`, each of these names is called: name -> files (relative, posix)."""
    watched = {
        "tap_proof",
        "InterfaceCodeProof",
        "approve_exact_by_code",
        "deny_exact_here",
        "answer_confirmation_here",
    }
    found: dict[str, list[str]] = {w: [] for w in watched}
    for path in sorted((ROOT / "src" / "pa").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in watched:
                found[called].append(path.relative_to(ROOT / "src" / "pa").as_posix())
    return found


def tap_via_sites() -> list[str]:
    """Every `ProofVia.TAP` in `src/pa` as `file:function` (not approvals.py, which refuses it)."""
    found: list[str] = []
    for path in sorted((ROOT / "src" / "pa").rglob("*.py")):
        relative = path.relative_to(ROOT / "src" / "pa").as_posix()
        if relative == "actions/approvals.py":
            continue  # the checker: it refuses a TAP proof where only a code will do
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "TAP"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "ProofVia"
                ):
                    found.append(f"{relative}:{fn.name}")
    return sorted(set(found))


def test_the_proof_has_one_maker_and_each_decision_method_one_caller() -> None:
    """A proof of a spent app code is built only by `appserver/codes.py`; the calendar answer is
    called only by the desk; `approve.py` is the one caller of the other two (H1b-D)."""
    found = calls_of()

    assert set(found["InterfaceCodeProof"]) == {"appserver/codes.py"}
    assert set(found["tap_proof"]) == {"appserver/confirm.py"}
    assert tap_via_sites() == ["appserver/codes.py:tap_proof"]
    assert set(found["answer_confirmation_here"]) == {"channel/held_changes.py"}
    assert set(found["approve_exact_by_code"]) == {"appserver/approve.py"}
    assert set(found["deny_exact_here"]) == {"appserver/approve.py"}


def test_only_the_cli_channel_is_ever_named_and_the_owner_is_never_read_from_a_request() -> None:
    for name in MODULES:
        text = MODULES[name].read_text(encoding="utf-8")
        assert "TrustedChannel.OWNER_CHAT" not in text and "TrustedChannel.WORKER" not in text
        assert "issue_trusted_context" not in text, f"{name} would make its own context"


def test_the_only_store_write_is_the_conversation_logs_interface_question() -> None:
    """E18: every call on the conversation log in the package is a read, bar one, and that one is
    made from the chat route's question handler and nowhere else."""
    reads = {"find_transport_message", "turn_view", "history", "live_cited"}
    writes: list[tuple[str, int]] = []
    for name in MODULES:
        for node in ast.walk(parse(name)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "log"
            ):
                if node.func.attr in reads:
                    continue
                assert node.func.attr == "record_interface_question", (name, node.func.attr)
                writes.append((name, node.lineno))
        assert not {n for n in names_called(parse(name)) if n.startswith("record_")} - {
            "record_interface_question"
        }, name
    assert [name for name, _ in writes] == ["chat.py"]
    assert not names_called(parse("chat.py")) & {"transaction"}
    runs = [
        ast.unparse(n.func.value)
        for n in ast.walk(parse("chat.py"))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "run"
    ]
    assert runs == ["runner"]  # H1c: the one call of the command port


def test_no_sql_string_of_the_app_writes() -> None:
    for name in MODULES:
        for node in ast.walk(parse(name)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value.upper()
                head = text.lstrip().split(" ", 1)[0]
                writes = {"INSERT", "UPDATE", "DELETE", "REPLACE", "DROP", "ALTER"}
                if head in writes and any(w in text for w in (" INTO ", " SET ", " FROM ")):
                    pytest.fail(f"{name} holds a write statement: {head}")


def test_the_app_never_selects_an_approvals_payload_preview_or_nonce() -> None:
    for name in MODULES:
        for node in ast.walk(parse(name)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                # The payload hash is the card's fingerprint (SF-d), not the payload.
                sql = node.value.lower().replace("payload_hash", "")
                if "from actions" in sql or "join actions" in sql:
                    for word in ("payload", "preview", "nonce", "evidence_json", "select *"):
                        assert word not in sql, f"{name}: a query on `actions` selects `{word}`"


def test_the_package_defines_no_private_variant_of_a_core_record() -> None:
    core_names = {n for n in dir(core_models) if n[:1].isupper()}
    for name in MODULES:
        defined = {n.name for n in ast.walk(parse(name)) if isinstance(n, ast.ClassDef)}
        assert not defined & core_names, f"{name} redefines {defined & core_names}"


def test_the_listener_host_is_a_literal_loopback_address_no_setting_can_change() -> None:
    files = MODULES["files.py"].read_text(encoding="utf-8")  # H2a: the one definition
    assert 'HOST = "127.0.0.1"' in files
    assert "HOST" in MODULES["server.py"].read_text(encoding="utf-8")
    for name, path in MODULES.items():
        text = path.read_text(encoding="utf-8")
        assert "0.0.0." + "0" not in text, name
        if name == "server.py":
            assert "localhost" not in text, "the listener never names localhost"
    config_calls = [
        n
        for n in ast.walk(parse("server.py"))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "Config"
    ]
    assert config_calls, "server.py builds its uvicorn Config in one place"
    for call in config_calls:
        host = next(k.value for k in call.keywords if k.arg == "host")
        assert isinstance(host, ast.Name) and host.id == "HOST"
    settings = (ROOT / "src" / "pa" / "ops" / "config.py").read_text(encoding="utf-8")
    assert "app_host" not in settings  # there is no PA_APP_HOST


def test_starlette_and_uvicorn_are_direct_dependencies_and_none_was_added() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = " ".join(project["project"]["dependencies"]).lower()

    assert "starlette" in declared and "uvicorn" in declared
    imports = set()
    for name in MODULES:
        tops = {m.split(".")[0] for m in imported(parse(name))}
        for package, owner in THIRD_PARTY_BY_FILE.items():
            if package in tops:
                assert name == owner, f"{name} imports {package}; only {owner} may"
                assert package in declared, f"{package} is not a declared dependency"
        imports |= tops - set(THIRD_PARTY_BY_FILE)
    third_party = imports - {"pa", "anyio", "starlette", "uvicorn", "pydantic"}
    stdlib = set(__import__("sys").stdlib_module_names)
    assert not (third_party - stdlib - {"__future__"}), third_party - stdlib
