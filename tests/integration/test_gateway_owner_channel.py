"""D6 acceptance 9 and 10 (and the approve/deny command path): echo suppression by stored sent
IDs, durable replay across a restart, and owner commands reaching the approval service only
through the strict router."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pa.channel.commands import OwnerCommandHandler
from pa.channel.notifications import deliver_due_reminders
from pa.channel.owner_router import (
    AssistantEcho,
    DurableSeenMessages,
    InMemorySeenMessages,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
    SourceContent,
    StoredSentMessages,
)
from pa.connectors.base import InboundMessage
from pa.core.models import (
    ActionState,
    ApprovalDecisionKind,
    OwnerCommand,
    OwnerCommandKind,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from tests.integration.d6_support import (
    CONTACT_HANDLE,
    CONTROL_CHAT,
    CONTROL_CONN,
    DUE,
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
    ctx,
    propose_move,
    rows,
)

_ids = itertools.count(1)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def config() -> OwnerChannelConfig:
    return OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )


def durable_router(w: World) -> OwnerRouter:
    return OwnerRouter(
        config(),
        DurableSeenMessages(w.store, OWNER, w.clock),
        w.clock,
        sent=StoredSentMessages(w.store, OWNER),
    )


def msg(text: str, **overrides: Any) -> InboundMessage:
    """By default: the owner, on the control chat, a fresh provider message ID."""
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


def send_reminder(w: World) -> InboundMessage:
    """Deliver the real reminder through the gateway and return the provider's echo of it."""
    assert w.clock.now() == DUE
    report = deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")
    assert report.delivered == 1
    (echo,) = w.channel.inbound_echoes()
    return echo


# --- 9. echo suppression -----------------------------------------------------------------------


def test_the_echo_of_a_sent_notice_is_an_assistant_echo_not_a_command_or_source(w: World) -> None:
    echo = send_reminder(w)
    assert echo.from_me is True and echo.sender_handle == OWNER_HANDLE  # looks like the owner
    router = durable_router(w)

    routed = router.route(echo)

    assert isinstance(routed, AssistantEcho)
    assert routed.message == echo
    (sent,) = rows(w.store, "SELECT action_id FROM sent_messages")
    assert routed.action_id == sent["action_id"]
    assert count(w.store, "owner_command_receipts") == 0  # recognised before replay handling
    # The echo is delivered again by a reconnecting transport: still an echo, not "replayed".
    assert isinstance(router.route(echo), AssistantEcho)


def test_the_owners_own_typed_status_is_still_a_command_although_it_is_from_me(w: World) -> None:
    send_reminder(w)
    typed = msg("/status", from_me=True, provider_message_id="pm_typed_by_owner")

    routed = durable_router(w).route(typed)

    assert isinstance(routed, OwnerCommand)
    assert routed.kind is OwnerCommandKind.STATUS
    assert routed.provider_message_id == "pm_typed_by_owner"


def test_a_third_party_quoting_the_notice_text_is_source_content(w: World) -> None:
    echo = send_reminder(w)
    router = durable_router(w)

    in_family_chat = msg(
        echo.text,
        connection_id=SOURCE_CONN,
        chat_id=FAMILY,
        sender_handle=CONTACT_HANDLE,
        provider_message_id="pm_quote_1",
    )
    in_control_chat = msg(echo.text, sender_handle=CONTACT_HANDLE, provider_message_id="pm_quote_2")

    assert isinstance(router.route(in_family_chat), SourceContent)
    assert isinstance(router.route(in_control_chat), SourceContent)


def test_the_same_provider_id_on_another_chat_or_connection_is_not_an_echo(w: World) -> None:
    echo = send_reminder(w)
    router = durable_router(w)

    other_chat = echo.model_copy(update={"chat_id": FAMILY})
    other_connection = echo.model_copy(update={"connection_id": SOURCE_CONN})

    assert isinstance(router.route(other_chat), SourceContent)  # not the control chat
    assert isinstance(router.route(other_connection), SourceContent)


def test_without_a_sent_lookup_the_router_behaves_as_before(w: World) -> None:
    echo = send_reminder(w)
    router = OwnerRouter(config(), InMemorySeenMessages(), w.clock)
    # The text is no command, and since D4.11 plain owner words are a question for John: this is
    # why the echo must be recognised (John's own reply would otherwise be asked about).
    assert isinstance(router.route(echo), OwnerQuestion)


def test_another_owners_sent_ids_are_not_visible(w: World) -> None:
    echo = send_reminder(w)
    lookup = StoredSentMessages(w.store, OWNER)
    assert lookup.find(echo.connection_id, echo.chat_id, echo.provider_message_id) is not None
    foreign = StoredSentMessages(w.store, OTHER)
    assert foreign.find(echo.connection_id, echo.chat_id, echo.provider_message_id) is None


# --- 10. durable replay ----------------------------------------------------------------------


def test_a_handled_command_is_rejected_after_a_restart(w: World, tmp_path: Path) -> None:
    command = msg("/status", provider_message_id="pm_status_1")
    first = durable_router(w).route(command)
    assert isinstance(first, OwnerCommand)
    w.store.close()

    reopened = open_store(tmp_path / "pa.db")
    try:
        router = OwnerRouter(
            config(),
            DurableSeenMessages(reopened, OWNER, w.clock),
            w.clock,
            sent=StoredSentMessages(reopened, OWNER),
        )
        with pytest.raises(PaError) as replay:
            router.route(command)
        assert replay.value.category is ErrorCategory.PERMISSION_DENIED
        assert isinstance(router.route(msg("/status")), OwnerCommand)  # a new message is fine
        (receipt,) = rows(
            reopened,
            "SELECT * FROM owner_command_receipts WHERE message_key LIKE ?",
            "%pm_status_1",
        )
        assert "/status" not in receipt["message_key"]  # transport IDs only, never text
    finally:
        reopened.close()
    # What the durable store fixes: a process-local store forgets everything on restart.
    assert isinstance(
        OwnerRouter(config(), InMemorySeenMessages(), w.clock).route(command), OwnerCommand
    )


def test_add_if_new_is_atomic_across_instances_and_rejects_unusable_keys(w: World) -> None:
    one = DurableSeenMessages(w.store, OWNER, w.clock)
    two = DurableSeenMessages(w.store, OWNER, w.clock)
    assert one.add_if_new("k1") is True
    assert two.add_if_new("k1") is False
    assert one.add_if_new("k2") is True
    for bad in ("", "x" * 513):
        with pytest.raises(PaError) as caught:
            one.add_if_new(bad)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "owner_command_receipts") == 2


# --- approve and deny commands through the router ------------------------------------------


def owner_ctx(w: World) -> TrustedContext:
    return ctx(OWNER, TrustedChannel.OWNER_CHAT)


def test_an_approve_command_from_the_router_makes_the_action_ready(w: World) -> None:
    proposed = propose_move(w)
    router = durable_router(w)
    text = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    routed = router.route(msg(text, provider_message_id="pm_approve_1"))
    assert isinstance(routed, OwnerCommand)

    result = OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())

    assert result.executed is True
    assert result.receipt is not None and result.receipt.state is ActionState.READY
    assert action_state(w.store, proposed.proposal.action_id) == "ready"
    assert proposed.nonce is not None and proposed.nonce not in result.reply
    (decision,) = rows(w.store, "SELECT * FROM approval_decisions")
    assert (decision["channel"], decision["provider_message_id"]) == ("owner_chat", "pm_approve_1")


def test_a_replayed_approve_message_never_reaches_the_approval_service(w: World) -> None:
    proposed = propose_move(w)
    router = durable_router(w)
    text = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    approve_message = msg(text, provider_message_id="pm_approve_1")
    routed = router.route(approve_message)
    assert isinstance(routed, OwnerCommand)
    OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())

    with pytest.raises(PaError) as replay:
        router.route(approve_message)

    assert replay.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "approval_decisions") == 1


def test_a_deny_command_denies_and_remembers(w: World) -> None:
    proposed = propose_move(w)
    routed = durable_router(w).route(msg(f"/deny {proposed.proposal.action_id}"))
    assert isinstance(routed, OwnerCommand)

    result = OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())

    assert result.receipt is not None
    assert result.receipt.decision is ApprovalDecisionKind.DENY
    assert action_state(w.store, proposed.proposal.action_id) == "denied"
    assert count(w.store, "rejection_controls") == 1


def test_a_command_with_a_wrong_nonce_is_refused_by_the_approval_service(w: World) -> None:
    proposed = propose_move(w)
    text = f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} wrong_nonce_00"
    routed = durable_router(w).route(msg(text))
    assert isinstance(routed, OwnerCommand)
    with pytest.raises(PaError) as caught:
        OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"


def test_other_commands_are_recognised_but_not_executed(w: World) -> None:
    routed = durable_router(w).route(msg("/tasks"))
    assert isinstance(routed, OwnerCommand)
    result = OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())
    assert result.executed is False and result.receipt is None
    assert count(w.store, "approval_decisions") == 0


def test_a_command_for_an_unknown_action_is_invalid_input(w: World) -> None:
    routed = durable_router(w).route(msg("/deny act_not_there"))
    assert isinstance(routed, OwnerCommand)
    with pytest.raises(PaError) as caught:
        OwnerCommandHandler(w.approvals).handle(owner_ctx(w), routed, w.clock.now())
    assert caught.value.category is ErrorCategory.INVALID_INPUT
