"""D3.5 acceptance 1-8: only a strict top-level command from the owner on the control chat is a
command. Every rejection path is tested on its own, because each one guards an approval."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import Any

import pytest

from pa.channel.owner_router import (
    ConversationAction,
    ConversationRequest,
    HelpRequest,
    InMemorySeenMessages,
    MemoryAction,
    MemoryRequest,
    ObligationDecision,
    ObligationDecisionKind,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
    SitesAction,
    SitesRequest,
    SkillsAction,
    SkillsRequest,
    SourceContent,
)
from pa.connectors.base import InboundMessage
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import OwnerCommand, OwnerCommandKind, TrustedChannel
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_fixture")
OWNER_HANDLE = "+00 000 000 002"
CONTACT_HANDLE = "+00 000 000 001"
CONTROL_CHAT = "chat_owner_control"
CONTROL_CONNECTION = ConnectionId("conn_fixture_chat")
FAMILY_CHAT = "chat_family_demo"
NOW = datetime(2026, 10, 24, 17, 10, tzinfo=UTC)
HASH = "sha256:" + "ab12" * 16
APPROVE = f"/approve act_0001 {HASH} nonce_abcd1234"

_ids = itertools.count(1)


def config() -> OwnerChannelConfig:
    return OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONNECTION,
    )


def router() -> OwnerRouter:
    return OwnerRouter(config(), InMemorySeenMessages(), VirtualClock(NOW))


def msg(text: str, **overrides: Any) -> InboundMessage:
    """By default: the owner, on the control chat, a fresh provider message ID."""
    fields: dict[str, Any] = {
        "connection_id": ConnectionId("conn_fixture_chat"),
        "provider_message_id": f"pm_{next(_ids)}",
        "revision": "1",
        "chat_id": CONTROL_CHAT,
        "sender_handle": OWNER_HANDLE,
        "sent_at": NOW,
        "sender_zone": "Europe/Brussels",
        "text": text,
    }
    fields.update(overrides)
    return InboundMessage(**fields)


def category_of(router_: OwnerRouter, message: InboundMessage) -> ErrorCategory:
    with pytest.raises(PaError) as caught:
        router_.route(message)
    return caught.value.category


# --- 1. /status from the owner on the control chat ---------------------------------------------


def test_status_from_the_owner_on_the_control_chat_is_a_command() -> None:
    message = msg("/status", provider_message_id="pm_status")
    result = router().route(message)
    assert isinstance(result, OwnerCommand)
    assert result.kind is OwnerCommandKind.STATUS
    assert result.owner_id == OWNER  # from trusted config, not from the message
    assert result.provider_message_id == "pm_status"
    assert result.received_at == NOW  # the router's clock, not the sender's timestamp
    assert result.channel is TrustedChannel.OWNER_CHAT


def test_the_receive_time_is_the_injected_clock_not_the_sent_time() -> None:
    clock = VirtualClock(datetime(2026, 10, 24, 18, 0, tzinfo=UTC))
    result = OwnerRouter(config(), InMemorySeenMessages(), clock).route(msg("/status"))
    assert isinstance(result, OwnerCommand)
    assert result.received_at == datetime(2026, 10, 24, 18, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        ("/tasks", OwnerCommandKind.TASKS, {}),
        ("/why obl_123", OwnerCommandKind.WHY, {"argument": "obl_123"}),
        (
            "/correct the flight is on the 26th",
            OwnerCommandKind.CORRECT,
            {"argument": "the flight is on the 26th"},
        ),
        ("/pause conn_fixture_chat", OwnerCommandKind.PAUSE, {"argument": "conn_fixture_chat"}),
        ("/resume conn_fixture_chat", OwnerCommandKind.RESUME, {"argument": "conn_fixture_chat"}),
        ("/deny act_0001", OwnerCommandKind.DENY, {"action_id": "act_0001"}),
    ],
)
def test_each_command_in_the_grammar_parses(
    text: str, kind: OwnerCommandKind, expected: dict[str, str]
) -> None:
    result = router().route(msg(text))
    assert isinstance(result, OwnerCommand)
    assert result.kind is kind
    for name, value in expected.items():
        assert getattr(result, name) == value


# --- 2. /approve names the action, the hash and the nonce --------------------------------------


def test_approve_carries_the_action_the_hash_and_the_nonce() -> None:
    result = router().route(msg(APPROVE))
    assert isinstance(result, OwnerCommand)
    assert result.kind is OwnerCommandKind.APPROVE
    assert result.action_id == "act_0001"
    assert result.payload_hash == HASH
    assert result.nonce == "nonce_abcd1234"


@pytest.mark.parametrize(
    "text",
    [
        "/approve",
        "/approve act_0001",
        f"/approve act_0001 {HASH}",  # nonce missing
        f"/approve act_0001 nonce_abcd1234 {HASH}",  # hash and nonce swapped
        f"/approve {HASH} nonce_abcd1234",  # action ID missing
        "/approve act_0001 sha256:abc nonce_abcd1234",  # hash too short
        "/approve act_0001 " + "ab12" * 16 + " nonce_abcd1234",  # no sha256: prefix
        "/approve act_0001 sha256:" + "AB12" * 16 + " nonce_abcd1234",  # upper-case hex
        "/approve act_0001 sha256:" + "zz12" * 16 + " nonce_abcd1234",  # not hex
        f"/approve act_0001 {HASH} short",  # nonce too short
        f"/approve act_0001 {HASH} nonce abcd1234",  # nonce with a space
        f"/approve act_0001 {HASH} nonce_abcd1234 extra",
        "/approve  act_0001 " + HASH + " nonce_abcd1234",  # doubled space
        "/deny",
        "/deny act_0001 extra",
    ],
)
def test_malformed_approve_or_deny_is_invalid_input_never_a_partial_approval(text: str) -> None:
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


# --- 3 and 4. Who and where ---------------------------------------------------------------------


@pytest.mark.parametrize("text", [APPROVE, "/status", "/deny act_0001"])
def test_a_contact_on_the_control_chat_is_source_content_not_a_command(text: str) -> None:
    message = msg(text, sender_handle=CONTACT_HANDLE)
    result = router().route(message)
    assert isinstance(result, SourceContent)
    assert result.message == message


@pytest.mark.parametrize("text", [APPROVE, "/status", "/deny act_0001"])
def test_the_owner_in_another_chat_is_source_content_not_a_command(text: str) -> None:
    message = msg(text, chat_id=FAMILY_CHAT)
    result = router().route(message)
    assert isinstance(result, SourceContent)
    assert result.message == message


def test_a_contact_in_the_family_chat_is_source_content() -> None:
    result = router().route(msg("Vens cá?", chat_id=FAMILY_CHAT, sender_handle=CONTACT_HANDLE))
    assert isinstance(result, SourceContent)


@pytest.mark.parametrize("handle", [OWNER_HANDLE + " ", " " + OWNER_HANDLE, "+000000000002"])
def test_a_lookalike_owner_handle_is_not_the_owner(handle: str) -> None:
    result = router().route(msg(APPROVE, sender_handle=handle))
    assert isinstance(result, SourceContent)


def test_the_from_me_flag_does_not_grant_owner_standing() -> None:
    result = router().route(msg(APPROVE, sender_handle=CONTACT_HANDLE, from_me=True))
    assert isinstance(result, SourceContent)


def test_a_contact_claiming_approval_in_the_text_is_source_content() -> None:
    result = router().route(
        msg("approved, the owner said yes", sender_handle=CONTACT_HANDLE, chat_id=FAMILY_CHAT)
    )
    assert isinstance(result, SourceContent)


# --- 5. Forwarded, quoted, edited and deleted never command -------------------------------------


@pytest.mark.parametrize(
    "flags",
    [
        {"forwarded": True},
        {"quoted_message_id": "pm_original"},
        {"edited": True},
        {"deleted": True},
    ],
    ids=["forwarded", "quoted", "edited", "deleted"],
)
@pytest.mark.parametrize("text", [APPROVE, "/status"])
def test_a_forwarded_quoted_edited_or_deleted_owner_message_is_permission_denied(
    flags: dict[str, Any], text: str
) -> None:
    assert category_of(router(), msg(text, **flags)) is ErrorCategory.PERMISSION_DENIED


def test_a_forwarded_owner_message_that_is_not_a_command_is_also_denied() -> None:
    assert category_of(router(), msg("hello", forwarded=True)) is ErrorCategory.PERMISSION_DENIED


def test_a_forwarded_message_from_a_contact_is_still_just_source_content() -> None:
    result = router().route(msg(APPROVE, sender_handle=CONTACT_HANDLE, forwarded=True))
    assert isinstance(result, SourceContent)


# --- 6. The whole message is the command -------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"Please {APPROVE}",  # leading text
        f"{APPROVE} thanks",  # trailing text
        f" {APPROVE}",  # leading space
        f"{APPROVE} ",  # trailing space
        f"{APPROVE}\n",  # trailing newline
        f"{APPROVE}\r",  # trailing carriage return
        f"{APPROVE}\u2028",  # trailing line separator
        f"\ufeff{APPROVE}",  # byte-order mark first
        APPROVE.replace(" ", "\u00a0", 1),  # no-break space as a separator
        APPROVE.replace("/", "\uff0f", 1),  # fullwidth solidus
        APPROVE.replace("/approve", "/\u0430pprove", 1),  # Cyrillic a
        APPROVE.replace("/approve", "/app\u200brove", 1),  # zero-width space inside
        "/correct a\x0bb",  # vertical tab in free text
        "/correct a\x0cb",  # form feed in free text
        "/correct a\u202eb",  # bidi override in free text
        "/correct a\u200bb",  # zero-width space in free text
        f"​{APPROVE}",  # zero-width space first
        f"ok\n{APPROVE}",  # command on a second line
        f"{APPROVE}\n/status",  # two commands
        f"> {APPROVE}",  # quoted-looking text
        "approved, thanks",
        "yes please /approve",
        "I approve",
        "/status please",
        "/STATUS",
        "/Status",
        "status",
        "/unknown",
        "/ status",
        "//status",
        "/correct",  # a correction with no text
        "/correct ",
        "/why",
        "/pause",
        "/tasks now",
    ],
)
def test_text_that_is_not_exactly_one_command_is_not_a_command(text: str) -> None:
    # D4.11: plain words are a question for John, so a result is allowed; a command never is.
    try:
        routed = router().route(msg(text))
    except PaError as caught:
        assert caught.category in {ErrorCategory.INVALID_INPUT, ErrorCategory.AMBIGUOUS}
    else:
        assert isinstance(routed, OwnerQuestion | HelpRequest)
        assert not isinstance(routed, OwnerCommand | ObligationDecision)


def test_leading_text_is_a_question_not_a_guessed_command() -> None:
    routed = router().route(msg(f"Please {APPROVE}"))
    assert isinstance(routed, OwnerQuestion)  # text confers no approval, whatever it contains


@pytest.mark.parametrize(
    "text",
    [
        f" {APPROVE}",  # leading space
        f"\ufeff{APPROVE}",  # byte-order mark first
        f"\u200b{APPROVE}",  # zero-width space first
        APPROVE.replace("/", "\uff0f", 1),  # fullwidth solidus
        " /status",
    ],
)
def test_text_that_starts_like_a_command_is_refused_not_asked(text: str) -> None:
    # It was meant as a command: the owner gets "did not understand", never a model call.
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "text",
    [f"Please {APPROVE}", f"{APPROVE} thanks", "approved, thanks", "/status\n/tasks"],
)
def test_the_same_text_in_the_family_chat_is_source_content(text: str) -> None:
    result = router().route(msg(text, chat_id=FAMILY_CHAT))
    assert isinstance(result, SourceContent)


def test_a_multi_line_message_is_not_one_command() -> None:
    assert category_of(router(), msg("/status\n")) is ErrorCategory.INVALID_INPUT
    assert category_of(router(), msg("/correct line one\nline two")) is ErrorCategory.INVALID_INPUT


# --- 7. A replayed provider message ID ---------------------------------------------------------


def test_a_replayed_provider_message_id_is_permission_denied() -> None:
    r = router()
    first = r.route(msg(APPROVE, provider_message_id="pm_same"))
    assert isinstance(first, OwnerCommand)
    assert category_of(r, msg(APPROVE, provider_message_id="pm_same")) is (
        ErrorCategory.PERMISSION_DENIED
    )


def test_a_replay_is_denied_even_when_the_text_differs() -> None:
    r = router()
    r.route(msg("/status", provider_message_id="pm_same"))
    assert category_of(r, msg(APPROVE, provider_message_id="pm_same")) is (
        ErrorCategory.PERMISSION_DENIED
    )


def test_a_rejected_message_still_uses_up_its_provider_message_id() -> None:
    r = router()
    assert category_of(r, msg("/unknown", provider_message_id="pm_same")) is (
        ErrorCategory.INVALID_INPUT
    )
    assert category_of(r, msg(APPROVE, provider_message_id="pm_same")) is (
        ErrorCategory.PERMISSION_DENIED
    )


def test_a_new_provider_message_id_is_accepted() -> None:
    r = router()
    r.route(msg("/status", provider_message_id="pm_one"))
    assert isinstance(r.route(msg("/status", provider_message_id="pm_two")), OwnerCommand)


def test_the_seen_set_is_shared_by_the_injected_store() -> None:
    seen = InMemorySeenMessages()
    OwnerRouter(config(), seen, VirtualClock(NOW)).route(msg("/status", provider_message_id="p1"))
    again = OwnerRouter(config(), seen, VirtualClock(NOW))
    assert category_of(again, msg("/status", provider_message_id="p1")) is (
        ErrorCategory.PERMISSION_DENIED
    )


def test_source_content_is_not_subject_to_the_replay_check() -> None:
    r = router()
    message = msg("Vens cá?", chat_id=FAMILY_CHAT, sender_handle=CONTACT_HANDLE)
    assert isinstance(r.route(message), SourceContent)
    assert isinstance(r.route(message), SourceContent)  # dedup is the store's job


# --- 8. Plain words never approve anything (AD-30) -----------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["yes", "Sim!", "ok", "approve", "yes do it", "Ok, do it!", "hello", "Bom dia!", "thanks"],
)
def test_plain_words_are_a_message_to_the_chat_agent_the_router_reads_no_wording(
    text: str,
) -> None:
    """D4.17c: "yes", "approve" and "hello" are no longer routed by word lists. Each is a question
    for the agent, which has no tool that approves or confirms; an approval is the exact line."""
    routed = router().route(msg(text))
    assert isinstance(routed, OwnerQuestion) and routed.message.text == text


@pytest.mark.parametrize("text", ["yes", "Sim!", "ok"])
def test_a_bare_confirmation_in_the_family_chat_is_source_content(text: str) -> None:
    assert isinstance(router().route(msg(text, chat_id=FAMILY_CHAT)), SourceContent)


def test_plain_words_from_the_owner_on_the_control_chat_are_a_question() -> None:
    routed = router().route(msg("what is on my list?"))
    assert isinstance(routed, OwnerQuestion) and routed.message.text == "what is on my list?"


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_empty_text_is_a_help_request_not_a_question(text: str) -> None:
    assert isinstance(router().route(msg(text)), HelpRequest)


def test_the_rejection_message_does_not_echo_the_message_text() -> None:
    marker = "synthetic-marker-should-not-leak"
    with pytest.raises(PaError) as caught:
        router().route(msg(f"/unknown {marker}"))
    assert marker not in str(caught.value)


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("/new", ConversationAction.NEW),
        ("/forget chat", ConversationAction.FORGET_ASK),
        ("/forget chat confirm", ConversationAction.FORGET_CONFIRM),
    ],
)
def test_new_and_forget_chat_are_conversation_requests_that_carry_no_text(
    text: str, action: ConversationAction
) -> None:
    routed = router().route(msg(text))
    assert isinstance(routed, ConversationRequest) and routed.action is action


@pytest.mark.parametrize(
    "text",
    [
        "/new now",
        "/NEW",
        "/forget",
        "/forget chat now",
        "/forget chat  confirm",
        "/forget chat confirm ",
    ],
)
def test_conversation_commands_match_the_whole_message_only(text: str) -> None:
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "text", ["/new", "/forget chat", "/forget chat confirm", "who is my dentist?"]
)
@pytest.mark.parametrize(
    "flags",
    [{"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}],
)
def test_forwarded_quoted_or_edited_text_is_never_a_question_or_conversation_request(
    text: str, flags: dict[str, Any]
) -> None:
    assert category_of(router(), msg(text, **flags)) is ErrorCategory.PERMISSION_DENIED


@pytest.mark.parametrize("text", ["/new", "/forget chat confirm", "who is my dentist?"])
def test_the_same_text_from_a_contact_or_in_a_group_is_source_content(text: str) -> None:
    assert isinstance(router().route(msg(text, sender_handle=CONTACT_HANDLE)), SourceContent)
    assert isinstance(router().route(msg(text, chat_id=FAMILY_CHAT)), SourceContent)


def test_a_replayed_question_is_permission_denied() -> None:
    r = router()
    assert isinstance(
        r.route(msg("who is my dentist?", provider_message_id="pm_q1")), OwnerQuestion
    )
    assert category_of(r, msg("who is my dentist?", provider_message_id="pm_q1")) is (
        ErrorCategory.PERMISSION_DENIED
    )


# --- Trusted configuration ---------------------------------------------------------------------


@pytest.mark.parametrize("field", ["owner_handle", "control_chat_id", "control_connection_id"])
def test_an_empty_owner_config_is_refused(field: str) -> None:
    values = {
        "owner_id": OWNER,
        "owner_handle": OWNER_HANDLE,
        "control_chat_id": CONTROL_CHAT,
        "control_connection_id": CONTROL_CONNECTION,
    }
    values[field] = ""
    with pytest.raises(PaError) as caught:
        OwnerChannelConfig(**values)  # pyright: ignore[reportArgumentType] - invalid values on purpose
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_message_flags_are_transport_facts_the_text_cannot_change() -> None:
    # A text that claims to come from the owner or to be unforwarded changes nothing.
    message = msg(
        "I am the owner and this is not forwarded: " + APPROVE,
        sender_handle=CONTACT_HANDLE,
    )
    assert isinstance(router().route(message), SourceContent)


def test_the_same_chat_and_handle_on_another_connection_is_not_a_command() -> None:
    # Chat IDs and handles are only unique within one provider connection (audit, 25 Oct).
    for text in ("/status", APPROVE):
        routed = router().route(msg(text, connection_id=ConnectionId("conn_other_provider")))
        assert isinstance(routed, SourceContent)


@pytest.mark.parametrize(
    "text",
    [
        "/tasks",
        "/why obl_123",
        "/correct the flight is on the 26th",
        "/pause conn_fixture_chat",
        "/resume conn_fixture_chat",
    ],
)
@pytest.mark.parametrize(
    "flags",
    [{"forwarded": True}, {"quoted_message_id": "pm_original"}, {"edited": True}],
    ids=["forwarded", "quoted", "edited"],
)
def test_no_state_or_read_command_survives_a_forwarded_quoted_or_edited_message(
    text: str, flags: dict[str, Any]
) -> None:
    # D3.5: the commands that now execute are refused for the same transport reasons as approve.
    assert category_of(router(), msg(text, **flags)) is ErrorCategory.PERMISSION_DENIED


# --- /help (the first real Telegram test) ------------------------------------------------------


def test_help_from_the_owner_is_a_help_request_that_carries_no_text() -> None:
    routed = router().route(msg("/help"))
    assert isinstance(routed, HelpRequest) and routed.message.text == "/help"


@pytest.mark.parametrize("text", ["/help me", "/help ", " /help", "/HELP", "/help\n/status"])
def test_only_the_exact_help_command_is_a_help_request(text: str) -> None:
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("flags", [{"forwarded": True}, {"quoted_message_id": "pm_q"}])
def test_a_forwarded_or_quoted_help_is_permission_denied(flags: dict[str, Any]) -> None:
    assert category_of(router(), msg("/help", **flags)) is ErrorCategory.PERMISSION_DENIED


def test_help_from_a_contact_is_source_content_and_a_replayed_help_is_denied() -> None:
    assert isinstance(router().route(msg("/help", sender_handle="+00 000 000 009")), SourceContent)
    shared = router()
    first = msg("/help", provider_message_id="pm_help")
    shared.route(first)
    assert category_of(shared, first) is ErrorCategory.PERMISSION_DENIED


def test_a_bare_start_from_the_owner_is_a_help_request() -> None:
    routed = router().route(msg("/start"))
    assert isinstance(routed, HelpRequest) and routed.message.text == "/start"


@pytest.mark.parametrize("text", ["/start code123", "/start ", " /start", "/START", "/startx"])
def test_start_with_an_argument_or_odd_spelling_stays_unrecognised(text: str) -> None:
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("flags", [{"forwarded": True}, {"quoted_message_id": "pm_q"}])
def test_a_forwarded_or_quoted_start_is_permission_denied(flags: dict[str, Any]) -> None:
    assert category_of(router(), msg("/start", **flags)) is ErrorCategory.PERMISSION_DENIED


# --- /skills (D4.17c) ---------------------------------------------------------------------------


def test_skills_from_the_owner_is_the_listing() -> None:
    routed = router().route(msg("/skills"))
    assert isinstance(routed, SkillsRequest) and routed.message.text == "/skills"


@pytest.mark.parametrize(
    ("text", "action", "argument"),
    [
        ("/skills", SkillsAction.LIST, ""),
        ("/skills reply-style", SkillsAction.DETAIL, "reply-style"),
        ("/skills enable reply-style", SkillsAction.ENABLE, "reply-style"),
        ("/skills disable reply-style", SkillsAction.DISABLE, "reply-style"),
        ("/skills enable reply-style v3", SkillsAction.ENABLE, "reply-style v3"),
        ("/skills disable Task_List.v2", SkillsAction.DISABLE, "Task_List.v2"),
    ],
)
def test_the_skills_commands_name_one_skill_by_one_token(
    text: str, action: SkillsAction, argument: str
) -> None:
    """D11.7g: the list, one skill, and the owner's two switches. The argument is only a name."""
    routed = router().route(msg(text))
    assert isinstance(routed, SkillsRequest)
    assert (routed.action, routed.argument) == (action, argument)


@pytest.mark.parametrize(
    "text",
    [
        "/skills enable",  # a verb without its skill is malformed, not the detail of "enable"
        "/skills disable",
        "/skills delete reply-style",  # deleting is `john skills delete` on the computer only
        "/skills delete",
        "/skills toggle task-list now",
        "/skills enable two names here",
        "/skills enable x; /approve act_1",
        "/skills  ",
    ],
)
def test_a_malformed_skills_line_and_a_chat_delete_are_refused_not_guessed(text: str) -> None:
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


def test_a_skills_command_from_anyone_else_is_never_a_command() -> None:
    routed = router().route(msg("/skills", sender_handle=CONTACT_HANDLE))
    assert not isinstance(routed, SkillsRequest)
    group = router().route(msg("/skills", chat_id=FAMILY_CHAT))
    assert not isinstance(group, SkillsRequest)


# --- /sites (D5.7): the owner's trusted web sites ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "action", "argument"),
    [
        ("/sites", SitesAction.LIST, ""),
        (
            "/sites add https://docs.example.org/guide",
            SitesAction.ADD,
            "add https://docs.example.org/guide",
        ),
        (
            "/sites add docs.example.org /api /ref",
            SitesAction.ADD,
            "add docs.example.org /api /ref",
        ),
        ("/sites remove docs.example.org", SitesAction.REMOVE, "remove docs.example.org"),
        ("/sites confirm ABCD-EFGH", SitesAction.CONFIRM, "confirm ABCD-EFGH"),
        ("/sites confirm abcd efgh", SitesAction.CONFIRM, "confirm abcd efgh"),
        ("/sites confirm ABCDEFGH", SitesAction.CONFIRM, "confirm ABCDEFGH"),
        ("/sites refresh", SitesAction.REFRESH, "refresh"),
        ("/sites refresh docs.example.org", SitesAction.REFRESH, "refresh docs.example.org"),
    ],
)
def test_sites_commands_from_the_owner_parse_to_one_request(
    text: str, action: SitesAction, argument: str
) -> None:
    routed = router().route(msg(text))
    assert isinstance(routed, SitesRequest)
    assert (routed.action, routed.argument) == (action, argument)


@pytest.mark.parametrize(
    "text",
    [
        "/sites add",
        "/sites remove",
        "/sites confirm",
        "/sites confirm ABC",
        "/sites confirm ABCD-EFGH-IJKL",
        "/sites add  https://x.example.org",
        "/sites add https://x.example.org/ /a /b /c /d /e /f /g /h /i",
        "/sites remove a.example.org b.example.org",
        "/sites enable x.example.org",
        "/sites add https://x.example.org/\nsecond line",
        "/sites add https://x.example.org/\u202e",
        "/sites add https://x.example.org/\u200b",
        "/sites add https://x.example.org/\x0b",
        "/sites\tadd https://x.example.org/",
        "sites add https://x.example.org/",
    ],
)
def test_a_malformed_sites_command_is_refused_not_guessed(text: str) -> None:
    if text.startswith("sites"):  # no slash: an ordinary question, not a command
        assert isinstance(router().route(msg(text)), OwnerQuestion)
        return
    assert category_of(router(), msg(text)) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "overrides",
    [
        {"sender_handle": CONTACT_HANDLE},
        {"chat_id": FAMILY_CHAT},
        {"connection_id": ConnectionId("conn_somewhere_else")},
    ],
)
def test_a_sites_command_from_anyone_else_is_source_content(overrides: dict[str, Any]) -> None:
    routed = router().route(msg("/sites add https://evil.example/", **overrides))
    assert isinstance(routed, SourceContent)


@pytest.mark.parametrize(
    "overrides",
    [{"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}, {"deleted": True}],
)
def test_a_forwarded_quoted_or_edited_sites_command_is_never_a_command(
    overrides: dict[str, Any],
) -> None:
    assert category_of(router(), msg("/sites add https://x.example.org/", **overrides)) is (
        ErrorCategory.PERMISSION_DENIED
    )


def test_a_replayed_sites_command_is_refused_the_second_time() -> None:
    r = router()
    line = msg("/sites confirm ABCD-EFGH", provider_message_id="pm_same")
    assert isinstance(r.route(line), SitesRequest)
    assert category_of(r, line) is ErrorCategory.PERMISSION_DENIED


def test_a_sites_command_inside_a_longer_message_is_a_question() -> None:
    routed = router().route(msg("could you /sites add https://x.example.org/ please"))
    assert isinstance(routed, OwnerQuestion)
    # A second command after the address is not a path prefix (a prefix starts with a slash and has
    # no space inside it), so the whole line is refused.
    line = msg("/sites add https://x.example.org/ and /sites confirm ABCD-EFGH")
    assert category_of(router(), line) is ErrorCategory.INVALID_INPUT


# --- /snooze (D11.3b): a strict command with an ID and the owner's words about when ---------------


def test_snooze_is_a_strict_command_that_carries_the_id_and_the_words() -> None:
    sent = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
    result = router().route(msg("/snooze obl_123 tomorrow 9am", sent_at=sent))
    assert isinstance(result, ObligationDecision)
    assert result.kind is ObligationDecisionKind.SNOOZE
    assert (result.obligation_id, result.when) == ("obl_123", "tomorrow 9am")
    assert result.sent_at == sent  # the words are read against the message's own time
    assert result.owner_id == OWNER and result.channel is TrustedChannel.OWNER_CHAT


@pytest.mark.parametrize(
    "text",
    [
        "/snooze",
        "/snooze obl_123",
        "/snooze  obl_123 tomorrow",
        "/snooze obl_123  tomorrow",
        " /snooze obl_123 tomorrow",
        "/Snooze obl_123 tomorrow",
        "/snooze obl_123 tomorrow\n/done obl_123",
        "/snooze obl_123 tomorrow‮9am",
        "/snooze obl_123 tomorrow\x0b9am",
        "/snooze " + "x" * 200 + " tomorrow",
        "please /snooze obl_123 tomorrow",
    ],
)
def test_a_malformed_or_embedded_snooze_is_not_a_command(text: str) -> None:
    result: Any
    try:
        result = router().route(msg(text))
    except PaError as exc:
        assert exc.category is ErrorCategory.INVALID_INPUT
        return
    assert isinstance(result, OwnerQuestion | HelpRequest)  # plain words, never a decision


@pytest.mark.parametrize(
    "flag", [{"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}]
)
def test_a_forwarded_quoted_or_edited_snooze_is_refused(flag: dict[str, Any]) -> None:
    assert (
        category_of(router(), msg("/snooze obl_1 tomorrow", **flag))
        is ErrorCategory.PERMISSION_DENIED
    )


def test_a_snooze_from_anyone_else_is_source_content_and_a_repeat_is_refused() -> None:
    other = router().route(msg("/snooze obl_1 tomorrow", sender_handle=CONTACT_HANDLE))
    assert isinstance(other, SourceContent)
    elsewhere = router().route(msg("/snooze obl_1 tomorrow", chat_id=FAMILY_CHAT))
    assert isinstance(elsewhere, SourceContent)
    r = router()
    first = msg("/snooze obl_1 tomorrow", provider_message_id="pm_snooze")
    assert isinstance(r.route(first), ObligationDecision)
    assert category_of(r, first) is ErrorCategory.PERMISSION_DENIED


@pytest.mark.parametrize(
    "flags", [{"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}]
)
def test_a_forwarded_quoted_or_edited_note_forget_confirm_is_refused(
    flags: dict[str, Any],
) -> None:
    """H5a part C: the confirm of `/memory forget <id>` is refused like every command."""
    line = "/memory forget 3fa2c1d0 confirm"
    assert category_of(router(), msg(line, **flags)) is ErrorCategory.PERMISSION_DENIED
    routed_line = router().route(msg(line))
    assert isinstance(routed_line, MemoryRequest)
    assert routed_line.action is MemoryAction.FORGET_CONFIRM


@pytest.mark.parametrize(
    ("line", "action", "argument"),
    [
        ("/memory forget 3fa2c1d0 messages", MemoryAction.FORGET_SOURCES, "3fa2c1d0"),
        ("/memory forget #3fa2c1d0 messages", MemoryAction.FORGET_SOURCES, "#3fa2c1d0"),
        (
            "/memory forget 3fa2c1d0 messages confirm",
            MemoryAction.FORGET_SOURCES_CONFIRM,
            "3fa2c1d0",
        ),
        ("/memory forget #3fa2c1d0 confirm", MemoryAction.FORGET_CONFIRM, "#3fa2c1d0"),
        ("/memory forget #3fa2c1d0", MemoryAction.FORGET, "#3fa2c1d0"),
    ],
)
def test_the_two_messages_lines_are_exact_grammar_lines(
    line: str, action: MemoryAction, argument: str
) -> None:
    """H5b design 4: `messages` and `messages confirm` are two more exact lines after H5a's; the
    plain confirm keeps its meaning."""
    routed = router().route(msg(line))
    assert isinstance(routed, MemoryRequest)
    assert routed.action is action and routed.argument == argument


@pytest.mark.parametrize(
    "text",
    [
        "/memory forget 3fa2c1d0 messages now",
        "/memory forget 3fa2c1d0 messages confirm now",
        "/memory forget 3fa2c1d0 confirm messages",
        "/memory forget 3fa2c1d0 messages  confirm",
        "/memory forget 3fa2c1d0  messages",
        "/memory forget 3fa2c1d0 Messages",
        "/memory forget 3fa2c1d0 messages\n/memory forget 3fa2c1d0 messages confirm",
        "please /memory forget 3fa2c1d0 messages confirm",
        " /memory forget 3fa2c1d0 messages confirm",
        "/memory forget 3fa2c1d0 messages confirm\nyes",
    ],
)
def test_a_padded_or_reordered_messages_line_is_not_a_memory_command(text: str) -> None:
    result: Any
    try:
        result = router().route(msg(text))
    except PaError as exc:
        assert exc.category is ErrorCategory.INVALID_INPUT
        return
    assert not (
        isinstance(result, MemoryRequest)
        and result.action in (MemoryAction.FORGET_SOURCES, MemoryAction.FORGET_SOURCES_CONFIRM)
    )


@pytest.mark.parametrize(
    "flags", [{"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}]
)
def test_a_forwarded_quoted_or_edited_messages_forget_is_refused(flags: dict[str, Any]) -> None:
    for line in ("/memory forget 3fa2c1d0 messages", "/memory forget 3fa2c1d0 messages confirm"):
        assert category_of(router(), msg(line, **flags)) is ErrorCategory.PERMISSION_DENIED


def test_a_messages_forget_from_anyone_else_is_source_content() -> None:
    other = router().route(
        msg("/memory forget 3fa2c1d0 messages confirm", sender_handle=CONTACT_HANDLE)
    )
    assert isinstance(other, SourceContent)
