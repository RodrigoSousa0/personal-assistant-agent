"""D4.17a: the lines code writes about what an effect did are language-neutral, built from the
stored payload and the dispatch outcome, and honest about `unknown`. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.actions.calendar_events import calendar_create_payload, calendar_delete_payload
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import Mark, ascii_line
from pa.channel.result_lines import (
    EN_DASH,
    TASK_CHANGED_LINE,
    UNKNOWN_LINE,
    effect_line,
    event_span,
    not_done,
    refusal_line,
)
from pa.core.ids import OwnerId
from pa.core.models import ActionPayload, CapabilityId, DispatchOutcome
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
DOT = "·"
FRIDAY = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # 15:00 in Brussels (CET)


def create(start: datetime, end: datetime, title: str = "Dentist") -> ActionPayload:
    return calendar_create_payload(
        OWNER, calendar_id="cal_primary", intent_key="chat:1", title=title, start=start, end=end
    )


def test_a_confirmed_create_is_added_with_a_compact_local_window() -> None:
    line = effect_line(create(FRIDAY, FRIDAY + timedelta(hours=1)), DispatchOutcome.CONFIRMED)

    # No zone: every owner time is Brussels. The title is bold and the date is a date entity.
    assert line == f"\u2705 Added: Dentist {DOT} 2026-10-30 15:00{EN_DASH}16:00"
    marks = {(span.mark, line[span.start : span.end]) for span in line.spans}
    assert marks == {(Mark.STRONG, "Dentist"), (Mark.DATE, "2026-10-30")}


def test_summer_and_winter_time_are_both_shown_in_brussels_wall_time() -> None:
    summer = datetime(2026, 7, 1, 7, 0, tzinfo=UTC)  # 09:00 CEST
    assert event_span(summer, summer + timedelta(hours=2)) == f"2026-07-01 09:00{EN_DASH}11:00"


def test_a_window_over_midnight_is_written_in_full_for_both_ends() -> None:
    start = datetime(2026, 10, 30, 22, 30, tzinfo=UTC)  # 23:30 CET
    span = event_span(start, start + timedelta(hours=2))
    assert span == f"2026-10-30 23:30 {EN_DASH} 2026-10-31 01:30"


def test_the_hour_that_happens_twice_names_its_zone_on_both_ends() -> None:
    # 25 Oct 2026: 02:30 occurs as CEST (00:30Z) and again as CET (01:30Z).
    start = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert event_span(start, start + timedelta(hours=1)) == (
        f"2026-10-25 02:30 CEST {EN_DASH} 2026-10-25 02:30 CET"
    )
    # A window that ends in the repeated hour gets the abbreviation on that end only.
    before = datetime(2026, 10, 24, 23, 30, tzinfo=UTC)  # 01:30 CEST
    assert event_span(before, before + timedelta(hours=1)) == (
        f"2026-10-25 01:30 {EN_DASH} 2026-10-25 02:30 CEST"
    )


def test_a_confirmed_delete_uses_the_receipt_line_of_the_payload() -> None:
    payload = calendar_delete_payload(
        OWNER,
        calendar_id="cal_primary",
        event_key="evt_dinner",
        etag='"etag-1"',
        title="Dentist",
        start=FRIDAY,
    )
    assert effect_line(payload, DispatchOutcome.CONFIRMED) == (
        f"\u2705 Deleted: Dentist {DOT} 2026-10-30 15:00"
    )


def test_a_confirmed_move_names_the_title_and_the_new_window() -> None:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    payload = ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="cal_primary",
        arguments={
            "calendar_id": "cal_primary",
            "event_id": "evt_dinner",
            "etag": '"etag-1"',
            "title": "Dinner",
            "start": "2026-12-26T18:00:00.000000Z",
            "end": "2026-12-26T20:00:00.000000Z",
        },
        policy_revision=POLICY_REVISION,
    )
    assert effect_line(payload, DispatchOutcome.CONFIRMED) == (
        f"\u2705 Moved: Dinner \u00b7 2026-12-26 19:00{EN_DASH}21:00"
    )


@pytest.mark.parametrize(
    ("outcome", "line"),
    [
        (DispatchOutcome.UNKNOWN, UNKNOWN_LINE),
        (
            DispatchOutcome.KNOWN_NOT_SENT,
            "\u274c Not done: not sent \u2014 nothing changed",
        ),
    ],
)
def test_an_effect_that_is_not_confirmed_never_says_it_happened(
    outcome: DispatchOutcome, line: str
) -> None:
    text = effect_line(create(FRIDAY, FRIDAY + timedelta(hours=1)), outcome)

    assert text == line and "Added" not in text
    assert UNKNOWN_LINE == "\u26a0\ufe0f Unknown: check Google Calendar \u00b7 not retried"


def test_the_words_follow_the_transport_language_and_the_marker_and_date_do_not() -> None:
    payload = create(FRIDAY, FRIDAY + timedelta(hours=1))
    portuguese = effect_line(payload, DispatchOutcome.CONFIRMED, "pt-PT")
    english = effect_line(payload, DispatchOutcome.CONFIRMED, "en")
    other = effect_line(payload, DispatchOutcome.CONFIRMED, "ja")  # not in the catalogue

    assert portuguese == f"\u2705 Adicionado: Dentist {DOT} 2026-10-30 15:00{EN_DASH}16:00"
    assert other == english  # English when the language is unknown
    assert not_done("rate_limited", "pt") == (
        "\u274c N\u00e3o feito: demasiadas altera\u00e7\u00f5es numa s\u00f3 mensagem"
    )


def test_a_payload_that_is_no_calendar_effect_has_no_line() -> None:
    notice = notify_owner_payload(OWNER, target="chat", text="hi")
    with pytest.raises(PaError) as caught:
        effect_line(notice, DispatchOutcome.CONFIRMED)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_not_done_lines_show_a_phrase_and_never_the_typed_category() -> None:
    assert not_done("needs_confirmation") == "\u274c Not done: needs your confirmation"
    assert refusal_line(ErrorCategory.RATE_LIMITED) == (
        "\u274c Not done: too many changes in one message"
    )
    assert TASK_CHANGED_LINE == "\u274c Not done: the task changed \u2014 /tasks"
    for category in ErrorCategory:
        line = refusal_line(category)
        assert category.value not in line, category  # the typed value stays in the logs
        assert refusal_line(category, "pt") != line
    # A key the catalogue does not know gets a generic phrase, never the key itself.
    assert "made_up_reason" not in not_done("made_up_reason")


def test_the_terminal_swaps_the_marker_emoji_for_ascii_and_touches_nothing_else() -> None:
    assert ascii_line(not_done("rate_limited")).startswith("x Not done")
    assert ascii_line(UNKNOWN_LINE).startswith("! Unknown")
    assert ascii_line("Dentist at 15:00") == "Dentist at 15:00"


@pytest.mark.parametrize(
    "bad", [chr(c) for c in (10, 13, 0x2028, 0x2029, 0x85, 0x202E, 0x200B, 0x2066, 0xFEFF)]
)
def test_a_record_title_is_one_clean_line_inside_the_bar(bad: str) -> None:
    from pa.channel.result_lines import object_line, task_added_line
    from pa.core.models import TimeWindow

    for line in (
        object_line("saved", f"Plan{bad}B", "en"),
        task_added_line(f"Plan{bad}B", TimeWindow(uncertain=True), "en"),
    ):
        assert len(str(line).splitlines()) == 1
        assert bad not in str(line)
        assert "Plan B" in str(line)


# --- H5b: the line under a chat forget of a note that came from the owner's own message -----------


def test_the_source_stays_line_is_one_fixed_line_with_the_short_id_only() -> None:
    from pa.channel.result_lines import source_stays_line

    line = source_stays_line("3fa2c1d0")
    assert str(line) == (
        "⏳ Still stored: the message it came from · /memory forget #3fa2c1d0 messages"
    )
    command = "/memory forget #3fa2c1d0 messages"
    (span,) = [s for s in line.spans if s.mark is Mark.CODE]
    assert str(line)[span.start : span.end] == command  # the command is the code span (tap to copy)
    pt = source_stays_line("3fa2c1d0", "pt")
    assert str(pt) == (
        "⏳ Ainda guardada: a mensagem de onde veio · /memory forget #3fa2c1d0 messages"
    )
    assert "\n" not in str(line) and "\n" not in str(pt)
