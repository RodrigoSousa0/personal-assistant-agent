"""Crash-safe retraction, header identity, paused connections and a clean CLI failure (D3.x review).

Synthetic mail only, fake Gmail transport. Each test fails without the fix it names.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pa.channel.owner_router import ToolsAction
from pa.cli.program import _recheck_mail
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import GmailHeaders
from pa.connectors.gmail_filter import gmail_dir
from pa.connectors.sync import SyncRunner
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops import mail_filter
from pa.ops.mail_filter import recheck_stored_bulk, retract_sender
from pa.web.confirm import Binding
from tests.cli_support import make_ui
from tests.integration.test_gmail_bulk_filter import (
    PROMO,
    adapter_for,
    seed_stored,
    stored_ids,
    tools_for,
)
from tests.integration.test_gmail_sync import CONN, CTX, MAILBOX, OWNER, T0, T1, T2


async def no_sleep(_seconds: float) -> None:
    return None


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


class Crash(Exception):
    """Stands in for a process death between the two steps of a retraction."""


def crash_once(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    real = mail_filter.erase_event_body
    calls: list[int] = []

    def flaky(*args: Any, **kwargs: Any) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise Crash
        return real(*args, **kwargs)

    monkeypatch.setattr(mail_filter, "erase_event_body", flaky)
    return calls


async def seed_promo(store: Store, folder: Path) -> FakeGmailApi:
    api = FakeGmailApi()
    api.add_message("m_keep", from_="Ana <ana@example.test>", body="Keep.")
    api.add_message("m_p1", from_=PROMO, body="Promo one text.")
    api.add_message("m_p2", from_=PROMO, body="Promo two text.")
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)
    return api


@pytest.mark.anyio
async def test_a_crash_between_the_delete_and_the_erasure_is_finished_by_the_next_exclusion(
    store: Store, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_promo(store, folder)
    crash_once(monkeypatch)

    with pytest.raises(Crash):
        retract_sender(store, CTX, "@shop.example.test", T2)

    first = stored_ids(store)["m_p1"]
    assert store.events.is_retracted(CTX, first.event_id)  # the DELETE was written...
    assert store.events.get_body(CTX, first.event_id) is not None  # ...the text was not erased

    done = retract_sender(store, CTX, "@shop.example.test", T2)  # the next run

    events = stored_ids(store)
    assert store.events.get_body(CTX, events["m_p1"].event_id) is None
    assert store.events.get_body(CTX, events["m_p2"].event_id) is None
    assert done.removed == 1  # only m_p2 was still live; m_p1 was finished, not retracted twice
    assert store.events.get_body(CTX, events["m_keep"].event_id) is not None


@pytest.mark.anyio
async def test_a_crash_between_the_delete_and_the_erasure_is_finished_by_the_next_recheck(
    store: Store, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = await seed_stored(store, folder)
    crash_once(monkeypatch)

    with pytest.raises(Crash):
        await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=no_sleep)
    retracted = [
        e for e in stored_ids(store).values() if store.events.is_retracted(CTX, e.event_id)
    ]
    assert len(retracted) == 1
    assert store.events.get_body(CTX, retracted[0].event_id) is not None

    await recheck_stored_bulk(store, CTX, api, now=lambda: T2, sleep=no_sleep)

    for event in stored_ids(store).values():
        if store.events.is_retracted(CTX, event.event_id):
            assert store.events.get_body(CTX, event.event_id) is None


@pytest.mark.anyio
async def test_the_completion_pass_leaves_ordinary_retractions_alone(
    store: Store, folder: Path
) -> None:
    """A message retracted for another reason (a provider delete) is not this pass's business."""
    api = FakeGmailApi()
    api.add_message("m_gone", body="Deleted at the provider.")
    api.add_message("m_ok", body="Fine.")
    runner = SyncRunner(store.sync, store.jobs)
    adapter = adapter_for(api, folder)
    await runner.run_once(CTX, adapter, CONN, T1)
    api.delete_message("m_gone")
    await runner.run_once(CTX, adapter, CONN, T2)

    assert mail_filter.finish_erasures(store, CTX) == 0
    assert store.events.get_body(CTX, stored_ids(store)["m_gone"].event_id) is not None


class WrongId(FakeGmailApi):
    async def get_message_headers(self, message_id: str) -> GmailHeaders:
        real = await super().get_message_headers(message_id)
        return replace(real, id="m_other")


@pytest.mark.anyio
async def test_the_recheck_ignores_an_answer_for_another_message(
    store: Store, folder: Path
) -> None:
    api = await seed_stored(store, folder)
    liar = WrongId()
    liar._messages = api._messages  # the same mailbox, answering with the wrong ID
    liar._order = api._order

    result = await recheck_stored_bulk(store, CTX, liar, now=lambda: T2, sleep=no_sleep)

    assert result.retracted == 0
    assert not any(store.events.is_retracted(CTX, e.event_id) for e in stored_ids(store).values())


@pytest.mark.anyio
async def test_a_paused_gmail_connection_is_named_in_the_exclusion_reply(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    await seed_promo(store, folder)
    store.connections.register_connection(
        CTX,
        Connection(
            connection_id=ConnectionId("conn_gmail_second"),
            owner_id=OWNER,
            provider="gmail",
            provider_principal="second@example.test",
            state=ConnectionState.PAUSED,
            generation=1,
        ),
        T0,
    )
    tools = tools_for(store, tmp_path)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)

    reply = tools.handle(
        ctx, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=Binding(OWNER, "c", "c")
    )

    assert "2 stored message(s) were removed" in reply.text
    assert "1 Gmail connection(s) are paused or disconnected" in reply.text


@pytest.mark.anyio
async def test_an_all_active_setup_says_nothing_about_paused_connections(
    store: Store, folder: Path, tmp_path: Path
) -> None:
    await seed_promo(store, folder)
    tools = tools_for(store, tmp_path)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    reply = tools.handle(
        ctx, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=Binding(OWNER, "c", "c")
    )
    assert "paused" not in reply.text


def test_recheck_mail_turns_a_typed_failure_into_a_clean_exit(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Apis:
        def __init__(self, *_a: object, **_k: object) -> None: ...

        def gmail(self) -> object:
            return object()

        async def aclose(self) -> None:
            return None

    async def refused(*_a: object, **_k: object) -> object:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "Google no longer accepts the sign-in")

    import pa.ops.sources as sources

    monkeypatch.setattr(sources, "HttpGoogleApis", Apis)
    monkeypatch.setattr(sources, "google_account_matches", lambda *_a: True)
    monkeypatch.setattr(mail_filter, "recheck_stored_bulk", refused)
    world = SimpleNamespace(
        secrets=object(),
        settings=SimpleNamespace(mode=RuntimeMode.PERSONAL),
        store=store,
        channel=SimpleNamespace(ctx=CTX),
        clock=VirtualClock(T2),
    )
    ui, buffer = make_ui()

    code = _recheck_mail(world, ui, SimpleNamespace())  # type: ignore[arg-type]  # a stand-in world

    assert code == 1
    assert "Google no longer accepts the sign-in" in buffer.getvalue()
    assert MAILBOX not in buffer.getvalue()
