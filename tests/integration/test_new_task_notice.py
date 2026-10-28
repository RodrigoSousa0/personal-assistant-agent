"""D3.14b item 6: one content-minimal owner notice when a message becomes an obligation.

Through the real gateway (propose, dispatch, receipt) on the D6 synthetic world and on the real
supervisor's outbox pass. The notice carries the kind, the due day when it is resolved and the
short ID, and nothing the source said. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from pa.channel.new_task_notices import (
    LOOKBACK,
    NEW_TASK_TEMPLATE,
    NewTaskReport,
    deliver_new_task_notices,
)
from pa.channel.previews import render_new_task_notice
from pa.core.ids import EventId
from pa.core.models import (
    ConnectionState,
    LinkIntent,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    TimeWindow,
    normalise_when,
)
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.ops.recovery import RecoveryReason
from tests.integration.d6_support import (
    CONTROL_CONN,
    FAMILY,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,  # pyright: ignore[reportPrivateUsage] - the world's own synthetic evidence
    build_world,
    bump_revision,
    count,
    rows,
)
from tests.integration.test_run_supervisor import running, world_rig

TITLE = "Travel home for Christmas"  # the world's obligation; the source's own words
INVITED_TITLE = "Dana invites you to a synthetic dinner"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def send(w: World) -> NewTaskReport:
    return deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock)


def sent(w: World) -> list[str]:
    return [record.text for record in w.channel.log]


def get(w: World, obligation_id: str) -> Obligation:
    found = w.obligations.get_obligation(w.ctx, obligation_id)
    assert found is not None
    return found


def invite(w: World) -> str:
    """A second obligation, only invited: `proposed` until the owner decides."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_invite', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_invite",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.MEETING,
            state=ObligationState.PROPOSED,
            tentative=True,
            title=INVITED_TITLE,
            due=TimeWindow(start_day=date(2026, 10, 30), zone="Europe/Brussels", uncertain=False),
            when_key=normalise_when("dinner"),
            evidence=(_evidence(3),),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    return result.obligation_id


# --- what the notice says ---------------------------------------------------------------------


def test_a_new_obligation_is_announced_once_with_its_kind_and_id_and_none_of_the_source(
    w: World,
) -> None:
    report = send(w)

    assert report.delivered == 1
    (text,) = sent(w)
    assert text == (
        f"New task (travel), due date unclear. ID {w.obligation_id}. "
        f"/why {w.obligation_id} shows the evidence."
    )
    assert TITLE not in text and "Natal" not in text  # no title and no source wording
    (action,) = rows(w.store, "SELECT state, capability, obligation_id FROM actions")
    assert (action["state"], action["capability"]) == ("confirmed", "notify_owner")
    assert action["obligation_id"] == w.obligation_id
    receipts = rows(w.store, "SELECT phase FROM action_receipts")
    assert [r["phase"] for r in receipts] == ["accepted"]  # the gateway's own receipt


def test_a_resolved_due_day_is_shown_as_a_day_and_an_unclear_one_never_as_a_date(
    w: World,
) -> None:
    resolved = get(w, w.obligation_id).model_copy(
        update={
            "due": TimeWindow(start_day=date(2026, 12, 24), zone="Europe/Brussels", uncertain=False)
        }
    )
    assert "due 2026-12-24." in render_new_task_notice(resolved)
    instant = resolved.model_copy(
        update={
            "due": TimeWindow(
                start=T0 + timedelta(days=90), zone="Europe/Brussels", uncertain=False
            )
        }
    )
    assert "due 2027-01-22." in render_new_task_notice(instant)
    # D4.10 resolves "Friday" to a one-day window whose end is exclusive: the due day is the first.
    friday = resolved.model_copy(
        update={
            "due": TimeWindow(
                start_day=date(2026, 10, 30),
                end_day=date(2026, 10, 31),
                zone="Europe/Brussels",
                uncertain=False,
            )
        }
    )
    assert "due 2026-10-30." in render_new_task_notice(friday)
    unclear = resolved.model_copy(
        update={"due": TimeWindow(start_day=date(2026, 12, 24), label="Natal", uncertain=True)}
    )
    text = render_new_task_notice(unclear)
    assert "due date unclear" in text and "2026-12-24" not in text and "Natal" not in text


def test_an_invited_obligation_names_both_commands(w: World) -> None:
    send(w)  # the world's own obligation first
    invited_id = invite(w)

    send(w)

    text = sent(w)[-1]
    assert text == (
        f"New task invitation (meeting), due 2026-10-30. ID {invited_id}. "
        f"/why {invited_id} shows the evidence; /accept {invited_id} keeps it, "
        f"/dismiss {invited_id} drops it."
    )
    assert INVITED_TITLE not in text
    assert not text.startswith("/")  # a notice can never be mistaken for a command


# --- idempotence ------------------------------------------------------------------------------


def test_a_second_pass_a_revision_and_a_redelivery_send_nothing_new(w: World) -> None:
    send(w)
    assert len(sent(w)) == 1

    assert send(w) == NewTaskReport()  # a second pass finds nothing to do
    bump_revision(w)  # the obligation moved to revision 2 (a link, more evidence)
    assert send(w) == NewTaskReport()
    # The same email delivered again only links to the obligation: no 'created' event, no notice.
    w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_1",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.TRAVEL,
            state=ObligationState.ACTIVE,
            tentative=True,
            title=TITLE,
            due=TimeWindow(label="Natal", uncertain=True),
            when_key=normalise_when("natal"),
            evidence=(_evidence(1),),
            requested_at=T0,
        ),
    )
    assert send(w) == NewTaskReport()

    assert len(sent(w)) == 1
    assert count(w.store, "actions", "capability = 'notify_owner'") == 1


def test_an_obligation_older_than_the_look_back_is_not_announced_late(w: World) -> None:
    w.clock.advance(LOOKBACK + timedelta(hours=1))

    assert send(w) == NewTaskReport()
    assert sent(w) == []


def test_a_dismissed_or_closed_obligation_is_not_announced(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'cancelled'")

    assert send(w) == NewTaskReport()


# --- failure paths ----------------------------------------------------------------------------


def test_a_provably_unsent_notice_is_retried_a_bounded_number_of_times(w: World) -> None:
    for _ in range(3):
        w.channel.refuse_next()
        assert send(w).known_not_sent == 1
    assert sent(w) == []

    # Three attempts were made; a fourth pass does not go on forever.
    assert send(w) == NewTaskReport()
    assert count(w.store, "dispatch_attempts") == 3


def test_a_notice_that_failed_once_is_sent_on_the_next_pass(w: World) -> None:
    w.channel.refuse_next()
    assert send(w).known_not_sent == 1

    assert send(w).delivered == 1

    assert len(sent(w)) == 1
    assert count(w.store, "actions", "capability = 'notify_owner'") == 1  # the same action


def test_an_unknown_outcome_is_never_sent_again(w: World) -> None:
    w.channel.timeout_next()  # no trace at the provider

    assert send(w).unknown == 1
    assert send(w) == NewTaskReport()
    assert send(w) == NewTaskReport()

    assert sent(w) == []
    assert count(w.store, "dispatch_attempts") == 1


def test_nothing_is_sent_while_the_instance_is_in_recovery(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    report = send(w)

    assert report.skipped_recovery is True and sent(w) == []
    assert count(w.store, "actions") == 0  # not even proposed


def test_a_paused_control_connection_defers_the_notice_and_a_resume_delivers_it(
    w: World,
) -> None:
    w.store.connections.set_connection_state(w.ctx, CONTROL_CONN, ConnectionState.PAUSED, T0)

    assert send(w).deferred == 1
    assert sent(w) == []

    w.store.connections.set_connection_state(w.ctx, CONTROL_CONN, ConnectionState.ACTIVE, T0)
    assert send(w).delivered == 1


def test_the_notice_is_a_new_task_action_of_the_owner_only(w: World) -> None:
    send(w)

    (payload,) = rows(w.store, "SELECT payload_json, obligation_revision FROM actions")
    assert f'"template":"{NEW_TASK_TEMPLATE}"' in payload["payload_json"]
    assert payload["obligation_revision"] == 1


# --- the supervisor's outbox pass -------------------------------------------------------------


@pytest.mark.anyio
async def test_the_supervisor_announces_a_new_obligation_once_across_ticks_and_restarts(
    tmp_path: Path,
) -> None:
    rig, world, channel = world_rig(tmp_path)
    rig.parts.announce_new_tasks = True

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=10))  # 20 outbox ticks
    async with running(rig.supervisor(OWNER)):  # a restart on the same database
        await rig.vt.run_for(timedelta(minutes=10))

    notices = [r.text for r in channel.adapter.log if r.text.startswith("New task")]
    reminders = [r.text for r in channel.adapter.log if r.text.startswith("Possible task")]
    assert len(notices) == 1 and notices[0].startswith("New task (travel), due date unclear. ID ")
    assert len(reminders) == 1  # the 08:00 digest reminder is a different message
    assert TITLE not in notices[0]
    assert world.obligation_id in notices[0]


@pytest.mark.anyio
async def test_without_the_flag_the_supervisor_sends_reminders_only(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=10))

    assert [r.text for r in channel.adapter.log if r.text.startswith("New task")] == []


def test_an_invitation_whose_source_the_owner_erased_gets_no_notice(w: World) -> None:
    """Erasure redacts the obligation's text; announcing it would send what is gone."""
    invite(w)
    assert erase_event_body(w.store, w.ctx, EventId("evt_3")) is True

    assert send(w) == NewTaskReport()

    assert sent(w) == []
    assert count(w.store, "actions", "capability = 'notify_owner'") == 0
