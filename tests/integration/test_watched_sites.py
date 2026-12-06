"""A watched site's deadlines through the real publication, change gate and ledger (AD-42).

The reads are scripted typed results, so no browser runs here (the replay itself is covered by
`tests/contract/test_leho_workflow.py`). What is checked is everything after the read: a new
deadline proposes one obligation, a changed one revises it, an unchanged read publishes nothing
and so reaches no model, a removed one is tombstoned and flagged, and a sign-out stops the read
without touching anything.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio
import pytest

from pa.browser import sites as sites_module
from pa.browser.fixtures.sites import LEHO_HOST
from pa.browser.sites import BrowserSite, BrowserSites, SiteAdapter, SiteState, fixture_browsers
from pa.connectors.sync import SyncRunner
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.models import (
    LehoItem,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.store import Store, open_store
from pa.workflows.model import SiteStop, WorkflowRunResult, WorkflowStop, build_leho_item
from tests.integration.workflow_support import EDGE_AVAILABLE

T0 = datetime(2026, 10, 20, 9, tzinfo=UTC)
OWNER = OwnerId("owner_sites_a")
BRUSSELS = ZoneInfo("Europe/Brussels")


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def item(item_id: str, due: str, title: str = "Synthetic lab report") -> LehoItem:
    return build_leho_item(
        {"item_id": item_id, "title": title, "due": due, "course": "Synthetic Course A"}
    )


def done(at: datetime, *items: LehoItem) -> WorkflowRunResult:
    return WorkflowRunResult(
        run_id="run_x",
        workflow_id="course_deadlines_x",
        version=1,
        stop=WorkflowStop.COMPLETED,
        items=items,
        started_at=at,
        finished_at=at,
    )


def signed_out(at: datetime) -> WorkflowRunResult:
    return WorkflowRunResult(
        run_id="run_y",
        workflow_id="course_deadlines_x",
        version=1,
        stop=WorkflowStop.FAILED,
        failure=Failure(category=ErrorCategory.SOURCE_UNAVAILABLE, message="sign-in page"),
        stop_reason=SiteStop.SIGNED_OUT,
        started_at=at,
        finished_at=at,
    )


class World:
    def __init__(self, store: Store, tmp_path: Path) -> None:
        self.store = store
        self.clock = VirtualClock(T0)
        self.sites = BrowserSites(store, self.clock, tmp_path)
        self.site: BrowserSite = self.sites.add(ctx(), "Leho", LEHO_HOST)
        self.sites.set_watch(ctx(), self.site.site_id, True)
        self.runner = SyncRunner(store.sync, store.jobs)

    async def read(self, result: WorkflowRunResult) -> None:
        sites, site = self.sites, self.site

        async def scripted() -> tuple[WorkflowRunResult, dict[str, str | None]]:
            sites.record_read(ctx(), site.site_id, result)
            return result, sites.live_heads(ctx(), site.connection_id)

        self.clock.advance(timedelta(minutes=30))
        await self.runner.run_once(
            ctx(), SiteAdapter(site, scripted), site.connection_id, self.clock.now()
        )

    def count(self, sql: str) -> int:
        with self.store.db.reader() as conn:
            return conn.execute(sql).fetchone()[0]

    def obligations(self) -> list[tuple[str, str, str]]:
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT title, state, due_json FROM obligations ORDER BY created_at"
            ).fetchall()
        return [(r["title"], r["state"], r["due_json"]) for r in rows]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "sites.db") as store:
        yield World(store, tmp_path)


@pytest.mark.anyio
async def test_a_new_deadline_proposes_one_obligation_without_triage(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))

    [(title, state, _)] = world.obligations()
    assert title == "Synthetic lab report (Synthetic Course A)"
    assert state == ObligationState.PROPOSED.value
    assert world.count("SELECT count(*) FROM jobs WHERE kind = 'triage_source_event'") == 0
    site = world.sites.get(ctx(), world.site.site_id)
    assert site is not None and site.state is SiteState.OK and site.items == 1


@pytest.mark.anyio
async def test_a_changed_deadline_revises_the_same_obligation(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))
    await world.read(done(T0, item("a101", "2026-11-05T12:00:00+01:00")))

    [(_, _, due)] = world.obligations()
    assert "2026-11-05T11:00:00" in due
    assert world.count("SELECT count(*) FROM obligation_events WHERE reason = 'site_revised'") == 1


@pytest.mark.anyio
async def test_a_deadline_moved_back_to_its_first_date_revises_again(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))
    await world.read(done(T0, item("a101", "2026-11-05T12:00:00+01:00")))
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))

    [(_, _, due)] = world.obligations()
    assert "2026-11-03T11:00:00" in due


@pytest.mark.anyio
async def test_a_read_with_an_unusable_row_tombstones_nothing(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))
    await world.read(done(T0).model_copy(update={"records_dropped": 1}))

    assert world.count("SELECT count(*) FROM source_events WHERE event_kind = 'delete'") == 0


@pytest.mark.anyio
async def test_an_unchanged_read_publishes_nothing_and_reaches_no_model(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))
    events = world.count("SELECT count(*) FROM source_events")
    jobs = world.count("SELECT count(*) FROM jobs")

    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))

    assert world.count("SELECT count(*) FROM source_events") == events
    assert world.count("SELECT count(*) FROM jobs") == jobs == 0
    assert len(world.obligations()) == 1


@pytest.mark.anyio
async def test_a_removed_deadline_is_a_tombstone_that_flags_its_obligation(world: World) -> None:
    await world.read(
        done(T0, item("a101", "2026-11-03T12:00:00+01:00"), item("a102", "2026-11-04T12:00:00Z"))
    )
    await world.read(done(T0, item("a102", "2026-11-04T12:00:00Z")))

    assert world.count("SELECT count(*) FROM source_events WHERE event_kind = 'delete'") == 1
    assert sorted(state for _, state, _ in world.obligations()) == [
        ObligationState.PROPOSED.value,
        ObligationState.WAITING_USER.value,
    ]
    # A later identical read does not tombstone it again.
    await world.read(done(T0, item("a102", "2026-11-04T12:00:00Z")))
    assert world.count("SELECT count(*) FROM source_events WHERE event_kind = 'delete'") == 1


@pytest.mark.anyio
async def test_a_signed_out_read_publishes_nothing_and_asks_for_one_notice(world: World) -> None:
    await world.read(done(T0, item("a101", "2026-11-03T12:00:00+01:00")))
    events = world.count("SELECT count(*) FROM source_events")

    with pytest.raises(PaError) as caught:
        await world.read(signed_out(T0))
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    assert world.count("SELECT count(*) FROM source_events") == events
    assert [s for _, s, _ in world.obligations()] == [ObligationState.PROPOSED.value]
    site = world.sites.get(ctx(), world.site.site_id)
    assert site is not None and site.state is SiteState.SIGNED_OUT and site.signed_in is False
    assert site.items == 1  # the last good count is kept
    assert world.sites.unnotified_sign_outs(ctx()) == (site,)
    world.sites.mark_notified(ctx(), site.site_id)
    # Still signed out on the next read: no second notice.
    assert world.sites.record_read(ctx(), site.site_id, signed_out(T0)) is False
    assert world.sites.unnotified_sign_outs(ctx()) == ()
    # Signed in again, then out again: one new notice.
    assert world.sites.record_read(ctx(), site.site_id, done(T0)) is False
    assert world.sites.record_read(ctx(), site.site_id, signed_out(T0)) is True


@pytest.mark.anyio
async def test_a_deadline_on_the_dst_night_keeps_its_brussels_day(world: World) -> None:
    # 02:30 after the clocks went back (+01:00) is 01:30 UTC, still 25 Oct in Brussels.
    await world.read(done(T0, item("a102", "2026-10-25T02:30:00+01:00", "Synthetic quiz")))

    with world.store.db.reader() as conn:
        due = conn.execute("SELECT due_json FROM obligations").fetchone()[0]
    assert '"2026-10-25T01:30:00' in due and "Europe/Brussels" in due
    instant = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert instant.astimezone(BRUSSELS).date().isoformat() == "2026-10-25"


def test_delete_forgets_the_connection_and_removes_the_profile(world: World) -> None:
    profile = world.sites.profile(world.site.site_id)
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("synthetic", encoding="utf-8")

    world.sites.delete(ctx(), world.site.site_id)

    assert not profile.exists()
    assert world.sites.get(ctx(), world.site.site_id) is None
    assert world.count("SELECT count(*) FROM connections WHERE state = 'forgotten'") == 1


@pytest.mark.anyio
@pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge unavailable")
async def test_the_watch_replays_the_synthetic_canvas_page_end_to_end(tmp_path: Path) -> None:
    with open_store(tmp_path / "e2e.db") as store:
        clock = VirtualClock(T0)
        sites = BrowserSites(
            store, clock, tmp_path, browsers=fixture_browsers(tmp_path / "data", clock)
        )
        site = sites.add(ctx(), "Leho", LEHO_HOST)
        sites.set_watch(ctx(), site.site_id, True)
        connection = store.connections.get_connection(ctx(), site.connection_id)
        assert connection is not None
        adapter = sites.adapter(ctx(), connection)
        assert adapter is not None

        receipt = await SyncRunner(store.sync, store.jobs).run_once(
            ctx(), adapter, site.connection_id, clock.now()
        )

        assert receipt is not None and receipt.events_new == 3
        with store.db.reader() as conn:
            states = [r[0] for r in conn.execute("SELECT state FROM obligations")]
        assert states == [ObligationState.PROPOSED.value] * 3
        read = sites.get(ctx(), site.site_id)
        assert read is not None and read.items == 3 and read.signed_in is True


# --- audit S2, S4, R3 -------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_stored_deadline_with_a_hidden_character_never_becomes_a_task_title(
    world: World,
) -> None:
    # The replay drops such a row (build_leho_item); this body skips it, as a stored or forged
    # revision would, and the projection still refuses it.
    hidden = item("a101", "2026-11-03T12:00:00+01:00").model_copy(
        update={"title": "Synthetic ‮troper bal"}
    )
    await world.read(done(T0, hidden))

    assert world.obligations() == []


def test_delete_while_the_browser_is_busy_keeps_the_row_and_the_profile(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sites_module, "_LOCK_WAIT_S", 0.1)
    profile = world.sites.profile(world.site.site_id)
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("synthetic", encoding="utf-8")

    world.sites._lock.acquire()  # pyright: ignore[reportPrivateUsage] - a read in progress
    try:
        with pytest.raises(PaError) as busy:
            world.sites.delete(ctx(), world.site.site_id)
    finally:
        world.sites._lock.release()  # pyright: ignore[reportPrivateUsage]

    assert busy.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "busy" in busy.value.failure.message
    assert (profile / "Cookies").exists()
    assert world.sites.get(ctx(), world.site.site_id) is not None
    assert world.count("SELECT count(*) FROM connections WHERE state = 'forgotten'") == 0


def test_a_profile_that_cannot_be_deleted_keeps_the_row_and_reports_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = world.sites.profile(world.site.site_id)
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("synthetic", encoding="utf-8")

    def locked(*args: object, **kwargs: object) -> None:
        raise PermissionError("synthetic: the profile is in use")

    monkeypatch.setattr(sites_module.shutil, "rmtree", locked)
    with pytest.raises(PaError) as failed:
        world.sites.delete(ctx(), world.site.site_id)

    assert failed.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert world.sites.get(ctx(), world.site.site_id) is not None
    assert world.count("SELECT count(*) FROM connections WHERE state = 'forgotten'") == 0


def test_start_up_sweeps_orphan_profiles_and_nothing_else(world: World, tmp_path: Path) -> None:
    kept = world.sites.profile(world.site.site_id)
    kept.mkdir(parents=True)
    root = kept.parent
    orphan = root / "site_0123456789abcdef"
    orphan.mkdir()
    (orphan / "Cookies").write_text("synthetic", encoding="utf-8")
    unrelated = [root / "notes", root / "site_0123", root / "site_0123456789abcdefx"]
    for folder in unrelated:
        folder.mkdir()
    a_file = root / "site_fedcba9876543210"
    a_file.write_text("not a profile", encoding="utf-8")

    BrowserSites(world.store, world.clock, tmp_path)  # start-up

    assert not orphan.exists()
    assert kept.exists() and a_file.exists()
    assert all(folder.exists() for folder in unrelated)


@pytest.mark.anyio
async def test_a_read_while_the_browser_is_busy_fails_fast_and_the_watch_moves_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sites_module, "_LOCK_WAIT_S", 0.2)
    connection = world.store.connections.get_connection(ctx(), world.site.connection_id)
    assert connection is not None
    adapter = world.sites.adapter(ctx(), connection)
    assert adapter is not None

    world.sites._lock.acquire()  # pyright: ignore[reportPrivateUsage] - a sign-in window is open
    try:
        with anyio.fail_after(3):
            with pytest.raises(PaError) as busy:
                await world.sites.read(ctx(), world.site.site_id)
            with pytest.raises(PaError) as watch:
                await world.runner.run_once(
                    ctx(), adapter, world.site.connection_id, world.clock.now()
                )
    finally:
        world.sites._lock.release()  # pyright: ignore[reportPrivateUsage]

    assert busy.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "busy" in busy.value.failure.message
    assert watch.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    site = world.sites.get(ctx(), world.site.site_id)
    assert site is not None and site.state is SiteState.NEVER_READ  # nothing recorded
