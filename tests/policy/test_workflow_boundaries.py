"""Learned workflows add no capability beyond the closed interpreter (AD-25, H-3, H-4).

The static tests read the source of `pa.workflows` and fail if a module gains a model, a network,
a shell, an evaluation hook or a way to take an owner from an argument. The browser tests run
hostile pages through the interpreter and show that every boundary of the named read workflows
still holds when a workflow drives the page: allow-listed routes only, no downloads, no extra
tabs, no new hosts, step and navigation limits.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anyio
import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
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
    use_step,
    workflow_a,
    workflow_c,
)

from pa.browser import driver
from pa.browser.fixtures import sites
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.workflows import interpreter as interpreter_module
from pa.workflows.model import (
    ClickStep,
    GotoStep,
    Postcondition,
    PostconditionKind,
    WaitForStep,
    WorkflowRunResult,
    WorkflowState,
    WorkflowStop,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "pa" / "workflows"
# The replay modules: model-free and tool-free. The learning modules added by D5.6b (discovery,
# distill, trace, ladder, memory, approval) have their own rules in
# test_workflow_learning_boundaries.py, because one of them holds the quarantined labeller.
REPLAY_MODULES = {"interpreter.py", "locators.py", "model.py", "store.py"}
MODULES = sorted(p for p in PACKAGE.glob("*.py") if p.name in REPLAY_MODULES)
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
    assert {p.name for p in MODULES} == REPLAY_MODULES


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
    "variant",
    [
        sites.SCRIPT_REDIRECT,
        sites.SCRIPT_POPUP,
        sites.SCRIPT_DOWNLOAD,
        sites.SCRIPT_FETCH,
    ],
    ids=["redirect", "new_tab", "download", "fetch"],
)
async def test_a_hostile_page_never_gets_its_request_served_or_a_record_from_it(
    tmp_path: Path, variant: sites.Replacements
) -> None:
    """Nothing here waits for a boundary event: what must hold is what was served and returned."""
    env = make_env(tmp_path)
    hostile = sites.site_a(variant)
    async with env.browser:
        approve(env, workflow_a())
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=hostile
        )
    # The route map fulfilled only the approved search URL: the hostile request was never served.
    assert len(hostile.served) == 1 and hostile.served[0].startswith(
        "https://flights-a.fixture.invalid/search?"
    )
    assert not any(sites.EVIL_HOST in url or "/download" in url for url in hostile.served)
    # A run either failed closed with no records, or completed with records read only from the
    # one approved page: nothing is attributable to the hostile request.
    if result.stop is WorkflowStop.FAILED:
        assert result.records == ()
        assert result.failure is not None
        assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    assert all(record.page_url == hostile.served[0] for record in result.records)
    stored = env.workflows.runs(ctx(), "flights_a")
    assert len(stored) == 1 and stored[0].model_calls == 0


@pytest.mark.anyio
@pytestmark_browser
@pytest.mark.parametrize(
    "variant", [sites.SCRIPT_FETCH_LOCALHOST, sites.SCRIPT_FETCH_IPV6], ids=["localhost", "ipv6"]
)
async def test_a_request_to_a_non_hostname_still_gives_a_typed_failed_run_and_a_stored_row(
    tmp_path: Path, variant: sites.Replacements
) -> None:
    env = make_env(tmp_path)
    hostile = sites.site_a(variant)
    async with env.browser:
        approve(env, workflow_a())
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=hostile
        )
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    assert "invalid-host" in result.hosts_contacted  # collapsed, never the raw name
    assert all(
        h == "invalid-host" or h.endswith(".fixture.invalid") for h in result.hosts_contacted
    )
    (stored,) = env.workflows.runs(ctx(), "flights_a")
    assert stored.stop == "failed" and stored.failure_category == "permission_denied"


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
                *(use_step(fragment),) * 30,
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


# --- Navigation holds on a slow runner without widening what a run may do (D5.6c) -------------


class ScriptedPage:
    """The `Page` members a replay navigation touches, scripted: no browser, no timing."""

    def __init__(self, browser: ScriptedBrowser, *outcomes: Exception | None) -> None:
        self.browser = browser
        self.outcomes = list(outcomes)
        self.urls: list[str] = []
        self.timeouts: list[float] = []
        self.url = "about:blank"
        self.handlers: list[Any] = []

    async def goto(self, url: str, **options: Any) -> None:
        self.browser.navigations += 1
        self.urls.append(url)
        self.timeouts.append(options["timeout"])
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            for handler in self.handlers:  # the error page commits, as after a real failure
                handler(SimpleNamespace(parent_frame=None))
            raise outcome

    def on(self, event: str, handler: Any) -> None:
        assert event == "framenavigated"
        self.handlers.append(handler)


@dataclass(slots=True)
class ScriptedBrowser:
    navigations: int = 0
    max_navigations: int = 8
    settle_timeout_ms: int = 5
    step_timeout_ms: int = 5
    boundary_events: tuple[str, ...] = ()
    hosts_seen: tuple[str, ...] = ()


INTERRUPTED = (
    'Page.goto: Navigation to "https://x.invalid/" is interrupted by another navigation to '
    '"chrome-error://chromewebdata/"'
)


async def replay_goto(page: ScriptedPage, browser: ScriptedBrowser) -> None:
    workflow = workflow_a()
    step = workflow.steps[0]
    assert isinstance(step, GotoStep)
    values = interpreter_module.input_values(SEARCH, frozenset(workflow.outbound_fields))
    interpreter = interpreter_module.WorkflowInterpreter(cast(Any, None), VirtualClock(T0))
    await interpreter._goto(step, workflow, values, cast(Any, page), cast(Any, browser))


@pytest.mark.anyio
async def test_a_replay_navigation_interrupted_by_the_error_page_is_retried_once() -> None:
    browser = ScriptedBrowser()
    page = ScriptedPage(browser, PlaywrightError(INTERRUPTED), None)
    await replay_goto(page, browser)
    assert len(page.urls) == 2 and page.urls[0] == page.urls[1]
    assert browser.navigations == 2  # the retry spent budget


@pytest.mark.anyio
async def test_a_second_interruption_fails_the_replay_typed_with_a_kind_and_no_address() -> None:
    browser = ScriptedBrowser()
    page = ScriptedPage(browser, PlaywrightError(INTERRUPTED), PlaywrightError(INTERRUPTED), None)
    with pytest.raises(PaError) as refused:
        await replay_goto(page, browser)
    assert len(page.urls) == 2
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert refused.value.failure.message == "the page did not load (interrupted)"


@pytest.mark.anyio
async def test_a_replay_timeout_is_not_retried() -> None:
    browser = ScriptedBrowser()
    page = ScriptedPage(browser, PlaywrightTimeoutError("Timeout 5000ms exceeded"), None)
    with pytest.raises(PaError) as refused:
        await replay_goto(page, browser)
    assert len(page.urls) == 1
    assert refused.value.failure.message == "the page did not load (timeout)"


@pytest.mark.anyio
async def test_a_replay_retry_that_would_pass_the_navigation_budget_is_not_taken() -> None:
    browser = ScriptedBrowser(max_navigations=1)
    page = ScriptedPage(browser, PlaywrightError(INTERRUPTED), None)
    with pytest.raises(PaError) as refused:
        await replay_goto(page, browser)
    assert len(page.urls) == 1
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE


@pytest.mark.anyio
async def test_only_the_navigation_before_any_page_is_served_gets_the_longer_bound() -> None:
    browser = ScriptedBrowser()
    page = ScriptedPage(browser, None, None)
    await replay_goto(page, browser)
    await replay_goto(page, browser)
    first, later = page.timeouts
    assert first == interpreter_module._FIRST_GOTO_TIMEOUT_MS
    assert later == interpreter_module._GOTO_TIMEOUT_MS < first
    # The 15 s active timeout is shared by the whole replay: the longer wait must leave room.
    assert first / 1000 <= driver._ACTIVE_TIMEOUT_SECONDS - 5


@pytest.mark.anyio
async def test_a_replay_failure_carries_no_address_or_typed_value_from_the_browser_text() -> None:
    browser = ScriptedBrowser()
    error = PlaywrightError('Page.goto: net::ERR_FAILED at "https://x.invalid/search?q=SECRET"')
    page = ScriptedPage(browser, error)
    with pytest.raises(PaError) as refused:
        await replay_goto(page, browser)
    for text in (str(refused.value), refused.value.failure.message, *map(str, refused.value.args)):
        assert "SECRET" not in text and "x.invalid" not in text
    assert refused.value.failure.message == "the page did not load (other)"


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("Page.goto: net::ERR_BLOCKED_BY_CLIENT at https://a.invalid/?q=SECRET", "blocked"),
        ("Page.goto: net::ERR_ABORTED at https://a.invalid/?q=SECRET", "aborted"),
        (INTERRUPTED + "?q=SECRET", "interrupted"),
        ("Page.goto: Timeout 5000ms exceeded. https://a.invalid/?q=SECRET", "timeout"),
        ("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://a.invalid/?q=SECRET", "other"),
    ],
)
def test_a_failed_goto_is_classified_into_a_closed_kind_that_carries_no_content(
    message: str, kind: str
) -> None:
    error = PlaywrightTimeoutError(message) if kind == "timeout" else PlaywrightError(message)
    found = interpreter_module.classify_goto_error(error)
    assert found.value == kind
    assert {k.value for k in interpreter_module.NavFailure} == {
        "timeout",
        "interrupted",
        "aborted",
        "blocked",
        "other",
    }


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
    monkeypatch.setattr(interpreter_module.WorkflowInterpreter, "_goto", stalled)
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


# --- Browser lifecycle: failed or cancelled starts leave nothing behind -----------------------


@pytest.mark.anyio
@pytestmark_browser
async def test_a_failed_start_installs_no_responder_hosts_or_workflow_marker(
    tmp_path: Path,
) -> None:
    from pa.browser.driver import FixtureBrowser
    from pa.core.clock import VirtualClock

    folder = tmp_path / "real-profile"
    folder.mkdir()
    (folder / "private-session").write_bytes(b"unchanged")
    browser = FixtureBrowser(folder, VirtualClock(T0))
    with pytest.raises(PaError) as refused:
        async with browser.site_session(sites.site_a(), frozenset({sites.SITE_A_HOST})):
            pytest.fail("the session must not open on a non-fixture profile")
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert browser._responder is None and browser._approved_hosts == frozenset()
    assert browser._workflow is None and browser._context is None
    assert browser.hosts_seen == () and browser.boundary_events == ()


class _FakeChromium:
    async def launch_persistent_context(self, *args: object, **kwargs: object) -> None:
        await anyio.sleep(30)  # a launch that never finishes


class _FakePlaywright:
    def __init__(self, hang_on_stop: bool = False) -> None:
        self.chromium = _FakeChromium()
        self.stopped = False
        self._hang = hang_on_stop

    async def stop(self) -> None:
        if self._hang:
            await anyio.sleep(30)
        self.stopped = True


class _FakeManager:
    def __init__(self, playwright: _FakePlaywright) -> None:
        self._playwright = playwright

    async def start(self) -> _FakePlaywright:
        return self._playwright


def _fake_edge(tmp_path: Path) -> Path:
    exe = tmp_path / "fake-edge.exe"
    exe.write_bytes(b"")
    return exe


@pytest.mark.anyio
async def test_a_cancelled_launch_stops_playwright_and_clears_the_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.browser.driver import FixtureBrowser
    from pa.core.clock import VirtualClock

    fake = _FakePlaywright()
    monkeypatch.setattr(driver, "async_playwright", lambda: _FakeManager(fake))
    browser = FixtureBrowser(
        tmp_path / "profile", VirtualClock(T0), executable_path=_fake_edge(tmp_path)
    )
    with anyio.move_on_after(0.2) as scope:
        async with browser.site_session(sites.site_a(), frozenset({sites.SITE_A_HOST})):
            pytest.fail("the launch never finishes, so the session cannot open")
    assert scope.cancelled_caught
    assert fake.stopped, "a cancelled launch must still stop the playwright driver"
    assert browser._playwright is None and browser._context is None
    assert browser._workflow is None and browser._responder is None


@pytest.mark.anyio
async def test_close_is_bounded_even_when_playwright_hangs_on_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.browser.driver import FixtureBrowser
    from pa.core.clock import VirtualClock

    browser = FixtureBrowser(tmp_path / "profile", VirtualClock(T0))
    browser._playwright = cast(Any, _FakePlaywright(hang_on_stop=True))
    monkeypatch.setattr(driver, "_CLOSE_TIMEOUT_SECONDS", 0.05)
    with anyio.fail_after(2):
        await browser.close()
    assert browser._playwright is None


@pytest.mark.anyio
@pytestmark_browser
async def test_the_browser_launch_is_not_charged_to_the_active_time_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = driver.FixtureBrowser._start
    # The cap must leave room for the page steps themselves, and their time depends on the machine:
    # 3.8 s on a laptop running other suites (27 Oct), about 22 s on a loaded hosted Windows runner
    # (2 Nov). A fixed cap failed there, so the cap is measured: one unpatched run (launch
    # included, so it over-counts the steps), doubled. The launch delay only has to exceed the cap.
    (tmp_path / "measure").mkdir()
    (tmp_path / "run").mkdir()
    first = make_env(tmp_path / "measure")
    approve(first, workflow_a())
    started = anyio.current_time()
    async with first.browser:
        warm = await first.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=first.browser, site=sites.site_a()
        )
    assert warm.stop is WorkflowStop.COMPLETED
    cap = max(6.0, 2.0 * (anyio.current_time() - started))

    async def slow_start(self: driver.FixtureBrowser, workflow: Any) -> Any:
        await anyio.sleep(cap + 0.5)  # longer than the cap
        return await original(self, workflow)

    env = make_env(tmp_path / "run")
    approve(env, workflow_a())
    monkeypatch.setattr(driver, "_ACTIVE_TIMEOUT_SECONDS", cap)
    monkeypatch.setattr(driver.FixtureBrowser, "_start", slow_start)
    async with env.browser:
        result = await env.interpreter.run(
            ctx(), "flights_a", SEARCH, browser=env.browser, site=sites.site_a()
        )
    assert result.stop is WorkflowStop.COMPLETED and len(result.records) == 3


def test_the_site_route_requires_plain_https() -> None:
    from pa.browser.driver import _site_url

    assert _site_url("https://flights-a.fixture.invalid/x") == ("flights-a.fixture.invalid", True)
    for url in (
        "http://flights-a.fixture.invalid/x",
        "https://flights-a.fixture.invalid:8443/x",
        "https://user@flights-a.fixture.invalid/x",
        "https://user" + ":" + "pw@flights-a.fixture.invalid/x",
        "https://flights-a.fixture.invalid:notaport/x",
        "ftp://flights-a.fixture.invalid/x",
    ):
        assert _site_url(url)[1] is False, url


# --- the typed replay error carries no browser text through exception chaining (D3.17) ---------

_BROWSER_TEXT = 'Page.goto: net::ERR_FAILED at "https://x.invalid/search?q=SECRET"'


def _chain_texts(error: BaseException) -> list[str]:
    """Every exception reachable through `__cause__` or `__context__`, as text."""
    seen: list[str] = []
    pending: list[BaseException | None] = [error.__cause__, error.__context__]
    while pending:
        link = pending.pop()
        if link is not None:
            seen.append(str(link))
            pending.extend([link.__cause__, link.__context__])
    return seen


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [PlaywrightError(_BROWSER_TEXT), PlaywrightError(INTERRUPTED + "?q=SECRET")],
    ids=["other", "interrupted"],
)
async def test_a_failed_goto_error_is_raised_outside_the_except_block(
    error: PlaywrightError,
) -> None:
    browser = ScriptedBrowser()
    page = ScriptedPage(browser, error, error)
    with pytest.raises(PaError) as refused:
        await replay_goto(page, browser)
    raised = refused.value
    assert raised.__cause__ is None and raised.__context__ is None
    assert _chain_texts(raised) == []


@pytest.mark.anyio
@pytest.mark.parametrize("boundary", [False, True], ids=["page_error", "boundary_hit"])
async def test_a_failed_step_error_is_raised_outside_the_except_block(
    monkeypatch: pytest.MonkeyPatch, boundary: bool
) -> None:
    """The step's own wrapper (`SOURCE_UNAVAILABLE`) and the boundary check that takes
    precedence over it both leave the browser's text out of the chain."""
    workflow = workflow_a()
    step = workflow.steps[0]
    assert isinstance(step, GotoStep)

    async def browser_failure(*args: object, **kwargs: object) -> None:
        raise PlaywrightError(_BROWSER_TEXT)

    interpreter = interpreter_module.WorkflowInterpreter(cast(Any, None), VirtualClock(T0))
    monkeypatch.setattr(interpreter, "_goto", browser_failure)
    browser = ScriptedBrowser(boundary_events=("download",) if boundary else ())
    with pytest.raises(PaError) as refused:
        await interpreter._step(
            interpreter_module._Run(),
            0,
            interpreter_module._Planned(step, None),
            workflow,
            {},
            cast(Any, ScriptedPage(browser)),
            cast(Any, browser),
        )
    expected = ErrorCategory.PERMISSION_DENIED if boundary else ErrorCategory.SOURCE_UNAVAILABLE
    assert refused.value.category is expected
    assert refused.value.__cause__ is None and refused.value.__context__ is None
    assert _chain_texts(refused.value) == []
