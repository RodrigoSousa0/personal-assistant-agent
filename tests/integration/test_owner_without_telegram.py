"""H1a-2: an owner without Telegram asks from the app and the terminal.

Every app and terminal turn is stored on the one local owner connection that code creates. These
tests use the real supervisor, the real chat routes and the real conversation log; the model is
scripted and Telegram is absent, paired later, unpaired or forgotten as each test needs. Synthetic
data only.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.ids import EventId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PROVIDER,
    Connection,
    ConnectionState,
    OwnerInterface,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.memory.conversation import (
    API_APP_PREFIX,
    API_TERMINAL_PREFIX,
    APP_CHAT_ID,
    CLI_CHAT_ID,
    LAN_APP_PREFIX,
    QuestionCaps,
    QuestionResult,
    ensure_local_owner_connection,
)
from pa.memory.owner_profile import OwnerProfile
from pa.ops.runtime import Supervisor
from tests.integration.conversation_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    ChatWorld,
    build_chat_world,
)
from tests.integration.test_chat_routes import BASE, asgi, cid, supervisor_app
from tests.integration.test_interface_routing import QUESTION, routing_rig
from tests.integration.test_run_supervisor import OWNER, running

LOCAL = LOCAL_OWNER_CONNECTION_ID


def rows(db: Path, sql: str, *args: object) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def local_rows(db: Path) -> list[sqlite3.Row]:
    return rows(db, "SELECT * FROM connections WHERE provider = ?", LOCAL_OWNER_PROVIDER)


# --- 1. no Telegram at all --------------------------------------------------------------------


@pytest.mark.anyio
async def test_h1a2_no_telegram_at_all_the_app_asks_and_the_supervisor_answers(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path, telegram=False, local_row=False, open_channel=False)
    assert local_rows(q.rig.db) == []  # nothing before a first question
    async with running(q.supervisor()) as sup:
        assert sup._channel is None  # pyright: ignore[reportPrivateUsage]
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:
            me = (await client.get("/api/v1/me")).json()
            assert me["features"] == ["chat"]
            posted = await client.post(
                "/api/v1/chat/messages",
                json={"client_id": cid(), "text": QUESTION, "language": "en"},
            )
            assert posted.status_code == 202, posted.text
            turn_id = posted.json()["turn_id"]
            await q.rig.vt.run_for(timedelta(minutes=3))
            read = (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()
            assert read["state"] == "answered" and read["interface"] == "app"
    (stored,) = rows(
        q.rig.db,
        "SELECT e.connection_id, e.resource_id FROM source_events e"
        " JOIN conversation_turns t ON t.event_id = e.event_id AND t.role = 'owner'",
    )
    assert (stored["connection_id"], stored["resource_id"]) == (str(LOCAL), APP_CHAT_ID)
    assert rows(q.rig.db, "SELECT 1 FROM connections WHERE provider = 'telegram'") == []
    assert len(local_rows(q.rig.db)) == 1


# --- 3. one row, created by code, idempotent ---------------------------------------------------


def test_h1a2_two_first_questions_at_once_and_a_restart_give_one_row_and_one_generation(
    tmp_path: Path,
) -> None:
    w = build_chat_world(tmp_path)
    db = tmp_path / "pa.db"
    assert local_rows(db) == []  # before a first ask or terminal open there is no row
    barrier = threading.Barrier(2)
    seen: list[Connection] = []
    failures: list[BaseException] = []

    def first_question() -> None:
        try:
            with open_store(db) as store:
                barrier.wait(timeout=10)
                seen.append(ensure_local_owner_connection(store, w.ctx, w.clock))
        except BaseException as exc:  # reported below, outside the thread
            failures.append(exc)

    threads = [threading.Thread(target=first_question) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert failures == []
    again = ensure_local_owner_connection(w.store, w.ctx, w.clock)  # a restart
    assert len(local_rows(db)) == 1
    assert {c.generation for c in (*seen, again)} == {1}
    assert again.state is ConnectionState.ACTIVE and again.connection_id == LOCAL
    w.store.close()


@pytest.mark.anyio
async def test_h1a2_a_restart_keeps_the_generation_so_nothing_is_moved(tmp_path: Path) -> None:
    q = routing_rig(tmp_path, telegram=False, local_row=False, open_channel=False)
    for _ in range(2):
        sup = q.supervisor()
        async with running(sup):
            assert sup.interface_connection().connection_id == LOCAL
    (row,) = local_rows(q.rig.db)
    assert row["generation"] == 1


# --- 4. Telegram paired later, history kept ----------------------------------------------------


def app_turn(w: ChatWorld, text: str, *, terminal: bool = False, lan: bool = False) -> Any:
    prefix = API_TERMINAL_PREFIX if terminal else (LAN_APP_PREFIX if lan else API_APP_PREFIX)
    return w.log.record_owner_message(
        w.ctx,
        connection_id=str(LOCAL),
        chat_id=CLI_CHAT_ID if terminal else APP_CHAT_ID,
        provider_message_id=f"{prefix}{uuid.uuid4()}",
        text=text,
    )


def ev(turn: Any) -> EventId:
    assert turn.event_id is not None  # a joined turn always has its event
    return EventId(turn.event_id)


def local_world(tmp_path: Path) -> ChatWorld:
    w = build_chat_world(tmp_path)
    ensure_local_owner_connection(w.store, w.ctx, w.clock)
    return w


def caps(w: ChatWorld) -> QuestionCaps:
    return QuestionCaps(
        per_hour=50,
        cap_window=timedelta(hours=1),
        queue_window=timedelta(minutes=10),
        queue_max=5,
        now=w.clock.now(),
    )


def ask_on_local(w: ChatWorld, text: str, pmid: str | None = None) -> QuestionResult:
    return w.log.record_interface_question(
        w.ctx,
        connection_id=str(LOCAL),
        chat_id=APP_CHAT_ID,
        provider_message_id=pmid or f"{API_APP_PREFIX}{uuid.uuid4()}",
        text=text,
        caps=caps(w),
    ).result


def test_h1a2_telegram_paired_later_keeps_the_history_and_the_profile_reads_both(
    tmp_path: Path,
) -> None:
    w = local_world(tmp_path)
    first = app_turn(w, "my dentist is Dr Silva")
    second = app_turn(w, "what is on today?", terminal=True)
    # Telegram is paired later: its connection is the fixture's control connection.
    third = w.log.record_owner_message(
        w.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="tg_after_pairing",
        text="my mother is called Ana",
    )
    views, more = w.log.history(w.ctx, None, 20)
    assert not more
    assert [v.owner.interface for v in views] == [
        OwnerInterface.APP,
        OwnerInterface.TERMINAL,
        OwnerInterface.TELEGRAM,
    ]
    assert [v.owner.seq for v in views] == [first.seq, second.seq, third.seq]
    old = w.log.turn_view(w.ctx, first.seq)  # an old app turn still resolves
    assert old is not None and old.owner.connection_id == str(LOCAL)
    # A replay of its client ID is the existing turn, not a new one.
    replay = w.log.record_interface_question(
        w.ctx,
        connection_id=str(LOCAL),
        chat_id=APP_CHAT_ID,
        provider_message_id=first.provider_message_id or "",
        text="my dentist is Dr Silva",
        caps=caps(w),
    )
    assert replay.result is QuestionResult.EXISTING
    assert replay.turn is not None and replay.turn.seq == first.seq
    # A new app question still goes to the local connection.
    fresh = w.log.record_interface_question(
        w.ctx,
        connection_id=str(LOCAL),
        chat_id=APP_CHAT_ID,
        provider_message_id=f"{API_APP_PREFIX}{uuid.uuid4()}",
        text="and tomorrow?",
        caps=caps(w),
    )
    assert fresh.result is QuestionResult.STORED
    assert fresh.turn is not None and fresh.turn.connection_id == str(LOCAL)
    # The profile reads the owner's words from both connections.
    profile = OwnerProfile(
        w.store,
        w.clock,
        w.log,
        control_connection_id=LOCAL,
        owner_entity=w.owner_entity,
        also_connection_ids=(CONTROL_CONN,),
    )
    profile.record(w.ctx, ev(first), [("people", "dentist", "Dr Silva")])
    profile.record(w.ctx, ev(third), [("people", "mother", "Ana")])
    assert set(profile.lines(w.ctx)) == {"people: dentist=Dr Silva", "people: mother=Ana"}
    # Without the second connection a Telegram message is not support, as before the pairing.
    local_only = OwnerProfile(
        w.store, w.clock, w.log, control_connection_id=LOCAL, owner_entity=w.owner_entity
    )
    with pytest.raises(PaError) as caught:
        local_only.record(w.ctx, ev(third), [("people", "mother", "Ana")])
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    w.store.close()


# --- 5. Telegram unpaired or forgotten ---------------------------------------------------------


def telegram_turn(w: ChatWorld, text: str = "a Telegram question") -> Any:
    return w.log.record_owner_message(
        w.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id=f"tg_{uuid.uuid4().hex[:8]}",
        text=text,
    )


def test_h1a2_forgetting_telegram_erases_telegram_turns_and_keeps_app_and_terminal_ones(
    tmp_path: Path,
) -> None:
    w = local_world(tmp_path)
    app = app_turn(w, "an app question")
    terminal = app_turn(w, "a terminal question", terminal=True)
    w.log.record_reply(w.ctx, app, "an app reply", plan={"outcome": "answered"})
    w.log.record_reply(w.ctx, terminal, "a terminal reply", plan={"outcome": "answered"})
    tg = telegram_turn(w)
    w.log.record_reply(w.ctx, tg, "a Telegram reply", plan={"outcome": "answered"})

    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.FORGOTTEN, w.clock.now()
    )

    texts = {
        r["text"]
        for r in rows(tmp_path / "pa.db", "SELECT text FROM conversation_turns WHERE text <> ''")
    }
    assert texts == {"an app question", "a terminal question", "an app reply", "a terminal reply"}
    row = w.store.connections.get_connection(w.ctx, LOCAL)
    assert row is not None and row.state is ConnectionState.ACTIVE
    assert ask_on_local(w, "still asking") is QuestionResult.STORED
    w.store.close()


@pytest.mark.parametrize("state", [ConnectionState.PAUSED, ConnectionState.REVOKED])
def test_h1a2_a_paused_or_revoked_telegram_does_not_affect_the_app(
    tmp_path: Path, state: ConnectionState
) -> None:
    w = local_world(tmp_path)
    app_turn(w, "before")
    w.store.connections.set_connection_state(w.ctx, CONTROL_CONN, state, w.clock.now())
    assert ask_on_local(w, "after") is QuestionResult.STORED
    assert w.log.count(w.ctx) == 2
    w.store.close()


# --- 7. a lan session --------------------------------------------------------------------------


@pytest.mark.anyio
async def test_h1a2_a_lan_question_without_telegram_is_stored_locally_with_writes_off(
    tmp_path: Path,
) -> None:
    from pa.appserver.auth import SessionOrigin
    from pa.memory.conversation import turn_origin

    calls = {"n": 0}

    def script(prompt: str, n: int) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return ("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"})
        return "I could not add it."

    q = routing_rig(tmp_path, script=script, telegram=False, local_row=False, open_channel=False)
    async with running(q.supervisor()) as sup:
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions, SessionOrigin.LAN) as client:
            key = cid()
            posted = await client.post(
                "/api/v1/chat/messages",
                json={"client_id": key, "text": "add a dentist visit friday 3pm", "language": None},
            )
            assert posted.status_code == 202, posted.text
            turn_id = posted.json()["turn_id"]
            await q.rig.vt.run_for(timedelta(minutes=3))
            read = (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()
        assert read["state"] == "answered" and "not from here" in read["reply"]["text"]
        (stored,) = rows(
            q.rig.db,
            "SELECT e.connection_id, o.provider_message_id FROM conversation_turns o"
            " JOIN source_events e ON e.event_id = o.event_id WHERE o.role = 'owner'",
        )
        assert stored["connection_id"] == str(LOCAL)
        assert stored["provider_message_id"] == f"{LAN_APP_PREFIX}{key}"
        # The N1 dump: nothing the owner's words could have written exists beyond the turn.
        assert rows(q.rig.db, "SELECT 1 FROM actions") == []
        assert rows(q.rig.db, "SELECT 1 FROM obligations") == []
        # The background passes skip a lan turn (owner facts, skill learner).
        from pa.core.models import TrustedChannel, issue_trusted_context

        ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, q.rig.settings.mode)
        since = sup._clock.now() - timedelta(days=1)  # pyright: ignore[reportPrivateUsage]
        assert sup._ask is not None  # pyright: ignore[reportPrivateUsage]
        log = sup._ask.log  # pyright: ignore[reportPrivateUsage]
        assert log.facts_pending(ctx, since=since, limit=5) == ()
        assert log.learn_turns(ctx, since=since, limit=5) == ()
        view = log.turn_view(ctx, int(turn_id.removeprefix("turn_")))
        assert view is not None and turn_origin(view.owner) == "lan"
    assert BASE.startswith("http://127.0.0.1")  # the harness's loopback origin, never a LAN host


# --- 8. erasure of the local connection's turns ------------------------------------------------


def test_h1a2_forget_chat_erases_local_turns_and_leaves_the_row_active(tmp_path: Path) -> None:
    w = local_world(tmp_path)
    profile = OwnerProfile(
        w.store,
        w.clock,
        w.log,
        control_connection_id=LOCAL,
        owner_entity=w.owner_entity,
        also_connection_ids=(CONTROL_CONN,),
    )
    app = app_turn(w, "my dentist is Dr Silva")
    terminal = app_turn(w, "I live in Ghent", terminal=True)
    w.log.record_reply(w.ctx, app, "noted", plan={"outcome": "answered"})
    w.log.record_reply(w.ctx, terminal, "noted too", plan={"outcome": "answered"})
    profile.record(w.ctx, ev(app), [("people", "dentist", "Dr Silva")])
    profile.record(w.ctx, ev(terminal), [("places", "home", "Ghent")])
    assert len(profile.lines(w.ctx)) == 2

    preview = profile.preview_forget_chat(w.ctx)  # (b) the preview counts them
    assert sum(preview.counts.values()) > 0
    assert any(count >= 2 for count in preview.counts.values())

    profile.forget_chat(w.ctx)  # (a)
    db = tmp_path / "pa.db"
    assert rows(db, "SELECT 1 FROM conversation_turns") == []
    assert profile.lines(w.ctx) == ()
    erased = rows(db, "SELECT retention FROM source_events WHERE connection_id = ?", str(LOCAL))
    assert erased and all(r["retention"] != "retained" for r in erased)
    row = w.store.connections.get_connection(w.ctx, LOCAL)
    assert row is not None and row.state is ConnectionState.ACTIVE
    w.store.close()


def test_h1a2_log_forget_all_erases_app_and_terminal_turns(tmp_path: Path) -> None:
    w = local_world(tmp_path)
    app_turn(w, "an app question")
    app_turn(w, "a terminal question", terminal=True)
    assert w.log.forget_all(w.ctx) == 2
    assert rows(tmp_path / "pa.db", "SELECT 1 FROM conversation_turns") == []
    row = w.store.connections.get_connection(w.ctx, LOCAL)
    assert row is not None and row.state is ConnectionState.ACTIVE
    w.store.close()


@pytest.mark.parametrize(
    "state", [ConnectionState.FORGOTTEN, ConnectionState.PAUSED, ConnectionState.REVOKED]
)
def test_h1a2_the_owner_cannot_forget_pause_or_revoke_the_local_connection(
    tmp_path: Path, state: ConnectionState
) -> None:
    w = local_world(tmp_path)
    turn = app_turn(w, "keep me")
    w.log.record_reply(w.ctx, turn, "kept", plan={"outcome": "answered"})
    before = rows(tmp_path / "pa.db", "SELECT generation, state FROM connections")
    with pytest.raises(PaError) as caught:
        w.store.connections.set_connection_state(w.ctx, LOCAL, state, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert [
        tuple(r) for r in rows(tmp_path / "pa.db", "SELECT generation, state FROM connections")
    ] == [tuple(r) for r in before]
    assert w.log.count(w.ctx) == 2  # no corpus was erased
    w.store.close()


def test_h1a2_pause_of_the_local_connection_refuses_and_resume_changes_nothing(
    tmp_path: Path,
) -> None:
    from pa.cli.local_channel import LocalOwnerChannel

    w = local_world(tmp_path)
    channel = LocalOwnerChannel(
        w.store, w.ctx.owner_id, w.clock, owner_entity=w.owner_entity, control_connection=LOCAL
    )
    assert channel.run(f"/pause {LOCAL}").refused
    channel.run(f"/resume {LOCAL}")  # already running: says so, changes nothing
    row = w.store.connections.get_connection(w.ctx, LOCAL)
    assert row is not None and row.state is ConnectionState.ACTIVE and row.generation == 1
    w.store.close()


def test_h1a2_a_replay_of_an_erased_client_id_is_forgotten_not_a_new_turn(tmp_path: Path) -> None:
    w = local_world(tmp_path)
    pmid = f"{API_APP_PREFIX}{uuid.uuid4()}"
    assert ask_on_local(w, "to be erased", pmid) is QuestionResult.STORED
    w.log.forget_all(w.ctx)
    assert ask_on_local(w, "to be erased", pmid) is QuestionResult.ERASED
    assert w.log.count(w.ctx) == 0
    w.store.close()


# --- a hand-edited row ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_h1a2_a_local_row_that_is_not_active_pauses_the_interface_with_its_own_sentence(
    tmp_path: Path,
) -> None:
    from pa.appserver.chat import InterfaceState

    q = routing_rig(tmp_path, telegram=False, local_row=True, open_channel=False)
    with sqlite3.connect(q.rig.db) as conn:  # a hand edit; no code path can do this
        conn.execute("UPDATE connections SET state = 'paused' WHERE provider = 'local_owner'")
    sup: Supervisor = q.supervisor()
    async with running(sup):
        assert sup.interface_connection().state is InterfaceState.PAUSED
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:
            refused = await client.post(
                "/api/v1/chat/messages",
                json={"client_id": cid(), "text": QUESTION, "language": None},
            )
            assert refused.status_code == 503
            assert "not active" in refused.json()["error"]["message"]
            assert (await client.get("/api/v1/me")).json()["features"] == []
