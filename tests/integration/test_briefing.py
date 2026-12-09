"""D6.9: the morning briefing and the Sunday review. The model is a `FunctionModel`; the owner
channel is the in-memory fake. Nothing here calls a real model, provider or clock."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.hosted_wait import HostedWait, WaitReason
from pa.channel import briefing
from pa.channel.briefing import (
    BriefingKind,
    BriefingOutcome,
    BriefingReport,
    build_digest,
    deliver_briefing,
)
from pa.channel.owner_text import task_handle
from pa.channel.quiet_hours import QuietHours
from pa.core.models import RuntimeMode, TimeWindow, TrustedChannel, issue_trusted_context
from pa.db.codec import to_text
from tests.integration.d6_support import OWNER, World, build_world, count, propose_move, rows

NIGHT = QuietHours(time(22, 0), time(8, 0))
# Monday 26 Oct 2026, 08:30 CET: half an hour after quiet hours ended.
# The supervisor's own context: a worker may ask the owner, the fixture channel may not.
WORKER = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
MORNING = datetime(2026, 10, 26, 7, 30, tzinfo=UTC)
TODAY_10 = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)  # 10:00 CET
# Sunday 1 Nov 2026, 18:30 CET.
SUNDAY_EVENING = datetime(2026, 11, 1, 17, 30, tzinfo=UTC)


class Scripted:
    """A model that answers with `reply` and counts its calls."""

    def __init__(self, reply: str = "Good morning. One bill is due today.") -> None:
        self.reply = reply
        self.faithful = True
        self.calls = 0
        self.prompts: list[str] = []
        self.model = FunctionModel(self._answer)

    def _answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.calls += 1
        self.prompts.append(repr(messages))
        if self.faithful and self.reply.strip():
            # A faithful model repeats the IDs and times of the digest it was given.
            facts = re.findall(r"#[0-9a-f]{6,8}\b|act_\w+|\b\d\d:\d\d\b", self.prompts[-1])
            self.reply = " ".join([self.reply, *dict.fromkeys(facts)])
            self.faithful = False
        return ModelResponse(parts=[TextPart(self.reply)])


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(MORNING)
    yield world
    world.store.close()


def due_today(w: World, at: datetime = TODAY_10) -> None:
    due = TimeWindow(start=at, uncertain=False)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET due_json = ?", (due.model_dump_json(),))


async def deliver(w: World, model: Scripted | None = None, **kwargs: Any) -> BriefingReport:
    options: dict[str, Any] = {"quiet": NIGHT, "model": None if model is None else model.model}
    options.update(kwargs)
    return await deliver_briefing(WORKER, w.store, w.channel, w.clock, **options)


def notices(w: World) -> list[str]:
    return [r.text for r in w.channel.log]


@pytest.mark.anyio
async def test_nothing_to_say_sends_nothing_and_records_nothing(w: World) -> None:
    model = Scripted()
    assert (await deliver(w, model)).outcome is BriefingOutcome.EMPTY
    assert notices(w) == [] and count(w.store, "actions") == 0 and model.calls == 0


@pytest.mark.anyio
async def test_the_briefing_is_one_message_in_the_models_words_and_goes_out_once(w: World) -> None:
    due_today(w)
    model = Scripted()

    report = await deliver(w, model)

    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, True)
    assert notices(w) == [model.reply]
    assert "Due today:" in model.prompts[0] and task_handle(w.obligation_id) in model.prompts[0]
    (action,) = rows(w.store, "SELECT state, logical_effect_key FROM actions")
    assert action["state"] == "confirmed"
    # Later passes the same day, and a restart (a new call with nothing remembered), do nothing.
    for minutes in (1, 90, 200):
        w.clock.advance(timedelta(minutes=minutes))
        assert (await deliver(w, model)).outcome is BriefingOutcome.DONE
    assert notices(w) == [model.reply] and model.calls == 1


@pytest.mark.anyio
async def test_the_next_day_gets_its_own_briefing(w: World) -> None:
    due_today(w)
    await deliver(w, Scripted())
    w.clock.set_wall(MORNING + timedelta(days=1))
    due_today(w, TODAY_10 + timedelta(days=1))
    assert (await deliver(w, Scripted("Day two."))).outcome is BriefingOutcome.SENT
    assert len(notices(w)) == 2


@pytest.mark.anyio
async def test_nothing_is_sent_inside_quiet_hours_or_long_after_they_end(w: World) -> None:
    due_today(w)
    model = Scripted()
    w.clock.set_wall(MORNING - timedelta(minutes=45))  # 07:45 CET: still quiet
    assert (await deliver(w, model)).outcome is BriefingOutcome.NOT_DUE
    w.clock.set_wall(MORNING + timedelta(hours=7))  # 15:30 CET: too late to be a briefing
    assert (await deliver(w, model)).outcome is BriefingOutcome.NOT_DUE
    assert notices(w) == [] and model.calls == 0


@pytest.mark.anyio
async def test_the_briefing_can_be_turned_off(w: World) -> None:
    due_today(w)
    assert (await deliver(w, Scripted(), daily=False)).outcome is BriefingOutcome.NOT_DUE
    assert notices(w) == []


@pytest.mark.anyio
@pytest.mark.parametrize("reply", ["", "   \n ", "x" * 5000, "\n".join(["line"] * 40)])
async def test_a_useless_model_answer_is_replaced_by_the_code_list(w: World, reply: str) -> None:
    due_today(w)
    report = await deliver(w, Scripted(reply))
    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, False)
    (text,) = notices(w)
    assert text.startswith("\U0001f4c5 Daily briefing") and task_handle(w.obligation_id) in text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "template",
    ["Good morning. Meeting at 14:30 with Sam.", "Good morning, a quiet day."],
    ids=["invented time", "task id left out"],
)
async def test_a_message_that_leaves_the_digest_is_replaced_by_the_code_list(
    w: World, template: str
) -> None:
    due_today(w)
    model = Scripted(template)
    model.faithful = False
    report = await deliver(w, model)
    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, False)
    assert task_handle(w.obligation_id) in notices(w)[0] and "14:30" not in notices(w)[0]


@pytest.mark.anyio
async def test_the_saved_language_reaches_the_model_and_the_code_list(w: World) -> None:
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    due_today(w)
    OwnerNotes(w.store, w.clock).save(
        w.ctx,
        kind=NoteKind.PROFILE,
        text="pt",
        source=NoteSource.OWNER_STATED,
        turn_id="t1",
        key="language",
    )
    model = Scripted()
    await deliver(w, model)
    assert 'preference: \\"pt\\"' in model.prompts[0] or 'preference: "pt"' in model.prompts[0]
    # A model whose text leaves the digest: the code list follows the saved language tag.
    w.clock.set_wall(MORNING + timedelta(days=1))
    due_today(w, TODAY_10 + timedelta(days=1))
    bad = Scripted("Meeting at 14:30.")
    bad.faithful = False
    await deliver(w, bad)
    assert "Daily briefing" not in notices(w)[-1]


@pytest.mark.anyio
async def test_without_a_model_the_code_list_is_sent(w: World) -> None:
    due_today(w)
    assert (await deliver(w, None)).used_model is False
    assert "\n\nDue today\n" in notices(w)[0]


@pytest.mark.anyio
async def test_a_failing_model_falls_back_to_the_code_list(w: World) -> None:
    due_today(w)

    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise TimeoutError

    report = await deliver_briefing(
        WORKER, w.store, w.channel, w.clock, quiet=NIGHT, model=FunctionModel(boom)
    )
    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, False)
    assert notices(w)[0].startswith("\U0001f4c5 Daily briefing")


@pytest.mark.anyio
@pytest.mark.parametrize("reason", list(WaitReason))
async def test_a_hosted_wait_sends_the_code_list_and_gives_the_call_back(
    w: World, reason: WaitReason
) -> None:
    """D1.7e item 3: the briefing is composed by code and the episode is not charged for a call
    that never left."""
    due_today(w)

    def wait(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise HostedWait(reason)

    report = await deliver_briefing(
        WORKER, w.store, w.channel, w.clock, quiet=NIGHT, model=FunctionModel(wait)
    )
    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, False)
    assert notices(w)[0].startswith("📅 Daily briefing")
    assert rows(w.store, "SELECT MAX(calls_used) AS used FROM episodes")[0]["used"] == 0


@pytest.mark.anyio
async def test_a_prompt_over_the_token_budget_never_reaches_the_model(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    due_today(w)
    model = Scripted()
    monkeypatch.setattr(briefing, "estimate_tokens", lambda text: 10**6)

    report = await deliver(w, model)

    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, False)
    assert model.calls == 0 and notices(w)[0].startswith("\U0001f4c5 Daily briefing")


@pytest.mark.anyio
async def test_a_refused_send_is_resumed_as_stored_without_asking_the_model_again(
    w: World,
) -> None:
    due_today(w)
    model = Scripted()
    w.channel.refuse_next()

    first = await deliver(w, model)
    assert first.outcome is BriefingOutcome.FAILED and notices(w) == []

    w.clock.advance(timedelta(minutes=1))
    second = await deliver(w, model)

    assert second.outcome is BriefingOutcome.RESUMED
    assert notices(w) == [model.reply] and model.calls == 1
    assert count(w.store, "actions") == 1


@pytest.mark.anyio
async def test_an_unknown_send_is_never_repeated(w: World) -> None:
    due_today(w)
    w.channel.timeout_next()
    await deliver(w, Scripted())
    w.clock.advance(timedelta(minutes=5))
    assert (await deliver(w, Scripted())).outcome is BriefingOutcome.DONE
    assert notices(w) == []  # the provider kept nothing; the briefing is not resent


@pytest.mark.anyio
async def test_a_proposal_waits_with_its_own_notice_and_buttons(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'proposed'")
    model = Scripted("One proposal waits for you.")

    report = await deliver(w, model)

    assert (report.outcome, report.follow_ups) == (BriefingOutcome.SENT, 1)
    assert len(notices(w)) == 2 and notices(w)[0] == model.reply
    # The follow-up has no handle line (9 Nov): it is the title, tied to the task by its action.
    assert notices(w)[1].split("\n")[0].endswith(" Travel home for Christmas")
    assert "#" not in notices(w)[1] and "obl_" not in notices(w)[1]
    assert count(w.store, "actions", "obligation_id = ?", w.obligation_id) >= 1
    payloads = [r["payload_json"] for r in rows(w.store, "SELECT payload_json FROM actions")]
    buttons = [p for p in payloads if p is not None and "buttons" in p]
    assert len(buttons) == 1
    for kind in ("accept", "dismiss", "why"):
        assert kind in buttons[0]


@pytest.mark.anyio
async def test_a_waiting_approval_is_listed_and_gets_its_confirm_notice(w: World) -> None:
    proposed = propose_move(w)
    assert proposed.state.value == "awaiting_approval"

    report = await deliver(w, None)

    assert report.outcome is BriefingOutcome.SENT and report.follow_ups == 1
    assert "Waiting for you\n" in notices(w)[0] and "Move: Dinner" in notices(w)[0]
    assert len(notices(w)) == 2  # the briefing, then the one-tap confirmation


@pytest.mark.anyio
async def test_a_source_problem_is_one_line_with_the_provider_and_no_identifier(
    w: World,
) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state = 'paused' WHERE connection_id = 'conn_family_chat'"
        )

    await deliver(w, None)

    (text,) = notices(w)
    assert "Sources\n" in text and "chat_fixture: paused" in text
    assert "conn_family_chat" not in text


@pytest.mark.anyio
async def test_the_digest_lists_overdue_and_due_today_apart(w: World) -> None:
    due_today(w, MORNING - timedelta(days=2))
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert [t.obligation_id for t in digest.overdue] == [w.obligation_id] and not digest.due
    due_today(w)
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert [t.obligation_id for t in digest.due] == [w.obligation_id] and not digest.overdue


@pytest.mark.anyio
async def test_a_task_whose_date_is_not_fixed_is_never_overdue(w: World) -> None:
    # AUDIT6: Today said "Overdue" over "Date not fixed yet". A guessed day is not a deadline.
    guessed = TimeWindow(start=MORNING - timedelta(days=2), uncertain=True)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET due_json = ?", (guessed.model_dump_json(),))
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.DAILY)
    assert not digest.overdue and not any(t.late for t in digest.waiting)


@pytest.mark.anyio
async def test_the_weekly_review_covers_the_next_seven_days_and_stale_tasks(w: World) -> None:
    w.clock.set_wall(SUNDAY_EVENING)
    tomorrow = SUNDAY_EVENING + timedelta(days=3)
    due_today(w, tomorrow)
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.WEEKLY)
    assert [t.obligation_id for t in digest.due] == [w.obligation_id]

    # A task nobody touched for a month, with no date, is stale.
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET due_json = ?, created_at = ?, updated_at = ?",
            (
                TimeWindow(label="sometime", uncertain=True).model_dump_json(),
                to_text(SUNDAY_EVENING - timedelta(days=60)),
                to_text(SUNDAY_EVENING - timedelta(days=30)),
            ),
        )
    digest = build_digest(w.store, w.ctx, w.clock.now(), BriefingKind.WEEKLY)
    assert [t.obligation_id for t in digest.stale] == [w.obligation_id] and not digest.due

    model = Scripted("Your week.")
    report = await deliver(w, model)
    assert report.outcome is BriefingOutcome.SENT and notices(w) == [model.reply]
    assert (await deliver(w, Scripted("Your week."))).outcome is BriefingOutcome.DONE


@pytest.mark.parametrize(
    ("now", "daily_end", "weekly_start", "weekly_end"),
    [
        # 25 Oct 2026 has 25 hours: the day ends at 26 Oct 00:00 CET, not 24 h after 00:00 CEST.
        (
            datetime(2026, 10, 25, 9, 0, tzinfo=UTC),
            datetime(2026, 10, 25, 23, 0, tzinfo=UTC),
            datetime(2026, 10, 25, 23, 0, tzinfo=UTC),
            datetime(2026, 11, 1, 23, 0, tzinfo=UTC),
        ),
        # 29 Mar 2026 has 23 hours: the day ends at 30 Mar 00:00 CEST.
        (
            datetime(2026, 3, 29, 9, 0, tzinfo=UTC),
            datetime(2026, 3, 29, 22, 0, tzinfo=UTC),
            datetime(2026, 3, 29, 22, 0, tzinfo=UTC),
            datetime(2026, 4, 5, 22, 0, tzinfo=UTC),
        ),
    ],
)
def test_the_digest_windows_end_at_the_local_midnight_they_mean(
    w: World,
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    daily_end: datetime,
    weekly_start: datetime,
    weekly_end: datetime,
) -> None:
    seen: list[tuple[datetime, datetime]] = []

    def record(_store: Any, _ctx: Any, start: datetime, end: datetime, *_a: Any, **_k: Any):
        seen.append((start, end))
        return (), 0

    monkeypatch.setattr(briefing, "_event_lines", record)
    build_digest(w.store, w.ctx, now, BriefingKind.DAILY)
    build_digest(w.store, w.ctx, now, BriefingKind.WEEKLY)

    assert seen[0][1] == daily_end
    assert seen[1] == (weekly_start, weekly_end)
