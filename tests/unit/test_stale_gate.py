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


def written(body: str, age: timedelta, *, owner: bool = True) -> TriageMessage:
    """A message written `age` before the processing time."""
    sample = base.message(body, owner=owner)
    anchor = TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=PROCESSED - age,
        zone="Europe/Brussels",
    )
    return TriageMessage(
        event=sample.event.model_copy(update={"anchor": anchor}), body=body, is_owner=owner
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


def test_live_mail_about_a_date_just_gone_is_a_real_overdue_task() -> None:
    # Received two hours ago, due the day before: inside the grace, so it counts.
    command, _ = derive("Pagar 2026-11-07.", "2026-11-07", timedelta(hours=2))
    assert command is not None
    assert command.due.start_day == date(2026, 11, 7)


def test_the_grace_ends_after_forty_eight_hours() -> None:
    inside, _ = derive("Pagar 2026-11-05.", "2026-11-05", timedelta(hours=47))
    outside, notes = derive("Pagar 2026-11-05.", "2026-11-05", timedelta(hours=49))
    assert inside is not None
    assert outside is None and notes == ("skipped:stale_past_due",)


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
    old = datetime(2026, 8, 1, tzinfo=UTC)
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
    assert (
        staleness.gate_reason(far, PROCESSED - timedelta(days=60), PROCESSED, timedelta(days=14))
        is None
    )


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
