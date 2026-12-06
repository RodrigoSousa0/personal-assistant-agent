"""SF-b: the follow-through score, the "Waiting on others" section, the weekly privacy count and
the notes nobody used, all built by code from the stored rows (no model call, no migration)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from pa.channel import briefing
from pa.channel.briefing import (
    MAX_MESSAGE_CHARS,
    MAX_TASKS,
    BriefingKind,
    WeekScore,
    build_digest,
    render_digest,
)
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import OwnerChannelConfig
from pa.channel.owner_text import task_handle
from pa.channel.status import model_runs_week
from pa.core.ids import EntityId
from pa.core.models import TimeWindow
from pa.db.codec import to_text
from pa.memory.feedback import FeedbackService
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from tests.integration.d6_support import (
    CONTROL_CONN,
    OTHER,
    OTHER_CONN,
    OWNER,
    World,
    build_world,
    ctx,
)

# Sunday 25 Oct 2026, 18:30 CET: the evening of the 25-hour day (03:00 CEST becomes 02:00 CET).
SUNDAY = datetime(2026, 10, 25, 17, 30, tzinfo=UTC)
# The owner's week starts Monday 19 Oct 00:00 CEST = 18 Oct 22:00Z, not 168 hours before now.
WEEK_START = datetime(2026, 10, 18, 22, 0, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(SUNDAY)
    # The world's own task is not part of these scenarios: move its history out of every window.
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE obligation_events SET recorded_at = '2026-01-01T00:00:00.000000Z'")
        conn.execute("UPDATE obligations SET state = 'cancelled'")
    yield world
    world.store.close()


def make_task(
    w: World,
    oid: str,
    *,
    created: datetime,
    state: str = "active",
    closure: str = "booking_confirmation",
    ended: datetime | None = None,
    due: TimeWindow | None = None,
    title: str = "Synthetic task",
    owner: str = OWNER,
    connection: str = "conn_family_chat",
    first_state: str = "active",
    history: tuple[tuple[str, datetime], ...] = (),
) -> None:
    """One obligation with a first event at `created`, then the `history` events, then, when
    `ended` is given, one that moves it to `state` (closed or cancelled) at `ended`. Rows are
    written directly: the score reads nothing but these two tables."""
    due_json = (due or TimeWindow(label="sometime", uncertain=True)).model_dump_json()
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at)"
            " SELECT ?, ?, 'sha256:' || ?, ?, resource_id, kind, ?, ?,"
            " tentative, ?, evidence_json, 1, NULL, ?, ?, ?, ? FROM obligations LIMIT 1",
            (
                oid,
                owner,
                oid,
                connection,
                title,
                state,
                due_json,
                closure,
                "rcpt_1" if state == "closed" else None,
                to_text(created),
                to_text(ended or created),
            ),
        )
        conn.execute(
            "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state,"
            " to_state, reason, window_id, evidence_json, recorded_at)"
            " VALUES (?, ?, 1, NULL, ?, 'noticed', NULL, '[]', ?)",
            (owner, oid, first_state, to_text(created)),
        )
        later = [*history, *([(state, ended)] if ended is not None else [])]
        for revision, (to_state, at) in enumerate(later, start=2):
            conn.execute(
                "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state,"
                " to_state, reason, window_id, evidence_json, recorded_at)"
                " VALUES (?, ?, ?, 'active', ?, 'moved', NULL, '[]', ?)",
                (owner, oid, revision, to_state, to_text(at)),
            )


def weekly(w: World) -> briefing.BriefingDigest:
    return build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.WEEKLY)


def text_of(digest: briefing.BriefingDigest) -> str:
    return render_digest(digest, "en").text


# --- idea 2: the follow-through score ----------------------------------------------------------


def test_the_score_counts_the_owners_week_across_the_dst_change(w: World) -> None:
    hour = timedelta(hours=1)
    # Noticed 1 minute before the owner's week began: not a task of this week, and not 168 hours
    # back either (that boundary would be 18 Oct 17:30Z, so it must not count by that rule).
    make_task(w, "obl_before", created=WEEK_START - timedelta(minutes=1))
    # Noticed at the first minute of the week, closed with a receipt 48 hours later.
    make_task(w, "obl_b", created=WEEK_START, state="closed", ended=WEEK_START + 48 * hour)
    # Closed on the owner's word after 4 hours.
    created = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
    make_task(
        w,
        "obl_c",
        created=created,
        state="closed",
        closure="owner_verified",
        ended=created + 4 * hour,
    )
    make_task(
        w,
        "obl_d",
        created=datetime(2026, 10, 24, 10, 0, tzinfo=UTC),
        state="cancelled",
        ended=datetime(2026, 10, 24, 11, 0, tzinfo=UTC),
    )
    # Noticed long ago, closed this week with a receipt: closed counts, noticed does not.
    make_task(
        w,
        "obl_e",
        created=datetime(2026, 10, 11, 0, 0, tzinfo=UTC),
        state="closed",
        closure="payment_match",
        ended=datetime(2026, 10, 21, 0, 0, tzinfo=UTC),
    )

    score = weekly(w).score

    # noticed: b, c, d (+ the rows older than the week are not); median of 48 h, 4 h, 240 h.
    assert score == WeekScore(noticed=3, receipt=2, owner_word=1, cancelled=1, median_hours=48.0)
    text = text_of(weekly(w))
    assert "3 noticed" in text and "2 closed with a receipt" in text
    assert "1 closed on your word" in text and "1 cancelled" in text
    assert "median 2 d" in text


def test_a_median_under_two_days_is_in_hours(w: World) -> None:
    created = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
    make_task(w, "obl_a", created=created, state="closed", ended=created + timedelta(hours=5))
    assert weekly(w).score == WeekScore(1, 1, 0, 0, 5.0)
    assert "median 5 h" in text_of(weekly(w))


def test_an_empty_week_shows_no_score_and_a_daily_digest_never_does(w: World) -> None:
    assert weekly(w).score is None
    assert "noticed" not in text_of(weekly(w))
    created = datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    make_task(w, "obl_a", created=created, state="closed", ended=created + timedelta(hours=1))
    daily = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert daily.score is None and weekly(w).score is not None


def test_a_week_with_only_a_score_is_not_an_empty_digest(w: World) -> None:
    created = datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    make_task(w, "obl_a", created=created, state="closed", ended=created + timedelta(hours=1))
    assert not weekly(w).is_empty


# --- idea 4: waiting on others -----------------------------------------------------------------


def waiting(w: World, oid: str, *, due: datetime | None, title: str = "Awaiting a reply") -> None:
    make_task(
        w,
        oid,
        created=datetime(2026, 10, 20, 9, 0, tzinfo=UTC),
        state="waiting_external",
        due=None if due is None else TimeWindow(start=due, uncertain=False),
        title=title,
    )


def seed_waiting(w: World) -> None:
    waiting(w, "obl_future", due=SUNDAY + timedelta(days=2))
    waiting(w, "obl_nodate", due=None)
    waiting(w, "obl_today", due=SUNDAY + timedelta(hours=1))
    waiting(w, "obl_late", due=SUNDAY - timedelta(days=1))
    waiting(w, "obl_later", due=SUNDAY - timedelta(days=3))


def test_the_weekly_lists_every_waiting_task_late_ones_first(w: World) -> None:
    seed_waiting(w)

    digest = weekly(w)

    assert [t.obligation_id for t in digest.waiting] == [
        "obl_later",
        "obl_late",
        "obl_today",
        "obl_future",
        "obl_nodate",
    ]
    assert [t.late for t in digest.waiting] == [True, True, False, False, False]
    # Shown once, in its own section: never also as overdue, due or stale.
    assert not (digest.overdue or digest.due or digest.stale)
    lines = text_of(digest).splitlines()
    heading = lines.index("Waiting on others")
    shown = lines[heading + 1 : heading + 6]
    assert [("late" in line) for line in shown] == [True, True, False, False, False]
    assert task_handle("obl_later") in shown[0]


def test_the_daily_lists_only_waiting_tasks_that_are_late_or_due_today(w: World) -> None:
    seed_waiting(w)
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert [t.obligation_id for t in digest.waiting] == ["obl_later", "obl_late", "obl_today"]
    assert not (digest.overdue or digest.due or digest.stale)


def test_a_daily_with_only_undated_or_future_waiting_tasks_is_empty(w: World) -> None:
    waiting(w, "obl_future", due=SUNDAY + timedelta(days=2))
    waiting(w, "obl_nodate", due=None)
    daily = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert daily.waiting == () and daily.is_empty
    assert not weekly(w).is_empty  # the weekly still lists them


def test_the_waiting_section_is_capped_with_a_count(w: World) -> None:
    for n in range(MAX_TASKS + 3):
        waiting(w, f"obl_w{n:02d}", due=None)
    digest = weekly(w)
    assert len(digest.waiting) == MAX_TASKS and digest.waiting_more == 3
    assert "+3 more" in text_of(digest)


def test_a_task_that_leaves_waiting_disappears_from_the_section(w: World) -> None:
    waiting(w, "obl_a", due=None)
    assert [t.obligation_id for t in weekly(w).waiting] == ["obl_a"]
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'active' WHERE obligation_id = 'obl_a'")
    digest = weekly(w)
    assert digest.waiting == ()
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'waiting_external' WHERE obligation_id = 'obl_a'"
        )
        conn.execute(
            "UPDATE obligations SET state = 'closed', receipt_id = 'r'"
            " WHERE obligation_id = 'obl_a'"
        )
    assert weekly(w).waiting == ()


def test_the_model_is_given_the_waiting_section_too(w: World) -> None:
    waiting(w, "obl_a", due=SUNDAY - timedelta(days=1))
    prompt = briefing.digest_prompt(weekly(w), marker="m")
    assert "Waiting on others:" in prompt and task_handle("obl_a") in prompt


# --- idea 7: the weekly privacy count ----------------------------------------------------------


def add_run(w: World, n: int, model_id: str, at: datetime, *, owner: str = OWNER) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO episodes VALUES (?, ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
            (f"ep_{n}", owner, to_text(at), to_text(at)),
        )
        conn.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id, prompt_version,"
            " model_calls, started_at, ended_at) VALUES (?, ?, ?, 'completed', ?, 'v1', 1, ?, ?)",
            (f"run_{n}", owner, f"ep_{n}", model_id, to_text(at), to_text(at)),
        )


LOCAL = "pa-qwen3.5-4b:8k"
HOSTED = "claude-haiku-5-5"


def test_runs_of_the_owners_week_split_by_provider(w: World) -> None:
    inside = WEEK_START + timedelta(hours=1)
    add_run(w, 1, LOCAL, inside)
    add_run(w, 2, LOCAL, inside)
    add_run(w, 3, HOSTED, inside)
    add_run(w, 4, LOCAL, WEEK_START - timedelta(minutes=1))  # before the week
    assert model_runs_week(w.store, w.ctx, SUNDAY, HOSTED) == (3, 1)


def test_all_local_and_no_runs(w: World) -> None:
    assert model_runs_week(w.store, w.ctx, SUNDAY, HOSTED) == (0, 0)
    add_run(w, 1, LOCAL, SUNDAY - timedelta(days=1))
    assert model_runs_week(w.store, w.ctx, SUNDAY, HOSTED) == (1, 0)


# --- idea 8: notes you have not used -----------------------------------------------------------


def save_note(w: World, n: int, *, idle_days: float, pinned: bool = False) -> str:
    notes = OwnerNotes(w.store, w.clock)
    change = notes.save(
        w.ctx,
        kind=NoteKind.NOTE,
        text=f"Synthetic note {n}",
        source=NoteSource.OWNER_STATED if pinned else NoteSource.MODEL_FROM_MESSAGE,
        turn_id=f"turn_{n}",
        derived_from=() if pinned else ("event:evt_1",),
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE owner_notes SET last_used_at = ? WHERE note_id = ?",
            (to_text(SUNDAY - timedelta(days=idle_days)), change.note.note_id),
        )
    return change.note.note_id


def test_unused_notes_are_counted_and_three_are_shown_with_their_forget_command(
    w: World,
) -> None:
    ids = [save_note(w, n, idle_days=70 + n) for n in range(5)]
    digest = weekly(w)
    assert digest.unused_notes_total == 5 and len(digest.unused_notes) == 3
    # The longest unused first.
    assert [n.note_id for n in digest.unused_notes] == [ids[4], ids[3], ids[2]]
    text = text_of(digest)
    assert "5" in text and "Synthetic note 4" in text
    short = ids[4].partition("_")[2][:8]
    assert f"/memory forget #{short}" in text and "Synthetic note 0" not in text


def test_a_pinned_note_is_never_listed(w: World) -> None:
    save_note(w, 1, idle_days=200, pinned=True)
    assert weekly(w).unused_notes_total == 0


def test_sixty_days_is_the_line(w: World) -> None:
    save_note(w, 1, idle_days=59)
    assert weekly(w).unused_notes_total == 0
    save_note(w, 2, idle_days=61)
    digest = weekly(w)
    assert digest.unused_notes_total == 1 and digest.unused_notes[0].text == "Synthetic note 2"


def test_the_daily_digest_has_no_notes_section(w: World) -> None:
    save_note(w, 1, idle_days=90)
    daily = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert daily.unused_notes == () and daily.unused_notes_total == 0


# --- /status in the chat -----------------------------------------------------------------------


def test_the_chat_status_counts_the_tasks_waiting_on_others(w: World) -> None:
    services = OwnerCommandServices(
        store=w.store,
        feedback=FeedbackService(w.store, w.clock),
        channel=OwnerChannelConfig(
            owner_id=OWNER,
            owner_handle="+00 000 000 002",
            control_chat_id="chat_owner_control",
            control_connection_id=CONTROL_CONN,
        ),
        owner_entity=EntityId("ent_owner"),
    )

    def tasks_line() -> str:
        text = OwnerCommandHandler._status(w.ctx, services, SUNDAY).text
        return next(line for line in text.splitlines() if line.startswith("Tasks"))

    assert "waiting on others" not in tasks_line()
    waiting(w, "obl_a", due=None)
    waiting(w, "obl_b", due=None)
    assert "2 waiting on others" in tasks_line()


@pytest.mark.anyio
async def test_the_models_weekly_text_still_ends_with_the_code_written_score(w: World) -> None:
    created = datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    make_task(w, "obl_a", created=created, state="closed", ended=created + timedelta(hours=1))
    waiting(w, "obl_w", due=None)
    handle = task_handle("obl_w")
    model = FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(f"A quiet week {handle}")]))
    text, used_model = await briefing.compose(
        w.ctx, w.store, w.clock, model, weekly(w), "weekly:2026-10-25"
    )
    assert used_model and text.text.startswith("A quiet week")
    assert "2 noticed" in text.text and "median 1 h" in text.text


# --- the footer survives a busy week -----------------------------------------------------------


def busy_week(w: World) -> briefing.BriefingDigest:
    """Full due, overdue and waiting sections, a score and unused notes."""
    day = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)
    for n in range(MAX_TASKS):
        make_task(
            w,
            f"obl_due{n:02d}",
            created=day,
            due=TimeWindow(start=SUNDAY + timedelta(days=1), uncertain=False),
        )
        make_task(w, f"obl_old{n:02d}", created=day, due=TimeWindow(start=day, uncertain=False))
        waiting(w, f"obl_wai{n:02d}", due=SUNDAY - timedelta(days=1))
    make_task(w, "obl_done", created=day, state="closed", ended=day + timedelta(hours=3))
    for n in range(3):
        save_note(w, n, idle_days=90 + n)
    return weekly(w)


def test_the_footer_is_whole_when_the_code_list_is_cut(w: World) -> None:
    digest = busy_week(w)
    footer = briefing._footer(digest, "en").text
    assert "Follow-through" in footer and "/memory forget #" in footer

    text = render_digest(digest, "en").text

    assert len(text) <= MAX_MESSAGE_CHARS and text.endswith(footer)
    assert "\u2026" in text  # the body was the part that was cut


@pytest.mark.anyio
async def test_the_footer_is_whole_when_the_models_text_is_clipped(w: World) -> None:
    digest = busy_week(w)
    footer = briefing._footer(digest, "en").text
    # Every handle first (so a clip keeps the digest's IDs), then filler up to the limit.
    handles = " ".join(briefing._handles(digest).values())
    reply = handles + " " + "x" * (MAX_MESSAGE_CHARS - len(handles) - 1)
    model = FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(reply)]))

    text, used_model = await briefing.compose(w.ctx, w.store, w.clock, model, digest, "k")

    assert used_model and len(text.text) <= MAX_MESSAGE_CHARS and text.text.endswith(footer)


# --- the score's named cases -------------------------------------------------------------------


def test_closed_reopened_and_closed_again_counts_once(w: World) -> None:
    first = datetime(2026, 10, 21, 10, 0, tzinfo=UTC)
    make_task(
        w,
        "obl_a",
        created=first - timedelta(hours=2),
        state="closed",
        history=(("closed", first), ("active", first + timedelta(hours=1))),
        ended=first + timedelta(hours=4),
    )
    # One closing, timed from the one that stands: 6 hours after noticed.
    assert weekly(w).score == WeekScore(1, 1, 0, 0, 6.0)


def test_a_task_closed_and_then_reopened_is_not_counted_as_closed(w: World) -> None:
    """The rule: the end state decides, so a closing that was undone this week does not count."""
    first = datetime(2026, 10, 21, 10, 0, tzinfo=UTC)
    make_task(
        w,
        "obl_a",
        created=first - timedelta(hours=2),
        state="active",
        history=(("closed", first), ("active", first + timedelta(hours=1))),
    )
    assert weekly(w).score == WeekScore(1, 0, 0, 0, None)


def test_a_dismissed_proposal_counts_as_noticed_and_cancelled(w: World) -> None:
    at = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
    make_task(
        w,
        "obl_a",
        created=at,
        first_state="proposed",
        state="cancelled",
        ended=at + timedelta(hours=1),
    )
    assert weekly(w).score == WeekScore(1, 0, 0, 1, None)


def test_another_owners_events_notes_and_runs_are_not_counted(w: World) -> None:
    at = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
    make_task(
        w,
        "obl_theirs",
        created=at,
        state="closed",
        ended=at + timedelta(hours=1),
        owner=OTHER,
        connection=OTHER_CONN,
    )
    assert weekly(w).score is None

    theirs = OwnerNotes(w.store, w.clock).save(
        ctx(OTHER),
        kind=NoteKind.NOTE,
        text="Their note",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_x",
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE owner_notes SET source = 'model_from_message', last_used_at = ?"
            " WHERE note_id = ?",
            (to_text(SUNDAY - timedelta(days=200)), theirs.note.note_id),
        )
    assert weekly(w).unused_notes_total == 0

    add_run(w, 1, HOSTED, at, owner=OTHER)
    assert model_runs_week(w.store, w.ctx, SUNDAY, HOSTED) == (0, 0)


def test_the_footer_is_in_portuguese_when_the_owner_reads_portuguese(w: World) -> None:
    created = datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    make_task(w, "obl_a", created=created, state="closed", ended=created + timedelta(hours=1))
    save_note(w, 1, idle_days=90)
    text = render_digest(weekly(w), "pt").text
    assert "Acompanhamento, últimos 7 dias" in text and "fechadas com comprovativo" in text
    assert "Notas sem uso há 60 dias" in text and "mediana 1 h" in text
