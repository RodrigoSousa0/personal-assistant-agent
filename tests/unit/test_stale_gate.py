"""D3.x: old messages no longer become tasks. The creation gate decides on dates and types only.

Synthetic data; the processing time is injected, so a 60-day-old mail is just an earlier anchor.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
import test_triage_context as base
from test_triage_context import extraction

from pa.core.models import (
    AnchorProvenance,
    Commitment,
    LinkIntent,
    ObligationState,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
)
from pa.ingest.triage import DEFAULT_UNDATED_MAX_AGE, TriageMessage, derive_command
from pa.obligations import staleness
from pa.ops.config import Settings

PROCESSED = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)


def written(
    body: str, age: timedelta, *, owner: bool = True, seen_gap: timedelta = timedelta(0)
) -> TriageMessage:
    """A message written `age` before the processing time and first seen `seen_gap` before it
    (so it was `age - seen_gap` old when John saw it)."""
    sample = base.message(body, owner=owner)
    anchor = TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=PROCESSED - age,
        zone="Europe/Brussels",
    )
    return TriageMessage(
        event=sample.event.model_copy(
            update={"anchor": anchor, "observed_at": PROCESSED - seen_gap}
        ),
        body=body,
        is_owner=owner,
    )


def derive(body: str, quote: str | None, age: timedelta, **extra: object):
    commitment = extra.pop("commitment", Commitment.TENTATIVE)
    assert isinstance(commitment, Commitment)
    answer = extraction(commitment).model_copy(update={"when_quote": quote})
    return derive_command(base.context((written(body, age),)), answer, PROCESSED)


def test_old_mail_about_a_date_that_has_passed_makes_no_task() -> None:
    command, notes = derive("Entrego amanhã.", "amanhã", timedelta(days=60))
    assert command is None
    assert notes == ("skipped:stale_past_due",)


def test_old_mail_about_a_future_date_still_makes_a_task() -> None:
    command, notes = derive("Voo a 25 December 2026.", "25 December 2026", timedelta(days=60))
    assert command is not None and command.intent is LinkIntent.UPSERT
    assert notes == ()


def test_live_mail_about_a_date_just_gone_makes_no_task() -> None:
    # Received two hours ago, due the day before: the owner asked for no outdated tasks
    # (9 Nov), so a date already over is skipped however fresh the message.
    command, notes = derive("Pagar 2026-11-07.", "2026-11-07", timedelta(hours=2))
    assert command is None and notes == ("skipped:stale_past_due",)


def test_a_dated_past_due_is_skipped_whatever_the_age_at_first_sight() -> None:
    # Seen the moment it was written, or seen only after a three-day backlog: either way the
    # date is over at processing time, so there is no task.
    answer = extraction().model_copy(update={"when_quote": "2026-11-07"})
    for seen_gap in (timedelta(0), timedelta(days=3) - timedelta(hours=1)):
        message = written("Pagar 2026-11-07.", timedelta(days=3), seen_gap=seen_gap)
        command, notes = derive_command(base.context((message,)), answer, PROCESSED)
        assert command is None and notes == ("skipped:stale_past_due",)


def test_a_dated_future_due_stands_after_a_backlog() -> None:
    # The model was down for three days: the due is resolved against the message's own time and
    # is still ahead, so the task is made.
    answer = extraction().model_copy(update={"when_quote": "2026-11-20"})
    message = written(
        "Pagar 2026-11-20.", timedelta(days=3), seen_gap=timedelta(days=3) - timedelta(hours=1)
    )
    command, notes = derive_command(base.context((message,)), answer, PROCESSED)
    assert command is not None and notes == ()


def test_age_at_first_sight_matters_only_for_an_undated_suggestion() -> None:
    past = TimeWindow(start_day=date(2026, 10, 30), end_day=date(2026, 10, 30), uncertain=False)
    ahead = TimeWindow(start_day=date(2026, 12, 1), end_day=date(2026, 12, 1), uncertain=False)
    undated = TimeWindow(uncertain=True)
    limit = DEFAULT_UNDATED_MAX_AGE
    for age in (timedelta(hours=1), timedelta(days=6), timedelta(days=60), None):
        assert staleness.gate_reason(past, age, PROCESSED, limit) == "stale:past_due"
        assert staleness.gate_reason(ahead, age, PROCESSED, limit) is None
    assert staleness.gate_reason(undated, timedelta(days=60), PROCESSED, limit) is not None
    assert staleness.gate_reason(undated, timedelta(days=1), PROCESSED, limit) is None
    assert staleness.gate_reason(undated, None, PROCESSED, limit) is None


@pytest.mark.parametrize(("days", "made"), [(20, False), (15, False), (10, True), (1, True)])
def test_old_undated_mail_is_skipped_after_the_configured_age(days: int, made: bool) -> None:
    command, notes = derive("Vens no Natal?", "Natal", timedelta(days=days))
    assert (command is not None) is made
    assert notes == (() if made else ("skipped:stale_old_undated",))


def test_the_undated_age_follows_the_argument() -> None:
    answer = extraction().model_copy(update={"when_quote": "Natal"})
    context = base.context((written("Vens no Natal?", timedelta(days=20)),))
    command, _ = derive_command(context, answer, PROCESSED, timedelta(days=30))
    assert command is not None


def test_a_proposal_from_old_undated_mail_is_skipped_too() -> None:
    answer = extraction(Commitment.INVITED).model_copy(update={"when_quote": None})
    context = base.context((written("Convite", timedelta(days=40), owner=False),))
    command, notes = derive_command(context, answer, PROCESSED)
    assert command is None and notes == ("skipped:stale_old_undated",)


def test_an_old_cancellation_still_cancels() -> None:
    command, notes = derive(
        "Cancelado, afinal: o Natal.", "Natal", timedelta(days=60), commitment=Commitment.CANCELLED
    )
    assert command is not None and command.intent is LinkIntent.CANCEL
    assert notes == ()


def test_a_source_with_no_time_is_never_judged_old() -> None:
    sample = written("Vens no Natal?", timedelta(days=60))
    unknown = TemporalAnchor(
        precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
    )
    message = TriageMessage(
        event=sample.event.model_copy(update={"anchor": unknown}), body=sample.body, is_owner=True
    )
    answer = extraction().model_copy(update={"when_quote": "Natal"})
    command, _ = derive_command(base.context((message,)), answer, PROCESSED)
    assert command is not None


def test_the_newest_message_of_the_window_sets_the_age() -> None:
    old = written("Vens no Natal?", timedelta(days=60), owner=False)
    fresh = base.message("Sim", owner=True, n=2)
    fresh = TriageMessage(
        event=fresh.event.model_copy(
            update={"anchor": written("x", timedelta(hours=1)).event.anchor}
        ),
        body="Sim",
        is_owner=True,
    )
    answer = extraction().model_copy(update={"when_quote": "Natal"})
    command, _ = derive_command(base.context((old, fresh)), answer, PROCESSED)
    assert command is not None


def test_a_day_that_is_still_today_in_brussels_is_not_past_across_the_dst_change() -> None:
    today = TimeWindow(start_day=date(2026, 10, 25), end_day=date(2026, 10, 25), uncertain=False)
    old = timedelta(days=60)
    # 01:30 UTC on 25 Oct 2026 is 02:30 CET, after the clocks went back: still the 25th.
    now = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert staleness.gate_reason(today, old, now, DEFAULT_UNDATED_MAX_AGE) is None
    late = datetime(2026, 10, 25, 22, 59, tzinfo=UTC)  # 23:59 CET
    assert staleness.gate_reason(today, old, late, DEFAULT_UNDATED_MAX_AGE) is None
    after = datetime(2026, 10, 25, 23, 1, tzinfo=UTC)  # 00:01 CET on the 26th
    assert staleness.gate_reason(today, old, after, DEFAULT_UNDATED_MAX_AGE) == "stale:past_due"


def test_a_date_at_the_edge_of_the_calendar_is_not_a_crash() -> None:
    far = TimeWindow(end_day=date(9999, 12, 31), uncertain=False)
    assert staleness.ended_at(far) is None
    assert staleness.gate_reason(far, timedelta(days=60), PROCESSED, timedelta(days=14)) is None


def test_the_setting_defaults_to_fourteen_days_and_stays_in_range() -> None:
    from pydantic import ValidationError

    def make(**kw: object) -> Settings:
        return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue] - runtime-only argument

    assert make().triage_undated_max_age_days == 14
    assert make(triage_undated_max_age_days=3650).triage_undated_max_age_days == 3650
    for bad in (0, 3651, -1):
        with pytest.raises(ValidationError):
            make(triage_undated_max_age_days=bad)


def test_a_new_obligation_state_is_unchanged_by_the_gate() -> None:
    command, _ = derive("Entrego 2026-12-24.", "2026-12-24", timedelta(days=3))
    assert command is not None and command.state is ObligationState.ACTIVE


def test_a_start_with_no_end_is_over_at_the_end_of_its_brussels_day() -> None:
    meeting = TimeWindow(start=datetime(2026, 11, 7, 17, 0, tzinfo=UTC), uncertain=False)
    assert staleness.ended_at(meeting) == datetime(2026, 11, 7, 23, 0, tzinfo=UTC)
    age = timedelta(days=60)
    during = datetime(2026, 11, 7, 20, tzinfo=UTC)
    after = datetime(2026, 11, 7, 23, 30, tzinfo=UTC)
    assert staleness.gate_reason(meeting, age, during, DEFAULT_UNDATED_MAX_AGE) is None
    assert staleness.gate_reason(meeting, age, after, DEFAULT_UNDATED_MAX_AGE) == "stale:past_due"


def test_the_age_is_that_of_the_newest_event_when_it_was_first_seen() -> None:
    old = written("Vens no Natal?", timedelta(days=60), owner=False)
    fresh = written("Sim", timedelta(hours=1), owner=True)
    assert staleness.newest_source_age([old.event]) == timedelta(days=60)
    assert staleness.newest_source_age([old.event, fresh.event]) == timedelta(hours=1)
    assert staleness.newest_source_age([]) is None
