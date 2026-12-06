"""`john sites browser|watch|sign-in|read` (BROWSER-1, CLI parity with the app's Setup > Sites).

Only the verbs that start no browser run here (the read and the sign-in are covered by the route
and watch tests in fixture mode); a site is named by its name, never by a host or URL.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.browser.sites import BrowserSites
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from tests.integration.d6_support import OWNER
from tests.integration.test_command_parity import build, john

HOST = "leho.example.be"


def test_list_and_watch_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = build(tmp_path, "cli")
    try:
        ctx = issue_trusted_context(OwnerId(OWNER), TrustedChannel.CLI, RuntimeMode.PERSONAL)
        sites = BrowserSites(rig.w.store, rig.w.clock, tmp_path / "data")
        site = sites.add(ctx, "Leho", HOST)

        code, out = john(rig, tmp_path, monkeypatch, "sites", "browser")
        assert code == 0 and "Leho" in out and HOST in out and "not watching" in out

        code, out = john(rig, tmp_path, monkeypatch, "sites", "watch", "leho", "on")
        assert code == 0 and "watching" in out
        assert sites.must_get(ctx, site.site_id).watching is True

        code, _ = john(rig, tmp_path, monkeypatch, "sites", "watch", "Leho", "maybe")
        assert code == 2
        code, _ = john(rig, tmp_path, monkeypatch, "sites", "watch", "https://evil.example.org")
        assert code == 2
        code, _ = john(rig, tmp_path, monkeypatch, "sites", "sign-in", "Nope")
        assert code == 2
        assert sites.must_get(ctx, site.site_id).watching is True
    finally:
        rig.w.store.close()
