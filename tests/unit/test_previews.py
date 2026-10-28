"""Owner-facing copy is rendered by code from typed records: uncertain dates stay uncertain and
times are shown in Europe/Brussels (plan 16, 24.7)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pa.actions.calendar_events import calendar_create_payload
from pa.actions.policy import POLICY_REVISION
from pa.channel.notifications import notify_owner_payload
from pa.channel.previews import (
    MAX_DIGEST_CHARS,
    MAX_PREVIEW_CHARS,
    MAX_REMINDER_CHARS,
    REMINDER_HINT,
    DigestItem,
    digest_item,
    reminder_hint,
    render_approval_request,
    render_preview,
    render_reminder_digest,
    render_reminder_text,
)
from pa.core.ids import ActionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    CapabilityId,
    ClosurePredicate,
    EvidenceRef,
    Obligation,
    ObligationKind,
    ObligationState,
    TimeWindow,
)
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
HASH = "sha256:" + "ab12" * 16


def obligation(due: TimeWindow, *, tentative: bool, title: str = "Travel home") -> Obligation:
    return Obligation(
        obligation_id=ObligationId("obl_1"),
        owner_id=OWNER,
        creation_key="sha256:" + "0" * 64,
        kind=ObligationKind.TRAVEL,
        title=title,
        state=ObligationState.ACTIVE,
        due=due,
        tentative=tentative,
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_1"),
                revision="1",
                provider_id="msg_1",
                span_start=0,
                span_end=5,
                observed_at=T0,
            ),
        ),
        revision=1,
        closure=ClosurePredicate.BOOKING_CONFIRMATION,
        created_at=T0,
        updated_at=T0,
    )


def move(start: str, end: str) -> ActionPayload:
    return ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=1,
        payload_schema_version=1,
        target="cal_primary",
        arguments={
            "calendar_id": "cal_primary",
            "event_id": "evt_dinner",
            "etag": "etag-1",
            "start": start,
            "end": end,
        },
        policy_revision=POLICY_REVISION,
    )


def test_an_uncertain_window_says_dates_are_unclear_and_invents_none() -> None:
    text = render_reminder_text(
        obligation(TimeWindow(label="Natal", uncertain=True), tentative=True)
    )
    first_line = text.split("\n")[0]  # the hint line below it carries the task's ID
    assert first_line.startswith("Possible task — dates unclear: Travel home")
    assert '"Natal"' in first_line
    assert not any(ch.isdigit() for ch in first_line)


def test_a_tentative_task_with_a_known_day_is_still_only_possible() -> None:
    text = render_reminder_text(
        obligation(
            TimeWindow(start_day=date(2026, 12, 24), end_day=date(2026, 12, 24), uncertain=False),
            tentative=True,
        )
    )
    assert text == f"Possible task: Travel home — 2026-12-24\n{reminder_hint('obl_1')}"


def test_a_confirmed_task_is_a_plain_reminder_with_its_local_time() -> None:
    text = render_reminder_text(
        obligation(
            TimeWindow(start=datetime(2026, 10, 25, 7, 0, tzinfo=UTC), uncertain=False),
            tentative=False,
        )
    )
    # 07:00Z on 25 Oct 2026 is 08:00 in Brussels: the clocks went back at 01:00Z that day.
    assert text == f"Reminder: Travel home — 2026-10-25 08:00 CET\n{reminder_hint('obl_1')}"


def test_a_window_with_an_end_shows_both_ends() -> None:
    text = render_reminder_text(
        obligation(
            TimeWindow(start_day=date(2026, 12, 24), end_day=date(2026, 12, 26), uncertain=False),
            tentative=False,
        )
    )
    # A day window's end is exclusive: 24 to 26 December is the 24th and the 25th.
    assert text == f"Reminder: Travel home — 2026-12-24 to 2026-12-25\n{reminder_hint('obl_1')}"


def test_a_one_day_window_shows_one_date() -> None:
    text = render_reminder_text(
        obligation(
            TimeWindow(start_day=date(2026, 10, 30), end_day=date(2026, 10, 31), uncertain=False),
            tentative=False,
        )
    )
    assert text == f"Reminder: Travel home — 2026-10-30\n{reminder_hint('obl_1')}"


def test_reminder_text_is_bounded_to_fit_an_argument_value() -> None:
    long = obligation(TimeWindow(label="x" * 5000, uncertain=True), tentative=True)
    assert len(render_reminder_text(long)) <= MAX_REMINDER_CHARS


def test_the_notice_preview_is_its_text_and_is_bounded() -> None:
    payload = notify_owner_payload(OWNER, target="chat_control", text="Synthetic notice")
    assert render_preview(payload) == "Synthetic notice"
    huge = notify_owner_payload(OWNER, target="chat_control", text="y" * 2000)
    assert len(render_preview(huge)) <= MAX_PREVIEW_CHARS


def test_the_move_preview_shows_brussels_time_not_utc() -> None:
    preview = render_preview(move("2026-12-26T18:00:00.000000Z", "2026-12-26T20:00:00.000000Z"))
    assert "evt_dinner" in preview
    assert "2026-12-26 19:00 CET until 2026-12-26 21:00 CET" in preview  # UTC+1 in December


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-12-26T18:00:00", "2026-12-26T20:00:00"),  # naive
        ("not a time", "2026-12-26T20:00:00.000000Z"),
        ("2026-12-26T20:00:00.000000Z", "2026-12-26T18:00:00.000000Z"),  # ends before it starts
    ],
)
def test_an_unusable_move_window_is_invalid_input(start: str, end: str) -> None:
    with pytest.raises(PaError) as caught:
        render_preview(move(start, end))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_approval_request_carries_the_exact_command_the_owner_must_send() -> None:
    text = render_approval_request(
        action_id=ActionId("act_1"),
        payload_hash=HASH,
        nonce="nonce_abcd1234",
        preview="Move calendar event evt_dinner",
        expires_at=datetime(2026, 10, 25, 7, 10, tzinfo=UTC),
    )
    assert f"/approve act_1 {HASH} nonce_abcd1234" in text
    assert "/deny act_1" in text
    assert "2026-10-25 08:10 CET" in text


def test_the_repeated_hour_on_the_day_the_clocks_go_back_reads_differently() -> None:
    # 25 Oct 2026: 02:00-02:59 happens twice in Brussels, at 00:30Z (CEST) and 01:30Z (CET).
    first = render_preview(move("2026-10-25T00:30:00.000000Z", "2026-10-25T00:45:00.000000Z"))
    second = render_preview(move("2026-10-25T01:30:00.000000Z", "2026-10-25T01:45:00.000000Z"))
    assert "2026-10-25 02:30 CEST" in first
    assert "2026-10-25 02:30 CET" in second
    assert first != second


def test_a_window_straddling_the_fold_reads_as_ending_after_it_starts() -> None:
    preview = render_preview(move("2026-10-25T00:30:00.000000Z", "2026-10-25T01:30:00.000000Z"))
    assert "2026-10-25 02:30 CEST until 2026-10-25 02:30 CET" in preview


def test_an_expiry_across_the_fold_reads_after_the_proposal_time() -> None:
    def request(expires_at: datetime) -> str:
        return render_approval_request(
            action_id=ActionId("act_1"),
            payload_hash=HASH,
            nonce="nonce_abcd1234",
            preview="Move calendar event evt_dinner",
            expires_at=expires_at,
        )

    created = request(datetime(2026, 10, 25, 0, 55, tzinfo=UTC))  # 02:55 CEST
    expires = request(datetime(2026, 10, 25, 1, 5, tzinfo=UTC))  # 02:05 CET, ten minutes later
    assert "2026-10-25 02:55 CEST" in created
    assert "2026-10-25 02:05 CET" in expires


# --- calendar_create_event (D4.15) ------------------------------------------------------------


def create(
    start: datetime, end: datetime, title: str = "Dentist", intent: str = "chat:1"
) -> ActionPayload:
    return calendar_create_payload(
        OWNER, calendar_id="primary", intent_key=intent, title=title, start=start, end=end
    )


def test_the_create_preview_names_title_and_brussels_times() -> None:
    # Friday 30 October 2026, 14:00Z is 15:00 CET (the clocks went back on the 25th).
    preview = render_preview(
        create(datetime(2026, 10, 30, 14, 0, tzinfo=UTC), datetime(2026, 10, 30, 15, 0, tzinfo=UTC))
    )
    assert preview == (
        "Add to your calendar: Dentist on 2026-10-30 15:00 CET until 2026-10-30 16:00 CET "
        "(Europe/Brussels)."
    )


def test_the_create_preview_is_single_line_clipped_and_free_of_control_characters() -> None:
    start = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)
    preview = render_preview(create(start, start + timedelta(hours=1), title="A\nB\x00‮C" * 80))
    assert "\n" not in preview
    assert not any(ord(c) < 32 or c == "‮" for c in preview)
    assert "…" in preview and len(preview) <= MAX_PREVIEW_CHARS


def test_the_create_preview_tells_the_two_hours_of_the_repeated_hour_apart() -> None:
    first = render_preview(
        create(datetime(2026, 10, 25, 0, 30, tzinfo=UTC), datetime(2026, 10, 25, 0, 45, tzinfo=UTC))
    )
    second = render_preview(
        create(datetime(2026, 10, 25, 1, 30, tzinfo=UTC), datetime(2026, 10, 25, 1, 45, tzinfo=UTC))
    )
    assert "2026-10-25 02:30 CEST" in first and "2026-10-25 02:30 CET" in second


@pytest.mark.parametrize(
    "changes",
    [
        {"end": "2026-10-30T13:00:00.000000Z"},  # ends before it starts
        {"end": "2026-10-30T14:03:00.000000Z"},  # shorter than five minutes
        {"end": "2026-10-31T14:00:00.000000Z"},  # longer than twelve hours
        {"start": "1969-12-31T23:00:00.000000Z", "end": "1970-01-01T00:00:00.000000Z"},
        {"start": "9999-12-31T22:00:00.000000Z", "end": "9999-12-31T23:00:00.000000Z"},
        {"title": "two\nlines"},
        {"event_key": "NOT_AN_ID"},
    ],
)
def test_an_unusable_create_is_invalid_input_before_the_owner_is_asked(
    changes: dict[str, str],
) -> None:
    good = create(
        datetime(2026, 10, 30, 14, 0, tzinfo=UTC), datetime(2026, 10, 30, 15, 0, tzinfo=UTC)
    )
    forged = good.model_copy(update={"arguments": {**good.arguments, **changes}})
    with pytest.raises(PaError) as caught:
        render_preview(forged)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- D11.3b: the lateness label and the digest of reminders ---------------------------------


def test_a_late_reminder_ends_with_when_it_was_due() -> None:
    task = obligation(TimeWindow(start_day=date(2026, 10, 30), uncertain=False), tentative=False)
    text = render_reminder_text(task, was_due="08:00")
    assert text == f"Reminder: Travel home — 2026-10-30 (was due 08:00)\n{reminder_hint('obl_1')}"
    assert (
        render_reminder_text(task)
        == f"Reminder: Travel home — 2026-10-30\n{reminder_hint('obl_1')}"
    )


def test_the_label_survives_when_the_text_has_to_be_clipped() -> None:
    long = obligation(TimeWindow(label="x" * 5000, uncertain=True), tentative=True)
    text = render_reminder_text(long, was_due="Sun 08:00")
    first_line, hint = text.split("\n")
    assert len(text) <= MAX_REMINDER_CHARS and first_line.endswith(" (was due Sun 08:00)")
    assert hint == reminder_hint("obl_1")


def test_a_reminders_summary_lists_typed_records_only() -> None:
    private_title = "Wire the SYNTHETIC-PRIVATE deposit"
    certain = obligation(TimeWindow(start_day=date(2026, 11, 20), uncertain=False), tentative=False)
    unclear = obligation(
        TimeWindow(label="Natal", uncertain=True), tentative=True, title=private_title
    )
    second = unclear.model_copy(update={"obligation_id": ObligationId("obl_2")})
    items = [digest_item(certain, "2026-10-25 08:00"), digest_item(second, "Sun 08:00")]

    text = render_reminder_digest(items)

    lines = text.split("\n")
    assert lines[0] == "2 reminders came due together:"
    assert lines[1] == "- obl_1 (travel), due 2026-11-20, reminder was set for 2026-10-25 08:00"
    assert lines[2] == "- obl_2 (travel), due date unclear, reminder was set for Sun 08:00"
    assert lines[3].startswith("Send /tasks") and "/why <id>" in lines[3]
    assert lines[4] == REMINDER_HINT and len(lines) == 5
    assert private_title not in text and "Natal" not in text and "Travel home" not in text
    assert len(text) <= MAX_DIGEST_CHARS


def test_fifteen_lines_fit_one_message_with_the_longest_kind() -> None:
    item = DigestItem("obl_" + "f" * 32, "follow_up", "2026-11-20", "2026-10-25 02:30 CEST")
    text = render_reminder_digest([item] * 15)
    assert len(text) <= MAX_DIGEST_CHARS and "…" not in text


def test_a_reminder_names_its_own_task_in_the_hint_and_the_digest_stays_generic() -> None:
    task = obligation(TimeWindow(label="Natal", uncertain=True), tentative=True)
    assert render_reminder_text(task).endswith("\nDone? /done obl_1 · Later? /snooze obl_1 <when>")
    other = task.model_copy(update={"obligation_id": ObligationId("obl_other_7")})
    assert "obl_other_7" in render_reminder_text(other).split("\n")[-1]
    assert "obl_1" not in render_reminder_text(other)
    assert REMINDER_HINT == "Done? /done <id> · Later? /snooze <id> <when>"  # the digest's line


def test_every_reminder_ends_with_the_two_next_moves() -> None:
    for window in (
        TimeWindow(label="Natal", uncertain=True),
        TimeWindow(start_day=date(2026, 10, 30), uncertain=False),
    ):
        for tentative in (True, False):
            text = render_reminder_text(obligation(window, tentative=tentative), was_due="08:00")
            assert text.endswith(f"\n{reminder_hint('obl_1')}") and text.count("\n") == 1
