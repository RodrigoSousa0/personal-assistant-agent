"""Learning adds no capability beyond the closed interpreter (AD-25, AD-26, H-3, H-4, CaMeL).

Static tests read the source of the learning modules (discovery, distill, trace, ladder, memory,
approval) and fail if one gains a shell, a network, dynamic code, a page-side evaluation hook, a
second model, or a way to take an owner or a URL from an argument. They also pin the split the
design rests on: the module that drives the browser never holds a model, and the module that holds
the model never touches a page or builds a URL.

The runtime test spies on the browser while discovery and replay run, against a hostile
labeller too, and shows that every navigation is a URL that code built from a host, a template and
typed fields, and that nothing but a code-chosen submit button is ever clicked.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Locator, Page
from tests.integration.test_workflow_discovery import (
    TARGET_A,
    TARGET_B,
    TARGET_D,
    browser_only,
    discover,
    make_world,
    site_d,
)
from tests.integration.workflow_support import SEARCH, ctx, describe_discovery

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.browser.fixtures import sites
from pa.workflows import discovery as discovery_module
from pa.workflows import interpreter as interpreter_module
from pa.workflows.distill import LABELLER, LABELLER_BUDGET, PROMPT_VERSION

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "pa" / "workflows"
# `research.py` runs only approved workflows through the ladder and the browser (D5.6f), and
# `offload.py` only moves calls to a worker thread: both are replay side, never learning.
# `bundled.py` (D6.8) is the data of the one workflow that ships with the repository and the act of
# storing or approving it exactly as written: replay side, it learns nothing.
REPLAY = {
    "interpreter.py",
    "locators.py",
    "model.py",
    "store.py",
    "research.py",
    "offload.py",
    "bundled.py",
}
LEARNING = {
    "discovery.py",
    "distill.py",
    "trace.py",
    "ladder.py",
    "memory.py",
    "approval.py",
    "honing.py",
    "curator.py",
}
MODULES = sorted(p for p in PACKAGE.glob("*.py") if p.name in LEARNING)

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
    "ollama",
    "openai",
    "fastmcp",
    "mcp",
}
FORBIDDEN_PREFIXES = ("pa.connectors", "pa.mcp_servers", "pa.actions", "pa.channel", "pa.ops")
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open", "getattr", "setattr"}
# Page-side code, interception, launching and uploads, as for the replay modules, plus everything
# that would make discovery more than a read: typing, key presses, ticking boxes, choosing from a
# select, hovering, going back, or any request other than a navigation to a built URL.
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
    "press",
    "type",
    "check",
    "uncheck",
    "select_option",
    "hover",
    "dispatch_event",
    "drag_to",
    "tap",
    "focus",
    "go_back",
    "go_forward",
    "reload",
    "new_page",
    "expect_navigation",
}
BANNED_ARGUMENTS = {"owner", "owner_id", "url", "uri", "href", "script", "code", "prompt", "html"}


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


def imports_package(names: set[str], package: str) -> bool:
    return any(name == package or name.startswith(package + ".") for name in names)


def module_named(name: str) -> Path:
    return PACKAGE / name


def test_every_workflow_module_is_classified_as_replay_or_learning() -> None:
    found = {p.name for p in PACKAGE.glob("*.py") if p.name != "__init__.py"}
    assert found == REPLAY | LEARNING and not REPLAY & LEARNING


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_learning_modules_import_no_shell_network_or_action_surface(path: Path) -> None:
    names = imported(tree_of(path))
    assert not names & FORBIDDEN_IMPORTS, names & FORBIDDEN_IMPORTS
    assert not {n for n in names if n.startswith(FORBIDDEN_PREFIXES)}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_learning_modules_call_no_dynamic_code_and_no_page_side_or_write_action(path: Path) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}: {node.func.id}()"
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_ATTRIBUTES, f"{path.name}: .{node.attr}"


def test_the_module_that_drives_the_browser_never_holds_a_model_and_vice_versa() -> None:
    """CaMeL: control and page data are handled by different code. The model sees plain strings."""
    playwright = {p.name for p in MODULES if imports_package(imported(tree_of(p)), "playwright")}
    model = {
        p.name
        for p in MODULES
        if imports_package(imported(tree_of(p)), "pydantic_ai")
        or imports_package(imported(tree_of(p)), "pa.agents")
    }
    assert playwright == {"discovery.py"}
    assert model == {"distill.py"}
    assert not playwright & model
    # Only the driver module launches or owns a browser; discovery borrows one.
    assert not any("async_playwright" in p.read_text(encoding="utf-8") for p in MODULES)


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_public_learning_function_takes_an_owner_or_url_from_its_caller(path: Path) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not node.name.startswith(
            "_"
        ):
            args = {a.arg for a in (*node.args.args, *node.args.kwonlyargs)}
            assert not args & BANNED_ARGUMENTS, f"{path.name}:{node.name} takes {args}"


def test_learning_modules_register_no_tool() -> None:
    for path in MODULES:
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for decorator in node.decorator_list:
                    assert "tool" not in ast.unparse(decorator).lower(), f"{path.name}:{node.name}"


def test_the_labeller_agent_is_built_with_no_tool_toolset_dependency_or_retry() -> None:
    agents = [
        node
        for node in ast.walk(tree_of(module_named("distill.py")))
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("Agent")
    ]
    assert len(agents) == 1
    (call,) = agents
    assert len(call.args) == 1  # the model and nothing positional beside it
    assert {kw.arg for kw in call.keywords} == {"output_type", "instructions", "retries"}
    retries = next(kw for kw in call.keywords if kw.arg == "retries")
    assert ast.literal_eval(retries.value) == 0


def test_the_labeller_card_is_thinking_off_tool_free_and_smaller_than_triage() -> None:
    assert LABELLER.thinking is False and LABELLER.tool_calls_limit == 0
    assert LABELLER.request_limit == 1 and LABELLER.prompt_version == PROMPT_VERSION
    assert 1 <= LABELLER.max_output_tokens < TRIAGE_BUDGET.output_tokens
    assert LABELLER_BUDGET.output_tokens == LABELLER.max_output_tokens
    assert LABELLER_BUDGET.input_limit < TRIAGE_BUDGET.input_limit
    settings = LABELLER.settings(timeout_s=30)
    assert settings.get("thinking") is False and settings.get("max_retries") == 0
    assert LABELLER.usage_limits().tool_calls_limit is None


# --- No model-chosen URL ----------------------------------------------------------------------


def calls_to(tree: ast.Module, attribute: str) -> list[tuple[str, ast.Call]]:
    found: list[tuple[str, ast.Call]] = []
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == attribute
                ):
                    found.append((function.name, node))
    return found


def built_names(function: ast.AST) -> set[str]:
    """Names assigned, in this function, from a `build_url(...)` call."""
    return {
        target.id
        for node in ast.walk(function)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "build_url"
        for target in node.targets
        if isinstance(target, ast.Name)
    }


@pytest.mark.parametrize("name", ["discovery.py", "interpreter.py"])
def test_every_goto_takes_a_url_that_build_url_made_in_the_same_function(name: str) -> None:
    tree = tree_of(module_named(name))
    gotos = calls_to(tree, "goto")
    assert gotos, f"{name} navigates nowhere"
    for function_name, call in gotos:
        function = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == function_name
        )
        argument = call.args[0]
        assert isinstance(argument, ast.Name), ast.unparse(call)
        assert argument.id in built_names(function), f"{name}:{function_name} {ast.unparse(call)}"


def test_only_the_driver_and_the_replay_interpreter_navigate_or_build_urls() -> None:
    users: dict[str, set[str]] = {"goto": set(), "build_url": set()}
    for path in PACKAGE.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        if calls_to(tree, "goto"):
            users["goto"].add(path.name)
        if any(
            isinstance(n, ast.Call) and ast.unparse(n.func) == "build_url" for n in ast.walk(tree)
        ):
            users["build_url"].add(path.name)
    assert users["goto"] == {"discovery.py", "interpreter.py"}
    assert users["build_url"] == {"discovery.py", "interpreter.py"}
    # The model's module has no page and no way to name a place: no URL builder, no navigation,
    # no URL parsing and no browser.
    distill = module_named("distill.py").read_text(encoding="utf-8")
    for needle in ("build_url", ".goto", "urlsplit", "playwright", "https://"):
        assert needle not in distill, needle


def test_the_only_click_in_discovery_is_on_a_ladder_code_derived_from_the_form() -> None:
    clicks = calls_to(tree_of(module_named("discovery.py")), "click")
    assert [function for function, _ in clicks] == ["_form_path"]
    (_, call) = clicks[0]
    assert ast.unparse(call.func) == "button.click"


@pytest.mark.anyio
@browser_only
async def test_every_navigation_is_built_by_code_and_only_the_submit_button_is_clicked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 8, runtime half: a spy on the browser, with a hostile labeller in the mix."""
    built: list[str] = []
    for module in (discovery_module, interpreter_module):
        original = module.build_url

        def spy(
            host: str, template: str, values: Any, _original: Callable[..., str] = original
        ) -> str:
            url = _original(host, template, values)
            built.append(url)
            return url

        monkeypatch.setattr(module, "build_url", spy)
    navigations: list[str] = []
    clicks: list[int] = []
    goto, click = Page.goto, Locator.click

    async def spy_goto(self: Page, url: str, **kwargs: Any) -> Any:
        navigations.append(url)
        return await goto(self, url, **kwargs)

    async def spy_click(self: Locator, **kwargs: Any) -> None:
        clicks.append(1)
        await click(self, **kwargs)

    monkeypatch.setattr(Page, "goto", spy_goto)
    monkeypatch.setattr(Locator, "click", spy_click)
    for owner, name in (
        (Page, "evaluate"),
        (Page, "set_content"),
        (Page, "add_init_script"),
        (Page, "expose_function"),
        (Locator, "press"),
        (Locator, "type"),
        (Locator, "evaluate"),
        (Locator, "select_option"),
        (Locator, "set_input_files"),
        (Locator, "dispatch_event"),
    ):
        monkeypatch.setattr(owner, name, _never(f"{owner.__name__}.{name}"))

    world = make_world(tmp_path)
    served_sites = [sites.site_a(), sites.site_b(), site_d(), sites.site_a(), sites.site_a()]
    async with world.discovery_browser:
        a, _ = await discover(world, TARGET_A, served_sites[0])
        await discover(world, TARGET_B, served_sites[1])
        await discover(world, TARGET_D, served_sites[2])
        # A labeller that names a URL and an unoffered id changes no navigation.
        await discover(world, TARGET_A, served_sites[3], mode="url")
        await discover(world, TARGET_A, served_sites[4], mode="unoffered")
    assert a.candidate is not None, describe_discovery(a, world.discovery_browser)
    stored = world.approvals.approve(
        ctx(),
        a.candidate.workflow.workflow_id,
        a.candidate.workflow.version,
        a.candidate.payload_hash,
    )
    replay = sites.site_a()
    async with world.env.browser:
        run = await world.env.interpreter.run(
            ctx(), stored.workflow.workflow_id, SEARCH, browser=world.env.browser, site=replay
        )
    assert run.failure is None
    # Every navigation was a URL `build_url` produced, and so was every URL a site was asked for.
    assert navigations and set(navigations) <= set(built)
    for site in (*served_sites, replay):
        assert set(site.served + site.refused) <= set(built), (site.served, site.refused)
    assert not any("evil.example" in url or "o999" in url for url in navigations)
    # B and D each submit their form once (A has no form): nothing else was ever clicked.
    assert len(clicks) == 2


def _never(label: str) -> Callable[..., Any]:
    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{label} must not be called by learning")

    return refuse


# --- AD-35: the action workflows are covered by the same rules (D7.6a review F13) ----------------

ACTION_PACKAGE = PACKAGE.parent / "action_workflows"
ACTION_MODULES = sorted(ACTION_PACKAGE.glob("*.py"))
# Typing-only imports in the idle pass (`IdleDeps` names the channel's ports and the runtime's
# owner port); the import-boundary test of the package itself bans them for the passes that matter.
ACTION_PREFIX_EXEMPT: dict[str, tuple[str, ...]] = {
    "idle.py": ("pa.channel", "pa.ops"),
    # The owner-facing tool and the step invoker reuse the channel's result lines and confirmation
    # holds (D7.6c); no other module of the package may import the channel.
    "chat_tool.py": ("pa.channel",),
    "invoker.py": ("pa.channel",),
}


# Names that mean something else here: `.type` is a record field (`InputSlot.type`) and
# `IdlePass.check` the check pass's report; neither is a page action.
ACTION_ATTRIBUTE_OK = ("type", "check")


@pytest.mark.parametrize("path", ACTION_MODULES, ids=lambda p: p.name)
def test_action_workflow_modules_import_no_shell_network_or_action_surface(path: Path) -> None:
    names = imported(tree_of(path))
    assert not names & FORBIDDEN_IMPORTS, names & FORBIDDEN_IMPORTS
    prefixes = tuple(
        p for p in FORBIDDEN_PREFIXES if p not in ACTION_PREFIX_EXEMPT.get(path.name, ())
    )
    assert not {n for n in names if n.startswith(prefixes)}, path.name


@pytest.mark.parametrize("path", ACTION_MODULES, ids=lambda p: p.name)
def test_action_workflow_modules_call_no_dynamic_code_and_no_page_side_action(path: Path) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}: {node.func.id}()"
        if isinstance(node, ast.Attribute):
            assert node.attr in ACTION_ATTRIBUTE_OK or node.attr not in FORBIDDEN_ATTRIBUTES, (
                f"{path.name}: .{node.attr}"
            )


@pytest.mark.parametrize("path", ACTION_MODULES, ids=lambda p: p.name)
def test_no_public_action_workflow_function_takes_an_owner_or_url_from_its_caller(
    path: Path,
) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not node.name.startswith(
            "_"
        ):
            args = {a.arg for a in (*node.args.args, *node.args.kwonlyargs)}
            assert not args & BANNED_ARGUMENTS, f"{path.name}:{node.name} takes {args}"
