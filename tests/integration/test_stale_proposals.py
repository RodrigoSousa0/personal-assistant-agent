"""D3.x: undecided suggestions tidy themselves, and tasks made from history are tidied once.

The D6 synthetic world: its source events are all written at T0, so an obligation created
later than that is "made from old mail". Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.channel.new_task_notices import NewTaskReport, deliver_new_task_notices
from pa.channel.status import TIDIED_NOTE, tidied_text
from pa.core.models import (
    LinkIntent,
    LinkOutcome,
    LinkResult,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import ObligationRepository
from pa.obligations.service import ObligationService
from pa.obligations.staleness import (
    EXPIRY_BATCH,
    TidyReport,
    ended_at,
    expire_unanswered,
    tidy_stale_on_arrival,
)
from tests.integration.d6_support import (
    CONTROL_CONN,
    FAMILY,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,  # pyright: ignore[reportPrivateUsage] - the world's own synthetic evidence
    build_world,
    count,
    ctx,
    rows,
)

LATER = T0 + timedelta(days=60)
MAX_AGE = timedelta(days=14)
WORKER = ctx(channel=TrustedChannel.WORKER)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def past(days: int, *, now: datetime = LATER) -> TimeWindow:
    """A due day `days` before `now`, the resolver's way (the end day is one after)."""
    day = (now - timedelta(days=days)).date()
    return TimeWindow(
        start_day=day, end_day=day + timedelta(days=1), zone="Europe/Brussels", uncertain=False
    )


def make(
    w: World,
    name: str,
    due: TimeWindow,
    *,
    state: ObligationState = ObligationState.PROPOSED,
    created: datetime = T0,
    evidence: int = 2,
    seen: datetime | None = None,
) -> str:
    """One extracted obligation created at `created` from the world's evidence event."""
    window = f"win_{name}"
    with w.store.writer.transaction() as conn:
        if seen is not None:  # John first saw this message late, as on a first mailbox read
            conn.execute(
                "UPDATE source_events SET observed_at = ? WHERE event_id = ?",
                (to_text(seen), _evidence(evidence).source_event_id),
            )
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window, OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id=window,
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.MEETING,
            state=state,
            tentative=True,
            title=f"Synthetic {name}",
            due=due,
            when_key=normalise_when(name),
            evidence=(_evidence(evidence),),
            requested_at=created,
        ),
    )
    assert result.obligation_id is not None
    return result.obligation_id


def old(w: World, name: str, due: TimeWindow, **kw: Any) -> str:
    """An obligation made 60 days after the world's message, which was first seen only then."""
    kw.setdefault("created", LATER)
    kw.setdefault("seen", LATER)
    return make(w, name, due, **kw)


def state_of(w: World, obligation_id: str) -> ObligationState:
    found = w.obligations.get_obligation(w.ctx, obligation_id)
    assert found is not None
    return found.state


def reasons(w: World, obligation_id: str) -> list[str]:
    return [e.reason for e in w.obligations.history(w.ctx, obligation_id)]


def sweep(w: World, at: datetime = LATER, limit: int = EXPIRY_BATCH) -> int:
    return expire_unanswered(w.store, WORKER, at, limit)


# --- the expiry sweep -------------------------------------------------------------------------


def test_a_proposal_whose_date_ended_eight_days_ago_expires_with_its_reason(w: World) -> None:
    stale = make(w, "stale", past(9))  # the resolver's day window ended 8 days ago
    assert sweep(w) == 1
    assert state_of(w, stale) is ObligationState.CANCELLED
    assert reasons(w, stale)[-1] == "expired_unanswered"


def test_a_proposal_whose_date_ended_under_a_day_ago_stays_and_two_days_ago_expires(
    w: World,
) -> None:
    # The owner asked for no outdated tasks (9 Nov): an unanswered suggestion goes a day after
    # its date ended (and after it was made or last changed).
    recent = make(w, "recent", past(1), created=LATER - timedelta(days=3))
    ended = ended_at(past(1))
    assert ended is not None
    assert sweep(w, ended + timedelta(hours=23)) == 0  # under a day after the due ended
    assert state_of(w, recent) is ObligationState.PROPOSED
    assert sweep(w, ended + timedelta(days=1, hours=1)) == 1
    assert state_of(w, recent) is ObligationState.CANCELLED
    # The end day is exclusive: a due day three days back ended at midnight two to three days ago.
    two_days = make(w, "two_days", past(3), created=LATER - timedelta(days=5))
    two_ended = ended_at(past(3))
    assert two_ended is not None and timedelta(days=2) <= LATER - two_ended < timedelta(days=3)
    assert sweep(w) == 1
    assert state_of(w, two_days) is ObligationState.CANCELLED
    assert reasons(w, two_days)[-1] == "expired_unanswered"


def test_an_undecided_undated_proposal_expires_only_after_thirty_days(w: World) -> None:
    undated = make(w, "undated", TimeWindow(label="Natal", uncertain=True), created=T0)
    assert sweep(w, T0 + timedelta(days=29)) == 0
    assert sweep(w, T0 + timedelta(days=31)) == 1
    assert state_of(w, undated) is ObligationState.CANCELLED


def test_a_future_proposal_never_expires(w: World) -> None:
    future = make(w, "future", past(-20), created=T0)
    assert sweep(w, LATER) == 0
    assert state_of(w, future) is ObligationState.PROPOSED


def test_an_owner_accepted_task_is_never_touched_however_old(w: World) -> None:
    accepted = make(w, "accepted", past(30))
    revision = w.obligations.get_obligation(w.ctx, accepted)
    assert revision is not None
    w.obligations.decide_proposed(
        w.ctx, accepted, accept=True, expected_revision=revision.revision, now=LATER
    )
    assert sweep(w, LATER + timedelta(days=100)) == 0
    assert state_of(w, accepted) is ObligationState.ACTIVE


def test_an_active_task_is_not_a_suggestion_and_is_not_expired(w: World) -> None:
    active = make(w, "active", past(30), state=ObligationState.ACTIVE)
    assert sweep(w) == 0
    assert state_of(w, active) is ObligationState.ACTIVE


def test_a_proposal_changed_since_it_was_read_is_skipped_never_forced(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = make(w, "racing", past(30))
    real = ObligationRepository.list_obligations

    def read_then_change(
        self: ObligationRepository,
        ctx: TrustedContext,
        state: ObligationState | None = None,
        *,
        updated_before: datetime | None = None,
    ) -> tuple[Obligation, ...]:
        found = real(self, ctx, state, updated_before=updated_before)
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE obligations SET revision = revision + 1 WHERE state = 'proposed'")
        return found

    monkeypatch.setattr(ObligationRepository, "list_obligations", read_then_change)
    assert sweep(w) == 0
    monkeypatch.undo()
    assert state_of(w, stale) is ObligationState.PROPOSED
    assert sweep(w) == 1  # the next pass reads the new revision and cancels it


def test_the_sweep_is_idempotent_and_bounded(w: World) -> None:
    ids = [make(w, f"old{n}", past(30)) for n in range(5)]
    assert sweep(w, limit=2) == 2
    assert sweep(w, limit=2) == 2
    assert sweep(w, limit=2) == 1
    assert sweep(w) == 0
    assert all(state_of(w, i) is ObligationState.CANCELLED for i in ids)


def test_expiry_cancels_the_reminders_of_what_it_closes(w: World) -> None:
    stale = make(w, "stale", past(30))
    with w.store.writer.transaction() as conn:
        w.obligations._derive_reminder(  # pyright: ignore[reportPrivateUsage] - a pending reminder to cancel
            conn,
            w.obligations.get_obligation(w.ctx, stale).model_copy(  # pyright: ignore[reportOptionalMemberAccess]
                update={"state": ObligationState.ACTIVE}
            ),
            LATER,
        )
    assert count(w.store, "jobs", "obligation_id = ? AND state = 'pending'", stale) >= 1
    assert sweep(w) == 1
    assert count(w.store, "jobs", "obligation_id = ? AND state = 'pending'", stale) == 0


def test_only_the_worker_may_expire(w: World) -> None:
    stale = make(w, "stale", past(30))
    with pytest.raises(PaError) as caught:
        ObligationService(w.store).cancel_unattended(
            w.ctx, stale, expected_revision=1, reason="expired_unanswered", now=LATER
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert state_of(w, stale) is ObligationState.PROPOSED


# --- the one-time tidy ------------------------------------------------------------------------


def tidy(w: World) -> TidyReport:
    return tidy_stale_on_arrival(w.store, WORKER, LATER, MAX_AGE)


def test_the_tidy_cancels_what_would_have_failed_the_gate_and_keeps_the_rest(w: World) -> None:
    # The world's own obligation is undated and was created at T0, from a message at T0: fine.
    gone = old(w, "gone", past(20), state=ObligationState.ACTIVE)  # past date, mail 60 days old
    undated = old(w, "undated", TimeWindow(label="Natal", uncertain=True))
    coming = old(w, "coming", past(-30), state=ObligationState.ACTIVE)  # old mail, future date
    report = tidy(w)
    assert (report.examined, report.cancelled) == (4, 2)
    assert state_of(w, gone) is ObligationState.CANCELLED
    assert reasons(w, gone)[-1] == "stale_on_arrival"
    assert state_of(w, undated) is ObligationState.CANCELLED
    assert state_of(w, coming) is ObligationState.ACTIVE
    assert state_of(w, w.obligation_id) is ObligationState.ACTIVE


def test_the_tidy_never_touches_a_decided_or_owner_written_task(w: World) -> None:
    accepted = old(w, "accepted", past(20))
    current = w.obligations.get_obligation(w.ctx, accepted)
    assert current is not None
    w.obligations.decide_proposed(
        w.ctx, accepted, accept=True, expected_revision=current.revision, now=LATER
    )
    owned = w.obligations.create_owner_authored(
        ctx(channel=TrustedChannel.OWNER_CHAT),
        connection_id=CONTROL_CONN,
        chat_id="control",
        message_id="owner_msg_1",
        title="Write the synthetic report",
        due=past(20),
        at=T0,
        now=LATER,
    ).obligation
    assert tidy(w).cancelled == 0
    assert state_of(w, accepted) is ObligationState.ACTIVE
    assert state_of(w, owned.obligation_id) is ObligationState.ACTIVE


def forget_source_time(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "UPDATE source_events SET anchor_json = ? WHERE event_id = 'evt_2'",
            ('{"precision":"unknown","provenance":"unknown","at":null,"day":null,"zone":null}',),
        )
        conn.execute("UPDATE source_events SET source_created_at = NULL WHERE event_id = 'evt_2'")


def test_an_undated_task_whose_source_time_cannot_be_found_is_left_alone(w: World) -> None:
    orphan = old(
        w, "orphan", TimeWindow(label="Natal", uncertain=True), state=ObligationState.ACTIVE
    )
    forget_source_time(w)
    assert tidy(w).cancelled == 0  # an unknown age proves nothing about an undated task
    assert state_of(w, orphan) is ObligationState.ACTIVE


def test_a_dated_task_whose_due_ended_before_it_was_made_is_tidied_without_a_source_time(
    w: World,
) -> None:
    # A dated past due needs no age: the due had ended when the task was created (9 Nov rule).
    orphan = old(w, "orphan", past(20), state=ObligationState.ACTIVE)
    forget_source_time(w)
    assert tidy(w).cancelled == 1
    assert state_of(w, orphan) is ObligationState.CANCELLED
    assert reasons(w, orphan)[-1] == "stale_on_arrival"


def test_a_task_whose_source_event_is_gone_is_left_alone_even_when_dated_past(w: World) -> None:
    orphan = old(w, "gone_source", past(20), state=ObligationState.ACTIVE)
    with w.store.writer.transaction() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DELETE FROM source_events WHERE event_id = 'evt_2'")
    assert tidy(w).cancelled == 0
    assert state_of(w, orphan) is ObligationState.ACTIVE


def test_the_tidy_is_state_based_so_a_second_run_finds_nothing(w: World) -> None:
    old(w, "gone", past(20), state=ObligationState.ACTIVE)
    assert tidy(w).cancelled == 1
    assert tidy(w).cancelled == 0


# --- notices ----------------------------------------------------------------------------------


def test_an_obligation_cancelled_before_its_notice_pass_gets_no_notice(w: World) -> None:
    stale = make(w, "stale", past(30), created=w.clock.now())
    w.clock.advance(timedelta(minutes=1))
    assert expire_unanswered(w.store, WORKER, w.clock.now() + timedelta(days=100)) == 1
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock)
    # The notice has no handle, so identify each by its action row (and title).
    assert all("Synthetic stale" not in record.text for record in w.channel.log)
    assert count(w.store, "actions", "obligation_id = ?", stale) == 0
    # The world's own, still-live obligation is announced as before.
    assert count(w.store, "actions", "obligation_id = ?", w.obligation_id) == 1
    assert len(w.channel.log) == 1 and "Travel home for Christmas" in w.channel.log[0].text
    assert deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock) == NewTaskReport()


def test_the_status_line_is_catalogued_in_both_languages_and_content_free() -> None:
    assert tidied_text(3) == "Tidied 3 outdated tasks from old messages"
    assert tidied_text(3, "pt-PT") == "Limpei 3 tarefas desatualizadas de mensagens antigas"
    assert TIDIED_NOTE == "tidied"


def test_the_expiry_reason_is_free_text_in_the_event_log(w: World) -> None:
    stale = make(w, "stale", past(30))
    sweep(w)
    (event,) = rows(
        w.store,
        "SELECT reason, from_state, to_state FROM obligation_events"
        " WHERE obligation_id = ? AND revision = 2",
        stale,
    )
    assert (event["reason"], event["from_state"], event["to_state"]) == (
        "expired_unanswered",
        "proposed",
        "cancelled",
    )


# --- review round: the owner's engagement, premature expiry, tombstones, the batch -------------


def test_a_snoozed_task_is_never_tidied_or_cancelled_by_the_worker(w: World) -> None:
    from pa.obligations.reminders import snooze_reminder

    snoozed = old(w, "snoozed", past(20), state=ObligationState.ACTIVE)
    snooze_reminder(
        w.store,
        w.ctx,
        snoozed,
        expected_revision=1,
        run_at=LATER + timedelta(days=1),
        receipt_key="tap_1",
        now=LATER,
    )
    found = w.obligations.get_obligation(w.ctx, snoozed)
    assert found is not None and found.revision == 1  # a snooze does not bump the revision
    assert tidy(w).cancelled == 0
    assert state_of(w, snoozed) is ObligationState.ACTIVE
    assert not w.obligations.cancel_unattended(
        WORKER, snoozed, expected_revision=1, reason="expired_unanswered", now=LATER
    )
    assert state_of(w, snoozed) is ObligationState.ACTIVE


def test_the_worker_refuses_a_task_with_an_owner_event_in_its_history(w: World) -> None:
    kept = make(w, "kept", past(30))
    current = w.obligations.get_obligation(w.ctx, kept)
    assert current is not None
    w.obligations.decide_proposed(
        w.ctx, kept, accept=True, expected_revision=current.revision, now=LATER
    )
    assert not w.obligations.cancel_unattended(
        WORKER, kept, expected_revision=2, reason="stale_on_arrival", now=LATER
    )
    assert state_of(w, kept) is ObligationState.ACTIVE


def test_live_mail_today_about_a_date_ten_days_ago_is_not_expired_by_the_next_prune(
    w: World,
) -> None:
    fresh = make(w, "fresh", past(10), created=LATER)
    assert sweep(w, LATER + timedelta(hours=6)) == 0
    assert state_of(w, fresh) is ObligationState.PROPOSED
    assert sweep(w, LATER + timedelta(days=2)) == 1  # a day after it arrived, it goes


def test_an_undated_proposal_linked_yesterday_is_not_expired_though_created_long_ago(
    w: World,
) -> None:
    undated = make(w, "undated", TimeWindow(label="Natal", uncertain=True), created=T0)
    touched = LATER - timedelta(days=1)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET updated_at = ? WHERE obligation_id = ?",
            (to_text(touched), undated),
        )
    assert sweep(w, T0 + timedelta(days=61)) == 0
    assert state_of(w, undated) is ObligationState.PROPOSED
    assert sweep(w, touched + timedelta(days=31)) == 1


def link_again(w: World, name: str, window: str, state: ObligationState) -> LinkResult:
    """A later message with the same key (kind, chat, quote) as `make(w, name, ...)`."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window, OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    return w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id=window,
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.MEETING,
            state=state,
            tentative=True,
            title=f"Synthetic {name}",
            due=past(-5),
            when_key=normalise_when(name),
            evidence=(_evidence(3),),
            requested_at=LATER + timedelta(days=2),
        ),
    )


@pytest.mark.parametrize("state", [ObligationState.PROPOSED, ObligationState.ACTIVE])
def test_a_system_closed_suggestion_does_not_swallow_a_later_live_one(
    w: World, state: ObligationState
) -> None:
    stale = make(w, "again", past(30))
    assert sweep(w) == 1
    result = link_again(w, "again", "win_again_2", state)
    assert result.outcome is LinkOutcome.REOPENED and result.obligation_id == stale
    reopened = w.obligations.get_obligation(w.ctx, stale)
    assert reopened is not None
    assert (reopened.state, reopened.revision) == (state, 3)
    assert {e.source_event_id for e in reopened.evidence} == {"evt_2", "evt_3"}


def test_the_tidy_tombstone_also_reopens_but_an_owner_dismissal_stays_closed(w: World) -> None:
    tidied = old(w, "tidied", past(20), state=ObligationState.ACTIVE)
    assert tidy(w).cancelled == 1
    again = link_again(w, "tidied", "win_tidied_2", ObligationState.ACTIVE)
    assert again.outcome is LinkOutcome.REOPENED and again.obligation_id == tidied

    dismissed = make(w, "no", past(-5))
    w.obligations.decide_proposed(w.ctx, dismissed, accept=False, expected_revision=1, now=LATER)
    kept = link_again(w, "no", "win_no_2", ObligationState.PROPOSED)
    assert kept.outcome is LinkOutcome.UNCHANGED
    assert state_of(w, dismissed) is ObligationState.CANCELLED


def test_the_tidy_stops_at_its_batch_and_the_next_pass_continues(w: World) -> None:
    for n in range(5):
        old(w, f"many{n}", past(20), state=ObligationState.ACTIVE)
    first = tidy_stale_on_arrival(w.store, WORKER, LATER, MAX_AGE, limit=2)
    assert (first.cancelled, first.complete) == (2, False)
    second = tidy_stale_on_arrival(w.store, WORKER, LATER, MAX_AGE, limit=2)
    assert (second.cancelled, second.complete) == (2, False)
    last = tidy_stale_on_arrival(w.store, WORKER, LATER, MAX_AGE, limit=2)
    assert (last.cancelled, last.complete) == (1, True)
