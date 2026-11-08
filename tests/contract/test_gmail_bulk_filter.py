"""The Gmail adapter's bulk gate and sender exclusions (D3.x), against the fake Gmail API.

Synthetic mail only. A filtered message must not become an event, must not reach the store with
a body, and must leave only a content-free counter. The gate runs where a fetched message is
staged, so rebuild, incremental and a label re-add all see the same rule.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import GmailAdapter
from pa.connectors.gmail_filter import (
    BulkHeaders,
    FilterCounters,
    SenderExclusions,
)
from pa.core.canonical import payload_hash
from pa.core.clock import VirtualClock
from pa.core.ids import BatchId, ConnectionId, OwnerId, new_id
from pa.core.models import (
    BatchState,
    ProviderPage,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_gmail")
CONN = ConnectionId("conn_gmail")
MAILBOX = "owner@example.test"
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)

SIGNALS = {
    "list_unsubscribe": BulkHeaders(list_unsubscribe="<https://shop.example.test/u>"),
    "list_id": BulkHeaders(list_id="<deals.shop.example.test>"),
    "precedence": BulkHeaders(precedence="bulk"),
    "auto_submitted": BulkHeaders(auto_submitted="auto-generated"),
    "auto_response_suppress": BulkHeaders(auto_response_suppress="All"),
}
MARKER_BODY = "synthetic body text that must never be stored"


def batch(mode: SyncMode = SyncMode.REBUILD) -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId(new_id("batch")),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        query_fingerprint=payload_hash({"provider": "gmail"}),
        mode=mode,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=NOW,
        updated_at=NOW,
    )


def adapter(api: FakeGmailApi, folder: Path | None = None) -> GmailAdapter:
    clock = VirtualClock(NOW)
    return GmailAdapter(
        api,
        owner_id=OWNER,
        connection_id=CONN,
        mailbox=MAILBOX,
        clock=clock,
        exclusions=None if folder is None else SenderExclusions(folder),
        counters=None if folder is None else FilterCounters(folder, clock),
    )


async def page(a: GmailAdapter, token: str | None = None) -> ProviderPage:
    result = await a.fetch_page(
        batch(SyncMode.INCREMENTAL if token else SyncMode.REBUILD), token, None
    )
    assert isinstance(result, ProviderPage)
    return result


def counts(folder: Path) -> dict[str, int]:
    return FilterCounters(folder, VirtualClock(NOW)).today()


@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(SIGNALS))
async def test_each_header_signal_keeps_a_message_out_and_a_plain_one_passes(
    tmp_path: Path, name: str
) -> None:
    api = FakeGmailApi()
    api.add_message("m_plain", body=MARKER_BODY)
    api.add_message("m_bulk", body=MARKER_BODY, bulk=SIGNALS[name])

    result = await page(adapter(api, tmp_path))

    assert [i.event.provider_id for i in result.items] == ["m_plain"]
    assert counts(tmp_path) == {name: 1}


@pytest.mark.anyio
async def test_a_filtered_message_is_no_event_and_its_text_is_in_no_item(tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message("m_bulk", body=MARKER_BODY, bulk=SIGNALS["list_id"])

    result = await page(adapter(api, tmp_path))

    assert result.items == () and result.rejected == ()  # not even a quarantine row
    stored = (tmp_path / "filtered-mail.json").read_text(encoding="utf-8")
    assert json.loads(stored) == {"days": {"2026-10-26": {"list_id": 1}}}
    assert "m_bulk" not in stored and MARKER_BODY not in stored


@pytest.mark.anyio
async def test_the_owners_own_sent_mail_is_never_filtered(tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message(
        "m_mine",
        from_=f"Owner <{MAILBOX}>",
        labels=("INBOX", "SENT"),
        bulk=BulkHeaders(list_id="<my-list.example.test>", precedence="bulk"),
    )

    result = await page(adapter(api, tmp_path))

    assert [i.event.provider_id for i in result.items] == ["m_mine"]
    assert counts(tmp_path) == {}


@pytest.mark.anyio
async def test_an_inbound_message_that_only_writes_the_owners_address_is_filtered(
    tmp_path: Path,
) -> None:
    """From is a header anyone can write: only a SENT label makes it the owner's."""
    api = FakeGmailApi()
    api.add_message("m_spoof", from_=f"Owner <{MAILBOX}>", bulk=SIGNALS["list_unsubscribe"])

    result = await page(adapter(api, tmp_path))

    assert result.items == ()
    assert counts(tmp_path) == {"list_unsubscribe": 1}


@pytest.mark.anyio
async def test_a_gate_without_a_folder_still_filters_and_counts_nothing() -> None:
    api = FakeGmailApi()
    api.add_message("m_bulk", bulk=SIGNALS["precedence"])
    api.add_message("m_plain")

    result = await page(adapter(api))

    assert [i.event.provider_id for i in result.items] == ["m_plain"]


@pytest.mark.anyio
async def test_an_excluded_address_and_an_excluded_domain_are_not_read(tmp_path: Path) -> None:
    exclusions = SenderExclusions(tmp_path)
    exclusions.add("Promo@Shop.Example.test")
    exclusions.add("@news.example.test")
    api = FakeGmailApi()
    api.add_message("m_addr", from_="Promo <promo@shop.example.test>")
    api.add_message("m_dom", from_="Digest <digest@NEWS.example.test>")
    api.add_message("m_other", from_="Friend <friend@shop.example.test>")
    api.add_message("m_sub", from_="X <x@a.news.example.test>")

    result = await page(adapter(api, tmp_path))

    assert sorted(i.event.provider_id for i in result.items) == ["m_other", "m_sub"]
    assert counts(tmp_path) == {"excluded_sender": 2}


@pytest.mark.anyio
async def test_excluding_the_owners_own_address_does_not_hide_the_owners_sent_mail(
    tmp_path: Path,
) -> None:
    SenderExclusions(tmp_path).add(f"@{MAILBOX.split('@')[1]}")
    api = FakeGmailApi()
    api.add_message("m_mine", from_=f"Owner <{MAILBOX}>", labels=("INBOX", "SENT"))

    result = await page(adapter(api, tmp_path))

    assert [i.event.provider_id for i in result.items] == ["m_mine"]


@pytest.mark.anyio
async def test_an_unreadable_exclude_list_stops_the_page_and_stages_nothing(tmp_path: Path) -> None:
    (tmp_path / "excluded-senders.json").write_bytes(b"{broken")
    api = FakeGmailApi()
    api.add_message("m_plain")

    with pytest.raises(PaError) as caught:
        await page(adapter(api, tmp_path))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


@pytest.mark.anyio
async def test_rebuild_and_incremental_filter_the_same_messages(tmp_path: Path) -> None:
    """The same mailbox, read once as a rebuild and once as it arrives through history."""

    def fill(api: FakeGmailApi) -> None:
        api.add_message("m1")
        api.add_message("m2", bulk=SIGNALS["list_id"])
        api.add_message("m3", from_="Promo <promo@shop.example.test>")
        api.add_message("m4", bulk=SIGNALS["auto_submitted"])
        api.add_message(
            "m5", from_=f"Owner <{MAILBOX}>", labels=("INBOX", "SENT"), bulk=SIGNALS["list_id"]
        )

    rebuilt_api = FakeGmailApi()
    fill(rebuilt_api)
    rebuilt_folder = tmp_path / "rebuilt"
    SenderExclusions(rebuilt_folder).add("@shop.example.test")
    rebuilt = await page(adapter(rebuilt_api, rebuilt_folder))

    live_api = FakeGmailApi()
    start = str(live_api.history_id)
    fill(live_api)
    live_folder = tmp_path / "live"
    SenderExclusions(live_folder).add("@shop.example.test")
    live = await page(adapter(live_api, live_folder), start)

    assert sorted(i.event.provider_id for i in rebuilt.items) == ["m1", "m5"]
    assert sorted(i.event.provider_id for i in live.items) == ["m1", "m5"]
    assert (
        counts(rebuilt_folder)
        == counts(live_folder)
        == {
            "list_id": 1,
            "excluded_sender": 1,
            "auto_submitted": 1,
        }
    )


@pytest.mark.anyio
async def test_a_label_readd_of_a_bulk_message_is_filtered_too(tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message("m1", labels=("INBOX", "STARRED"), bulk=SIGNALS["list_unsubscribe"])
    start = str(api.history_id)
    api.remove_label("m1", "INBOX")
    api.add_label("m1", "INBOX")

    result = await page(adapter(api, tmp_path), start)

    assert all(i.event.event_kind.value != "email" for i in result.items)  # no text comes back
    assert counts(tmp_path) == {"list_unsubscribe": 1}
