"""MEM-MAIL: John's memory learns from the owner's email through the same chat digest.

Through the real Gmail adapter (fake transport), `SyncRunner`, the window machinery and the stores:
a mail thread is a window like a chat, its digest lines cite the mail's events, erasing the mail
removes the line, retention waits for the digest before it drops the mail text, and mail the
filter left out (bulk at staging, an excluded sender after staging) never reaches the model.
Synthetic mail only; the digest model is a scripted `FunctionModel`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.app import _chat_gate
from pa.channel.owner_router import ToolsAction
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import GMAIL_PROVIDER
from pa.connectors.sync import SyncRunner
from pa.connectors.whatsapp import EXCLUSIONS_FILE_NAME, WHATSAPP_PROVIDER, ChatExclusions
from pa.core.clock import VirtualClock
from pa.core.models import (
    Connection,
    ConnectionState,
    JobKind,
    JobState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.retention import (
    MAX_DIGEST_ATTEMPTS,
    BodyRule,
    drop_processed_bodies,
    erase_event_body,
)
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.chat_gate import ChatAccess
from pa.ingest.digest import DigestOutcome, digest_next_window, digest_prompt_version
from pa.memory.chunk_index import ChunkIndex
from pa.memory.digest import DigestKind, digest_items
from pa.web.confirm import Binding
from tests.integration.test_gmail_bulk_filter import LIST, PROMO, adapter_for, tools_for
from tests.integration.test_gmail_sync import CONN, CTX, MAILBOX, OWNER, T0, T1

MARKER = "qmailmarker"
ANA_MAIL = f"Hi, Ana here, your cousin. Dinner in Ghent on Friday? {MARKER}"
PROMO_MAIL = f"Huge sale this weekend only, click now {MARKER}promo"
WEEK = timedelta(days=7)


class Digester:
    """A scripted digest model: one person and one plan when it sees Ana, nothing otherwise."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.model = FunctionModel(self._respond, model_name="synthetic-digest")

    def _respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = repr(messages)
        self.prompts.append(prompt)
        items: list[dict[str, Any]] = []
        if "Ana here" in prompt:
            items = [
                {"kind": "person", "text": "Ana", "relation": "family", "messages": [1]},
                {
                    "kind": "plan",
                    "text": "dinner in Ghent",
                    "when": "on Friday",
                    "with_whom": "Ana",
                    "messages": [1],
                },
            ]
        return ModelResponse(
            parts=[TextPart(json.dumps({"items": items}))],
            usage=RequestUsage(input_tokens=200, output_tokens=60),
        )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "mail.db") as opened:
        opened.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider=GMAIL_PROVIDER,
                provider_principal=MAILBOX,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield opened


async def sync_and_triage(store: Store, api: FakeGmailApi, folder: Path) -> None:
    """Mail is read, its events become jobs and windows (one per thread), the quiet windows close
    and each window's triage job succeeds: the state after which the digest runs."""
    await SyncRunner(store.sync, store.jobs).run_once(CTX, adapter_for(api, folder), CONN, T1)
    windows = WindowRepository(store.db)
    windows.process_event_jobs(CTX, store.jobs, "intake", T1, timedelta(minutes=5))
    windows.close_due_windows(CTX, T1 + timedelta(hours=2))
    triage_jobs(store)


def triage_jobs(store: Store) -> None:
    now = T1 + timedelta(hours=2)
    while (
        job := store.jobs.lease_next(
            CTX, "triage", now, timedelta(minutes=5), kinds=(JobKind.TRIAGE_WINDOW,)
        )
    ) is not None:
        store.jobs.complete(CTX, job.job_id, "triage", JobState.SUCCEEDED, now)


async def digest(
    store: Store, model: Digester, gate: Any = None, owner: frozenset[str] = frozenset()
) -> list[DigestOutcome]:
    seen: list[DigestOutcome] = []
    for _ in range(20):
        outcome = await digest_next_window(
            CTX, store, model.model, VirtualClock(T1), owner, {GMAIL_PROVIDER}, chat_gate=gate
        )
        if outcome is DigestOutcome.NONE:
            break
        seen.append(outcome)
    return seen


def mail_event(store: Store, provider_id: str) -> Any:
    return next(e for e in store.events.list_events(CTX) if e.provider_id == provider_id)


def gmail_rule() -> dict[str, BodyRule]:
    """What `pa.app` gives Gmail: wait for the digest, keep the raw chunks."""
    return {GMAIL_PROVIDER: BodyRule(7, digest_version=digest_prompt_version())}


@pytest.mark.anyio
async def test_a_mail_thread_is_digested_and_its_line_lists_the_mails_event(
    store: Store, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_ana", from_="Ana <ana@example.test>", subject="Friday", body=ANA_MAIL)
    model = Digester()
    await sync_and_triage(store, api, tmp_path / "data")

    assert await digest(store, model) == [DigestOutcome.DIGESTED]
    assert len(model.prompts) == 1 and "Ana here" in model.prompts[0]
    event = mail_event(store, "m_ana")
    items = {i.kind: i for i in digest_items(store, CTX)}
    assert set(items) == {DigestKind.PERSON, DigestKind.PLAN}
    for item in items.values():
        assert item.derived_from == (event.event_id,)
        assert not item.from_owner  # a contact's mail: never the owner's own words
    # Digested once: the next pass makes no call for the same thread.
    assert await digest(store, model) == [] and len(model.prompts) == 1


@pytest.mark.anyio
async def test_a_sent_reply_quoting_a_contact_gives_no_owner_authored_line(
    store: Store, tmp_path: Path
) -> None:
    """SEC-250 F1: SENT means the owner sent it, not that the owner wrote the quoted text."""
    api = FakeGmailApi()
    api.add_message(
        "m_sent",
        from_=MAILBOX,
        to=("ana@example.test",),
        labels=("INBOX", "SENT"),
        body=f"Thanks! > {ANA_MAIL}",
    )
    model = Digester()
    await sync_and_triage(store, api, tmp_path / "data")

    assert await digest(store, model, owner=frozenset({MAILBOX})) == [DigestOutcome.DIGESTED]
    items = digest_items(store, CTX)
    assert items and not any(item.from_owner for item in items)


@pytest.mark.anyio
async def test_erasing_the_mail_removes_the_line_it_supports(store: Store, tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message("m_ana", from_="Ana <ana@example.test>", body=ANA_MAIL)
    api.add_message("m_other", from_="Bo <bo@example.test>", body="Unrelated note.")
    await sync_and_triage(store, api, tmp_path / "data")
    await digest(store, Digester())
    assert digest_items(store, CTX)

    erase_event_body(store, CTX, mail_event(store, "m_ana").event_id)

    assert digest_items(store, CTX) == ()


@pytest.mark.anyio
async def test_retention_waits_for_the_mail_digest_before_it_drops_the_text(
    store: Store, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_ana", from_="Ana <ana@example.test>", body=ANA_MAIL)
    await sync_and_triage(store, api, tmp_path / "data")
    event = mail_event(store, "m_ana")
    late = T1 + WEEK + timedelta(days=1)
    # Triaged and past the grace, but not digested yet: the text stays.
    assert drop_processed_bodies(store, CTX, late, gmail_rule()).events == 0
    assert store.events.get_body(CTX, event.event_id) is not None

    ChunkIndex(store, None).index_missing_personal(CTX)  # the other wait: chunked
    assert drop_processed_bodies(store, CTX, late, gmail_rule()).events == 0  # digest still due

    await digest(store, Digester())
    assert drop_processed_bodies(store, CTX, late, gmail_rule()).events == 1
    assert store.events.get_body(CTX, event.event_id) is None
    assert digest_items(store, CTX)  # the information stays


@pytest.mark.anyio
async def test_bulk_mail_is_never_stored_so_never_digested(store: Store, tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message("m_promo", from_=PROMO, body=PROMO_MAIL, bulk=LIST)
    model = Digester()
    await sync_and_triage(store, api, tmp_path / "data")

    assert await digest(store, model) == []
    assert model.prompts == [] and digest_items(store, CTX) == ()


@pytest.mark.anyio
async def test_mail_of_a_sender_excluded_after_staging_never_reaches_the_digest(
    store: Store, tmp_path: Path
) -> None:
    api = FakeGmailApi()
    api.add_message("m_promo", from_=PROMO, body=PROMO_MAIL)  # no list headers: staged
    api.add_message("m_ana", from_="Ana <ana@example.test>", body=ANA_MAIL)
    await sync_and_triage(store, api, tmp_path / "data")
    owner = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    tools_for(store, tmp_path).handle(
        owner, ToolsAction.EXCLUDE_SENDER, "@shop.example.test", binding=Binding(OWNER, "t", "c")
    )
    model = Digester()

    outcomes = await digest(store, model)

    # The excluded thread holds no readable message: skipped, no call. Ana's thread is read.
    assert sorted(outcomes) == sorted([DigestOutcome.SKIPPED, DigestOutcome.DIGESTED])
    assert len(model.prompts) == 1
    assert all(f"{MARKER}promo" not in prompt for prompt in model.prompts)


def test_the_chat_gate_leaves_mail_open_even_when_the_chat_exclusions_are_unreadable(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "whatsapp"
    folder.mkdir()
    (folder / EXCLUSIONS_FILE_NAME).write_text("{not json", "utf-8")
    gate = _chat_gate(ChatExclusions(folder))

    assert gate(WHATSAPP_PROVIDER, "chat_x") is ChatAccess.UNKNOWN  # chats wait, fail closed
    assert gate(GMAIL_PROVIDER, "thr_m_ana") is ChatAccess.OPEN


# --- DIGEST-EMPTY: the "nothing to keep" answer in the shapes the 4B model gives it ---------------


def _scripted(reply: str) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(reply)])

    return FunctionModel(respond, model_name="synthetic-digest")


async def _receipt_window(store: Store, tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.add_message(
        "m_rcpt",
        from_="Shop <orders@shop.example.test>",
        subject="Shipped",
        body="Your order has shipped. Automated message, do not reply.",
    )
    await sync_and_triage(store, api, tmp_path / "data")


@pytest.mark.anyio
@pytest.mark.parametrize("reply", ['{"items": []}', "{}", '{"items": null}'])
async def test_an_empty_answer_in_any_of_its_json_shapes_digests_with_no_items(
    store: Store, tmp_path: Path, reply: str
) -> None:
    await _receipt_window(store, tmp_path)

    outcome = await digest_next_window(
        CTX, store, _scripted(reply), VirtualClock(T1), frozenset(), {GMAIL_PROVIDER}
    )

    assert outcome is DigestOutcome.DIGESTED
    assert digest_items(store, CTX) == ()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply", ["No items.", '{"items": [{"kind": "plan", "text": "x", "messages": []}]}']
)
async def test_an_invalid_answer_is_final_and_the_same_prompt_is_sent_once(
    store: Store, tmp_path: Path, reply: str
) -> None:
    await _receipt_window(store, tmp_path)
    calls: list[int] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(1)
        return ModelResponse(parts=[TextPart(reply)])

    seen = await _drain(store, FunctionModel(respond, model_name="synthetic-digest"))

    assert seen == [DigestOutcome.FAILED]
    assert len(calls) == 1  # a rejected answer never re-prompts the unchanged input


@pytest.mark.anyio
async def test_a_timeout_is_retried_up_to_the_attempt_limit_then_the_window_is_left(
    store: Store, tmp_path: Path
) -> None:
    await _receipt_window(store, tmp_path)

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise TimeoutError

    seen = await _drain(store, FunctionModel(respond, model_name="synthetic-digest"))

    assert seen == [DigestOutcome.FAILED] * MAX_DIGEST_ATTEMPTS


async def _drain(store: Store, model: FunctionModel) -> list[DigestOutcome]:
    seen: list[DigestOutcome] = []
    for _ in range(MAX_DIGEST_ATTEMPTS + 3):
        outcome = await digest_next_window(
            CTX, store, model, VirtualClock(T1), frozenset(), {GMAIL_PROVIDER}
        )
        if outcome is DigestOutcome.NONE:
            break
        seen.append(outcome)
    return seen
