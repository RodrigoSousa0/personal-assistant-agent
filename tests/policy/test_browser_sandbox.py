"""Edge always runs with its Chromium sandbox (audit S1).

Playwright 1.64 adds `--no-sandbox` to every Chromium launch unless `chromium_sandbox=True` is
passed, so a renderer exploit on an approved site would otherwise run as the Windows user, next to
the database and the Credential Manager. An Edge that refuses to start sandboxed fails closed as
`source_unavailable`; nothing retries it without the sandbox.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from pa.browser import driver
from pa.browser.fixtures import sites
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"
T0 = datetime(2026, 10, 24, 10, tzinfo=UTC)


def test_every_persistent_browser_launch_keeps_the_chromium_sandbox() -> None:
    calls: list[tuple[str, int, bool]] = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "launch_persistent_context"
            ):
                continue
            flag = next((k.value for k in node.keywords if k.arg == "chromium_sandbox"), None)
            sandboxed = isinstance(flag, ast.Constant) and flag.value is True
            calls.append((path.relative_to(SRC).as_posix(), node.lineno, sandboxed))
    assert calls, "the AST walk found no launch: the policy would pass vacuously"
    unsandboxed = [(name, line) for name, line, ok in calls if not ok]
    assert unsandboxed == [], "pass chromium_sandbox=True (Playwright adds --no-sandbox otherwise)"


class _RefusingChromium:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def launch_persistent_context(self, *args: object, **kwargs: Any) -> None:
        self.kwargs = kwargs
        raise PlaywrightError("synthetic: the sandbox could not be initialised")


class _FakePlaywright:
    def __init__(self) -> None:
        self.chromium = _RefusingChromium()
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeManager:
    """Both shapes the driver uses: `await async_playwright().start()` and `async with`."""

    def __init__(self, playwright: _FakePlaywright) -> None:
        self._playwright = playwright

    async def start(self) -> _FakePlaywright:
        return self._playwright

    async def __aenter__(self) -> _FakePlaywright:
        return self._playwright

    async def __aexit__(self, *exc: object) -> None:
        await self._playwright.stop()


def _fake_edge(tmp_path: Path) -> Path:
    exe = tmp_path / "fake-edge.exe"
    exe.write_bytes(b"")
    return exe


@pytest.mark.anyio
async def test_a_read_whose_edge_refuses_the_sandbox_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakePlaywright()
    monkeypatch.setattr(driver, "async_playwright", lambda: _FakeManager(fake))
    browser = driver.FixtureBrowser(
        tmp_path / "profile", VirtualClock(T0), executable_path=_fake_edge(tmp_path)
    )
    with pytest.raises(PaError) as refused:
        async with browser.site_session(sites.site_a(), frozenset({sites.SITE_A_HOST})):
            pytest.fail("the session must not open without a sandboxed browser")
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert fake.chromium.kwargs["chromium_sandbox"] is True
    assert fake.stopped and browser._context is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.anyio
async def test_a_sign_in_whose_edge_refuses_the_sandbox_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakePlaywright()
    monkeypatch.setattr(driver, "async_playwright", lambda: _FakeManager(fake))
    with pytest.raises(PaError) as refused:
        await driver.sign_in(
            tmp_path / "profile",
            "site_0123456789abcdef",
            "https://leho.fixture.invalid/courses",
            executable_path=_fake_edge(tmp_path),
            headless=True,
        )
    assert refused.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert fake.chromium.kwargs["chromium_sandbox"] is True
