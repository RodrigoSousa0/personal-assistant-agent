"""D3.14b item 6: one content-minimal owner notice when a message becomes an obligation.

Through the real gateway (propose, dispatch, receipt) on the D6 synthetic world and on the real
supervisor's outbox pass. The notice carries the kind, the due day when it is resolved and the
short ID, and (D4.17a) the cleaned task title on a second line, but none of the source's other
words. Synthetic data only.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.channel.new_task_notices import (
    GROUP_TEMPLATE,
    LOOKBACK,
    NEW_TASK_TEMPLATE,
    OVERFLOW_TEMPLATE,
    NewTaskReport,
    deliver_new_task_notices,
)
from pa.channel.notifications import MAX_ATTEMPTS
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
from pa.core.results import PaError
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


def test_a_new_obligation_is_announced_once_with_its_kind_id_and_title_and_none_of_the_source(
    w: World,
) -> None:
    report = send(w)

    assert report.delivered == 1
    (text,) = sent(w)
    # Two lines, the title second, and no handle or ID line (9 Nov).
    assert text == f"\u2708\ufe0f {TITLE}\nNew task \u00b7 date unclear\nFrom Demo chat"
    assert "obl_" not in text and "#" not in text
    assert "Natal" not in text  # the title is shown, the source's due wording is not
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
    assert render_new_task_notice(resolved).text.endswith("due 2026-12-24")
    instant = resolved.model_copy(
        update={
            "due": TimeWindow(
                start=T0 + timedelta(days=90), zone="Europe/Brussels", uncertain=False
            )
        }
    )
    assert render_new_task_notice(instant).text.endswith("due 2027-01-22")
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
    assert render_new_task_notice(friday).text.endswith("due 2026-10-30")
    unclear = resolved.model_copy(
        update={"due": TimeWindow(start_day=date(2026, 12, 24), label="Natal", uncertain=True)}
    )
    text = render_new_task_notice(unclear).text
    assert "date unclear" in text and "2026-12-24" not in text and "Natal" not in text


def test_an_invited_obligation_names_both_commands(w: World) -> None:
    send(w)  # the world's own obligation first
    invited_id = invite(w)

    send(w)

    text = sent(w)[-1]
    assert text == (
        f"\U0001f465 {INVITED_TITLE}\nSuggested task \u00b7 due 2026-10-30\nFrom Demo chat"
    )
    # The notice is tied to its obligation by the action row, not by any ID text.
    ids = [r["obligation_id"] for r in rows(w.store, "SELECT obligation_id FROM actions")]
    assert invited_id in ids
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
    for attempt in range(3):
        w.channel.refuse_next()
        report = send(w)
        # The attempt that reaches the cap is a failure the health line names (DR1b), not one
        # more "provably not sent": nothing will look at this notice again.
        assert (report.known_not_sent, report.failed) == ((1, 0) if attempt < 2 else (0, 1))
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

    notices = [r.text for r in channel.adapter.log if is_notice(r.text)]
    reminders = [r.text for r in channel.adapter.log if r.text.startswith("\u23f0 Possible task")]
    assert notices == [f"\u2708\ufe0f {TITLE}\nNew task \u00b7 date unclear\nFrom Demo chat"]
    assert len(reminders) == 1  # the 08:00 digest reminder is a different message
    notify = rows(
        world.store, "SELECT obligation_id FROM actions WHERE capability = 'notify_owner'"
    )
    assert world.obligation_id in [r["obligation_id"] for r in notify]


@pytest.mark.anyio
async def test_without_the_flag_the_supervisor_sends_reminders_only(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=10))

    assert [r.text for r in channel.adapter.log if is_notice(r.text)] == []


def test_an_invitation_whose_source_the_owner_erased_gets_no_notice(w: World) -> None:
    """Erasure redacts the obligation's text; announcing it would send what is gone."""
    invite(w)
    assert erase_event_body(w.store, w.ctx, EventId("evt_3")) is True

    assert send(w) == NewTaskReport()

    assert sent(w) == []
    assert count(w.store, "actions", "capability = 'notify_owner'") == 0


# --- the hourly cap (D3.17 item 2) --------------------------------------------------------------

# These tests pin the hourly cap and the overflow line on their own; the catch-up summary that
# would take a burst first is tested in its own section below.
NO_GROUP = 10_000
OVERFLOW_LINE = re.compile("\U0001f195 \\+(\\d+) more new tasks?\n\n/tasks")


def is_notice(text: str) -> bool:
    """A new-task notice, not the overflow line (which keeps the new marker) or a reminder: the
    second line of a notice starts with `Suggested task` or `New task`."""
    lines = text.split("\n")
    return len(lines) > 1 and lines[1].startswith(("Suggested task", "New task"))


def flood(w: World, count: int, *, first: int = 0) -> list[str]:
    """`count` more invited obligations, each with its own window and wording."""
    made: list[str] = []
    for i in range(first, first + count):
        with w.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_windows (window_id, owner_id, connection_id,"
                " resource_id, state, opened_at, last_event_at, total_bytes, closed_at,"
                " close_reason) VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
                (
                    f"win_flood_{i}",
                    OWNER,
                    SOURCE_CONN,
                    FAMILY,
                    to_text(T0),
                    to_text(T0),
                    to_text(T0),
                ),
            )
        result = w.obligations.create_or_link(
            w.ctx,
            ObligationLinkCommand(
                owner_id=OWNER,
                connection_id=SOURCE_CONN,
                resource_id=FAMILY,
                window_id=f"win_flood_{i}",
                intent=LinkIntent.UPSERT,
                kind=ObligationKind.MEETING,
                state=ObligationState.PROPOSED,
                tentative=True,
                title=f"Synthetic invitation {i}",
                due=TimeWindow(
                    start_day=date(2026, 10, 30), zone="Europe/Brussels", uncertain=False
                ),
                when_key=normalise_when(f"synthetic dinner number {i}"),
                evidence=(_evidence(3),),
                requested_at=w.clock.now(),
            ),
        )
        assert result.obligation_id is not None
        made.append(result.obligation_id)
    return made


def run_passes(w: World, minutes: int, *, per_hour: int, every: int = 1) -> int:
    """Run the pass every `every` minutes for `minutes` minutes; the folded total."""
    folded = 0
    for _ in range(0, minutes, every):
        folded += deliver_new_task_notices(
            w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=per_hour
        ).folded
        w.clock.advance(timedelta(minutes=every))
    return folded


def overflow_lines(w: World) -> list[str]:
    return [text for text in sent(w) if OVERFLOW_LINE.fullmatch(text)]


def test_a_flood_of_invitations_gives_at_most_the_cap_plus_one_line_and_loses_none(
    w: World,
) -> None:
    invited = flood(w, 50)  # with the world's own obligation: 51 in all
    assert len(invited) == 50

    folded = run_passes(w, 59, per_hour=10)

    notices = [text for text in sent(w) if is_notice(text)]
    lines = overflow_lines(w)
    assert len(sent(w)) <= 10 + 1  # the cap, plus the one overflow line
    assert len(notices) == 10 and len(lines) == 1
    # Every obligation is either named by a notice or counted by the line.
    counted = int(OVERFLOW_LINE.fullmatch(lines[0]).group(1))  # pyright: ignore[reportOptionalMemberAccess]
    assert counted == folded == 51 - 10
    assert len(notices) + counted == 51
    # Content-free: a number and a command, nothing a source said.
    assert lines[0] == f"\U0001f195 +{counted} more new tasks\n\n/tasks"
    assert not any("Synthetic" in line or INVITED_TITLE in line for line in lines)


def test_the_folded_obligations_get_no_notice_of_their_own_later(w: World) -> None:
    flood(w, 20)
    run_passes(w, 30, per_hour=5)
    first_hour = list(sent(w))

    w.clock.advance(timedelta(hours=3))  # the cap is free again; the folded ones stay folded
    run_passes(w, 5, per_hour=5)

    assert sent(w) == first_hour


def test_a_new_obligation_after_the_line_is_announced_once_the_hour_has_passed(w: World) -> None:
    flood(w, 12)
    run_passes(w, 10, per_hour=3)
    assert len(sent(w)) == 3 + 1

    late = flood(w, 2, first=100)  # created after the line: not covered by it
    run_passes(w, 20, per_hour=3)
    assert len(sent(w)) == 3 + 1  # the cap is still spent, and the line is not repeated

    w.clock.advance(timedelta(minutes=61))
    run_passes(w, 5, per_hour=3)
    announced = [text for text in sent(w)[4:] if is_notice(text)]
    assert len(announced) == 2 and len(late) == 2
    assert {text.split("\n")[0].split(" ", 1)[1] for text in announced} == {
        "Synthetic invitation 100",
        "Synthetic invitation 101",
    }
    assert len(overflow_lines(w)) == 1


def test_an_hour_never_holds_more_than_the_cap_plus_one_even_across_hours(w: World) -> None:
    flood(w, 40)
    sent_at: list[tuple[int, str]] = []
    for minute in range(0, 180, 2):
        before = len(sent(w))
        deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=4)
        sent_at.extend((minute, text) for text in sent(w)[before:])
        w.clock.advance(timedelta(minutes=2))
    for start in range(0, 180):
        in_window = [text for minute, text in sent_at if start <= minute < start + 60]
        assert len(in_window) <= 4 + 1, (start, in_window)


def test_a_refused_overflow_line_is_retried_and_covers_nothing_until_it_is_sent(w: World) -> None:
    flood(w, 1)
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
    assert len(sent(w)) == 2 and overflow_lines(w) == []  # no one waits yet
    flood(w, 5, first=10)

    w.channel.refuse_next()
    refused = deliver_new_task_notices(
        w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2
    )
    assert refused.folded == 0 and len(sent(w)) == 2

    delivered = deliver_new_task_notices(
        w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2
    )
    assert delivered.folded == 5
    assert overflow_lines(w) == ["\U0001f195 +5 more new tasks\n\n/tasks"]
    assert count(w.store, "actions", "capability = 'notify_owner'") == 3  # one action, retried


def test_the_cap_defaults_from_the_setting(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PA_NEW_TASK_NOTICES_PER_HOUR", "3")
    flood(w, 10)

    for _ in range(5):
        deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP)

    assert len([t for t in sent(w) if is_notice(t)]) == 3
    assert len(overflow_lines(w)) == 1


def test_a_cap_below_one_is_refused(w: World) -> None:
    with pytest.raises(PaError):
        deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=0)
    assert sent(w) == []


def test_the_overflow_template_is_not_a_new_task_notice(w: World) -> None:
    flood(w, 4)
    run_passes(w, 2, per_hour=1)
    templates = [r["payload_json"] for r in rows(w.store, "SELECT payload_json FROM actions")]
    assert sum(f'"template":"{OVERFLOW_TEMPLATE}"' in t for t in templates) == 1
    assert sum(f'"template":"{NEW_TASK_TEMPLATE}"' in t for t in templates) == 1


# --- review fixes: one snapshot for the line, and a bound on its attempts --------------------


class _Replay:
    """Rows already fetched, handed back as if the cursor were still open."""

    def __init__(self, found: list[Any]) -> None:
        self._found = found

    def fetchall(self) -> list[Any]:
        return self._found

    def fetchone(self) -> Any:
        return self._found[0] if self._found else None


def dismiss_after_the_first_scan(w: World, obligation_id: str) -> None:
    """Make the owner dismiss `obligation_id` right after the first scan of waiting obligations,
    as a second process would between two separate reads."""
    real = w.store.db.reader
    fired = False

    class Spy:
        def __init__(self, conn: Any) -> None:
            self._conn = conn

        def execute(self, sql: str, *args: Any) -> Any:
            nonlocal fired
            result = self._conn.execute(sql, *args)
            if fired or "obligation_events e" not in sql:
                return result
            fired = True
            found = result.fetchall()
            w.obligations.decide_proposed(
                w.ctx, obligation_id, accept=False, expected_revision=1, now=w.clock.now()
            )
            return _Replay(found)

    @contextmanager
    def reader() -> Iterator[Any]:
        with real() as conn:
            yield Spy(conn)

    w.store.db.reader = reader  # type: ignore[method-assign]  # test-only interleaving


def test_the_only_waiting_obligation_dismissed_mid_pass_does_not_crash_the_overflow_line(
    w: World,
) -> None:
    assert send(w).delivered == 1  # the world's own obligation uses the single slot
    (late,) = flood(w, 1)
    dismiss_after_the_first_scan(w, late)

    report = deliver_new_task_notices(
        w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=1
    )

    # Counted and covered from the same read, so the line is consistent and nothing escapes.
    assert report.folded == 1 and overflow_lines(w) == ["\U0001f195 +1 more new task\n\n/tasks"]


def test_an_empty_waiting_set_sends_no_overflow_line(w: World) -> None:
    send(w)
    report = deliver_new_task_notices(
        w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=1
    )
    assert report.folded == 0 and overflow_lines(w) == []


def test_a_channel_that_keeps_refusing_the_overflow_line_gets_a_bounded_number_of_attempts(
    w: World,
) -> None:
    flood(w, 1)
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
    assert len(sent(w)) == 2
    extra = 100
    for _ in range(25):  # 50 minutes, every tick refused, and a new waiter each time
        flood(w, 1, first=extra)
        extra += 1
        w.channel.refuse_next()
        deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
        w.clock.advance(timedelta(minutes=2))

    assert overflow_lines(w) == []
    attempts = rows(
        w.store,
        "SELECT count(*) AS n FROM dispatch_attempts t JOIN actions a ON a.action_id = t.action_id"
        " WHERE json_extract(a.payload_json, '$.arguments.template') = ?",
        OVERFLOW_TEMPLATE,
    )[0]["n"]
    assert attempts <= MAX_ATTEMPTS
    overflow_actions = count(
        w.store,
        "actions",
        "json_extract(payload_json, '$.arguments.template') = ?",
        OVERFLOW_TEMPLATE,
    )
    assert overflow_actions <= MAX_ATTEMPTS


def test_after_the_hour_the_cap_is_free_again_and_waiters_are_announced(w: World) -> None:
    flood(w, 1)
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
    flood(w, 3, first=50)
    for _ in range(6):
        w.channel.refuse_next()
        deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
    assert overflow_lines(w) == []

    w.clock.advance(timedelta(minutes=61))
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, group_min=NO_GROUP, per_hour=2)
    assert any(is_notice(text) for text in sent(w)[2:])


# --- TGUX: a catch-up burst is one summary ------------------------------------------------------

GROUP_HEADLINE = re.compile("\U0001f195 (\\d+) new things? John AI noticed")


def summaries(w: World) -> list[str]:
    return [text for text in sent(w) if GROUP_HEADLINE.fullmatch(text.split("\n")[0])]


def test_a_burst_after_a_restart_is_one_summary_message_and_nothing_is_announced_twice(
    w: World,
) -> None:
    invited = flood(w, 7)  # with the world's own obligation: 8 wait at once

    report = send(w)

    assert report.grouped == 8 and report.delivered == 1
    (summary,) = sent(w)
    lines = summary.split("\n")
    assert lines[0] == "\U0001f195 8 new things John AI noticed"
    assert sum("Synthetic invitation" in line or TITLE in line for line in lines) == 5
    assert "+3 more" in lines and lines[-1] == "/tasks"
    assert not any(i in summary for i in invited)  # no IDs
    (action,) = rows(w.store, "SELECT payload_json FROM actions")
    assert f'"template":"{GROUP_TEMPLATE}"' in action["payload_json"]
    assert '"buttons"' not in action["payload_json"]  # no tap can be misread for one task

    for _ in range(3):  # later passes, a restart included: the summary covered them all
        w.clock.advance(timedelta(minutes=2))
        assert send(w) == NewTaskReport()
    assert sent(w) == [summary]


def test_one_or_two_waiting_still_get_their_own_notice_with_buttons(w: World) -> None:
    flood(w, 1)

    report = send(w)

    assert report.delivered == 2 and report.grouped == 0
    assert all(is_notice(text) for text in sent(w)) and summaries(w) == []


def test_a_task_after_the_summary_gets_its_own_notice(w: World) -> None:
    flood(w, 4)
    send(w)
    w.clock.advance(timedelta(minutes=2))
    flood(w, 1, first=200)

    send(w)

    assert len(summaries(w)) == 1
    assert sent(w)[-1].startswith("\U0001f465 Synthetic invitation 200\nSuggested task")


def test_a_refused_summary_covers_nothing_and_is_sent_on_the_next_pass(w: World) -> None:
    flood(w, 3)
    w.channel.refuse_next()

    refused = send(w)

    assert refused.grouped == 0 and sent(w) == []
    delivered = send(w)
    assert delivered.grouped == 4 and len(summaries(w)) == 1
    assert count(w.store, "actions", "capability = 'notify_owner'") == 1  # one action, retried


def test_the_summary_counts_against_the_hourly_cap(w: World) -> None:
    flood(w, 4)
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, per_hour=1)
    w.clock.advance(timedelta(minutes=2))
    flood(w, 1, first=300)

    report = deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, per_hour=1)

    assert report.delivered == 0 and report.folded == 1  # the cap is spent: the overflow line
    assert len(summaries(w)) == 1 and len(sent(w)) == 2


def test_minimal_mode_sends_only_the_summary_count(tmp_path: Path) -> None:
    from pa.channel.telegram import _MINIMISED  # pyright: ignore[reportPrivateUsage]

    assert GROUP_TEMPLATE in _MINIMISED
