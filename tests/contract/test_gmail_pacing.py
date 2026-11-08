"""D3.3 fix: the first Gmail read gets past Google's rate limit.

A real rebuild staged 500 messages and then failed six times in a row with `rate_limited`: six
parallel `messages.get` calls tripped Google's per-user limits on every retry. The adapter now
reads two at a time, at most ten a second, and pauses and repeats the unfinished reads of a page
when Google asks it to slow down. Everything runs on a virtual clock whose `sleep` advances it, so
no test waits for real.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import httpx
import pytest
from tests.gmail_pacing_support import FailFirst, QuotaFake, Time

from pa.connectors.base import RateLimited
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import (
    DEFAULT_CONCURRENCY,
    DEFAULT_GETS_PER_SECOND,
    GmailAdapter,
    GmailMessage,
)
from pa.connectors.google_auth import map_http_error
from pa.core.canonical import payload_hash
from pa.core.ids import BatchId, ConnectionId, OwnerId, new_id
from pa.core.models import BatchState, ProviderPage, SyncBatch, SyncMode
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_gmail")
CONN = ConnectionId("conn_gmail")
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


def make_batch() -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId(new_id("batch")),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        query_fingerprint=payload_hash({"provider": "gmail", "labels": ["INBOX"]}),
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=NOW,
        updated_at=NOW,
    )


def mailbox(api: FakeGmailApi, count: int) -> None:
    for i in range(count):
        api.add_message(f"m{i:03}")


def adapter_on(
    api: FakeGmailApi,
    time: Time,
    *,
    get_rate: float | None = DEFAULT_GETS_PER_SECOND,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> GmailAdapter:
    return GmailAdapter(
        api,
        owner_id=OWNER,
        connection_id=CONN,
        mailbox="owner@example.test",
        clock=time.clock,
        get_rate=get_rate,
        sleep=time.sleep,
        concurrency=concurrency,
    )


async def rebuild(adapter: GmailAdapter) -> list[ProviderPage]:
    pages: list[ProviderPage] = []
    page: str | None = None
    while True:
        result = await adapter.fetch_page(make_batch(), None, page)
        assert isinstance(result, ProviderPage)
        pages.append(result)
        if result.next_page is None:
            return pages
        page = result.next_page


# --- 1. pacing -----------------------------------------------------------------------------------


def test_the_default_is_two_reads_at_a_time_and_ten_a_second() -> None:
    assert DEFAULT_CONCURRENCY == 2
    assert DEFAULT_GETS_PER_SECOND == 10


@pytest.mark.anyio
async def test_a_500_message_rebuild_finishes_under_a_provider_that_limits_bursts() -> None:
    time = Time()
    api = QuotaFake(time)
    mailbox(api, 500)
    pages = await rebuild(adapter_on(api, time))
    assert sum(len(p.items) for p in pages) == 500
    assert pages[-1].final_token is not None
    assert api.rejected == 0  # the pace alone kept it under the limit, no backoff was needed
    assert len(api.get_calls) == 500


@pytest.mark.anyio
async def test_the_old_settings_do_not_finish_the_same_rebuild() -> None:
    """Six in flight and no pace: the first page trips the provider's limit, as it did live."""
    time = Time()
    api = QuotaFake(time)
    mailbox(api, 500)
    with pytest.raises(PaError) as err:
        await rebuild(adapter_on(api, time, get_rate=None, concurrency=6))
    assert err.value.category is ErrorCategory.RATE_LIMITED
    assert api.rejected > 0


@pytest.mark.anyio
async def test_the_pace_is_the_same_for_an_incremental_run() -> None:
    time = Time()
    api = QuotaFake(time)
    mailbox(api, 5)
    anchor = str(api.history_id)
    for i in range(60):
        api.add_message(f"n{i:03}")
    adapter = adapter_on(api, time)
    page = await adapter.fetch_page(make_batch(), anchor, None)
    assert isinstance(page, ProviderPage) and len(page.items) == 60
    assert api.rejected == 0
    assert time.sleeps  # it waited between reads instead of bursting


@pytest.mark.anyio
async def test_the_pace_spaces_reads_by_a_tenth_of_a_second_and_never_waits_without_need() -> None:
    time = Time()
    api = FakeGmailApi()
    mailbox(api, 4)
    await rebuild(adapter_on(api, time, concurrency=1))
    assert [round(s, 6) for s in time.sleeps] == [0.1, 0.1, 0.1]  # the first read goes at once


# --- 2. backoff inside the page ------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_rate_limit_without_retry_after_backs_off_two_four_then_eight_seconds() -> None:
    time = Time()
    api = FailFirst({"m003"}, times=3)
    mailbox(api, 6)
    adapter = adapter_on(api, time, get_rate=None)
    page = (await rebuild(adapter))[0]
    assert len(page.items) == 6
    assert time.sleeps == [2.0, 4.0, 8.0]
    assert adapter.backoffs == 3


@pytest.mark.anyio
async def test_a_retry_after_of_five_seconds_is_honoured() -> None:
    time = Time()
    api = FailFirst({"m001"}, times=1, retry_after_s=5.0)
    mailbox(api, 3)
    page = (await rebuild(adapter_on(api, time, get_rate=None)))[0]
    assert len(page.items) == 3
    assert time.sleeps == [5.0]


@pytest.mark.anyio
async def test_a_retry_after_above_the_cap_is_clamped_to_sixty_seconds() -> None:
    time = Time()
    api = FailFirst({"m001"}, times=1, retry_after_s=3600.0)
    mailbox(api, 3)
    await rebuild(adapter_on(api, time, get_rate=None))
    assert time.sleeps == [60.0]


@pytest.mark.anyio
async def test_only_the_unfinished_reads_are_repeated_and_new_reads_stop_at_the_limit() -> None:
    time = Time()
    api = FailFirst({"m002"}, times=1)
    mailbox(api, 8)
    await rebuild(adapter_on(api, time, get_rate=None, concurrency=1))
    # m000 and m001 were read before the limit and are not read again; m003 on was not started
    # until the pause was over. One extra call: the one that was limited.
    assert sorted(api.get_calls) == sorted([f"m{i:03}" for i in range(8)] + ["m002"])


@pytest.mark.anyio
async def test_three_backoffs_in_a_row_on_one_page_end_the_slice_as_rate_limited() -> None:
    time = Time()
    api = FailFirst({"m003"}, times=99)
    mailbox(api, 6)
    adapter = adapter_on(api, time, get_rate=None, concurrency=1)
    with pytest.raises(PaError) as err:
        await rebuild(adapter)
    assert err.value.category is ErrorCategory.RATE_LIMITED
    assert time.sleeps == [2.0, 4.0, 8.0]
    assert adapter.backoffs == 3
    assert isinstance(err.value, RateLimited) and err.value.backoffs == 3  # for the activity log
    assert api.get_calls.count("m003") == 4  # the first try and three repeats
    assert api.get_calls.count("m000") == 1  # read before the limit, never read again


@pytest.mark.anyio
async def test_a_failure_that_is_not_a_rate_limit_is_not_repeated() -> None:
    class Broken(FakeGmailApi):
        async def get_message(self, message_id: str) -> GmailMessage:
            raise OSError("boom SECRET-TEXT")

    time = Time()
    api = Broken()
    mailbox(api, 3)
    with pytest.raises(PaError) as err:
        await rebuild(adapter_on(api, time, get_rate=None))
    assert err.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert time.sleeps == []


@pytest.mark.anyio
async def test_backoffs_are_logged_without_any_message_id_or_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    time = Time()
    api = FailFirst({"m001"}, times=1)
    mailbox(api, 3)
    with caplog.at_level(logging.INFO, logger="pa.connectors.gmail"):
        await rebuild(adapter_on(api, time, get_rate=None))
    lines = [r.getMessage() for r in caplog.records if "backoff" in r.getMessage()]
    assert len(lines) == 1
    assert "m001" not in lines[0] and "Synthetic" not in lines[0]


# --- the provider's answer ----------------------------------------------------------------------


def _response(status: int, headers: dict[str, str], body: str = "{}") -> httpx.Response:
    return httpx.Response(status, headers=headers, text=body)


@pytest.mark.parametrize(
    ("header", "expected"),
    [("5", 5.0), (" 12 ", 12.0), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-3", None), ("", None)],
)
def test_a_429_carries_retry_after_only_when_it_is_a_plain_number(
    header: str, expected: float | None
) -> None:
    headers = {"Retry-After": header} if header else {}
    error = map_http_error("gmail", _response(429, headers))
    assert isinstance(error, RateLimited) and error.category is ErrorCategory.RATE_LIMITED
    assert error.retry_after_s == expected


def test_a_403_for_quota_is_rate_limited_with_its_retry_after_and_another_403_is_not() -> None:
    quota = '{"error": {"errors": [{"reason": "rateLimitExceeded"}]}}'
    limited = map_http_error("gmail", _response(403, {"Retry-After": "7"}, quota))
    assert isinstance(limited, RateLimited) and limited.retry_after_s == 7.0
    denied = map_http_error(
        "gmail",
        _response(403, {"Retry-After": "7"}, '{"error": {"errors": [{"reason": "forbidden"}]}}'),
    )
    assert denied.category is ErrorCategory.PERMISSION_DENIED
