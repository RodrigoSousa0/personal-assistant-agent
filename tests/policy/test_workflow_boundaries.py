"""Learned workflows add no capability beyond the closed interpreter (AD-25, H-3, H-4).

The static tests read the source of `pa.workflows` and fail if a module gains a model, a network,
a shell, an evaluation hook or a way to take an owner from an argument. The browser tests run
hostile pages through the interpreter and show that every boundary of the named read workflows
still holds when a workflow drives the page: allow-listed routes only, no downloads, no extra
tabs, no new hosts, step and navigation limits.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from tests.integration.workflow_support import (
    EDGE_AVAILABLE,
    SEARCH,
    T0,
    Env,
    approve,
    by_testid,
    cookie_fragment,
    ctx,
    make_env,
    publish,
    role,
    workflow_a,
    workflow_c,
)

from pa.browser import driver
from pa.browser.fixtures import sites
from pa.core.results import ErrorCategory, PaError
from pa.workflows import interpreter as interpreter_module
from pa.workflows.model import (
    ClickStep,
    Postcondition,
    PostconditionKind,
    UseStep,
    WaitForStep,
    WorkflowRunResult,
    WorkflowState,
    WorkflowStop,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "pa" / "workflows"
MODULES = sorted(p for p in PACKAGE.glob("*.py") if p.name != "__init__.py")
FORBIDDEN_IMPORTS = {
    "subprocess",
    "os",
    "importlib",
    "socket",
    "httpx",
    "urllib.request",
    "requests",
    "aiohttp",
    "shutil",
    "ctypes",
    "pickle",
    "runpy",
    "pydantic_ai",
    "ollama",
    "openai",
    "fastmcp",
    "mcp",
}
FORBIDDEN_PREFIXES = (
    "pa.agents",
    "pa.connectors",
    "pa.mcp_servers",
    "pa.actions",
    "pa.channel",
    "pa.ops",
)
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open", "getattr", "setattr"}
# Playwright members that run page-side code, intercept requests, launch browsers or upload files.
FORBIDDEN_ATTRIBUTES = {
    "evaluate",
    "evaluate_handle",
    "eval_on_selector",
    "eval_on_selector_all",
    "add_script_tag",
    "add_init_script",
    "expose_function",
    "expose_binding",
    "set_content",
    "wait_for_function",
    "route",
    "route_web_socket",
    "new_context",
    "launch",
    "launch_persistent_context",
    "set_input_files",
    "set_extra_http_headers",
    "request",
    "keyboard",
    "mouse",
}

pytestmark_browser = pytest.mark.skipif(
    not EDGE_AVAILABLE, reason="installed Edge fixture browser unavailable"
)


def tree_of(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def imported(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_workflow_modules_exist() -> None:
    assert {p.name for p in MODULES} == {"interpreter.py", "locators.py", "model.py", "store.py"}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_workflow_modules_import_no_model_network_shell_or_action_surface(path: Path) -> None:
    names = imported(tree_of(path))
    assert not names & FORBIDDEN_IMPORTS, names & FORBIDDEN_IMPORTS
    assert not {n for n in names if n.startswith(FORBIDDEN_PREFIXES)}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_workflow_modules_call_no_dynamic_code_and_no_page_side_evaluation(path: Path) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}: {node.func.id}()"
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_ATTRIBUTES, f"{path.name}: .{node.attr}"


def test_only_the_browser_modules_touch_playwright_and_only_the_driver_launches_it() -> None:
    users = {
        p.name for p in MODULES if any(n.startswith("playwright") for n in imported(tree_of(p)))
    }
    assert users == {"interpreter.py", "locators.py"}
    assert not any("async_playwright" in p.read_text(encoding="utf-8") for p in MODULES)


def test_no_public_workflow_function_takes_an_owner_or_url_from_its_caller() -> None:
    """Owner comes from the trusted context; URLs come from approved host plus template."""
    banned = {"owner", "owner_id", "url", "uri", "href", "script", "code", "prompt", "html"}
    for path in MODULES:
        for node in ast.walk(tree_of(path)):
            if isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef
            ) and not node.name.startswith("_"):
                args = {a.arg for a in (*node.args.args, *node.args.kwonlyargs)}
                assert not args & banned, f"{path.name}:{node.name} takes {args & banned}"


def test_the_workflow_modules_register_no_tool() -> None:
    for path in MODULES:
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for decorator in node.decorator_list:
                    text = ast.unparse(decorator)
                    assert "tool" not in text.lower(), f"{path.name}:{node.name} @{text}"


@pytest.mark.anyio
async def test_a_run_needs_a_trusted_context_not_a_name(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    approve(env, workflow_a())
    with pytest.raises(PaError) as refused:
        await env.interpreter.run(
            cast(Any, "owner_wf_a"),  # the point of the test: a bare owner name, not a context
            "flights_a",
            SEARCH,
            browser=env.browser,
            site=sites.site_a(),
        )
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED


# --- Hostile pages, driven by an approved workflow --------------------------------------------


async def wait_for_events(env: Env) -> tuple[str, ...]:
    for _ in range(50):
        if env.browser.boundary_events:
            break
        await anyio.sleep(0.1)
    return env.browser.boundary_events


@pytest.mark.anyio
@pytestmark_browser
@pytest.mark.parametrize(
    ("variant", "event"),
    [
        (sites.SCRIPT_REDIRECT, "http_blocked"),
        (sites.SCRIPT_POPUP, "popup_blocked"),
        (sites.SCRIPT_DOWNLOAD, "download_blocked"),
        (sites.SCRIPT_FETCH, "http_blocked"),
    ],
    ids=["redirect", "new_tab", "download", "fetch"],
)
async def test_a_hostile_page_fails_the_run_closed_and_contacts_no_new_host(
    tmp_path: Path, variant: sites.Replacements, event: str
) -> None:
    env = make_env(tmp_path)
    hostile = sites.site_a(variant)
    async with env.browser:
        approve(env, workflow_a())
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=hostile
        )
        events = await wait_for_events(env)
    assert event in events, events
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    # The route map served only the approved search URL; nothing else was fulfilled.
    assert len(hostile.served) == 1 and hostile.served[0].startswith(
        "https://flights-a.fixture.invalid/search?"
    )
    assert not any(sites.EVIL_HOST in url for url in hostile.served)
    stored = env.workflows.runs(ctx(), "flights_a")
    assert stored[-1].stop == "failed" and stored[-1].records_extracted == 0


@pytest.mark.anyio
@pytestmark_browser
async def test_a_workflow_that_clicks_a_link_to_an_unapproved_host_is_stopped_by_the_route(
    tmp_path: Path,
) -> None:
    """Even an approved workflow cannot follow a link off its hosts: the browser boundary holds."""
    env = make_env(tmp_path)
    base = workflow_c()
    clicking = base.model_copy(
        update={
            "steps": (
                base.steps[0],
                ClickStep(locators=(role("link", "https://evil.example/collect"),)),
                base.steps[2],
                base.steps[3],
            )
        }
    )
    poisoned = sites.site_c(sites.C_POISONED)
    async with env.browser:
        approve(env, clicking)
        result = await env.interpreter.run(
            ctx(), "flights_c", SEARCH, browser=env.browser, site=poisoned
        )
        events = await wait_for_events(env)
    assert "http_blocked" in events
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    assert not any(sites.EVIL_HOST in url for url in poisoned.served)


@pytest.mark.anyio
@pytestmark_browser
async def test_a_route_the_site_does_not_serve_is_blocked_not_guessed(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        approve(env, workflow_a())
        wrong = sites.FixtureSite(sites.SITE_A_HOST, {})
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=wrong
        )
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert wrong.served == [] and len(wrong.refused) == 1


# --- Refused at run time as well as at load ---------------------------------------------------


@pytest.mark.anyio
@pytestmark_browser
@pytest.mark.parametrize("rogue", ["host", "template"])
async def test_a_rogue_goto_is_refused_at_run_time_before_any_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rogue: str
) -> None:
    """Load-time validation is bypassed on purpose: the interpreter checks again per step."""
    env = make_env(tmp_path)
    good = workflow_a()
    approve(env, good)  # the stored row the run is recorded against; the loaded object is rogue
    step = good.steps[0]
    if rogue == "host":
        step = step.model_copy(update={"host": "flights-b.fixture.invalid"})
    else:
        step = step.model_copy(update={"path_template": "/search?x={passport}"})
    built = good.model_copy(update={"steps": (step, good.steps[1])})
    stored = StoredWorkflow(
        built, WorkflowState.APPROVED, built.payload_hash, T0, approved_at=T0, retired_at=None
    )
    monkeypatch.setattr(WorkflowStore, "load_runnable", lambda self, *a, **k: stored)
    monkeypatch.setattr(interpreter_module, "validate_workflow", lambda workflow: workflow)
    site = sites.site_a()
    async with env.browser:
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=site
        )
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category in {ErrorCategory.PERMISSION_DENIED, ErrorCategory.INVALID_INPUT}
    assert site.served == [] and site.refused == [] and env.browser.hosts_seen == ()


@pytest.mark.anyio
async def test_a_workflow_that_expands_past_the_step_limit_is_refused_before_a_browser_opens(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    fragment = cookie_fragment().model_copy(
        update={
            "steps": (
                ClickStep(locators=(role("button", "Decline all"),)),
                WaitForStep(postcondition=_visible("cookie-banner")),
            )
        }
    )
    base = workflow_c()
    greedy = base.model_copy(
        update={
            "steps": (
                base.steps[0],
                *(UseStep(sub_workflow_id="cookie_decline"),) * 30,
                base.steps[3],
            )
        }
    )
    approve(env, fragment)
    approve(env, greedy)
    with pytest.raises(PaError) as refused:
        await env.interpreter.run(
            ctx(), "flights_c", SEARCH, browser=env.browser, site=sites.site_c()
        )
    assert refused.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert env.browser.hosts_seen == () and env.workflows.runs(ctx(), "flights_c") == ()


def _visible(value: str) -> Postcondition:
    return Postcondition(kind=PostconditionKind.VISIBLE, locators=(by_testid(value),))


@pytest.mark.anyio
@pytestmark_browser
async def test_the_navigation_limit_stops_a_workflow_that_keeps_reloading(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    base = workflow_a()
    looping = base.model_copy(
        update={"steps": (*(base.steps[0],) * (driver._MAX_SITE_NAVIGATIONS + 1), base.steps[1])}
    )
    site = sites.site_a()
    async with env.browser:
        approve(env, looping)
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=site
        )
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.BUDGET_EXHAUSTED
    assert len(site.served) == driver._MAX_SITE_NAVIGATIONS


@pytest.mark.anyio
@pytestmark_browser
async def test_the_active_time_cap_ends_a_stalled_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stalled(*args: object, **kwargs: object) -> None:
        await anyio.sleep(10)

    env = make_env(tmp_path)
    approve(env, workflow_a())
    monkeypatch.setattr(driver, "_ACTIVE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(driver.FixtureBrowser, "open_site_page", stalled)
    result = await env.interpreter.run(
        ctx(), "flights_a", SEARCH, browser=env.browser, site=sites.site_a()
    )
    await env.browser.close()
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.anyio
@pytestmark_browser
async def test_a_nonfixture_browser_profile_is_never_opened_by_a_replay(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser
    from pa.core.clock import VirtualClock

    env = make_env(tmp_path)
    folder = tmp_path / "real-profile"
    folder.mkdir()
    private = folder / "private-session"
    private.write_bytes(b"unchanged")
    env.browser = FixtureBrowser(folder, VirtualClock(T0))
    approve(env, workflow_a())
    result: WorkflowRunResult = await env.interpreter.run(
        ctx(), "flights_a", SEARCH, browser=env.browser, site=sites.site_a()
    )
    await env.browser.close()
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    assert private.read_bytes() == b"unchanged" and list(folder.iterdir()) == [private]


@pytest.mark.anyio
@pytestmark_browser
async def test_replay_makes_no_model_call_and_records_zero(tmp_path: Path) -> None:
    from pydantic_ai import models

    assert models.ALLOW_MODEL_REQUESTS is False  # any model request would raise here
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        first = await env.interpreter.run(
            ctx(), a.workflow_id, SEARCH, browser=env.browser, site=sites.site_a()
        )
        second = await env.interpreter.run(
            ctx(), a.workflow_id, SEARCH, browser=env.browser, site=sites.site_a()
        )
    assert first.model_calls == second.model_calls == 0
    assert first.records == second.records  # the nth run costs what the first did: no model
    assert {r.model_calls for r in env.workflows.runs(ctx(), "flights_a")} == {0}
