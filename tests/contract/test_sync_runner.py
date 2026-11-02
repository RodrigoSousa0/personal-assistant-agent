"""SyncRunner against a scripted fake provider: slices, resumption, expiry and failures.

Synthetic data only. Each test drives `run_once` the way a scheduler would and checks the
visible result (events, cursor, jobs, batch states) rather than the runner's call sequence.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio.lowlevel
import pytest

from pa.connectors.base import AccessDenied
from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.connectors.sync import SYNC_STAGING_MAX_AGE, SyncRunner
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    SYNC_SLICE_MAX_PAGES,
    BatchState,
    Connection,
    ConnectionState,
    CursorCoverage,
    CursorExpired,
    ProviderPage,
    RuntimeMode,
    SyncBatch,
    SyncMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_sync")
CONN = ConnectionId("conn_sync")
T0 = datetime(2026, 10, 26, 8, tzinfo=UTC)
T1 = T0 + timedelta(minutes=5)
T2 = T0 + timedelta(minutes=10)
CTX = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)

TWO_PAGES = {
    None: FakePage((FakeItem("m1", "first"), FakeItem("m2", "second")), next_page="p2"),
    "p2": FakePage((FakeItem("m3", "third"),), final_token="tok-1"),
}


@pytest.fixture
def store(tmp_path: Path):
    with open_store(tmp_path / "runner.db") as opened:
        opened.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_fake",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield opened


@pytest.fixture
def runner(store: Store) -> SyncRunner:
    return SyncRunner(store.sync, store.jobs)


def provider_ids(store: Store) -> list[str]:
    return [e.provider_id for e in store.events.list_events(CTX)]


def job_count(store: Store) -> int:
    with store.db.reader() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def batch_states(store: Store) -> list[str]:
    with store.db.reader() as conn:
        return [r[0] for r in conn.execute("SELECT state FROM sync_batches ORDER BY rowid")]


def staged_count(store: Store) -> int:
    with store.db.reader() as conn:
        return conn.execute("SELECT COUNT(*) FROM sync_staged_events").fetchone()[0]


# --- acceptance 1 ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_two_pages_publish_then_jobs_are_materialized(
    store: Store, runner: SyncRunner
) -> None:
    seen_before_publication: list[tuple[int, int]] = []

    def watch(batch: SyncBatch, token: str | None, page: str | None) -> None:
        seen_before_publication.append((len(provider_ids(store)), job_count(store)))

    provider = FakeProvider(TWO_PAGES, on_fetch=watch)
    receipt = await runner.run_once(CTX, provider, CONN, T1)

    assert receipt is not None
    assert (receipt.events_new, receipt.events_duplicate) == (3, 0)
    assert (receipt.cursor.version, receipt.cursor.token) == (1, "tok-1")
    assert provider_ids(store) == ["m1", "m2", "m3"]
    assert job_count(store) == 3
    assert seen_before_publication == [(0, 0), (0, 0)]  # nothing visible while staging
    assert provider.calls == [(None, None), (None, "p2")]  # first sync is a rebuild
    assert staged_count(store) == 0


# --- acceptance 2 ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_redelivery_counts_duplicates_makes_no_jobs_and_advances_the_cursor(
    store: Store, runner: SyncRunner
) -> None:
    await runner.run_once(CTX, FakeProvider(TWO_PAGES), CONN, T1)
    again = FakeProvider(
        {None: FakePage((FakeItem("m1", "first"), FakeItem("m3", "third")), final_token="tok-2")}
    )
    receipt = await runner.run_once(CTX, again, CONN, T2)

    assert receipt is not None
    assert (receipt.events_new, receipt.events_duplicate) == (0, 2)
    assert (receipt.cursor.version, receipt.cursor.token) == (2, "tok-2")
    assert again.calls == [("tok-1", None)]  # incremental from the published token
    assert job_count(store) == 3


# --- acceptance 3 ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_crash_after_page_one_publishes_nothing_and_the_restart_resumes(
    store: Store, runner: SyncRunner
) -> None:
    # The "crash": page one was staged, then the process died before page two.
    batch = store.sync.begin_batch(CTX, CONN, FakeProvider(TWO_PAGES).query_fingerprint(), T0)
    seed = FakeProvider(TWO_PAGES)
    first = await seed.fetch_page(batch, None, None)
    assert isinstance(first, ProviderPage)
    store.sync.stage_page(CTX, batch.batch_id, first, T0, requested_page=None)
    assert provider_ids(store) == []
    assert store.sync.get_cursor(CTX, CONN, seed.query_fingerprint()) is None

    restarted = FakeProvider(TWO_PAGES)
    receipt = await runner.run_once(CTX, restarted, CONN, T1)

    assert restarted.calls == [(None, "p2")]  # resumed from next_page, page one not refetched
    assert receipt is not None and receipt.batch_id == batch.batch_id
    assert provider_ids(store) == ["m1", "m2", "m3"]
    assert batch_states(store) == ["published"]


@pytest.mark.anyio
async def test_a_batch_from_an_older_generation_is_abandoned_and_the_sync_restarts(
    store: Store, runner: SyncRunner
) -> None:
    provider = FakeProvider(TWO_PAGES)
    old = store.sync.begin_batch(CTX, CONN, provider.query_fingerprint(), T0)
    first = await provider.fetch_page(old, None, None)
    assert isinstance(first, ProviderPage)
    store.sync.stage_page(CTX, old.batch_id, first, T0, requested_page=None)
    store.connections.set_connection_state(CTX, CONN, ConnectionState.PAUSED, T1)
    store.connections.set_connection_state(CTX, CONN, ConnectionState.ACTIVE, T1)

    restarted = FakeProvider(TWO_PAGES)
    receipt = await runner.run_once(CTX, restarted, CONN, T2)

    assert restarted.calls == [(None, None), (None, "p2")]  # from the first page again
    assert receipt is not None and receipt.batch_id != old.batch_id
    assert batch_states(store) == ["abandoned", "published"]
    assert receipt.cursor.connection_generation == 3


@pytest.mark.anyio
async def test_a_complete_but_unpublished_batch_publishes_without_fetching(
    store: Store, runner: SyncRunner
) -> None:
    provider = FakeProvider(TWO_PAGES)
    batch = store.sync.begin_batch(CTX, CONN, provider.query_fingerprint(), T0)
    for page_token in (None, "p2"):
        page = await provider.fetch_page(batch, None, page_token)
        assert isinstance(page, ProviderPage)
        batch = store.sync.stage_page(CTX, batch.batch_id, page, T0, requested_page=page_token)
    assert batch.state is BatchState.COMPLETE  # crash between the last page and publication

    restarted = FakeProvider(TWO_PAGES)
    receipt = await runner.run_once(CTX, restarted, CONN, T1)
    assert restarted.calls == []
    assert receipt is not None and receipt.events_new == 3 and job_count(store) == 3


@pytest.mark.anyio
async def test_a_slice_stops_after_the_page_budget_and_the_next_run_resumes(
    store: Store, runner: SyncRunner
) -> None:
    last = SYNC_SLICE_MAX_PAGES  # one page more than a slice may fetch
    pages: dict[str | None, FakePage | CursorExpired] = {
        None if i == 0 else f"p{i}": FakePage(
            (FakeItem(f"m{i}", f"text {i}"),), next_page=f"p{i + 1}"
        )
        for i in range(last)
    }
    pages[f"p{last}"] = FakePage((FakeItem(f"m{last}", f"text {last}"),), final_token="tok-1")
    provider = FakeProvider(pages)

    assert await runner.run_once(CTX, provider, CONN, T1) is None
    assert len(provider.calls) == SYNC_SLICE_MAX_PAGES
    assert provider_ids(store) == [] and batch_states(store) == ["staging"]
    assert store.sync.get_cursor(CTX, CONN, provider.query_fingerprint()) is None

    receipt = await runner.run_once(CTX, provider, CONN, T2)
    assert receipt is not None and receipt.events_new == last + 1
    assert len(provider.calls) == SYNC_SLICE_MAX_PAGES + 1
    assert provider.calls[-1] == (None, f"p{last}")
    assert batch_states(store) == ["published"]


# --- acceptance 5 ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_pausing_between_pages_publishes_nothing(store: Store, runner: SyncRunner) -> None:
    def pause(batch: SyncBatch, token: str | None, page: str | None) -> None:
        if page == "p2":
            store.connections.set_connection_state(CTX, CONN, ConnectionState.PAUSED, T1)

    provider = FakeProvider(TWO_PAGES, on_fetch=pause)
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, provider, CONN, T1)

    assert err.value.category is ErrorCategory.STALE_REVISION
    assert provider_ids(store) == [] and job_count(store) == 0
    assert store.sync.get_cursor(CTX, CONN, provider.query_fingerprint()) is None
    assert batch_states(store) == ["abandoned"] and staged_count(store) == 0


# --- acceptance 6 ---------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("status", [410, 404])
async def test_an_expired_cursor_marks_rebuild_and_the_next_run_rebuilds_from_none(
    store: Store, runner: SyncRunner, status: int
) -> None:
    await runner.run_once(CTX, FakeProvider(TWO_PAGES), CONN, T1)
    provider = FakeProvider(
        {None: CursorExpired(provider_status=status)},
        rebuild_pages={
            None: FakePage((FakeItem("m1", "first"), FakeItem("m4", "fourth")), final_token="tok-9")
        },
        expired_tokens=() if status == 404 else ("tok-1",),
    )
    fingerprint = provider.query_fingerprint()

    assert await runner.run_once(CTX, provider, CONN, T2) is None
    cursor = store.sync.get_cursor(CTX, CONN, fingerprint)
    assert cursor is not None
    assert (cursor.coverage, cursor.token, cursor.version) == (
        CursorCoverage.REBUILD_REQUIRED,
        "tok-1",
        1,
    )
    assert provider_ids(store) == ["m1", "m2", "m3"]  # published history untouched
    assert provider.calls == [("tok-1", None)]

    receipt = await runner.run_once(CTX, provider, CONN, T2)
    assert provider.calls[-1] == (None, None)  # a rebuild starts from no token
    assert receipt is not None and (receipt.events_new, receipt.events_duplicate) == (1, 1)
    assert (receipt.cursor.coverage, receipt.cursor.version) == (CursorCoverage.COMPLETE, 2)
    assert receipt.cursor.token == "tok-9"
    batch = store.sync.get_batch(CTX, receipt.batch_id)
    assert batch is not None and batch.mode is SyncMode.REBUILD
    assert provider_ids(store) == ["m1", "m2", "m3", "m4"]


# --- failures: adapter errors, bad items, conflicts --------------------------------------------


@pytest.mark.anyio
async def test_an_adapter_exception_is_source_unavailable_with_the_cursor_unchanged(
    store: Store, runner: SyncRunner
) -> None:
    await runner.run_once(CTX, FakeProvider(TWO_PAGES), CONN, T1)
    failing = FakeProvider(TWO_PAGES, fail_with=ConnectionError("provider said: SECRET-BODY"))
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, failing, CONN, T2)

    assert err.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "SECRET-BODY" not in str(err.value)  # source and provider text is not echoed
    cursor = store.sync.get_cursor(CTX, CONN, failing.query_fingerprint())
    assert cursor is not None and (cursor.version, cursor.token) == (1, "tok-1")
    # A transient failure keeps the batch (empty here) so the next run resumes it.
    assert batch_states(store) == ["published", "staging"] and staged_count(store) == 0


@pytest.mark.anyio
async def test_a_rate_limited_page_two_keeps_page_one_and_the_next_run_resumes_at_p2(
    store: Store, runner: SyncRunner
) -> None:
    def limit_once(batch: SyncBatch, token: str | None, page: str | None) -> None:
        if page == "p2" and limited.calls.count((None, "p2")) == 1:  # first time p2 is asked for
            raise PaError(ErrorCategory.RATE_LIMITED, "provider asked to slow down")

    limited = FakeProvider(TWO_PAGES, on_fetch=limit_once)
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, limited, CONN, T1)
    assert err.value.category is ErrorCategory.RATE_LIMITED  # the typed category survives
    assert batch_states(store) == ["staging"] and staged_count(store) == 2
    assert provider_ids(store) == []  # still nothing visible

    receipt = await runner.run_once(CTX, limited, CONN, T2)
    assert limited.calls == [(None, None), (None, "p2"), (None, "p2")]  # page one not refetched
    assert receipt is not None and receipt.events_new == 3
    assert batch_states(store) == ["published"]


@pytest.mark.anyio
@pytest.mark.parametrize("category", [ErrorCategory.PERMISSION_DENIED, ErrorCategory.INVALID_INPUT])
async def test_an_adapter_failure_that_cannot_succeed_on_retry_abandons_the_batch(
    store: Store, runner: SyncRunner, category: ErrorCategory
) -> None:
    broken = FakeProvider(TWO_PAGES, fail_with=PaError(category, "adapter refused"))
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, broken, CONN, T1)
    assert err.value.category is category
    assert batch_states(store) == ["abandoned"]


@pytest.mark.anyio
async def test_a_credential_mismatch_abandons_the_batch(store: Store, runner: SyncRunner) -> None:
    """One of the three failures that end a batch as revoked (D3.20b S4): the stored credential is
    another account's, so nothing staged under this connection may be kept."""
    from pa.ops.sources import CredentialMismatch

    broken = FakeProvider(
        TWO_PAGES, fail_with=CredentialMismatch(ErrorCategory.PERMISSION_DENIED, "another account")
    )
    with pytest.raises(CredentialMismatch):
        await runner.run_once(CTX, broken, CONN, T1)
    assert batch_states(store) == ["abandoned"]


@pytest.mark.anyio
async def test_a_refused_request_keeps_the_staged_pages_and_the_next_run_resumes(
    store: Store, runner: SyncRunner
) -> None:
    """D3.20b S4: a 401 or 403 says the request was refused, not that the consent is gone. The
    batch used to be abandoned, so a rebuild half way through restarted at page one; it now stays
    and the next run continues where it stopped."""
    refusing = FakeProvider(TWO_PAGES)

    def refuse_second_page(batch: SyncBatch, token: str | None, page: str | None) -> None:
        if page == "p2":
            refusing.fail_with = AccessDenied(ErrorCategory.PERMISSION_DENIED, "refused")

    refusing.on_fetch = refuse_second_page
    with pytest.raises(AccessDenied):
        await runner.run_once(CTX, refusing, CONN, T1)
    assert batch_states(store) == ["staging"]  # kept
    assert provider_ids(store) == []  # still nothing visible

    refusing.fail_with, refusing.on_fetch = None, None
    receipt = await runner.run_once(CTX, refusing, CONN, T2)
    assert receipt is not None and receipt.events_new == 3
    assert refusing.calls == [(None, None), (None, "p2"), (None, "p2")]  # page one not refetched
    assert batch_states(store) == ["published"]


@pytest.mark.anyio
async def test_a_refused_request_is_still_recorded_as_a_permission_failure(
    store: Store, runner: SyncRunner
) -> None:
    """The owner notice reads `permission_denied` from the sync state, so keeping the batch must
    not hide the category."""
    refusing = FakeProvider(
        TWO_PAGES, fail_with=AccessDenied(ErrorCategory.PERMISSION_DENIED, "refused")
    )
    for at in (T1, T2):
        with pytest.raises(AccessDenied):
            await runner.run_once(CTX, refusing, CONN, at)
    state = store.sync.get_sync_state(CTX, CONN, refusing.query_fingerprint())
    assert state is not None
    assert (state.last_failure_category, state.consecutive_failures) == (
        ErrorCategory.PERMISSION_DENIED,
        2,
    )


# --- concurrent runs and stale expiry ------------------------------------------------------------


class _Yielding(FakeProvider):
    """Gives other tasks a turn on every fetch, as a real network call would."""

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        await anyio.lowlevel.checkpoint()
        return await super().fetch_page(batch, token, page)


@pytest.mark.anyio
async def test_two_interleaved_runs_publish_one_batch_once_and_the_loser_sees_stale(
    store: Store, runner: SyncRunner
) -> None:
    first, second = _Yielding(TWO_PAGES), _Yielding(TWO_PAGES)
    results = await asyncio.gather(
        runner.run_once(CTX, first, CONN, T1),
        runner.run_once(CTX, second, CONN, T1),
        return_exceptions=True,
    )

    receipts = [r for r in results if not isinstance(r, BaseException)]
    errors = [r for r in results if isinstance(r, PaError)]
    assert len(receipts) == 1 and len(errors) == 1
    assert errors[0].category is ErrorCategory.STALE_REVISION
    receipt = receipts[0]
    assert receipt is not None
    assert (receipt.events_new, receipt.events_duplicate) == (3, 0)  # no phantom duplicates
    assert provider_ids(store) == ["m1", "m2", "m3"] and job_count(store) == 3
    assert batch_states(store) == ["published"]  # the loser did not end the winner's batch
    published = store.sync.get_batch(CTX, receipt.batch_id)
    assert published is not None and published.staged_items == 3
    assert receipt.cursor.version == 1


@pytest.mark.anyio
async def test_an_expiry_for_an_old_batch_does_not_flip_a_newer_healthy_cursor(
    store: Store, runner: SyncRunner
) -> None:
    await runner.run_once(CTX, FakeProvider(TWO_PAGES), CONN, T1)  # cursor v1

    def other_run_publishes(batch: SyncBatch, token: str | None, page: str | None) -> None:
        # While this run's v1 batch waits on the provider, another run publishes v2.
        rival = store.sync.begin_batch(CTX, CONN, batch.query_fingerprint, T2)
        rival_page = FakeProvider.stage_item(rival, FakeItem("m9", "ninth"))
        store.sync.stage_page(
            CTX,
            rival.batch_id,
            ProviderPage(items=(rival_page,), final_token="tok-2"),
            T2,
            requested_page=None,
        )
        store.sync.publish_batch(CTX, rival.batch_id, T2)

    expiring = FakeProvider(TWO_PAGES, expired_tokens=("tok-1",), on_fetch=other_run_publishes)
    assert await runner.run_once(CTX, expiring, CONN, T2) is None

    cursor = store.sync.get_cursor(CTX, CONN, expiring.query_fingerprint())
    assert cursor is not None
    assert (cursor.version, cursor.token, cursor.coverage) == (2, "tok-2", CursorCoverage.COMPLETE)


@pytest.mark.anyio
async def test_an_item_for_another_owner_is_refused_and_the_batch_ended(
    store: Store, runner: SyncRunner
) -> None:
    class Wrong(FakeProvider):
        async def fetch_page(
            self, batch: SyncBatch, token: str | None, page: str | None
        ) -> ProviderPage | CursorExpired:
            result = await super().fetch_page(batch, token, page)
            assert isinstance(result, ProviderPage)
            item = result.items[0]
            moved = item.model_copy(
                update={"event": item.event.model_copy(update={"owner_id": OwnerId("owner_x")})}
            )
            return result.model_copy(update={"items": (moved, *result.items[1:])})

    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, Wrong(TWO_PAGES), CONN, T1)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED
    assert batch_states(store) == ["abandoned"] and staged_count(store) == 0
    assert provider_ids(store) == []


@pytest.mark.anyio
async def test_conflicting_content_is_quarantined_and_the_rest_of_the_batch_publishes(
    store: Store, runner: SyncRunner
) -> None:
    # D3.9: this used to raise invalid_input and roll everything back on every run (the source
    # was stalled by one revision). The conflicting revision is now set aside, content-free;
    # tests/integration/test_sync_quarantine.py covers the rest of that behaviour.
    await runner.run_once(CTX, FakeProvider(TWO_PAGES), CONN, T1)
    changed = FakeProvider(
        {None: FakePage((FakeItem("m1", "rewritten"), FakeItem("m5", "x")), final_token="tok-2")}
    )
    receipt = await runner.run_once(CTX, changed, CONN, T2)
    assert receipt is not None
    assert (receipt.events_new, receipt.quarantined_count) == (1, 1)
    cursor = store.sync.get_cursor(CTX, CONN, changed.query_fingerprint())
    assert cursor is not None and cursor.version == 2
    assert provider_ids(store) == ["m1", "m2", "m3", "m5"]
    (row,) = store.sync.list_quarantine(CTX)
    assert (row.provider_id, row.revision) == ("m1", "1")


# --- acceptance 11 --------------------------------------------------------------------------


@pytest.mark.anyio
async def test_no_page_is_fetched_inside_a_write_transaction(
    store: Store, runner: SyncRunner
) -> None:
    holders: list[int | None] = []
    probes: list[str] = []

    def check(batch: SyncBatch, token: str | None, page: str | None) -> None:
        holders.append(store.writer._holder)
        try:
            with store.writer.transaction():  # raises "nested" if this thread is inside one
                probes.append("free")
        except RuntimeError:
            probes.append("inside a transaction")

    provider = FakeProvider(TWO_PAGES, on_fetch=check)
    await runner.run_once(CTX, provider, CONN, T1)

    assert len(holders) == 2
    assert all(holder != threading.get_ident() for holder in holders)
    assert probes == ["free", "free"]


@pytest.mark.anyio
async def test_empty_middle_pages_do_not_keep_a_batch_alive_past_its_age_out(
    store: Store, runner: SyncRunner
) -> None:
    # A provider that only ever answers with an empty page pointing to itself makes no
    # progress; the batch ages out from its last real activity and its next run starts over.
    stuck = FakeProvider({None: FakePage(next_page="p1"), "p1": FakePage(next_page="p1")})
    assert await runner.run_once(CTX, stuck, CONN, T1) is None
    later = T1 + SYNC_STAGING_MAX_AGE + timedelta(minutes=1)
    assert await runner.run_once(CTX, stuck, CONN, later - timedelta(hours=1)) is None
    assert batch_states(store) == ["staging"]  # still within the age-out window
    assert await runner.run_once(CTX, stuck, CONN, later) is None
    assert batch_states(store) == ["abandoned", "staging"]  # aged out, then a fresh batch began


@pytest.mark.anyio
async def test_a_provider_id_with_the_owner_command_prefix_ends_the_batch(
    store: Store, runner: SyncRunner
) -> None:
    # The prefix is reserved; a provider that sends it must not leave a batch that can never
    # publish (it would be resumed and fail forever).
    forged = FakeProvider(
        {
            None: FakePage(
                items=(FakeItem(provider_id="owner_command:x", text="x"),), final_token="t"
            )
        }
    )
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, forged, CONN, T1)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED
    assert batch_states(store) == ["abandoned"] and staged_count(store) == 0
    assert provider_ids(store) == []
