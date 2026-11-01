"""S0b: the pure parts of policy revision 3 — how the approval mode is derived, how a delete payload
is read and rendered, and what a notice button may carry."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from pa.actions.calendar_events import (
    calendar_create_payload,
    calendar_delete_payload,
    format_event_time,
    parse_delete,
    render_delete_preview,
    render_delete_receipt,
)
from pa.actions.notice_buttons import (
    MAX_BUTTONS,
    ButtonKind,
    NoticeButton,
    buttons_of,
    encode_buttons,
    parse_buttons,
    with_buttons,
)
from pa.actions.policy import (
    CAPABILITIES,
    OWNER_CHAT_WRITE_CAPABILITIES,
    approval_mode_for,
    default_origin,
    spec_for,
)
from pa.channel.notifications import notify_owner_payload
from pa.core.canonical import payload_hash
from pa.core.ids import OwnerId
from pa.core.models import ApprovalMode, CapabilityId, ProposalOrigin
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
START = datetime(2026, 11, 7, 14, 0, tzinfo=UTC)  # 15:00 in Brussels (CET)
CALENDAR_WRITES = (
    CapabilityId.CALENDAR_CREATE_EVENT,
    CapabilityId.CALENDAR_MOVE_EVENT,
    CapabilityId.CALENDAR_DELETE_EVENT,
)


# --- the approval mode ------------------------------------------------------------------------


@pytest.mark.parametrize("capability", CALENDAR_WRITES)
@pytest.mark.parametrize(
    ("tainted", "guests", "expected"),
    [
        (False, False, ApprovalMode.DIRECT),
        (True, False, ApprovalMode.CONFIRM_TOKEN),
        (False, True, ApprovalMode.CONFIRM_TOKEN),
        (True, True, ApprovalMode.CONFIRM_TOKEN),
    ],
)
def test_an_owner_chat_calendar_write_is_direct_unless_tainted_or_guested(
    capability: CapabilityId, tainted: bool, guests: bool, expected: ApprovalMode
) -> None:
    mode = approval_mode_for(
        spec_for(capability), ProposalOrigin.OWNER_CHAT, tainted=tainted, has_other_attendees=guests
    )
    assert mode is expected


@pytest.mark.parametrize("capability", CALENDAR_WRITES)
@pytest.mark.parametrize(
    "origin",
    [
        ProposalOrigin.WORKER,
        ProposalOrigin.TRIAGE,
        ProposalOrigin.SPECIALIST,
        ProposalOrigin.SCHEDULE_REPAIR,
        ProposalOrigin.NOTIFICATION,
    ],
)
@pytest.mark.parametrize("tainted", [False, True])
def test_every_other_origin_keeps_the_exact_approval(
    capability: CapabilityId, origin: ProposalOrigin, tainted: bool
) -> None:
    mode = approval_mode_for(
        spec_for(capability), origin, tainted=tainted, has_other_attendees=False
    )
    assert mode is ApprovalMode.EXACT


@pytest.mark.parametrize("origin", list(ProposalOrigin))
def test_an_owner_notice_stays_automatic_whatever_the_origin(origin: ProposalOrigin) -> None:
    mode = approval_mode_for(
        spec_for(CapabilityId.NOTIFY_OWNER), origin, tainted=True, has_other_attendees=True
    )
    assert mode is ApprovalMode.AUTOMATIC


def test_no_default_origin_is_the_owners_chat() -> None:
    for spec in CAPABILITIES.values():
        assert default_origin(spec) is not ProposalOrigin.OWNER_CHAT
    assert default_origin(spec_for(CapabilityId.NOTIFY_OWNER)) is ProposalOrigin.NOTIFICATION
    assert default_origin(spec_for(CapabilityId.CALENDAR_MOVE_EVENT)) is ProposalOrigin.WORKER


def test_the_counted_capabilities_are_exactly_the_three_calendar_writes() -> None:
    assert set(OWNER_CHAT_WRITE_CAPABILITIES) == {c.value for c in CALENDAR_WRITES}


# --- the delete payload ---------------------------------------------------------------------


def delete_payload(**changes: Any):
    values: dict[str, Any] = {
        "calendar_id": "cal_primary",
        "event_key": "evt_dentist",
        "etag": '"etag-1"',
        "title": "Dentist",
        "start": START,
    }
    values.update(changes)
    return calendar_delete_payload(OWNER, **values)


def test_the_delete_line_is_the_same_in_every_language() -> None:
    payload = delete_payload(title="Zahnarzt · Müller")
    assert render_delete_receipt(payload) == (
        "Deleted: Zahnarzt · Müller · 2026-11-07 15:00 (Europe/Brussels)"
    )
    assert render_delete_preview(delete_payload()) == (
        "Delete: Dentist · 2026-11-07 15:00 (Europe/Brussels)"
    )


def test_the_repeated_hour_when_the_clocks_go_back_names_its_offset() -> None:
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET, an hour later
    assert format_event_time(first) == "2026-10-25 02:30 CEST (Europe/Brussels)"
    assert format_event_time(second) == "2026-10-25 02:30 CET (Europe/Brussels)"
    assert format_event_time(datetime(2026, 10, 25, 2, 30, tzinfo=UTC)) == (
        "2026-10-25 03:30 (Europe/Brussels)"
    )


def test_the_delete_start_is_truncated_to_the_minute_and_a_title_is_one_clean_line() -> None:
    payload = delete_payload(start=datetime(2026, 11, 7, 14, 0, 45, 5, tzinfo=UTC), title="A\nB")
    assert payload.arguments["start"] == "2026-11-07T14:00:00.000000Z"
    assert payload.arguments["title"] == "A B"


@pytest.mark.parametrize("key", ["", "..", ".", "a/b", "a b", "x" * 1025, "é"])
def test_an_event_key_that_cannot_stand_in_a_url_is_refused(key: str) -> None:
    with pytest.raises(PaError) as caught:
        parse_delete(delete_payload(event_key=key))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_parse_delete_refuses_what_code_would_not_have_built() -> None:
    good = delete_payload()
    assert parse_delete(good).event_key == "evt_dentist"
    forged: list[Any] = [
        good.model_copy(update={"target": "cal_other"}),
        good.model_copy(update={"arguments": {**good.arguments, "etag": ""}}),
        good.model_copy(update={"arguments": {**good.arguments, "etag": "x" * 129}}),
        good.model_copy(update={"arguments": {**good.arguments, "etag": " padded "}}),
        good.model_copy(update={"arguments": {**good.arguments, "title": "two\nlines"}}),
        good.model_copy(update={"arguments": {**good.arguments, "start": "2026-11-07T14:00Z"}}),
        good.model_copy(
            update={"arguments": {**good.arguments, "start": "9999-01-01T00:00:00.000000Z"}}
        ),
        good.model_copy(update={"arguments": {**good.arguments, "start": 5}}),
        calendar_create_payload(
            OWNER,
            calendar_id="cal_primary",
            intent_key="x",
            title="T",
            start=START,
            end=datetime(2026, 11, 7, 15, 0, tzinfo=UTC),
        ),
    ]
    for payload in forged:
        with pytest.raises(PaError) as caught:
            parse_delete(payload)
        assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_delete_start_outside_the_sane_band_is_refused_before_any_arithmetic() -> None:
    for year in (1, 1969, 2201, 9999):
        with pytest.raises(PaError) as caught:
            delete_payload(start=datetime(year, 1, 1, tzinfo=UTC))
        assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- notice buttons -------------------------------------------------------------------------


def notice():
    return notify_owner_payload(
        OWNER, target="chat_owner_control", text="Synthetic reminder", template="custom"
    )


BUTTONS = (NoticeButton(ButtonKind.DONE, "tk_a1"), NoticeButton(ButtonKind.LATER, "tk_b2"))


def test_buttons_round_trip_in_one_canonical_spelling() -> None:
    text = encode_buttons(BUTTONS)
    assert text == '[{"kind":"done","token_id":"tk_a1"},{"kind":"later","token_id":"tk_b2"}]'
    assert parse_buttons(text) == BUTTONS
    assert buttons_of(with_buttons(notice(), BUTTONS)) == BUTTONS
    assert buttons_of(notice()) == ()


def test_the_buttons_are_part_of_the_payload_hash_and_absent_buttons_change_nothing() -> None:
    plain = notice()
    with_one = with_buttons(plain, BUTTONS[:1])
    with_two = with_buttons(plain, BUTTONS)
    assert len({payload_hash(plain), payload_hash(with_one), payload_hash(with_two)}) == 3
    # The payload of a notice with no buttons is what it was before the argument existed.
    assert set(plain.arguments) == {"template", "text"}
    swapped = with_buttons(plain, [NoticeButton(ButtonKind.DONE, "tk_zz")])
    assert payload_hash(swapped) != payload_hash(with_one)


def test_at_most_three_buttons_each_with_its_own_token() -> None:
    four = [NoticeButton(ButtonKind.WHY, f"t{i}") for i in range(MAX_BUTTONS + 1)]
    for bad in ([], four, [BUTTONS[0], BUTTONS[0]]):
        with pytest.raises(PaError) as caught:
            encode_buttons(bad)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    three = [NoticeButton(ButtonKind(k), f"t_{k}") for k in ("done", "later", "why")]
    assert len(buttons_of(with_buttons(notice(), three))) == 3


@pytest.mark.parametrize(
    "token",
    [
        "",
        "x" * 41,  # callback_data would not fit Telegram's 64 bytes with a prefix
        "sha256:" + "a" * 20,  # a hash is never a token
        "a" * 64,
        "has space",
        "semi;colon",
        "dot.dot",
        "é",
        "tab\t",
    ],
)
def test_a_token_is_opaque_short_and_never_a_hash(token: str) -> None:
    with pytest.raises(PaError) as caught:
        NoticeButton(ButtonKind.DONE, token)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_forty_character_token_is_the_longest_allowed() -> None:
    assert NoticeButton(ButtonKind.CONFIRM, "t" * 40).token_id == "t" * 40


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "{}",
        "[]",
        '[{"kind":"done"}]',
        '[{"kind":"pay","token_id":"t1"}]',
        '[{"kind":"done","token_id":"t1","url":"https://example.test"}]',
        '[ {"kind":"done","token_id":"t1"} ]',  # not the canonical spelling
        '[{"token_id":"t1","kind":"done"}]',  # key order is part of the canonical form
        '[{"kind":"done","token_id":1}]',
    ],
)
def test_only_the_exact_canonical_text_parses(text: str) -> None:
    with pytest.raises(PaError) as caught:
        parse_buttons(text)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_only_an_owner_notice_carries_buttons() -> None:
    move = calendar_create_payload(
        OWNER,
        calendar_id="c",
        intent_key="x",
        title="T",
        start=START,
        end=datetime(2026, 11, 7, 15, 0, tzinfo=UTC),
    )
    with pytest.raises(PaError):
        with_buttons(move, BUTTONS)


def test_the_literal_owner_visible_messages_name_the_real_limits() -> None:
    """The refusal messages are literals, so they repeat the numbers; this keeps them honest if a
    limit moves."""
    import inspect

    from pa.actions.policy import OWNER_CHAT_WRITES_PER_DAY, OWNER_CHAT_WRITES_PER_TURN
    from pa.actions.proposals import ActionService
    from pa.skills.registry import MAX_CHAT_SKILLS, SkillRegistry

    text = inspect.getsource(ActionService)
    assert f'"at most {OWNER_CHAT_WRITES_PER_TURN} calendar changes in one turn"' in text
    assert f'"at most {OWNER_CHAT_WRITES_PER_DAY} calendar changes in 24 hours"' in text
    assert f'"at most {MAX_CHAT_SKILLS} chat skills; remove one first"' in inspect.getsource(
        SkillRegistry
    )
