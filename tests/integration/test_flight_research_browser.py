"""D5.6f with the real fixture browser: flight research reads a synthetic site once and the
observation cache serves the identical second request.

The other D5.6f tests stand in for the browser replay so they run everywhere. This one drives the
real `FixtureBrowser` and the route-served `site_a` through `FlightResearch.read`, so the path that
production fixture mode uses (ladder, interpreter, browser) is exercised end to end. It needs the
installed Edge and is skipped where there is none, like the other browser tests. Synthetic data.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from pa.browser.driver import FixtureBrowser
from pa.browser.fixtures import sites
from pa.core.models import BrowserStop
from pa.workflows.memory import ObservationCache, WorkflowMemory
from pa.workflows.research import ResearchServices, ResearchSetup, ResearchSite
from pa.workflows.trace import DiscoveryTarget
from tests.integration.workflow_support import (
    EDGE_AVAILABLE,
    SEARCH,
    ctx,
    make_env,
    publish,
    workflow_a,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge fixture browser unavailable"),
]


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


async def test_the_real_browser_reads_the_site_once_and_the_cache_serves_the_second_request(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    site = sites.site_a()
    await publish(env, workflow_a(), site)  # approve, run once for the fingerprints, approve v2
    served_before = len(site.served)

    setup = ResearchSetup(
        sites=(ResearchSite(DiscoveryTarget(site_key="site_a", host=sites.SITE_A_HOST), site),),
        browser=lambda: FixtureBrowser(tmp_path / "research-profile", env.clock),
        home_airport="BRU",
    )
    research = setup.build(
        ResearchServices(
            env.store,
            env.clock,
            env.workflows,
            WorkflowMemory(env.store, env.workflows, env.clock),
            ObservationCache(env.store, env.clock),
            blocking=inline,
        )
    )
    research.sync_workflow_index(ctx())

    first = (await research.read(ctx(), "find flights to Lisbon", SEARCH)).result
    assert first.stop is BrowserStop.COMPLETED and first.offers
    prices = [offer.price.amount_minor for offer in first.offers]
    assert prices == sorted(prices)
    assert first.page_url == f"https://{sites.SITE_A_HOST}/"
    assert len(site.served) == served_before + 1  # one page opened

    second = (
        await research.read(ctx(), "what is the cheapest plane ticket to Portugal", SEARCH)
    ).result
    assert second.stop is BrowserStop.COMPLETED and second.offers == first.offers
    assert len(site.served) == served_before + 1  # the browser did not open another page
