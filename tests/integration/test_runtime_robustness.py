"""D3.20a: the supervisor keeps working when something around it does not.

B1 triage lets a waiting owner question in between jobs; B2 a model that is not running defers
the backlog instead of burning it; B3 the owner channel is opened again after a failed start and
after a rejected token; S1 embeddings take the model lock; S5 an expired question gets one fixed
reply and the poll counts reach the health lines; S6 health shows fixed messages and never a
token; S8 pruning of old sync batches runs with or without a channel.

Everything is a fake on the virtual clock of the D3.7 harness. Synthetic data only.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anyio
import anyio.lowlevel
import httpx
import pytest
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

import pa.ops.runtime as runtime_module
from pa.actions.adapters import FakeOwnerChannel
from pa.channel.fallback_text import fallback
from pa.channel.notifications import notify_owner_payload
from pa.channel.telegram import DropReason, PollStats, TelegramApiError, TelegramChannel
from pa.channel.transport_language import TransportLanguages
from pa.connectors.fake_provider import FakeItem, FakePage
from pa.core.models import (
    EventKind,
    JobState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.memory.chunk_index import ChunkIndex
from pa.memory.conversation import CLI_CHAT_ID, ConversationLog
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.memory.owner_profile import OwnerProfile
from pa.ops.ask_compose import ChatParts
from pa.ops.logging import ACTIVITY_LOGGER
from pa.ops.runtime import AskDeps, ChannelState, Supervisor, TriageDeps
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, build_world
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.test_run_supervisor import (
    FakeChannel,
    NullLinker,
    VirtualTime,
    adopt,
    make_rig,
    provider,
    running,
    seed,
    world_rig,
)

pytestmark = pytest.mark.anyio

ANSWER = json.dumps(
    {
        "kind": "travel",
        "commitment": "none",
        "owner_must_act": False,
        "when_quote": None,
        "destination_quote": None,
        "origin_airport_quote": None,
        "title": "Christmas travel",
    }
)

# The fixed "ask again" reply to an expired question, in each language it is written in.
_STALE_TEXTS = frozenset({fallback("stale", "en"), fallback("stale", "pt")})


def refused() -> ModelConnectionError:
    error = ModelConnectionError("synthetic-triage", "Connection error.", phase="connect")
    error.__cause__ = httpx.ConnectError("connection refused")
    return error


def triage_rig(
    tmp_path: Path,
    respond: Callable[[Any, Any], Any],
    *,
    items: int = 4,
    **overrides: Any,
) -> tuple[Any, VirtualTime]:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    batch = tuple(
        FakeItem(f"m{n}", f"Vens cá no Natal? {n}", kind=EventKind.MESSAGE) for n in range(items)
    )
    mail, _ = provider(vt, {None: FakePage(batch, final_token="t")})
    model = FunctionModel(
        respond,
        model_name="synthetic-triage",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )
    rig = make_rig(
        tmp_path,
        {"conn_mail": mail},
        db=db,
        triage=lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"})),
        **overrides,
    )
    adopt(rig, vt)
    return rig, vt


def ok_reply() -> ModelResponse:
    return ModelResponse(
        parts=[TextPart(ANSWER)], usage=RequestUsage(input_tokens=200, output_tokens=40)
    )


def job_states(sup: Supervisor) -> list[str]:
    jobs = sup.store.jobs.list_jobs(sup.ctx)
    return sorted(j.state.value for j in jobs if j.kind.value == "triage_window")


# --- B1: one job per lock hold --------------------------------------------------------------------


async def test_triage_gives_the_model_lock_back_between_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A question that queues for the model during a long backlog is served after the job in
    flight, not after the whole drain; and the owner check runs before every job."""
    order: list[str] = []
    asked = anyio.Event()

    async def respond(messages: Any, info: Any) -> ModelResponse:
        order.append("model")
        if order.count("model") == 2:
            asked.set()  # the owner writes while the second job holds the lock
        await anyio.lowlevel.checkpoint()
        await anyio.lowlevel.checkpoint()
        return ok_reply()

    rig, vt = triage_rig(tmp_path, respond)
    original = Supervisor._owner_first

    async def spy(self: Supervisor) -> None:
        order.append("check")
        await original(self)

    monkeypatch.setattr(Supervisor, "_owner_first", spy)

    async def question(sup: Supervisor) -> None:
        await asked.wait()
        async with sup.model_lock:
            order.append("ask")

    states: list[str] = []
    async with anyio.create_task_group() as tg, running(rig.supervisor()) as sup:
        tg.start_soon(question, sup)
        await vt.run_for(timedelta(minutes=3))
        states = job_states(sup)

    assert states == ["succeeded"] * 4
    assert order.count("model") == 4
    # The question got the lock right after the job that was running when it arrived.
    model_calls = [i for i, name in enumerate(order) if name == "model"]
    assert model_calls[1] < order.index("ask") < model_calls[2]
    # An owner check right before every job, not one for the whole drain.
    jobs = [name for name in order if name != "ask"]
    assert all(jobs[i - 1] == "check" for i, name in enumerate(jobs) if name == "model"), (
        jobs
    )  # never two model calls in a row without a look for the owner between them


# --- B2: a model that is not running --------------------------------------------------------------


async def test_a_model_outage_defers_the_backlog_and_it_is_read_when_the_model_returns(
    tmp_path: Path,
) -> None:
    up = {"value": False}
    calls: list[int] = []

    async def respond(messages: Any, info: Any) -> ModelResponse:
        calls.append(1)
        if not up["value"]:
            raise refused()
        return ok_reply()

    rig, vt = triage_rig(tmp_path, respond)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=2))
        assert "failed" not in job_states(sup) and job_states(sup) == ["pending"] * 4
        lines = sup.health.status_lines()
        assert any(line.startswith("triage: failing (model unavailable") for line in lines), lines
        assert not any(line.startswith("triage: ok") for line in lines)
        during = len(calls)
        assert 1 <= during <= 4  # one try per look, not a try per window

        up["value"] = True
        await vt.run_for(timedelta(minutes=40))
        assert job_states(sup) == ["succeeded"] * 4
        assert not any(line.startswith("triage:") for line in sup.health.status_lines())
    assert len(calls) == during + 4  # each window read once after the model came back


async def test_a_model_that_answers_with_an_error_stops_the_drain_and_is_reported(
    tmp_path: Path,
) -> None:
    """A 503 from the model server (busy, or its runner restarting) ends that window's job: a call
    that may have reached the model is never repeated. The drain used to go on regardless and
    feed every other waiting window to the same broken model within seconds, while the status
    said triage was fine and the model resident. Now the first failure at the model stage stops
    the drain, shows as a failing line, and each next look waits longer."""
    up = {"value": False}

    async def respond(messages: Any, info: Any) -> ModelResponse:
        if not up["value"]:
            raise ModelHTTPError(503, "synthetic-model", {"error": "server busy"})
        return ok_reply()

    rig, vt = triage_rig(tmp_path, respond)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=2))
        states = job_states(sup)
        failed = states.count("failed")
        assert 1 <= failed <= 2 and states.count("pending") == 4 - failed, states
        lines = sup.health.status_lines()
        assert any(line.startswith("triage: failing (model unavailable") for line in lines), lines
        assert sup.health.model_state == "unavailable"

        up["value"] = True
        await vt.run_for(timedelta(minutes=40))
        states = job_states(sup)
        assert states.count("failed") == failed and states.count("succeeded") == 4 - failed
        assert not any(line.startswith("triage:") for line in sup.health.status_lines())


# --- B3: the owner channel ------------------------------------------------------------------------


def activity(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]


async def test_a_channel_that_failed_to_open_is_opened_again_and_its_tasks_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)
    rig, _, channel = world_rig(tmp_path)
    attempts: list[int] = []

    def factory(store: Any) -> FakeChannel:
        attempts.append(1)
        if len(attempts) < 3:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the Telegram connection is paused")
        return channel

    rig.parts.owner_channel = factory
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        assert sup.channel_state is ChannelState.FAILED
        assert any(
            line.startswith("owner_channel: failing (permission_denied")
            for line in sup.health.status_lines()
        )
        assert channel.polls == 0 and not channel.adapter.log
        await rig.vt.run_for(timedelta(minutes=2))
        assert sup.channel_state is ChannelState.OPEN
        lines = sup.health.status_lines()

    assert len(attempts) == 3
    assert channel.polls > 10  # the poller runs
    assert len(channel.adapter.log) == 1  # the outbox delivered the due reminder
    assert not any(line.startswith("prune:") for line in lines)  # prune runs, channel or not
    assert not any(
        "owner_channel" in line or "waiting for the owner channel" in line for line in lines
    )
    assert channel.closed  # released with the supervisor, though it was opened after the start
    lines = activity(caplog)
    assert lines.count("area=run code=channel_failing") == 1  # once per streak...
    assert lines.index("area=run code=channel_failing") < lines.index("area=run code=started")


async def test_a_channel_that_is_not_paired_yet_starts_when_the_pairing_appears(
    tmp_path: Path,
) -> None:
    rig, _, channel = world_rig(tmp_path)
    paired = {"value": False}
    rig.parts.owner_channel = lambda store: channel if paired["value"] else None
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        assert sup.channel_state is ChannelState.NOT_PAIRED
        assert "owner_channel: not paired" in sup.health.status_lines()
        await rig.vt.run_for(timedelta(minutes=3))
        assert channel.polls == 0
        paired["value"] = True
        await rig.vt.run_for(timedelta(minutes=3))
        assert sup.channel_state is ChannelState.OPEN
        assert "owner_channel: not paired" not in sup.health.status_lines()
    assert channel.polls > 0 and len(channel.adapter.log) == 1


async def test_without_a_token_the_channel_is_not_configured(tmp_path: Path) -> None:
    rig, _, _channel = world_rig(tmp_path)
    rig.parts.owner_channel = lambda store: None
    rig.parts.telegram_configured = lambda: False
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        assert sup.channel_state is ChannelState.NOT_CONFIGURED
        assert "owner_channel: not configured" in sup.health.status_lines()


async def test_a_rejected_token_is_retried_slowly_and_a_fixed_token_works_without_a_restart(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = world_rig(tmp_path, script=[rejected])
    second = FakeChannel(first.adapter)
    opened: list[object] = []
    stamps: list[Any] = []

    def factory(store: Any) -> FakeChannel:
        opened.append(1)
        stamps.append(rig.vt.clock.now())
        return first if len(opened) == 1 else second

    rig.parts.owner_channel = factory
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=4))
        assert first.polls == 1 and second.polls == 0  # stopped, and not hammering
        assert len(opened) == 1
        assert any("stopped: permission_denied" in line for line in sup.health.status_lines())

        await rig.vt.run_for(timedelta(minutes=3))  # past the slow retry
        lines = sup.health.status_lines()
        assert not first.closed  # a send that began on it may still be running: not closed yet
    assert len(opened) == 2 and stamps[1] - stamps[0] >= timedelta(minutes=4)
    assert second.polls > 5  # the new token's channel polls
    assert first.closed and second.closed  # both are released with the supervisor
    assert not any("owner_channel" in line for line in lines)
    assert activity(caplog).count("area=run code=channel_stopped") == 1


async def test_a_token_that_is_still_wrong_keeps_the_channel_stopped_and_quiet(
    tmp_path: Path,
) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = world_rig(tmp_path, script=[rejected])
    second = FakeChannel(first.adapter, script=[rejected] * 50)  # rejects every poll
    opened: list[object] = []

    def factory(store: Any) -> FakeChannel:
        opened.append(1)
        return first if len(opened) == 1 else second

    rig.parts.owner_channel = factory
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=12))
        lines = sup.health.status_lines()
    # One request per slow retry, never a poll storm: 12 minutes hold two reopenings.
    assert 2 <= second.polls <= 3 and len(opened) == second.polls + 1
    assert any("stopped: permission_denied" in line for line in lines)


class GuardedAdapter(FakeOwnerChannel):
    """An adapter whose client is gone once its channel is closed, like a closed `httpx.Client`:
    a send through it then fails, and a send that failed after it began would be `unknown`."""

    owner: Any = None

    def execute(self, payload: Any, correlation: str) -> Any:
        if self.owner is not None and self.owner.closed:
            raise RuntimeError("the client is closed")
        return super().execute(payload, correlation)


async def test_a_reopen_does_not_close_the_channel_a_send_is_using(tmp_path: Path) -> None:
    """S5: the outbox takes `channel.adapter` and sends in a worker thread; a reopen that closed
    the old channel meanwhile would break that send mid-flight."""
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, plain = world_rig(tmp_path, script=[rejected])
    old_adapter = GuardedAdapter(CONTROL_CONN, CONTROL_CHAT, rig.vt.clock)
    first = FakeChannel(old_adapter, [rejected])
    old_adapter.owner = first
    second = FakeChannel(plain.adapter)
    opened: list[int] = []

    def factory(store: Any) -> FakeChannel:
        opened.append(1)
        return first if len(opened) == 1 else second

    rig.parts.owner_channel = factory
    payload = notify_owner_payload(
        WORLD_OWNER, target=CONTROL_CHAT, text="Synthetic notice", template="custom"
    )
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        in_flight = sup._channel  # pyright: ignore[reportPrivateUsage] - what a running step holds
        assert in_flight is first
        await rig.vt.run_for(timedelta(minutes=7))  # rejected, then reopened onto `second`
        assert len(opened) == 2 and sup._channel is second  # pyright: ignore[reportPrivateUsage]
        ack = old_adapter.execute(payload, "corr_in_flight")  # the send that began before
        assert ack is not None and not first.closed
    assert first.closed and second.closed  # and both are closed at shutdown


async def test_a_reopen_onto_a_different_paired_chat_is_logged_without_ids(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = world_rig(tmp_path, script=[rejected])
    other = FakeChannel(FakeOwnerChannel(CONTROL_CONN, "chat_another_owner_9", rig.vt.clock))
    same = FakeChannel(first.adapter)
    chosen: list[FakeChannel] = [first, other]
    rig.parts.owner_channel = lambda store: chosen.pop(0) if chosen else same
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=7))
    rebound = [r for r in caplog.records if "different paired chat" in r.getMessage()]
    assert len(rebound) == 1
    assert "chat_another_owner_9" not in " ".join(r.getMessage() for r in caplog.records)
    assert caplog.text.count("code=channel_rebound") == 1


async def test_reopening_onto_the_same_chat_logs_no_rebinding(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = world_rig(tmp_path, script=[rejected])
    second = FakeChannel(first.adapter)
    chosen = [first]
    rig.parts.owner_channel = lambda store: chosen.pop(0) if chosen else second
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=7))
    assert "different paired chat" not in caplog.text


async def test_many_reopens_do_not_pile_up_open_channels(tmp_path: Path) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = world_rig(tmp_path, script=[rejected])
    made = [first]

    def factory(store: Any) -> FakeChannel:
        if len(made) == 1 and not first.polls:
            return first
        channel = FakeChannel(first.adapter, [rejected])  # every new token is rejected too
        made.append(channel)
        return channel

    rig.parts.owner_channel = factory
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=40))
        open_now = [c for c in made if not c.closed]
    assert len(made) >= 8
    assert len(open_now) <= 1 + runtime_module.RETIRED_CHANNELS_KEPT
    assert all(c.closed for c in made)  # and every one is released at shutdown


async def test_the_keyring_check_runs_off_the_event_loop_when_the_channel_opens_late(
    tmp_path: Path,
) -> None:
    """The `telegram_configured` read goes through `blocking`; only the start-up read (nothing
    else is running yet) is made inline."""
    rig, _, _channel = world_rig(tmp_path)
    rig.parts.owner_channel = lambda store: None
    calls: list[str] = []
    via_blocking: list[str] = []
    inner = rig.parts.blocking

    def check() -> bool:
        calls.append("check")
        return False

    rig.parts.telegram_configured = check

    async def watching(fn: Any) -> Any:
        before = len(calls)
        result = await inner(fn)
        via_blocking.extend(calls[before:])
        return result

    rig.parts.blocking = watching
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=3))
    assert len(via_blocking) >= 1  # the late look at the keyring goes through `blocking`
    assert len(calls) - len(via_blocking) == 1  # and only the start-up read is made inline


async def test_an_expired_reply_uses_the_transport_language_and_never_guesses_from_text(
    tmp_path: Path,
) -> None:
    rig, _, plain = world_rig(tmp_path)
    languages = TransportLanguages()
    languages.note("old_pt", "pt-PT")
    channel = LanguageChannel(plain.adapter, languages)
    rig.parts.owner_channel = lambda store: channel
    rig.parts.ask = lambda store: ask_deps(store, rig.vt)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        log = ConversationLog(sup.store, rig.vt.clock)
        log.record_owner_message(
            owner_ctx(),
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="old_pt",
            text="when is my appointment?",
            sent_at=rig.vt.clock.now() - timedelta(hours=3),
        )
        sup.wake_ask()
        await rig.vt.run_for(timedelta(minutes=2))
    sent = [m.text for m in channel.adapter.log if m.text in _STALE_TEXTS]
    assert sent == [fallback("stale", "pt")]


class Announcements:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)


@pytest.mark.parametrize(
    ("factory", "configured", "state", "expected", "fix"),
    [
        (
            None,
            None,
            ChannelState.NOT_CONFIGURED,
            "Telegram not configured",
            "john onboard telegram",
        ),
        (
            lambda store: None,
            False,
            ChannelState.NOT_CONFIGURED,
            "Telegram not configured",
            "john onboard telegram",
        ),
        (
            lambda store: None,
            True,
            ChannelState.NOT_PAIRED,
            "Telegram not paired",
            "john onboard telegram",
        ),
    ],
    ids=["no_factory", "no_token", "no_pairing"],
)
async def test_start_announces_why_telegram_is_off_with_a_fix(
    tmp_path: Path,
    factory: Callable[[Any], Any] | None,
    configured: bool | None,
    state: ChannelState,
    expected: str,
    fix: str,
) -> None:
    rig, _, _ = world_rig(tmp_path)
    rig.parts.owner_channel = factory
    rig.parts.telegram_configured = None if configured is None else (lambda: configured)
    said = Announcements()
    sup = Supervisor(rig.settings, rig.parts, owner=WORLD_OWNER, db_path=rig.db, announce=said)
    async with running(sup):
        pass
    assert sup.channel_state is state
    assert len(said.lines) == 1
    assert said.lines[0].startswith(expected) and fix in said.lines[0]


async def test_start_announces_a_failed_open_with_its_category_and_a_fix(tmp_path: Path) -> None:
    rig, _, _ = world_rig(tmp_path)

    def broken(store: Any) -> FakeChannel:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "no bot token is stored (private note)")

    rig.parts.owner_channel = broken
    said = Announcements()
    sup = Supervisor(rig.settings, rig.parts, owner=WORLD_OWNER, db_path=rig.db, announce=said)
    async with running(sup):
        pass
    (line,) = said.lines
    assert line.startswith("Telegram failed to open: permission_denied")
    assert "john telegram status" in line and "private note" not in line


async def test_an_open_channel_announces_nothing(tmp_path: Path) -> None:
    rig, _, _ = world_rig(tmp_path)
    said = Announcements()
    sup = Supervisor(rig.settings, rig.parts, owner=WORLD_OWNER, db_path=rig.db, announce=said)
    async with running(sup):
        pass
    assert said.lines == []


# --- S1: embeddings under the model lock ----------------------------------------------------------


class LockCheckedEmbedder(FakeEmbedder):
    """A fake embedder that records whether the model lock was held at each of its calls."""

    def __init__(self) -> None:
        super().__init__()
        self.lock: anyio.Lock | None = None
        self.held: list[bool] = []

    def _note(self) -> None:
        if self.lock is not None:
            self.held.append(self.lock.locked())

    def identity(self) -> Any:
        self._note()
        return super().identity()

    def embed_documents(self, texts: Any) -> Any:
        self._note()
        return super().embed_documents(texts)


async def test_the_index_pass_embeds_only_while_it_holds_the_model_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(tmp_path)
    world.store.close()
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=world.clock.now())
    embedder = LockCheckedEmbedder()
    rig.parts.index = lambda store: ChunkIndex(
        store, DenseIndex(store, embedder, clock=rig.vt.clock), embed_on_index=False
    )
    checks: list[bool] = []
    original = Supervisor._owner_first

    async def spy(self: Supervisor) -> None:
        checks.append(self.model_lock.locked())
        await original(self)

    monkeypatch.setattr(Supervisor, "_owner_first", spy)

    sup = rig.supervisor(WORLD_OWNER)
    embedder.lock = sup.model_lock
    async with running(sup):
        await rig.vt.run_for(timedelta(minutes=2))

    assert embedder.held, "the embedder was never called"
    assert all(embedder.held), "an embedding call ran without the model lock"
    assert checks and not any(checks)  # the owner's waiting question is looked for first
    with closing(sqlite3.connect(rig.db)) as conn:
        chunks = conn.execute("SELECT COUNT(*) FROM retrieval_chunks").fetchone()[0]
        vectors = conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    assert chunks >= 3 and vectors == chunks


async def test_chunking_does_not_wait_for_the_model_lock(tmp_path: Path) -> None:
    """A model call in flight holds the lock for minutes; chunking needs no model, so it goes on."""
    world = build_world(tmp_path)
    world.store.close()
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=world.clock.now())
    embedder = LockCheckedEmbedder()
    rig.parts.index = lambda store: ChunkIndex(
        store, DenseIndex(store, embedder, clock=rig.vt.clock), embed_on_index=False
    )
    sup = rig.supervisor(WORLD_OWNER)
    embedder.lock = sup.model_lock
    async with sup.model_lock, running(sup):  # a model call holds the lock from the start
        await rig.vt.run_for(timedelta(minutes=1))
        with closing(sqlite3.connect(rig.db)) as conn:
            chunked = conn.execute("SELECT COUNT(*) FROM retrieval_chunks").fetchone()[0]
            vectors = conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
        assert chunked >= 3 and vectors == 0  # chunked, but nothing embedded under the lock
        sup.model_lock.release()  # the model call ends; the embedding may go
        await rig.vt.run_for(timedelta(minutes=2))
        await sup.model_lock.acquire()  # the context exit releases it again
    assert embedder.held and all(embedder.held)


# --- S5: expired questions, dropped updates -------------------------------------------------------


def ask_deps(store: Any, vt: VirtualTime) -> AskDeps:
    """Only the conversation log matters to the expired-question path: no model is asked."""

    async def forbidden(messages: Any, info: Any) -> ModelResponse:
        raise AssertionError("an expired question must not reach the model")

    return AskDeps(
        chat_agent=cast(ChatParts, SimpleNamespace()),
        model=FunctionModel(forbidden, model_name="synthetic-ask"),
        log=ConversationLog(store, vt.clock),
        profile=cast(OwnerProfile, SimpleNamespace()),
    )


def owner_ctx() -> Any:
    return issue_trusted_context(WORLD_OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


async def test_an_expired_question_gets_one_fixed_reply_and_is_not_asked_again(
    tmp_path: Path,
) -> None:
    rig, _, channel = world_rig(tmp_path)
    rig.parts.ask = lambda store: ask_deps(store, rig.vt)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        log = ConversationLog(sup.store, rig.vt.clock)
        old = rig.vt.clock.now() - timedelta(hours=3)
        turn = log.record_owner_message(
            owner_ctx(),
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="old_1",
            text="when is my dentist appointment?",
            sent_at=old,
        )
        assert turn.created_at == old
        sup.wake_ask()
        await rig.vt.run_for(timedelta(minutes=2))
        replies = [m.text for m in channel.adapter.log if m.text in _STALE_TEXTS]
        assert replies == [fallback("stale", "en")]
        stored = log.recent(owner_ctx(), turn.session_id, 5)
        reply = stored[-1].reply
        assert reply is not None and reply.text == fallback("stale", "en")

        await rig.vt.run_for(timedelta(minutes=5))
        assert len([m for m in channel.adapter.log if m.text in _STALE_TEXTS]) == 1


async def test_several_expired_questions_get_one_message_between_them(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)
    rig.parts.ask = lambda store: ask_deps(store, rig.vt)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        log = ConversationLog(sup.store, rig.vt.clock)
        for n in range(3):
            log.record_owner_message(
                owner_ctx(),
                connection_id=CONTROL_CONN,
                chat_id=CONTROL_CHAT,
                provider_message_id=f"old_{n}",
                text=f"question number {n}?",
                sent_at=rig.vt.clock.now() - timedelta(hours=2, minutes=n),
            )
        sup.wake_ask()
        await rig.vt.run_for(timedelta(minutes=2))
        await rig.vt.run_for(timedelta(minutes=5))
        offline = [m for m in channel.adapter.log if m.text in _STALE_TEXTS]
        assert len(offline) == 1
        assert log.unanswered(owner_ctx(), rig.vt.clock.now() - timedelta(days=1)) == ()


async def test_a_question_from_before_the_window_or_from_the_terminal_gets_no_telegram_reply(
    tmp_path: Path,
) -> None:
    rig, _, channel = world_rig(tmp_path)
    rig.parts.ask = lambda store: ask_deps(store, rig.vt)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        log = ConversationLog(sup.store, rig.vt.clock)
        log.record_owner_message(  # the terminal answers its own questions
            owner_ctx(),
            connection_id=CONTROL_CONN,
            chat_id=CLI_CHAT_ID,
            provider_message_id="cli_1",
            text="a question typed in the terminal?",
            sent_at=rig.vt.clock.now() - timedelta(hours=2),
        )
        log.record_owner_message(  # older than a day: too late to apologise for
            owner_ctx(),
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="ancient_1",
            text="a question from last week?",
            sent_at=rig.vt.clock.now() - timedelta(days=3),
        )
        sup.wake_ask()
        await rig.vt.run_for(timedelta(minutes=3))
    assert not [m for m in channel.adapter.log if m.text in _STALE_TEXTS]


class LanguageChannel(FakeChannel):
    """A channel with the transport's language memory, like `TelegramChannel.languages`."""

    def __init__(self, adapter: Any, languages: TransportLanguages) -> None:
        super().__init__(adapter)
        self.languages = languages

    def language_of(self, provider_message_id: str) -> str | None:
        return self.languages.lookup(provider_message_id)


class CountingChannel(FakeChannel):
    """A channel that reports what its poller counted."""

    def __init__(self, adapter: Any, counts: dict[str, int]) -> None:
        super().__init__(adapter)
        self.counts = counts

    def poll_counts(self) -> dict[str, int]:
        return dict(self.counts)


async def test_poll_errors_and_dropped_updates_reach_the_health_note_without_content(
    tmp_path: Path,
) -> None:
    rig, _, plain = world_rig(tmp_path)
    channel = CountingChannel(plain.adapter, {"errors": 0})
    rig.parts.owner_channel = lambda store: channel
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(seconds=30))
        assert not any("updates" in line for line in sup.health.status_lines())

        channel.counts = {"errors": 2, "no_text": 3, "wrong_user": 1}
        await rig.vt.run_for(timedelta(seconds=30))
        (note,) = [ln for ln in sup.health.status_lines() if ln.startswith("channel_updates:")]
        assert "2 could not be handled" in note and "4 dropped" in note
        assert "no_text 3" in note and "wrong_user 1" in note
        assert not any("failing" in line for line in sup.health.status_lines())


def test_the_telegram_channel_reports_its_poller_counts_except_replays() -> None:
    stats = PollStats(loop_errors=2)
    stats.dropped[DropReason.NO_TEXT] += 3
    stats.dropped[DropReason.ALREADY_HANDLED] += 9  # a replay the router already knew: no drop
    channel = TelegramChannel(
        client=cast(Any, None),
        binding=cast(Any, None),
        poller=cast(Any, SimpleNamespace(stats=stats, languages=TransportLanguages())),
        adapter=cast(Any, None),
        loop=cast(Any, None),
    )
    assert channel.poll_counts() == {"errors": 2, "no_text": 3}


# --- S6: a health detail never carries a token ----------------------------------------------------


TOKEN = "123456789:AAH-synthetic_token_value_0123456789abc"  # pragma: allowlist secret


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (
            TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "telegram getUpdates request failed (ConnectError)",
            ),
            "source_unavailable: telegram getUpdates request failed (ConnectError)",
        ),
        (
            TelegramApiError(
                ErrorCategory.RATE_LIMITED, "telegram rate limit (HTTP 429, sendMessage)"
            ),
            "rate_limited: telegram rate limit (HTTP 429, sendMessage)",
        ),
        (PaError(ErrorCategory.PERMISSION_DENIED, "no bot token is stored"), "permission_denied"),
        (RuntimeError("boom with private text"), "RuntimeError"),
    ],
)
def test_the_detail_shows_a_telegram_message_and_nothing_else(
    exc: BaseException, expected: str
) -> None:
    assert runtime_module._detail(exc) == expected


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        ("telegram answered HTTP 502 (getUpdates)", True),
        ("token endpoint answered status 503", True),
        ("telegram getUpdates request failed (ConnectTimeout)", True),
        ("telegram failed with code 123456", False),  # a digit run of six or more
        ("telegram request 42 failed", False),  # digits that are not a status
        ("telegram answered HTTP 12345", False),  # not a three-digit status
        ("telegram answered HTTP 502 for chat 77", False),  # a status, and one more number
        ("calendar page is not a valid listing (3 problems)", False),
    ],
)
def test_digits_are_shown_only_as_an_http_status(message: str, shown: bool) -> None:
    detail = runtime_module._detail(  # pyright: ignore[reportPrivateUsage] - the filter under test
        TelegramApiError(ErrorCategory.SOURCE_UNAVAILABLE, message)
    )
    assert (detail == f"source_unavailable: {message}") is shown
    if not shown:
        assert detail == "source_unavailable"


@pytest.mark.parametrize(
    "message",
    [
        f"telegram request failed for /bot{TOKEN}/getUpdates",
        f"token {TOKEN}",
        "https://api.telegram.org/botX/getUpdates?offset=5&token=abc",
        "telegram answered HTTP 502 (getUpdates?timeout=30)",
        "x" * 400,
        "line one\nline two",
        "",
    ],
)
def test_a_message_with_a_token_a_url_query_or_odd_characters_falls_back_to_the_category(
    message: str,
) -> None:
    detail = runtime_module._detail(
        TelegramApiError(ErrorCategory.SOURCE_UNAVAILABLE, message or "x")
    )
    if message == "":
        return  # a failure message is never empty (Failure forbids it)
    assert detail == "source_unavailable"
    assert TOKEN not in detail and "?" not in detail and "://" not in detail


async def test_a_google_failure_shows_its_fixed_message_in_the_sync_line(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "gmail"))
    vt = VirtualTime()
    mail, _ = provider(
        vt,
        name="gmail",
        fail_with=PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail api answered HTTP 503"),
    )
    rig = make_rig(tmp_path, {"conn_mail": mail}, providers=("gmail",), db=db)
    adopt(rig, vt)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=2))
        lines = sup.health.status_lines()
    assert any(
        ln.startswith("sync:gmail:1: failing (source_unavailable: gmail api answered HTTP 503 x")
        for ln in lines
    ), lines


async def test_a_google_failure_with_a_token_in_its_message_shows_the_category_only(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "gmail"))
    vt = VirtualTime()
    mail, _ = provider(
        vt,
        name="gmail",
        fail_with=PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"gmail said {TOKEN}?key=1"),
    )
    rig = make_rig(tmp_path, {"conn_mail": mail}, providers=("gmail",), db=db)
    adopt(rig, vt)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=2))
        text = "\n".join(sup.health.status_lines())
    assert "sync:gmail:1: failing (source_unavailable x" in text
    assert TOKEN not in text and "key=1" not in text


# --- S8: pruning ----------------------------------------------------------------------------------


def insert_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    connection_id: str,
    fingerprint: str,
    state: str,
    updated_at: str,
    *,
    owner: str,
) -> None:
    base = 1
    published = state == "published"
    conn.execute(
        "INSERT INTO sync_batches (batch_id, owner_id, connection_id, connection_generation,"
        " query_fingerprint, mode, base_version, state, staged_items, staged_bytes, next_page,"
        " final_token, published_version, created_at, updated_at)"
        " VALUES (?, ?, ?, 1, ?, 'incremental', ?, ?, 0, 0, ?, ?, ?, ?, ?)",
        (
            batch_id,
            owner,
            connection_id,
            fingerprint,
            base,
            state,
            "p2" if state == "staging" else None,
            "tok" if state in {"published", "complete"} else None,
            base + 1 if published else None,
            updated_at,
            updated_at,
        ),
    )


def batch_ids(db: Path) -> set[str]:
    with closing(sqlite3.connect(db)) as conn:
        return {r[0] for r in conn.execute("SELECT batch_id FROM sync_batches")}


def seed_batches(db: Path, now: Any) -> None:
    """Pair A: old published and abandoned runs plus a recent one. Pair B: a single old publish.
    Pair C: an old publish, then a newer old abandon. Plus an old batch that is still open."""
    fp_a, fp_b = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    def ago(days: int) -> str:
        return to_text(now - timedelta(days=days))

    owner = str(WORLD_OWNER)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for batch_id, connection, fingerprint, state, days in (
            ("a_pub40", "conn_family_chat", fp_a, "published", 40),
            ("a_pub35", "conn_family_chat", fp_a, "published", 35),
            ("a_ab33", "conn_family_chat", fp_a, "abandoned", 33),
            ("a_pub31", "conn_family_chat", fp_a, "published", 31),
            ("a_ab5", "conn_family_chat", fp_a, "abandoned", 5),
            ("b_pub40", "conn_owner_control", fp_b, "published", 40),
            ("c_pub50", "conn_family_chat", fp_b, "published", 50),
            ("c_ab45", "conn_family_chat", fp_b, "abandoned", 45),
            ("open_old", "conn_family_chat", fp_b, "staging", 60),
        ):
            insert_batch(conn, batch_id, connection, fingerprint, state, ago(days), owner=owner)
        conn.commit()


def test_prune_batches_keeps_recent_open_and_the_newest_per_pair(tmp_path: Path) -> None:
    world = build_world(tmp_path)
    now = world.clock.now()
    world.store.close()
    seed_batches(tmp_path / "pa.db", now)
    with open_store(tmp_path / "pa.db") as store:
        removed = store.sync.prune_batches(
            issue_trusted_context(WORLD_OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE),
            now - timedelta(days=30),
        )
    kept = batch_ids(tmp_path / "pa.db")
    # Pair (family, a): everything old goes except the newest row; the newest published row of
    # each pair stays as the record of the last publication.
    assert "a_pub40" not in kept and "a_pub35" not in kept and "a_ab33" not in kept
    assert "a_ab5" in kept  # recent, and the newest of its pair
    assert "a_pub31" in kept  # the newest publication of its pair
    assert "b_pub40" in kept  # the only row of its pair
    assert "open_old" in kept  # an open batch is the recovery pass's business
    # Pair (family, b): the abandon is newer than the publish; both stay (newest + last publish).
    assert {"c_pub50", "c_ab45"} <= kept
    assert removed == 3


async def test_the_daily_prune_removes_old_batches_with_no_owner_channel(tmp_path: Path) -> None:
    world = build_world(tmp_path)
    now = world.clock.now()
    world.store.close()
    seed_batches(tmp_path / "pa.db", now)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=now, run_prune_interval_h=1)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=5))
        lines = sup.health.status_lines()
    assert {"a_pub40", "a_pub35", "a_ab33"}.isdisjoint(batch_ids(tmp_path / "pa.db"))
    assert not any(line.startswith("prune:") for line in lines)  # and it is healthy


async def test_pruning_keeps_no_source_event_or_body(tmp_path: Path) -> None:
    """Retention of source text is AD-31's decision, not this prune's."""
    world = build_world(tmp_path)
    now = world.clock.now()
    world.store.close()
    seed_batches(tmp_path / "pa.db", now)
    tables = ("source_events", "source_bodies")
    with closing(sqlite3.connect(tmp_path / "pa.db")) as conn:
        before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}  # noqa: S608 - fixed names
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=now, run_prune_interval_h=1)
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=5))
    with closing(sqlite3.connect(tmp_path / "pa.db")) as conn:
        after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}  # noqa: S608 - fixed names
    assert before == after


async def test_the_prune_with_a_channel_still_prunes_receipts_and_batches(tmp_path: Path) -> None:
    rig, world, channel = world_rig(tmp_path, run_prune_interval_h=1)
    seed_batches(rig.db, world.clock.now())
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=5))
    assert channel.pruned and "a_pub40" not in batch_ids(rig.db)


_ = JobState  # imported for readers of the job-state assertions above
