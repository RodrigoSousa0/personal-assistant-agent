"""D3.8 acceptance 2 to 5, 7 and 8: the owner-channel loop answers control-chat commands through
the effects path, once per message, with fixed text for refusals, no reply to echoes or source
text, a reply cap, and a bounded replay-key table.

The world is the D6 synthetic one. Marker strings are planted in refused messages so an absence
assertion proves the reply does not echo them.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.fallback_text import fallback
from pa.channel.inbound import (
    DEFAULT_REFUSAL_TEXT,
    HELP_TEXT,
    REFUSAL_TEXT,
    LoopOutcome,
    OwnerChannelLoop,
)
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.connectors.base import InboundMessage
from pa.core.ids import EntityId
from pa.core.models import (
    ConnectionState,
    OwnerCommand,
    OwnerCommandKind,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.memory.conversation import MAX_TURN_CHARS
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from tests.integration.d6_support import (
    CONTACT_HANDLE,
    CONTROL_CHAT,
    CONTROL_CONN,
    FAMILY,
    OTHER,
    OWNER,
    OWNER_HANDLE,
    SOURCE_CONN,
    T0,
    World,
    action_state,
    build_world,
    count,
    propose_move,
    rows,
)

_ids = itertools.count(1)
MARKER = "PLANTED_TEXT_4711"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def config() -> OwnerChannelConfig:
    return OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )


def handler(w: World) -> OwnerCommandHandler:
    entity: EntityId = (
        IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner").entity_id
    )
    return OwnerCommandHandler(
        w.approvals,
        OwnerCommandServices(
            store=w.store,
            feedback=FeedbackService(w.store, w.clock),
            channel=config(),
            owner_entity=entity,
        ),
    )


def make_loop(w: World, **overrides: Any) -> OwnerChannelLoop:
    router = OwnerRouter(
        config(),
        DurableSeenMessages(w.store, OWNER, w.clock),
        w.clock,
        sent=StoredSentMessages(w.store, OWNER),
    )
    fields: dict[str, Any] = {
        "ctx": owner_ctx(),
        "store": w.store,
        "config": config(),
        "router": router,
        "handler": handler(w),
        "adapter": w.channel,
        "clock": w.clock,
    }
    fields.update(overrides)
    return OwnerChannelLoop(**fields)


def msg(text: str, **overrides: Any) -> InboundMessage:
    fields: dict[str, Any] = {
        "connection_id": CONTROL_CONN,
        "provider_message_id": f"pm_{next(_ids)}",
        "chat_id": CONTROL_CHAT,
        "sender_handle": OWNER_HANDLE,
        "sent_at": T0,
        "sender_zone": "Europe/Brussels",
        "text": text,
    }
    fields.update(overrides)
    return InboundMessage(**fields)


def notices(w: World) -> list[Any]:
    return rows(
        w.store, "SELECT * FROM actions WHERE capability = 'notify_owner' ORDER BY created_at"
    )


def expected_reply(w: World, kind: OwnerCommandKind, handle: OwnerCommandHandler) -> str:
    """What the handler says for this command, asked directly and not through the loop."""
    command = OwnerCommand(
        owner_id=OWNER,
        kind=kind,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_expected",
        received_at=w.clock.now(),
    )
    return handle.handle(owner_ctx(), command, w.clock.now()).reply


# --- 2. a command gets exactly one reply, equal to the handler's ------------------------------


def test_a_status_message_gets_one_notify_owner_action_with_the_handler_text(w: World) -> None:
    loop = make_loop(w)
    want = expected_reply(w, OwnerCommandKind.STATUS, handler(w))

    result = loop.process(msg("/status"))

    assert result.outcome is LoopOutcome.REPLIED and result.refused is False
    (action,) = notices(w)
    assert action["state"] == "confirmed"
    assert result.action_id == action["action_id"]
    assert '"target":"chat_owner_control"' in action["payload_json"].replace(" ", "")
    (sent,) = w.channel.log
    assert sent.text == want  # to the control chat: the fake adapter only accepts its own chat
    assert len(rows(w.store, "SELECT * FROM sent_messages")) == 1


def test_the_same_message_delivered_twice_gives_one_reply(w: World) -> None:
    loop = make_loop(w)
    delivered = msg("/status", provider_message_id="pm_dup_1")

    first = loop.process(delivered)
    second = loop.process(delivered)

    assert first.outcome is LoopOutcome.REPLIED
    assert second.outcome is LoopOutcome.DUPLICATE
    assert len(notices(w)) == 1 and len(w.channel.log) == 1


def test_a_replayed_command_does_not_run_again_and_gets_no_second_reply(w: World) -> None:
    proposed = propose_move(w)
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    loop = make_loop(w)
    approval = msg(line, provider_message_id="pm_approve_1")

    first = loop.process(approval)
    second = loop.process(approval)

    assert first.outcome is LoopOutcome.REPLIED
    assert w.channel.log[0].text == (
        f"\u2705 Approved \u2014 it is ready to send\n{proposed.proposal.action_id}"
    )
    assert second.outcome is LoopOutcome.DUPLICATE
    assert len(w.channel.log) == 1
    assert count(w.store, "approval_decisions") == 1
    assert action_state(w.store, proposed.proposal.action_id) == "ready"


def test_an_edit_of_a_message_is_a_new_message_with_its_own_reply(w: World) -> None:
    loop = make_loop(w)
    loop.process(msg("/status", provider_message_id="pm_e"))

    edited = loop.process(msg("/status", provider_message_id="pm_e", revision="2", edited=True))

    assert edited.outcome is LoopOutcome.REPLIED and edited.refused is True
    assert w.channel.log[-1].text == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]


def test_a_refused_approval_is_answered_and_leaves_the_action_waiting(w: World) -> None:
    proposed = propose_move(w)
    wrong = "sha256:" + "0" * 64
    loop = make_loop(w)

    result = loop.process(msg(f"/approve {proposed.proposal.action_id} {wrong} {proposed.nonce}"))

    assert result.outcome is LoopOutcome.REPLIED and result.refused is True
    assert w.channel.log[0].text == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert count(w.store, "approval_decisions") == 0


# --- 3. refusals get fixed text that never echoes the message ----------------------------------


@pytest.mark.parametrize(
    ("overrides", "text", "category"),
    [
        ({"forwarded": True}, f"/why {MARKER}", ErrorCategory.PERMISSION_DENIED),
        ({"quoted_message_id": "pm_q"}, "/status", ErrorCategory.PERMISSION_DENIED),
        ({}, f"/frobnicate {MARKER}", ErrorCategory.INVALID_INPUT),
    ],
)
def test_a_refusal_gets_one_fixed_text_reply_that_does_not_echo_the_message(
    w: World, overrides: dict[str, Any], text: str, category: ErrorCategory
) -> None:
    loop = make_loop(w)

    result = loop.process(msg(text, **overrides))

    assert result.outcome is LoopOutcome.REPLIED and result.refused is True
    (sent,) = w.channel.log
    assert sent.text == REFUSAL_TEXT[category]
    assert MARKER not in sent.text and text not in sent.text
    assert len(notices(w)) == 1
    assert MARKER not in (notices(w)[0]["payload_json"] or "")


def test_a_refused_message_delivered_twice_still_gets_one_reply(w: World) -> None:
    loop = make_loop(w)
    refused = msg("yes", provider_message_id="pm_yes_1")

    assert loop.process(refused).outcome is LoopOutcome.REPLIED
    assert loop.process(refused).outcome is LoopOutcome.DUPLICATE
    assert len(w.channel.log) == 1


def test_an_error_message_not_marked_as_code_authored_is_never_shown(w: World) -> None:
    """The category's own fixed text is sent (D11.3b), not the message, which could be anything."""

    class Failing(OwnerCommandHandler):
        def handle(self, ctx: Any, command: Any, now: Any) -> Any:
            raise PaError(ErrorCategory.STALE_REVISION, f"details {MARKER}")

    loop = make_loop(w, handler=Failing(w.approvals))

    result = loop.process(msg("/status"))

    assert result.refused is True
    assert w.channel.log[0].text == REFUSAL_TEXT[ErrorCategory.STALE_REVISION]
    assert w.channel.log[0].text != DEFAULT_REFUSAL_TEXT and MARKER not in w.channel.log[0].text


# --- 4. echoes and source content get nothing ---------------------------------------------------


def test_an_assistant_echo_gets_no_reply(w: World) -> None:
    loop = make_loop(w)
    loop.process(msg("/status"))
    (echo,) = w.channel.inbound_echoes()
    assert echo.from_me is True and echo.sender_handle == OWNER_HANDLE

    for _ in range(2):  # a reconnecting transport delivers it again
        assert loop.process(echo).outcome is LoopOutcome.IGNORED

    assert len(w.channel.log) == 1 and len(notices(w)) == 1


def test_a_contacts_messages_get_no_reply_in_any_chat(w: World) -> None:
    loop = make_loop(w)
    others = [
        msg("/status", connection_id=SOURCE_CONN, chat_id=FAMILY, sender_handle=CONTACT_HANDLE),
        msg("/status", sender_handle=CONTACT_HANDLE),  # the control chat, not the owner
        msg("/status", connection_id=SOURCE_CONN),  # the owner's handle on another connection
        msg("yes", chat_id=FAMILY, connection_id=SOURCE_CONN, sender_handle=CONTACT_HANDLE),
    ]

    outcomes = [loop.process(other).outcome for other in others]

    assert outcomes == [LoopOutcome.IGNORED] * 4
    assert notices(w) == [] and w.channel.log == []
    assert count(w.store, "owner_command_receipts") == 0  # source text is never a command key


# --- 5. rate cap ---------------------------------------------------------------------------------


def test_twenty_commands_in_a_minute_give_at_most_ten_replies_and_record_the_rest(
    w: World,
) -> None:
    loop = make_loop(w)

    outcomes = []
    for n in range(20):
        outcomes.append(loop.process(msg("/status", provider_message_id=f"pm_flood_{n}")).outcome)
        w.clock.advance(timedelta(seconds=2))

    assert outcomes.count(LoopOutcome.REPLIED) == 10
    assert outcomes.count(LoopOutcome.SKIPPED_RATE_LIMITED) == 10
    assert outcomes[:10] == [LoopOutcome.REPLIED] * 10
    assert len(w.channel.log) == 10 and len(notices(w)) == 10
    assert loop.stats.replied == 10 and loop.stats.skipped_rate_limited == 10
    # The skipped messages were still consumed: a replay does not run them.
    assert count(w.store, "owner_command_receipts") == 20


def test_replies_resume_when_the_window_passes(w: World) -> None:
    loop = make_loop(w, max_replies=2, window=timedelta(minutes=1))
    for n in range(3):
        loop.process(msg("/status", provider_message_id=f"pm_w_{n}"))
    assert len(w.channel.log) == 2

    w.clock.advance(timedelta(seconds=61))

    assert loop.process(msg("/status")).outcome is LoopOutcome.REPLIED
    assert len(w.channel.log) == 3


def test_refusals_count_against_the_cap_so_a_noise_loop_cannot_form(w: World) -> None:
    loop = make_loop(w, max_replies=3)

    outcomes = [loop.process(msg("yes")).outcome for _ in range(6)]

    assert outcomes.count(LoopOutcome.REPLIED) == 3
    assert outcomes.count(LoopOutcome.SKIPPED_RATE_LIMITED) == 3


def test_a_command_past_the_cap_still_runs_but_is_not_answered(w: World) -> None:
    loop = make_loop(w, max_replies=1)
    loop.process(msg("/status"))

    result = loop.process(msg(f"/pause {SOURCE_CONN}"))

    assert result.outcome is LoopOutcome.SKIPPED_RATE_LIMITED
    assert len(w.channel.log) == 1
    state = w.store.connections.get_connection(owner_ctx(), SOURCE_CONN)
    assert state is not None and state.state is ConnectionState.PAUSED


# --- provider failures and construction -------------------------------------------------------


def test_a_refused_send_is_reported_and_the_loop_keeps_going(w: World) -> None:
    loop = make_loop(w)
    w.channel.refuse_next()

    first = loop.process(msg("/status"))
    second = loop.process(msg("/status"))

    assert first.outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert first.action_id is not None
    assert action_state(w.store, first.action_id) == "known_not_sent"
    assert second.outcome is LoopOutcome.REPLIED
    assert len(w.channel.log) == 1


def test_an_unknown_send_is_never_repeated_by_the_loop(w: World) -> None:
    loop = make_loop(w)
    w.channel.timeout_next()
    delivered = msg("/status", provider_message_id="pm_unknown_1")

    first = loop.process(delivered)
    again = loop.process(delivered)

    assert first.outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert again.outcome is LoopOutcome.DUPLICATE
    assert w.channel.log == []  # the timeout left no provider trace and nothing was resent
    assert first.action_id is not None
    assert action_state(w.store, first.action_id) == "unknown"


def test_the_loop_refuses_an_adapter_for_another_chat_or_owner(w: World) -> None:
    from pa.actions.adapters import FakeOwnerChannel

    other_chat = FakeOwnerChannel(CONTROL_CONN, "chat_elsewhere", w.clock)
    with pytest.raises(PaError) as wrong_chat:
        make_loop(w, adapter=other_chat)
    assert wrong_chat.value.category is ErrorCategory.INVALID_INPUT

    other_owner = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    with pytest.raises(PaError) as wrong_owner:
        make_loop(w, ctx=other_owner)
    assert wrong_owner.value.category is ErrorCategory.PERMISSION_DENIED


# --- 7. replay keys are pruned after 30 days, not before ---------------------------------------


def seed_receipt(w: World, owner: str, key: str, age: timedelta) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owner_command_receipts (owner_id, message_key, recorded_at)"
            " VALUES (?, ?, ?)",
            (owner, key, to_text(w.clock.now() - age)),
        )


def test_the_prune_removes_keys_older_than_thirty_days_and_nothing_else(w: World) -> None:
    seed_receipt(w, OWNER, "old_key", timedelta(days=30, seconds=1))
    seed_receipt(w, OWNER, "edge_key", timedelta(days=30) - timedelta(seconds=1))
    seed_receipt(w, OWNER, "recent_key", timedelta(days=1))
    seed_receipt(w, OTHER, "other_owner_old_key", timedelta(days=90))
    loop = make_loop(w)

    assert loop.prune_receipts(w.clock.now()) == 1

    keys = {
        r["message_key"] for r in rows(w.store, "SELECT message_key FROM owner_command_receipts")
    }
    assert "old_key" not in keys
    assert {"edge_key", "recent_key", "other_owner_old_key"} <= keys
    assert loop.stats.pruned_receipts == 1


def test_processing_a_message_never_prunes_the_supervisor_does(w: World) -> None:
    """D3.14: the per-message prune is gone. A message on the command path is one read and one
    reply, never a write transaction of its own over the whole receipt table."""
    seed_receipt(w, OWNER, "old_key", timedelta(days=30, seconds=1))
    loop = make_loop(w)

    loop.process(msg("/status"))

    keys = {
        r["message_key"] for r in rows(w.store, "SELECT message_key FROM owner_command_receipts")
    }
    assert "old_key" in keys
    assert loop.stats.pruned_receipts == 0


def test_a_replay_inside_thirty_days_is_still_refused_after_a_prune(w: World) -> None:
    loop = make_loop(w)
    delivered = msg("/status", provider_message_id="pm_old_1")
    assert loop.process(delivered).outcome is LoopOutcome.REPLIED

    w.clock.advance(timedelta(days=29))
    loop.prune_receipts(w.clock.now())
    again = loop.process(delivered)

    assert again.outcome is LoopOutcome.DUPLICATE  # refused as already handled, not run again
    assert count(w.store, "owner_command_receipts") >= 1
    assert len(w.channel.log) == 1


def test_a_key_is_gone_after_thirty_days_so_the_table_stays_bounded(w: World) -> None:
    loop = make_loop(w)
    loop.process(msg("/status", provider_message_id="pm_old_2"))
    assert count(w.store, "owner_command_receipts") == 1

    w.clock.advance(timedelta(days=31))
    loop.process(msg("/status", provider_message_id="pm_new_2", sent_at=w.clock.now()))
    loop.prune_receipts(w.clock.now())

    keys = [
        r["message_key"] for r in rows(w.store, "SELECT message_key FROM owner_command_receipts")
    ]
    assert len(keys) == 1 and keys[0].endswith("pm_new_2")


# --- 8. one entry for owner-command events -----------------------------------------------------


def test_no_production_code_calls_the_private_event_writer_outside_its_two_owners() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "pa"
    allowed = {root / "db" / "repositories.py", root / "db" / "sync.py"}
    offenders = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if path not in allowed and re.search(r"\b_record_in\b", path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    # The public method is the one way to write the reserved owner-command prefix.
    assert "def record_owner_command_event" in (root / "db" / "repositories.py").read_text(
        encoding="utf-8"
    )


# --- security review patches ---------------------------------------------------------------


def test_an_owner_message_older_than_the_retention_is_not_routed_and_gets_fixed_text(
    w: World,
) -> None:
    loop = make_loop(w)
    # A history re-delivery of an old /pause whose replay key was pruned long ago.
    old = msg(f"/pause {SOURCE_CONN}", sent_at=w.clock.now() - timedelta(days=30, seconds=1))

    result = loop.process(old)

    assert result.outcome is LoopOutcome.REPLIED and result.refused is True
    assert w.channel.log[0].text == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    state = w.store.connections.get_connection(owner_ctx(), SOURCE_CONN)
    assert state is not None and state.state is ConnectionState.ACTIVE  # nothing ran
    assert count(w.store, "owner_command_receipts") == 0  # it never reached the router
    # Redelivered again: still one reply.
    assert loop.process(old).outcome is LoopOutcome.DUPLICATE
    assert len(w.channel.log) == 1


def test_a_message_just_inside_the_retention_is_still_a_command(w: World) -> None:
    loop = make_loop(w)
    recent = msg("/status", sent_at=w.clock.now() - timedelta(days=29))

    assert loop.process(recent).outcome is LoopOutcome.REPLIED
    assert w.channel.log[0].text.startswith("Status")


def test_an_old_echo_of_the_assistants_own_message_is_still_an_echo(w: World) -> None:
    loop = make_loop(w)
    loop.process(msg("/status"))
    (echo,) = w.channel.inbound_echoes()
    old_echo = echo.model_copy(update={"sent_at": w.clock.now() - timedelta(days=40)})

    assert loop.process(old_echo).outcome is LoopOutcome.IGNORED
    assert len(w.channel.log) == 1


def test_an_old_message_from_a_contact_is_source_content_not_a_refusal(w: World) -> None:
    loop = make_loop(w)
    old = msg("/pause x", sender_handle=CONTACT_HANDLE, sent_at=w.clock.now() - timedelta(days=90))

    assert loop.process(old).outcome is LoopOutcome.IGNORED
    assert w.channel.log == []


def test_no_reply_can_fullmatch_the_command_grammar(w: World) -> None:
    proposed = propose_move(w)
    loop = make_loop(w)
    texts = ["/status", "/tasks", f"/why {w.obligation_id}", "yes", "/unknown"]
    texts.append(f"/pause {SOURCE_CONN}")
    texts.append(
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )

    for text in texts:
        loop.process(msg(text))

    assert len(w.channel.log) == len(texts)
    assert all(not sent.text.startswith("/") for sent in w.channel.log)


def test_a_worker_context_cannot_write_an_owner_command_event(w: World) -> None:
    from pa.core.canonical import content_hash
    from pa.core.ids import ConnectionId, EventId
    from pa.core.models import (
        OWNER_COMMAND_PROVIDER_PREFIX,
        AnchorProvenance,
        EventKind,
        RevisionAuthority,
        SourceEvent,
        TemporalAnchor,
        TemporalPrecision,
    )

    body = "Synthetic correction text"
    event = SourceEvent(
        event_id=EventId("evt_ownercmd_worker"),
        owner_id=OWNER,
        connection_id=ConnectionId(CONTROL_CONN),
        connection_generation=1,
        provider_id=f"{OWNER_COMMAND_PROVIDER_PREFIX}pm_worker",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id=CONTROL_CHAT,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.TRANSPORT_RECEIVED,
            at=T0,
            zone="Europe/Brussels",
        ),
        observed_at=T0,
        content_hash=content_hash(body),
    )
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)

    with pytest.raises(PaError) as caught, w.store.writer.transaction() as conn:
        w.store.events.record_owner_command_event(conn, worker, event, body)

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "source_events", "resource_id = ?", CONTROL_CHAT) == 0
    with w.store.writer.transaction() as conn:  # an owner channel still can
        assert w.store.events.record_owner_command_event(conn, owner_ctx(), event, body) is True


def test_the_help_text_lists_every_command_the_router_accepts_and_the_refusal_points_to_it() -> (
    None
):
    """The list once stopped at the first eight; `/accept` and `/dismiss` came later (D3.17). The
    refusal itself is short and points at `/help` (D11.8), so the list lives in the help text."""
    from pa.channel.inbound import HELP_TEXT
    from pa.channel.owner_router import ObligationDecisionKind

    assert "/help" in REFUSAL_TEXT[ErrorCategory.INVALID_INPUT]
    text = HELP_TEXT
    listed = set(re.findall(r"/[a-z]+", text))
    accepted = {f"/{kind.value}" for kind in OwnerCommandKind} | {
        f"/{kind.value}" for kind in ObligationDecisionKind
    }
    # D4.11/H3 conversation commands, D4.15 skills, D5.7 sites, D11.7 tools/sources/mcp,
    # D11.12 memory, and AD-35 workflows (none of them an OwnerCommand).
    assert listed == accepted | {
        "/help",
        "/new",
        "/forget",
        "/stop",
        "/skills",
        "/sites",
        "/memory",
        "/workflows",
        "/tools",
        "/sources",
        "/mcp",
    }
    assert {"/accept", "/dismiss"} <= listed


# --- plain words and /help get the fixed help text (the first real Telegram test) -----------------


@pytest.mark.parametrize("text", ["hello", f"approved {MARKER}", "Ola, tudo bem?"])
def test_plain_text_in_the_control_chat_gets_the_fixed_help_text_and_no_echo(
    w: World, text: str
) -> None:
    loop = make_loop(w)

    result = loop.process(msg(text))

    assert result.outcome is LoopOutcome.REPLIED
    (sent,) = w.channel.log
    assert sent.text == HELP_TEXT
    assert text not in sent.text and MARKER not in sent.text
    assert not sent.text.startswith("/")
    assert "/help" in sent.text and "/accept" in sent.text and "John AI" in sent.text
    assert MARKER not in (notices(w)[0]["payload_json"] or "")


def test_help_gets_the_same_text_and_changes_nothing(w: World) -> None:
    loop = make_loop(w)

    result = loop.process(msg("/help"))

    assert result.outcome is LoopOutcome.REPLIED and result.refused is False
    (sent,) = w.channel.log
    assert sent.text == HELP_TEXT
    assert len(notices(w)) == 1  # the reply is the only action; nothing was approved or paused
    assert rows(w.store, "SELECT count(*) AS n FROM actions")[0]["n"] == 1


@pytest.mark.parametrize("text", ["/help me", "/help ", "/HELP", "/helpp"])
def test_a_malformed_help_command_keeps_the_did_not_understand_refusal(w: World, text: str) -> None:
    loop = make_loop(w)

    loop.process(msg(text))

    (sent,) = w.channel.log
    assert sent.text == REFUSAL_TEXT[ErrorCategory.INVALID_INPUT] and sent.text != HELP_TEXT


def test_the_help_text_is_not_a_command_and_a_bare_yes_still_approves_nothing(w: World) -> None:
    """D4.17c: "yes" is no refusal of the router any more. Without a conversation it gets the help
    text; with one it is stored as a question for the chat agent. Either way nothing is approved."""
    loop = make_loop(w)
    loop.process(msg("yes"))
    (sent,) = w.channel.log
    assert sent.text == HELP_TEXT
    assert count(w.store, "approval_decisions") == 0

    w.channel.log.clear()
    queued_loop, typing, log = conversation_loop(w)
    result = queued_loop.process(qmsg(w, "yes"))
    assert result.outcome is LoopOutcome.QUEUED and w.channel.log == []
    assert typing.calls == 1 and log.count(owner_ctx()) == 1
    assert count(w.store, "approval_decisions") == 0


def test_help_and_plain_text_replies_count_against_the_reply_cap(w: World) -> None:
    loop = make_loop(w, max_replies=2)

    first = loop.process(msg("hello"))
    second = loop.process(msg("/help"))
    third = loop.process(msg("hello again"))

    assert (first.outcome, second.outcome) == (LoopOutcome.REPLIED, LoopOutcome.REPLIED)
    assert third.outcome is LoopOutcome.SKIPPED_RATE_LIMITED
    assert len(w.channel.log) == 2


def test_a_help_message_delivered_twice_is_answered_once(w: World) -> None:
    loop = make_loop(w)
    message = msg("/help", provider_message_id="pm_help_1")

    assert loop.process(message).outcome is LoopOutcome.REPLIED
    loop.process(message)

    help_replies = [r for r in w.channel.log if r.text == HELP_TEXT]
    assert len(help_replies) == 1


def test_a_bare_start_gets_the_same_fixed_help_text_as_help(w: World) -> None:
    loop = make_loop(w)

    result = loop.process(msg("/start"))

    assert result.outcome is LoopOutcome.REPLIED and result.refused is False
    (sent,) = w.channel.log
    assert sent.text == HELP_TEXT
    assert rows(w.store, "SELECT count(*) AS n FROM actions")[0]["n"] == 1


def test_start_with_an_argument_is_still_refused_here(w: World) -> None:
    loop = make_loop(w)

    loop.process(msg("/start abc123"))

    (sent,) = w.channel.log
    assert sent.text == REFUSAL_TEXT[ErrorCategory.INVALID_INPUT]


# --- D4.11: free text is submitted here, never answered here ---------------------------------


def qmsg(w: World, text: str, **overrides: Any) -> InboundMessage:
    """A message the owner sends right now (the world's clock), so it is not stale."""
    return msg(text, sent_at=w.clock.now(), **overrides)


class Typing:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        return True


def conversation_loop(w: World, **overrides: Any) -> tuple[OwnerChannelLoop, Typing, Any]:
    from pa.memory.conversation import ConversationLog
    from pa.memory.owner_profile import OwnerProfile

    log = ConversationLog(w.store, w.clock)
    entity = IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Chat Owner").entity_id
    profile = OwnerProfile(
        w.store, w.clock, log, control_connection_id=CONTROL_CONN, owner_entity=entity
    )
    typing = Typing()
    loop = make_loop(w, conversation=log, profile=profile, typing=typing, **overrides)
    return loop, typing, log


def test_a_question_is_stored_once_typing_is_sent_and_the_model_is_not_involved(w: World) -> None:
    loop, typing, log = conversation_loop(w)
    question = qmsg(w, "What time is my meeting today?", provider_message_id="pm_q1")

    result = loop.process(question)

    assert result.outcome is LoopOutcome.QUEUED and loop.stats.queued == 1
    assert typing.calls == 1
    assert w.channel.log == []  # the loop sends no answer: the supervisor's ask step does
    (waiting,) = log.unanswered(owner_ctx(), T0 - timedelta(minutes=1))
    assert waiting.text == "What time is my meeting today?"
    assert waiting.provider_message_id == "pm_q1"


def test_a_redelivered_question_is_not_stored_asked_or_answered_twice(w: World) -> None:
    loop, typing, log = conversation_loop(w)
    question = qmsg(w, "What time is my meeting today?", provider_message_id="pm_q1")

    assert loop.process(question).outcome is LoopOutcome.QUEUED
    again = loop.process(question)  # the poller re-reads a batch after a crash

    assert again.outcome is LoopOutcome.DUPLICATE and w.channel.log == []
    assert typing.calls == 1 and log.count(owner_ctx()) == 1


@pytest.mark.parametrize(
    "text", ["hello", "Olá", "thanks", "approve act_123 please", "yes", "remind me to call Ana"]
)
def test_greetings_thanks_and_requests_to_act_are_stored_like_any_question(
    w: World, text: str
) -> None:
    """AD-30, D4.17c: no greeting table, no thanks table, no approval hint. Every plain message is
    stored for the chat agent, the typing action is sent, and the loop writes no answer."""
    loop, typing, log = conversation_loop(w)

    result = loop.process(qmsg(w, text))

    assert result.outcome is LoopOutcome.QUEUED and w.channel.log == []
    assert typing.calls == 1 and log.count(owner_ctx()) == 1
    assert count(w.store, "approval_decisions") == 0


def test_a_question_over_the_length_cap_gets_the_fixed_line_and_is_not_stored(w: World) -> None:
    loop, typing, log = conversation_loop(w)

    loop.process(qmsg(w, "a " * (MAX_TURN_CHARS // 2 + 1) + "?"))

    assert w.channel.log[0].text == fallback("too_long", "en")
    assert typing.calls == 0 and log.count(owner_ctx()) == 0


def test_the_hourly_question_cap_refuses_with_a_fixed_line_and_resets_after_an_hour(
    w: World,
) -> None:
    loop, typing, log = conversation_loop(w, ask_per_hour=2)

    assert loop.process(qmsg(w, "question one about the report")).outcome is LoopOutcome.QUEUED
    assert loop.process(qmsg(w, "question two about the report")).outcome is LoopOutcome.QUEUED
    third = loop.process(qmsg(w, "question three about the report"))

    assert third.outcome is LoopOutcome.REPLIED
    assert w.channel.log[-1].text == fallback("rate", "en")
    assert log.count(owner_ctx()) == 2 and typing.calls == 2 and loop.stats.ask_rate_limited == 1

    w.clock.advance(timedelta(minutes=61))
    assert loop.process(qmsg(w, "question four about the report")).outcome is LoopOutcome.QUEUED


def test_new_and_forget_chat_change_only_the_conversation_and_the_confirmation_is_exact(
    w: World,
) -> None:
    loop, _, log = conversation_loop(w)
    loop.process(qmsg(w, "question about the report"))
    first_session = log.current_session(owner_ctx())

    loop.process(qmsg(w, "/new"))
    assert log.current_session(owner_ctx()) not in {None, first_session}
    assert w.channel.log[-1].text.startswith("Started a new conversation")
    assert log.count(owner_ctx()) == 1  # a new session erases nothing

    loop.process(qmsg(w, "/forget chat"))
    assert "/forget chat confirm" in w.channel.log[-1].text and log.count(owner_ctx()) == 1

    loop.process(qmsg(w, "/forget chat confirm"))
    assert w.channel.log[-1].text.startswith("Erased on") and log.count(owner_ctx()) == 0


def test_a_loop_without_conversation_still_answers_plain_words_with_the_help_text(
    w: World,
) -> None:
    loop = make_loop(w)

    result = loop.process(qmsg(w, "what is on my list?"))

    assert result.refused is True and w.channel.log[0].text == HELP_TEXT
    loop.process(qmsg(w, "/new"))
    assert w.channel.log[-1].text == "Nothing to reset yet."  # not "I can't answer questions"
    loop.process(qmsg(w, "/forget chat"))
    assert w.channel.log[-1].text.startswith("Nothing to erase yet.")


def test_conversation_and_profile_are_given_together(w: World) -> None:
    from pa.memory.conversation import ConversationLog

    with pytest.raises(PaError) as caught:
        make_loop(w, conversation=ConversationLog(w.store, w.clock))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_counters_and_the_reply_window_are_guarded_by_one_lock(w: World) -> None:
    import threading

    loop, _, _ = conversation_loop(w)
    finished = threading.Event()

    def work() -> None:
        loop.process(qmsg(w, "hello there", chat_id=FAMILY))  # source content: counted as ignored
        loop.prune_receipts(w.clock.now())
        finished.set()

    # The poller thread and the supervisor's thread share the loop: while one holds the lock the
    # other must wait, or an increment can be lost.
    with loop._lock:  # pyright: ignore[reportPrivateUsage] - the guard is under test
        thread = threading.Thread(target=work)
        thread.start()
        assert not finished.wait(0.3)
        assert loop.stats.ignored == 0
    assert finished.wait(5)
    thread.join()
    assert loop.stats.ignored == 1


# --- review round: staleness and the day of a question are the transport's ---------------------


def test_a_question_sent_while_the_bot_was_off_gets_one_fixed_line_and_is_not_stored(
    w: World,
) -> None:
    loop, typing, log = conversation_loop(w)
    old = msg("What time is my meeting today?", sent_at=w.clock.now() - timedelta(minutes=11))

    result = loop.process(old)

    assert result.outcome is LoopOutcome.REPLIED
    assert w.channel.log[0].text.startswith("I could not answer this in time")
    assert log.count(owner_ctx()) == 0 and typing.calls == 0
    assert "meeting" not in w.channel.log[0].text  # nothing of the question is echoed


def test_a_recent_question_is_dated_by_when_it_was_sent_not_when_it_was_processed(
    w: World,
) -> None:
    loop, _, log = conversation_loop(w)
    sent = w.clock.now() - timedelta(minutes=9)

    assert loop.process(msg("What time is my meeting today?", sent_at=sent)).outcome is (
        LoopOutcome.QUEUED
    )

    (turn,) = log.unanswered(owner_ctx(), sent - timedelta(minutes=1))
    assert turn.created_at == sent  # "today" will be read against this, not against processing


def test_a_sent_time_in_the_future_is_clamped_to_now(w: World) -> None:
    loop, _, log = conversation_loop(w)
    loop.process(msg("question about the report", sent_at=w.clock.now() + timedelta(hours=5)))
    (turn,) = log.unanswered(owner_ctx(), w.clock.now() - timedelta(minutes=1))
    assert turn.created_at == w.clock.now()
