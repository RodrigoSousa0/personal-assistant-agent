"""The owner's sign-in window for a live site (AD-42 rule 2), driven offline.

The window opens the site's own profile on its start page; John types and reads nothing, it only
watches the address and whether a sign-in field still shows. Here the window is headless and
every request is answered from synthetic pages, so no window appears and nothing leaves the
machine.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.integration.workflow_support import EDGE_AVAILABLE

from pa.browser.driver import claim_profile, sign_in

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge unavailable"),
]

START = "https://leho.fixture.invalid/"
DASHBOARD = "<!doctype html><html><body><h1>To Do</h1></body></html>"
LOGIN = (
    "<!doctype html><html><body><form><label>Password"
    ' <input type="password"></label></form>{script}</body></html>'
)


class Pages:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages

    def respond(self, url: str) -> str | None:
        return self.pages.get(url)


async def test_a_signed_in_start_page_finishes_the_sign_in(tmp_path: Path) -> None:
    profile = tmp_path / "browser" / "site_a1"
    done = await sign_in(
        profile, "site_a1", START, headless=True, upstream=Pages({START: DASHBOARD})
    )
    assert done is True
    claim_profile(profile, "live-v1:site_a1")  # the reads use the same profile afterwards


async def test_the_owner_signing_in_is_seen_when_the_start_page_loads(tmp_path: Path) -> None:
    after = '<script>setTimeout(() => { location.href = "/?signed=1"; }, 400);</script>'
    pages = Pages({START: LOGIN.format(script=after), START + "?signed=1": DASHBOARD})
    done = await sign_in(
        tmp_path / "p", "site_a2", START, headless=True, upstream=pages, timeout_s=20
    )
    assert done is True


async def test_a_sign_in_that_never_happens_times_out_as_not_signed_in(tmp_path: Path) -> None:
    pages = Pages({START: LOGIN.format(script="")})
    done = await sign_in(
        tmp_path / "p", "site_a3", START, headless=True, upstream=pages, timeout_s=3
    )
    assert done is False
