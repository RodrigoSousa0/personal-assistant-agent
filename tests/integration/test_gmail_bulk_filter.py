"""D3.x: bulk mail is filtered before John reads it. Synthetic mail only, fake Gmail transport.

Through `SyncRunner` and the real stores: a filtered message leaves no event and no body, only a
counter; the owner's exclude list is typed in the owner's channels only and retracts what is
already stored (windows, jobs, bodies); the one-time header re-check retracts only bulk mail,
paced, without fetching a body, and is safe to repeat.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.app import build_parser
from pa.channel.owner_router import ToolsAction, ToolsRequest
from pa.channel.tools_commands import ReplyShape, ToolsService
from pa.cli.local_channel import LocalOwnerChannel
from pa.cli.program import _sources_line
from pa.cli.views import SourceInfo, StatusInputs, build_status_view
from pa.connectors.base import RateLimited
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import GmailAdapter
from pa.connectors.gmail_filter import (
    BulkHeaders,
    FilterCounters,
    SenderExclusions,
    gmail_dir,
    summary,
)
from pa.connectors.sync import SyncRunner
from pa.core.clock import VirtualClock
from pa.core.models import (
    Connection,
    ConnectionState,
    JobKind,
    JobState,
    ProviderPage,
    RuntimeMode,
    TrustedChannel,
    WindowState,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.triage import build_triage_context
from pa.ops.mail_filter import recheck_stored_bulk
from pa.ops.source_admin import SourceActions
from pa.web.confirm import Binding
from tests.contract.test_gmail_bulk_filter import batch
from tests.integration.test_gmail_sync import CONN, CTX, MAILBOX, OWNER, T0, T1, T2
from tests.unit.test_owner_router import msg, router

MARKER = "synthetic body that must never be stored for filtered mail"
PROMO = "Promo <promo@shop.example.test>"
LIST = BulkHeaders(list_id="<deals.shop.example.test>")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "gmail.db") as opened:
        opened.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="gmail",
                provider_principal=MAILBOX,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield opened


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return gmail_dir(tmp_path / "data")


def adapter_for(api: FakeGmailApi, folder: Path) -> GmailAdapter:
    clock = VirtualClock(T0)
    return GmailAdapter(
        api,
        owner_id=OWNER,
        connection_id=CONN,
        mailbox=MAILBOX,
        clock=clock,
        exclusions=SenderExclusions(folder),
        counters=FilterCounters(folder, clock),
    )


def tools_for(store: Store, tmp_path: Path, clock: VirtualClock | None = None) -> ToolsService:
    return ToolsService(
        store,
        clock or VirtualClock(T2),
        mode="fixture",
        actions=SourceActions(store, clock or VirtualClock(T2)),
        data_dir=tmp_path / "data",
    )


def stored_ids(store: Store) -> dict[str, Any]:
    return {
        e.provider_id: e for e in store.events.list_events(CTX) if e.event_kind.value == "email"
    }


def windows_closed(store: Store, now: datetime) -> list[Any]:
    """The real intake and window machinery up to closed windows with pending triage jobs."""
    windows = WindowRepository(store.db)
    windows.process_event_jobs(CTX, store.jobs, "intake", now, timedelta(minutes=5))
    windows.close_due_windows(CTX, now + timedelta(hours=2))
    return [w for w in windows.list_windows(CTX) if w.state is WindowState.CLOSED]


def window_texts(store: Store) -> list[str]:
    """What triage would read: the retained, non-retracted messages of every closed window."""
    texts: list[str] = []
    for window in WindowRepository(store.db).list_windows(CTX):
        if window.state is WindowState.CLOSED:
            texts += [m.body for m in build_triage_context(CTX, store, window, set()).new]
    return texts


def pending_triage_jobs(store: Store) -> int:
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE kind = ? AND state = ?",
            (JobKind.TRIAGE_SOURCE_EVENT.value, JobState.PENDING.value),
        ).fetchone()[0]


# --- the gate at staging: no event, no body, only a counter --------------------------------------


@pytest.mark.anyio
async def test_a_filtered_message_is_no_event_and_no_body_only_a_counter(
    store: Store, folder: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_plain", subject="Lunch", body="See you at noon.")
    for i in range(3):
        api.add_message(f"m_bulk{i}", subject="Sale", body=MARKER, bulk=LIST)
    api.add_message(
        "m_auto", subject="Away", body=MARKER, bulk=BulkHeaders(auto_submitted="auto-replied")
    )

    receipt = await SyncRunner(store.sync, store.jobs).run_once(
        CTX, adapter_for(api, folder), CONN, T1
    )

    assert receipt is not None and receipt.events_new == 1
    assert list(stored_ids(store)) == ["m_plain"]
    with store.db.reader() as conn:
        bodies = [r[0] for r in conn.execute("SELECT body FROM source_bodies")]
        quarantined = conn.execute("SELECT COUNT(*) FROM sync_quarantine").fetchone()[0]
    assert all(MARKER not in body for body in bodies)
    assert quarantined == 0  # not an "unreadable item": it was a decision, not a failure
    assert FilterCounters(folder, VirtualClock(T0)).today() == {
        "list_id": 3,
        "auto_submitted": 1,
    }


@pytest.mark.anyio
async def test_a_rebuild_and_an_incremental_read_store_the_same_messages(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    def mail(api: FakeGmailApi, tag: str) -> None:
        api.add_message(f"{tag}_a", body="Plain a")
        api.add_message(f"{tag}_b", body=MARKER, bulk=LIST)
        api.add_message(f"{tag}_c", from_=PROMO, body=MARKER)
        api.add_message(f"{tag}_d", body="Plain d")

    SenderExclusions(folder).add("@shop.example.test")
    # One mailbox read by an incremental run after a rebuild...
    live = FakeGmailApi()
    mail(live, "x")
    runner = SyncRunner(store.sync, store.jobs)
    adapter = adapter_for(live, folder)
    await runner.run_once(CTX, adapter, CONN, T1)
    mail(live, "y")
    second = await runner.run_once(CTX, adapter, CONN, T2)
    assert second is not None and second.events_new == 2
    # ...and the same messages read in one rebuild, on another database.
    with open_store(tmp_path / "other.db") as other:
        other.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="gmail",
                provider_principal=MAILBOX,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        SenderExclusions(tmp_path / "other").add("@shop.example.test")
        both = FakeGmailApi()
        mail(both, "x")
        mail(both, "y")
        await SyncRunner(other.sync, other.jobs).run_once(
            CTX, adapter_for(both, tmp_path / "other"), CONN, T1
        )
        assert (
            sorted(stored_ids(other))
            == sorted(stored_ids(store))
            == [
                "x_a",
                "x_d",
                "y_a",
                "y_d",
            ]
        )


# --- the owner's list: typed, owner channels only, parity ---------------------------------------


def test_the_list_is_written_only_for_the_owners_channels(store: Store, tmp_path: Path) -> None:
    tools = tools_for(store, tmp_path)
    binding = Binding(OWNER, "telegram", "chat")
    for channel in (TrustedChannel.WORKER, TrustedChannel.FIXTURE):
        ctx = issue_trusted_context(OWNER, channel, RuntimeMode.FIXTURE)
        with pytest.raises(PaError) as caught:
            tools.handle(ctx, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=binding)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert not (tmp_path / "data" / "gmail" / "excluded-senders.json").exists()


def test_a_forwarded_quoted_or_edited_command_is_not_a_command_and_changes_nothing(
    store: Store, tmp_path: Path
) -> None:
    for overrides in ({"forwarded": True}, {"quoted_message_id": "pm_1"}, {"edited": True}):
        with pytest.raises(PaError):
            router().route(msg("/sources exclude-sender @shop.example.test", **overrides))
    # A contact typing the same line is source content, never a command.
    routed = router().route(
        msg("/sources exclude-sender @shop.example.test", sender_handle="+00 000 000 001")
    )
    assert not isinstance(routed, ToolsRequest)
    assert not (tmp_path / "data" / "gmail").exists()


def test_telegram_and_the_cli_run_the_same_commands_with_the_same_replies(
    store: Store, tmp_path: Path
) -> None:
    tools = tools_for(store, tmp_path)
    clock = VirtualClock(T2)
    cli = LocalOwnerChannel(store, OWNER, clock, RuntimeMode.FIXTURE, tools=tools)
    telegram_ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    binding = Binding(OWNER, "telegram", "chat")

    def on_telegram(line: str) -> str:
        routed = router().route(msg(line))
        assert isinstance(routed, ToolsRequest)
        return tools.handle(telegram_ctx, routed.action, routed.argument, binding=binding).text

    assert cli.run("/sources senders").text == on_telegram("/sources senders")
    added = cli.run("/sources exclude-sender Promo@Shop.Example.TEST").text
    assert "promo@shop.example.test" in added
    assert on_telegram("/sources senders").splitlines()[1:] == ["promo@shop.example.test"]
    again = on_telegram("/sources exclude-sender promo@shop.example.test")
    assert (
        again
        == tools.handle(
            telegram_ctx, ToolsAction.EXCLUDE_SENDER, "promo@shop.example.test", binding=binding
        ).text
    )
    assert on_telegram("/sources exclude-sender @Bücher.example").count("xn--bcher-kva") == 1
    assert cli.run("/sources senders").text == on_telegram("/sources senders")
    assert "@xn--bcher-kva.example" in cli.run("/sources senders").text
    removed = cli.run("/sources include-sender PROMO@shop.example.test").text
    assert "promo@shop.example.test" in removed
    assert "promo@shop.example.test" not in on_telegram("/sources senders")
    assert "not on the list" in on_telegram("/sources include-sender promo@shop.example.test")


def test_the_shell_verbs_map_to_the_chat_lines_the_router_parses() -> None:
    parser = build_parser("john")
    for argv, line, action, argument in (
        (["sources", "senders"], "/sources senders", ToolsAction.SENDERS, ""),
        (
            ["sources", "exclude-sender", "@shop.example.test"],
            "/sources exclude-sender @shop.example.test",
            ToolsAction.EXCLUDE_SENDER,
            "@shop.example.test",
        ),
        (
            ["sources", "include-sender", "a@shop.example.test"],
            "/sources include-sender a@shop.example.test",
            ToolsAction.INCLUDE_SENDER,
            "a@shop.example.test",
        ),
    ):
        args: argparse.Namespace = parser.parse_args(argv)
        assert _sources_line(args) == line
        routed = router().route(msg(line))
        assert isinstance(routed, ToolsRequest)
        assert (routed.action, routed.argument) == (action, argument)


def test_a_malformed_sender_is_refused_in_fixed_words_and_writes_nothing(
    store: Store, tmp_path: Path
) -> None:
    tools = tools_for(store, tmp_path)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    reply = tools.handle(
        ctx, ToolsAction.EXCLUDE_SENDER, "not-an-address", binding=Binding(OWNER, "cli", "c")
    )
    assert reply.shape is ReplyShape.REFUSED
    assert not (tmp_path / "data" / "gmail" / "excluded-senders.json").exists()


# --- adding a sender retracts what is stored ----------------------------------------------------


@pytest.mark.anyio
async def test_excluding_a_sender_retracts_its_stored_mail_out_of_the_pending_windows(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_keep", from_="Ana <ana@example.test>", body="Keep this one.")
    api.add_message("m_promo1", from_=PROMO, body=MARKER + " one")
    api.add_message("m_promo2", from_=PROMO, body=MARKER + " two")
    api.add_message("m_news", from_="N <n@news.example.test>", body="News body stays.")
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)
    assert len(windows_closed(store, T1)) >= 1
    assert sum(MARKER in t for t in window_texts(store)) == 2
    erased_before = {
        e.provider_id
        for e in stored_ids(store).values()
        if store.events.get_body(CTX, e.event_id) is None
    }
    assert erased_before == set()

    tools = tools_for(store, tmp_path)
    ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    reply = tools.handle(
        ctx, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=Binding(OWNER, "t", "c")
    )

    assert "2 stored message(s) were removed" in reply.text
    events = stored_ids(store)
    for gone in ("m_promo1", "m_promo2"):
        assert store.events.is_retracted(CTX, events[gone].event_id)
        assert store.events.get_body(CTX, events[gone].event_id) is None  # erased, not hidden
    for kept in ("m_keep", "m_news"):
        assert not store.events.is_retracted(CTX, events[kept].event_id)
        assert store.events.get_body(CTX, events[kept].event_id) is not None
    texts = window_texts(store)
    assert not any(MARKER in t for t in texts)
    assert any("Keep this one." in t for t in texts)
    # Repeating it changes nothing.
    again = tools.handle(
        ctx, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=Binding(OWNER, "t", "c")
    )
    assert "already excluded" in again.text


@pytest.mark.anyio
async def test_excluding_never_touches_the_owners_own_sent_mail(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_mine", from_=f"Owner <{MAILBOX}>", labels=("INBOX", "SENT"), body="Mine.")
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)

    tools = tools_for(store, tmp_path)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    tools.handle(
        ctx,
        ToolsAction.EXCLUDE_SENDER,
        f"@{MAILBOX.split('@')[1]}",
        binding=Binding(OWNER, "c", "c"),
    )

    event = stored_ids(store)["m_mine"]
    assert not store.events.is_retracted(CTX, event.event_id)


# --- status says what was filtered --------------------------------------------------------------


@pytest.mark.anyio
async def test_the_gmail_detail_and_status_show_the_counts_and_the_excluded_senders(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_plain")
    for i in range(3):
        api.add_message(f"b{i}", bulk=LIST)
    api.add_message("p1", from_=PROMO)
    SenderExclusions(folder).add("@shop.example.test")
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)

    tools = tools_for(store, tmp_path, VirtualClock(T0))
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    detail = tools.handle(ctx, ToolsAction.SOURCE, "gmail", binding=Binding(OWNER, "c", "c")).text
    assert (
        "Bulk mail filtered today: 4 (excluded_sender 1, list_id 3). Excluded senders: 1." in detail
    )

    counts, senders = summary(folder, VirtualClock(T0))
    info = SourceInfo(
        "con_gmail",
        "gmail",
        "active",
        T1,
        filtered_today=tuple(sorted(counts.items())),
        excluded_senders=senders,
    )
    from tests.cli_support import healthy_inputs

    inputs: StatusInputs = replace(healthy_inputs(), sources=(info,), now=T1 + timedelta(minutes=1))
    rows = [row for _, group in build_status_view(inputs).blocks for row in group]
    (gmail,) = [r for r in rows if r.label == "Gmail" and r.area != "runtime"]
    assert "bulk mail filtered (4 today)" in gmail.detail
    assert "1 sender excluded" in gmail.detail
    assert "list_id: 3 today" in gmail.verbose


# --- the one-time header re-check of stored mail ------------------------------------------------


async def seed_stored(store: Store, folder: Path) -> FakeGmailApi:
    """Mail stored before the gate existed: five messages read with no list headers, then two of
    them turn out (by their headers) to be bulk."""
    api = FakeGmailApi()
    for name in ("a", "b", "c", "d", "e"):
        api.add_message(
            f"m_{name}", from_=f"{name} <{name}@example.test>", body=f"Body {name} " + MARKER
        )
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)
    api.set_bulk("m_b", LIST)
    api.set_bulk("m_d", BulkHeaders(precedence="bulk"))
    windows_closed(store, T1)
    return api


@pytest.mark.anyio
async def test_the_recheck_retracts_only_bulk_events_paced_and_without_a_body_fetch(
    store: Store, folder: Path
) -> None:
    api = await seed_stored(store, folder)
    api.get_calls.clear()
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    result = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, get_rate=4.0, sleep=sleep)

    assert (result.checked, result.retracted, result.api_calls) == (5, 2, 5)
    assert pauses == [0.25] * 4  # one call at a time, 4 a second
    assert api.get_calls == []  # no body was fetched, only headers
    assert len(api.header_calls) == 5
    events = stored_ids(store)
    for gone in ("m_b", "m_d"):
        assert store.events.is_retracted(CTX, events[gone].event_id)
        assert store.events.get_body(CTX, events[gone].event_id) is None
    for kept in ("m_a", "m_c", "m_e"):
        assert not store.events.is_retracted(CTX, events[kept].event_id)
        assert store.events.get_body(CTX, events[kept].event_id) is not None
    assert len(window_texts(store)) == 3


@pytest.mark.anyio
async def test_the_recheck_is_idempotent_and_does_not_read_a_retracted_message_again(
    store: Store, folder: Path
) -> None:
    api = await seed_stored(store, folder)

    async def sleep(seconds: float) -> None:
        return None

    first = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=sleep)
    second = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=sleep)

    assert first.retracted == 2
    assert (second.retracted, second.checked) == (0, 3)  # only the three still stored
    assert len(api.header_calls) == 5 + 3
    assert len(window_texts(store)) == 3


@pytest.mark.anyio
async def test_the_recheck_never_retracts_the_owners_own_sent_mail(
    store: Store, folder: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_mine", from_=f"Owner <{MAILBOX}>", labels=("INBOX", "SENT"))
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)
    api.set_bulk("m_mine", LIST)

    result = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=_no_sleep)

    assert result.retracted == 0


async def _no_sleep(seconds: float) -> None:
    return None


@pytest.mark.anyio
async def test_the_recheck_stops_on_a_rate_limit_and_a_second_run_finishes(
    store: Store, folder: Path
) -> None:
    api = await seed_stored(store, folder)
    calls = {"n": 0}

    def limit_third(name: str) -> None:
        if name == "get_message_headers":
            calls["n"] += 1
            if calls["n"] == 3:
                raise RateLimited("slow down", retry_after_s=1.0)

    api.on_call = limit_third

    cut = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=_no_sleep)
    assert cut.stopped_rate_limited and cut.retracted == 1  # m_b only, m_d not reached yet

    api.on_call = None
    rest = await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=_no_sleep)
    assert not rest.stopped_rate_limited
    assert cut.retracted + rest.retracted == 2
    assert len(window_texts(store)) == 3


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("headers", "bulk"),
    [
        (BulkHeaders(), False),
        (BulkHeaders(precedence="first-class"), False),
        (BulkHeaders(auto_submitted="no"), False),
        (BulkHeaders(list_id="<l.example.test>"), True),
        (BulkHeaders(precedence="list"), True),
        (BulkHeaders(auto_submitted="auto-generated"), True),
    ],
)
async def test_the_recheck_and_the_adapter_apply_the_same_rule(
    store: Store, folder: Path, headers: BulkHeaders, bulk: bool
) -> None:
    # The adapter, reading the message with these headers:
    live = FakeGmailApi()
    live.add_message("m_x", bulk=headers)
    read = await adapter_for(live, folder).fetch_page(batch(), None, None)
    # The recheck, on the same message stored earlier without headers:
    stored = FakeGmailApi()
    stored.add_message("m_x")
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(stored, folder), CONN, T1)
    stored.set_bulk("m_x", headers)
    result = await recheck_stored_bulk(store, CTX, stored, now=lambda: T2, sleep=_no_sleep)

    assert isinstance(read, ProviderPage)
    assert (len(read.items) == 0) is bulk
    assert (result.retracted == 1) is bulk
