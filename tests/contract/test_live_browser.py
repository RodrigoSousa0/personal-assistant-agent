"""The live mode of the browser boundary (AD-42), driven offline.

`LiveBrowser` runs the installed Edge on a profile John owns for one site. Here every allowed
request is answered by the trusted `upstream` hook from synthetic pages, so nothing reaches a
network and no real profile or site is opened. What is shown: only the approved host and its
approved asset hosts are reached (an asset host off the list is aborted and fails the read), a
sign-in page or a redirect to a sign-in provider stops the read as `signed_out` with no records,
and a page whose layout changed stops it as `layout_changed`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.integration.workflow_support import (
    EDGE_AVAILABLE,
    SEARCH,
    T0,
    approve,
    ctx,
    make_env,
    workflow_a,
)

from pa.browser.driver import LiveBrowser, claim_profile
from pa.browser.fixtures import sites
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.workflows.model import SiteStop, Workflow, WorkflowStop

CDN = "cdn-a.fixture.invalid"
TRACKER = "tracker.fixture.invalid"
SEARCH_URL = f"https://{sites.SITE_A_HOST}/search?from=BRU&to=LIS&date=2026-12-20&currency=EUR"

needs_edge = pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge unavailable")


class Upstream:
    """Synthetic answers by exact URL; records what was asked."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.asked: list[str] = []

    def respond(self, url: str) -> str | None:
        self.asked.append(url)
        return self.pages.get(url)


def page_a(extra: str = "") -> str:
    html = sites.site_a().respond(SEARCH_URL)
    assert html is not None
    return html.replace("</main>", extra + "</main>", 1)


def with_assets() -> Workflow:
    return workflow_a().model_copy(update={"approved_hosts": (sites.SITE_A_HOST, CDN)})


def live(
    tmp_path: Path, pages: dict[str, str], sign_in_paths: tuple[str, ...] = ()
) -> tuple[LiveBrowser, Upstream]:
    upstream = Upstream(pages)
    browser = LiveBrowser(
        tmp_path / "browser" / "site_test",
        VirtualClock(T0),
        site_id="site_test",
        sign_in_paths=sign_in_paths,
        upstream=upstream,
    )
    return browser, upstream


@pytest.mark.anyio
@needs_edge
async def test_approved_asset_hosts_are_reached_and_the_read_completes(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, with_assets())
    css = f"https://{CDN}/site.css"
    browser, upstream = live(
        tmp_path, {SEARCH_URL: page_a(f'<link rel="stylesheet" href="{css}">'), css: "p{}"}
    )
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
    assert result.stop is WorkflowStop.COMPLETED, result.failure
    assert [o.offer_id for o in result.records] == ["FX-101", "FX-102", "FX-103"]
    assert css in upstream.asked
    assert set(result.hosts_contacted) == {sites.SITE_A_HOST, CDN}


@pytest.mark.anyio
@needs_edge
async def test_an_asset_host_off_the_list_is_aborted_and_fails_the_read(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, with_assets())
    pixel = f"https://{TRACKER}/p.png"
    browser, upstream = live(tmp_path, {SEARCH_URL: page_a(f'<img src="{pixel}" alt="">')})
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
        events = browser.boundary_events
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.PERMISSION_DENIED
    assert pixel not in upstream.asked  # aborted before it could be answered
    assert TRACKER in result.hosts_contacted and "http_blocked" in events


@pytest.mark.anyio
@needs_edge
async def test_a_password_field_is_signed_out_with_no_records(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, workflow_a())
    login = page_a('<form><label>Password <input type="password" name="p"></label></form>')
    browser, _ = live(tmp_path, {SEARCH_URL: login})
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert result.stop_reason is SiteStop.SIGNED_OUT


@pytest.mark.anyio
@needs_edge
async def test_a_redirect_to_a_sign_in_provider_is_signed_out(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, workflow_a())
    away = '<script>location.href = "https://login.fixture.invalid/sso";</script>'
    browser, upstream = live(tmp_path, {SEARCH_URL: page_a(away)})
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
    assert result.stop_reason is SiteStop.SIGNED_OUT and result.records == ()
    assert not any("login.fixture.invalid" in url for url in upstream.asked)


@pytest.mark.anyio
@needs_edge
async def test_a_configured_sign_in_path_is_signed_out(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, workflow_a())
    browser, _ = live(tmp_path, {SEARCH_URL: page_a()}, sign_in_paths=("/sea*",))
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
    assert result.stop_reason is SiteStop.SIGNED_OUT and result.records == ()


@pytest.mark.anyio
@needs_edge
async def test_a_changed_layout_is_layout_changed(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    workflow = approve(env, workflow_a())
    bare = "<!doctype html><html><body><main><h1>Moved</h1></main></body></html>"
    browser, _ = live(tmp_path, {SEARCH_URL: bare})
    async with browser:
        result = await env.interpreter.run(ctx(), workflow.workflow_id, SEARCH, browser=browser)
    assert result.stop is WorkflowStop.FAILED and result.records == ()
    assert result.stop_reason is SiteStop.LAYOUT_CHANGED


def test_a_profile_john_does_not_own_is_refused(tmp_path: Path) -> None:
    everyday = tmp_path / "Default"
    everyday.mkdir()
    (everyday / "Preferences").write_text("{}", encoding="utf-8")
    with pytest.raises(PaError) as caught:
        claim_profile(everyday, "live-v1:site_x")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    own = tmp_path / "browser" / "site_x"
    claim_profile(own, "live-v1:site_x")
    claim_profile(own, "live-v1:site_x")  # its own marker: accepted again
    with pytest.raises(PaError):
        claim_profile(own, "live-v1:site_y")  # another site's profile is not shared


@pytest.mark.anyio
async def test_a_live_profile_runs_no_named_fixture_read(tmp_path: Path) -> None:
    browser = LiveBrowser(tmp_path / "p", VirtualClock(T0), site_id="s")
    with pytest.raises(PaError) as caught:
        await browser.search_flights(SEARCH)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
