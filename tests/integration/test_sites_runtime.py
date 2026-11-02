"""D5.7 part 2, acceptance 1 to 3 and 6 in the running assistant: the supervisor's refresh task,
the embedding under the model lock, the expiry purge, the real wiring of `pa run`, and the erase
paths. The web is a `FakeWeb` (no socket), time is virtual, every site is synthetic.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

import pa.ops.runtime as runtime_module
from pa import app
from pa.app import RuntimeSeams
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import ConnectionState, RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import Store, open_store
from pa.memory.chunk_index import ChunkIndex, TextItem
from pa.memory.chunks import Corpus
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.web.fetch import FetchFailure, HttpxFetcher
from pa.web.reference import ReferenceIndex
from pa.web.registry import RefreshStatus, SiteRegistry
from pa.web.urls import parse_site_url
from pa.web.wiring import WebServices, build_web_services
from tests.integration.telegram_support import memory_secrets
from tests.integration.test_run_supervisor import (
    OWNER,
    START,
    Rig,
    make_rig,
    running,
    seed,
    settings_for,
)
from tests.web_support import FakeWeb, Reply, page

pytestmark = pytest.mark.anyio

HOST = "docs.example.org"
OTHER_HOST = "wiki.example.org"
CLI = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


class LockWatchingEmbedder(FakeEmbedder):
    """Records whether the supervisor's model lock was held at every embedding call."""

    def __init__(self) -> None:
        super().__init__()
        self.probe: Callable[[], bool] = lambda: False
        self.locked_at_call: list[bool] = []

    def embed_documents(self, texts: Any) -> Any:
        self.locked_at_call.append(self.probe())
        return super().embed_documents(texts)


@dataclass
class World:
    rig: Rig
    web: FakeWeb
    embedder: LockWatchingEmbedder
    services: list[WebServices]

    def supervisor(self) -> Supervisor:
        sup = self.rig.supervisor()
        self.embedder.probe = lambda: sup.model_lock.locked()
        return sup


def build(tmp_path: Path, *, hosts: tuple[str, ...] = (HOST,), dense: bool = False) -> World:
    db = tmp_path / "pa.db"
    seed(db, ("conn_x", "fake_mail"))
    with open_store(db) as store:
        registry = SiteRegistry(store)
        for host in hosts:
            registry.add(
                CLI,
                parse_site_url(f"https://{host}/docs"),
                refresh_hours=24,
                now=START,
                max_sites=20,
            )
    rig = make_rig(tmp_path)
    web = FakeWeb(clock=rig.vt.clock)
    web.pages[f"https://{HOST}/docs"] = page("Guide", "Tea guide.", "/docs/tea")
    web.pages[f"https://{HOST}/docs/tea"] = page("Tea", "Green tea steeps at eighty degrees.")
    web.pages[f"https://{OTHER_HOST}/docs"] = page("Wiki", "Espresso needs nine bars.")
    embedder = LockWatchingEmbedder()
    services: list[WebServices] = []

    def web_factory(store: Store) -> WebServices:
        built = build_web_services(store, rig.vt.clock, rig.settings, web, sleep=web.sleep)
        services.append(built)
        return built

    rig.parts.web = web_factory
    if dense:
        rig.parts.index = lambda store: ChunkIndex(
            store, DenseIndex(store, embedder, clock=rig.vt.clock), embed_on_index=False
        )
    return World(rig, web, embedder, services)


def one(db: Path, sql: str, *params: object) -> Any:
    with sqlite3.connect(db) as conn:
        return conn.execute(sql, params).fetchone()[0]


async def until(world: World, sql: str, wanted: object, params: tuple[object, ...] = ()) -> None:
    """Let the supervisor run until `sql` returns `wanted`: a bounded loop of real short sleeps,
    because the page index is written on a worker thread that virtual time cannot wait for."""
    for _ in range(100):
        await world.rig.vt.settle(12)
        if one(world.rig.db, sql, *params) == wanted:
            return
        await anyio.sleep(0.05)
    assert one(world.rig.db, sql, *params) == wanted


CHUNKS = "SELECT COUNT(*) FROM retrieval_chunks WHERE corpus='reference'"


# --- the task reads due sites, and only registered ones -------------------------------------------


async def test_a_due_site_is_read_indexed_and_recorded_and_a_quiet_tick_reads_nothing(
    tmp_path: Path,
) -> None:
    world = build(tmp_path)
    async with running(world.supervisor()) as sup:
        await until(world, CHUNKS, 2)
        await until(world, "SELECT last_refresh_status FROM web_sites", "ok")
        first = list(world.web.requests)

        assert world.web.fetched_hosts() == {HOST}  # only the registered host, never another
        assert sup.health.status_lines()  # the task reports in the health lines
        await world.rig.vt.run_for(timedelta(minutes=20))  # four ticks, nothing due
        assert world.web.requests == first


async def test_a_site_is_read_again_when_its_interval_has_passed(tmp_path: Path) -> None:
    world = build(tmp_path)
    async with running(world.supervisor()):
        await until(world, "SELECT last_refresh_status FROM web_sites", "ok")
        before = len(world.web.requests)

        await world.rig.vt.fast_forward(timedelta(hours=25))
        for _ in range(100):  # the last tick's read runs on the loop; let it finish
            if len(world.web.requests) > before:
                break
            await anyio.sleep(0.05)

        assert len(world.web.requests) > before  # read again, once its 24 hours were up
        assert one(world.rig.db, "SELECT COUNT(*) FROM web_site_pages") == 2


async def test_an_unreadable_site_is_marked_failed_and_the_others_are_still_read(
    tmp_path: Path,
) -> None:
    world = build(tmp_path, hosts=(HOST, OTHER_HOST))
    world.web.pages[f"https://{HOST}/docs"] = Reply(error=FetchFailure.NETWORK)
    async with running(world.supervisor()) as sup:
        await until(
            world, "SELECT COUNT(*) FROM web_sites WHERE last_refresh_status IS NOT NULL", 2
        )
        await world.rig.vt.settle()

        rows = dict(
            sqlite3.connect(world.rig.db).execute("SELECT host, last_refresh_status FROM web_sites")
        )
        assert rows == {HOST: RefreshStatus.FAILED.value, OTHER_HOST: RefreshStatus.OK.value}
        # The status rows are written before the purge and embed steps; the health note after
        # them, so a slow runner can look between the two. Wait for the note the same bounded way.
        lines = " ".join(sup.health.status_lines())
        for _ in range(100):
            if "1 trusted site(s) could not be read" in lines:
                break
            await world.rig.vt.settle(12)
            await anyio.sleep(0.05)
            lines = " ".join(sup.health.status_lines())
        assert "1 trusted site(s) could not be read" in lines
        assert HOST not in lines and "network" not in lines  # counts only


async def test_a_removed_site_is_not_read_and_leaves_no_text(tmp_path: Path) -> None:
    world = build(tmp_path)
    async with running(world.supervisor()) as sup:
        await until(world, CHUNKS, 2)
        SiteRegistry(sup.store).remove(CLI, HOST)
        world.web.requests.clear()

        await world.rig.vt.fast_forward(timedelta(hours=26))
        await world.rig.vt.settle()

        assert world.web.requests == []
        assert one(world.rig.db, "SELECT COUNT(*) FROM retrieval_chunks") == 0


async def test_expired_pages_are_purged_by_the_task(tmp_path: Path) -> None:
    world = build(tmp_path)
    async with running(world.supervisor()):
        await until(world, CHUNKS, 2)
        world.web.pages[f"https://{HOST}/docs"] = Reply(error=FetchFailure.NETWORK)

        # Past the 168-hour time to live with the site unreachable: the rows are gone, not just
        # hidden from search.
        await world.rig.vt.fast_forward(timedelta(hours=170))
        await until(world, CHUNKS, 0)


# --- embedding is a GPU job: under the model lock -------------------------------------------------


async def test_the_embedding_of_fresh_pages_runs_under_the_model_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The periodic index pass embeds any chunk without the lock (it always has, for every corpus);
    # silence it here so the only embedder is the refresh task's.
    monkeypatch.setattr(runtime_module, "INDEX_IDLE_S", 10.0**6)
    world = build(tmp_path, dense=True)
    async with running(world.supervisor()):
        await until(world, "SELECT COUNT(*) FROM chunk_vectors", 2)

        assert world.embedder.locked_at_call and all(world.embedder.locked_at_call)


async def test_the_refresh_waits_for_a_busy_model_before_embedding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "INDEX_IDLE_S", 10.0**6)
    world = build(tmp_path, dense=True)
    sup = world.supervisor()
    async with running(sup):
        async with sup.model_lock:  # a question is being answered
            await until(world, CHUNKS, 2)  # the text is in...
            await world.rig.vt.settle()
            assert one(world.rig.db, "SELECT COUNT(*) FROM chunk_vectors") == 0  # ...vectors wait
            assert world.embedder.locked_at_call == []
        await until(world, "SELECT COUNT(*) FROM chunk_vectors", 2)


async def test_without_a_dense_lane_nothing_is_embedded(tmp_path: Path) -> None:
    world = build(tmp_path)  # the lexical profile builds no index
    async with running(world.supervisor()):
        await until(world, CHUNKS, 2)

        assert world.embedder.locked_at_call == []


# --- the real wiring of `pa run` ------------------------------------------------------------------


def runtime_parts(
    tmp_path: Path, mode: RuntimeMode, fetcher: Any = None
) -> tuple[RuntimeParts, Callable[[], Awaitable[None]]]:
    settings = settings_for(tmp_path, mode=mode)
    seams = RuntimeSeams(secrets=memory_secrets(), web_fetcher=fetcher)
    return app._runtime_parts(settings, OWNER, seams)  # pyright: ignore[reportPrivateUsage] - the wiring under test


def test_fixture_mode_never_reads_the_live_web_but_still_has_the_sites_service(
    tmp_path: Path,
) -> None:
    parts, _close = runtime_parts(tmp_path, RuntimeMode.FIXTURE)
    store = open_store(tmp_path / "pa.db")
    try:
        assert parts.web is not None and parts.sites is not None
        assert parts.web(store) is None  # no refresh task, so no fetch
        assert parts.sites(store) is parts.sites(store)  # one service per process
    finally:
        store.close()


async def test_personal_mode_builds_the_real_fetcher_once_and_closes_it(tmp_path: Path) -> None:
    parts, close = runtime_parts(tmp_path, RuntimeMode.PERSONAL)
    store = open_store(tmp_path / "pa.db")
    try:
        assert parts.web is not None and parts.sites is not None
        services = parts.web(store)
        assert services is not None and parts.web(store) is services
        assert services.sites is parts.sites(store)  # the same service the owner channel gets
        fetcher = services.reference._crawler._fetcher  # pyright: ignore[reportPrivateUsage] - what the wiring chose
        assert isinstance(fetcher, HttpxFetcher)
        await close()
        assert fetcher._client.is_closed  # pyright: ignore[reportPrivateUsage] - closed with the run
    finally:
        store.close()


def test_a_seam_fetcher_is_used_in_any_mode(tmp_path: Path) -> None:
    web = FakeWeb()
    parts, _ = runtime_parts(tmp_path, RuntimeMode.FIXTURE, fetcher=web)
    store = open_store(tmp_path / "pa.db")
    try:
        assert parts.web is not None
        services = parts.web(store)
        assert services is not None
        assert services.reference._crawler._fetcher is web  # pyright: ignore[reportPrivateUsage] - the seam
    finally:
        store.close()


# --- forget: every reference text goes with an account's erasure ---------------------------------


def test_forgetting_a_connection_unregisters_the_sites_and_erases_every_reference_chunk(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_x", "fake_mail"))
    with open_store(db) as store:
        registry = SiteRegistry(store)
        for host in (HOST, OTHER_HOST):
            registry.add(
                CLI,
                parse_site_url(f"https://{host}/docs"),
                refresh_hours=24,
                now=START,
                max_sites=20,
            )
        chunks = ChunkIndex(store)
        for ref in (f"{HOST}/docs", f"{OTHER_HOST}/docs", "stray.example.org/x"):
            chunks.index_texts(
                CLI,
                Corpus.REFERENCE,
                [
                    TextItem(
                        source_kind="web",
                        source_ref=ref,
                        text="Some synthetic page text that is long enough to index.",
                        label=ref.split("/")[0],
                        at=START,
                        expires_at=START + timedelta(days=7),
                    )
                ],
            )
        with store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM retrieval_chunks").fetchone()[0] == 3

        store.connections.set_connection_state(
            CLI, ConnectionId("conn_x"), ConnectionState.FORGOTTEN, START
        )

        with store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM web_sites").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM web_site_pages").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM retrieval_chunks").fetchone()[0] == 0


def test_forgetting_a_connection_leaves_another_owners_sites_alone(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    other = OwnerId("owner_other")
    seed(db, ("conn_x", "fake_mail"))
    seed(db, ("conn_y", "fake_mail"), owner=other)
    other_ctx = issue_trusted_context(other, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        registry = SiteRegistry(store)
        registry.add(
            other_ctx,
            parse_site_url(f"https://{HOST}/docs"),
            refresh_hours=24,
            now=START,
            max_sites=20,
        )
        store.connections.set_connection_state(
            CLI, ConnectionId("conn_x"), ConnectionState.FORGOTTEN, START
        )
        assert registry.count(other_ctx) == 1


async def test_forget_all_and_the_sql_erase_agree(tmp_path: Path) -> None:
    """The repository erases in SQL what `ReferenceIndex.forget_all` erases through the service;
    both leave no site, page row or reference chunk behind."""
    ends: list[tuple[int, int, int]] = []
    for how in ("service", "forget"):
        db = tmp_path / f"{how}.db"
        seed(db, ("conn_x", "fake_mail"))
        with open_store(db) as store:
            web = FakeWeb()
            web.pages[f"https://{HOST}/docs"] = page("Guide", "Tea guide.")
            registry = SiteRegistry(store)
            registry.add(
                CLI,
                parse_site_url(f"https://{HOST}/docs"),
                refresh_hours=24,
                now=START,
                max_sites=20,
            )
            settings = app.Settings(_env_file=None, mode=RuntimeMode.FIXTURE)  # pyright: ignore[reportCallIssue] - runtime-only argument
            services = build_web_services(store, web.clock, settings, web, sleep=web.sleep)
            await services.reference.refresh_site(CLI, HOST)
            assert services.registry.total_chunks(CLI) > 0
            if how == "service":
                ReferenceIndex.forget_all(services.reference, CLI)
            else:
                store.connections.set_connection_state(
                    CLI, ConnectionId("conn_x"), ConnectionState.FORGOTTEN, START
                )
            with store.db.reader() as conn:
                ends.append(
                    tuple(
                        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed names
                        for table in ("web_sites", "web_site_pages", "retrieval_chunks")
                    )  # pyright: ignore[reportArgumentType] - three counts
                )
    assert ends == [(0, 0, 0), (0, 0, 0)]


def test_forgetting_a_connection_erases_replies_that_cited_any_site(tmp_path: Path) -> None:
    from tests.integration.d6_support import SOURCE_CONN
    from tests.integration.sites_support import build_rig, owner_ctx, reply_rows, store_reply

    rig = build_rig(tmp_path)
    try:
        rig.register()
        store_reply(rig, 1, (f"reference:{HOST}/docs/tea",))
        store_reply(rig, 2, ("event:evt_y",))

        rig.store.connections.set_connection_state(
            owner_ctx(), SOURCE_CONN, ConnectionState.FORGOTTEN, START
        )

        assert reply_rows(rig)[0][0] == "[erased]"
        assert rig.count("SELECT COUNT(*) FROM web_sites") == 0
    finally:
        rig.store.close()


# --- D5.7 fix round: the start-up sweep ----------------------------------------------------------


def _stray(db: Path, ref: str) -> None:
    with open_store(db) as store:
        ChunkIndex(store).index_texts(
            CLI,
            Corpus.REFERENCE,
            [
                TextItem(
                    source_kind="web",
                    source_ref=ref,
                    text="A stray page that no registered site accounts for.",
                    label=ref.split("/")[0],
                    at=START,
                    expires_at=START + timedelta(days=7),
                )
            ],
        )


async def test_start_up_erases_reference_chunks_no_registered_site_accounts_for(
    tmp_path: Path,
) -> None:
    world = build(tmp_path)
    for ref in ("gone.example.org/docs/a", f"{HOST}/blog/outside-the-prefix", f"{HOST}/docs/ok"):
        _stray(world.rig.db, ref)
    assert one(world.rig.db, CHUNKS) == 3

    async with running(world.supervisor()):
        await until(world, "SELECT COUNT(*) FROM web_sites WHERE last_refresh_status='ok'", 1)

        refs = {
            r[0]
            for r in sqlite3.connect(world.rig.db).execute(
                "SELECT source_ref FROM retrieval_chunks WHERE corpus='reference'"
            )
        }
        # The strays are gone; what the refresh wrote for the registered site is there.
        assert "gone.example.org/docs/a" not in refs
        assert f"{HOST}/blog/outside-the-prefix" not in refs
        assert f"{HOST}/docs" in refs


def test_the_sweep_keeps_the_pages_a_site_accounts_for(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_x", "fake_mail"))
    with open_store(db) as store:
        registry = SiteRegistry(store)
        registry.add(
            CLI, parse_site_url(f"https://{HOST}/docs"), refresh_hours=24, now=START, max_sites=20
        )
    _stray(db, f"{HOST}/docs/kept")
    _stray(db, "stray.example.org/x")
    with open_store(db) as store:
        registry = SiteRegistry(store)

        assert registry.sweep_unaccounted(CLI) == 1
        assert registry.sweep_unaccounted(CLI) == 0  # idempotent
        assert registry.total_chunks(CLI) == 1
