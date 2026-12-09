"""D4.17a fix round (security review): a confirm that the supervisor sent first, a preview bound
to its action, a confirmation notice that does not outlive its confirmation, a keyboard kept when
nothing was spent, the writer check before consuming, the stale-task check, the early answer, the
language-tagged y/N, invitation buttons and the task title on the new-task notice. Every test
fails without its fix. Synthetic data only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.adapters import FakeCalendar
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.notice_buttons import CONFIRMATION_TEMPLATE, ButtonKind
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel import tap_handler
from pa.channel.button_tap import TapAnswer
from pa.channel.confirmations import (
    CliConfirmations,
    ConfirmationRequest,
    ConfirmationStatus,
    TelegramConfirmations,
    confirmation_request,
)
from pa.channel.new_task_notices import deliver_new_task_notices
from pa.channel.result_lines import (
    EN_DASH,
    IN_PROGRESS_LINE,
    TASK_CHANGED_LINE,
    UNKNOWN_LINE,
)
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId
from pa.core.models import (
    CapabilityId,
    ObligationState,
    ProposalOrigin,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from tests.integration.d6_support import (
    OWNER,
    T0,
    TargetedActionService,
    action_state,
    bump_revision,
    count,
    ensure_calendar,
    rows,
)
from tests.integration.tap_support import (
    START,
    TapRig,
    build_tap_rig,
    calendar_creates,
    notice_buttons_of,
    occurrences,
)
from tests.integration.telegram_support import OTHER_USER_ID, USER_ID, user
from tests.integration.test_run_supervisor import running, world_rig
from tests.integration.test_telegram_buttons import invite

KIND = ButtonKind
OK, NO, WORKING = (TapAnswer.OK.value, TapAnswer.NO.value, TapAnswer.WORKING.value)
CLI = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
ADDED = f"\u2705 Added: Dentist · 2026-10-30 15:00{EN_DASH}16:00"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path)
    yield built
    assert built.fake.violations == []
    built.close()


def answers(rig: TapRig) -> list[str]:
    return [body["text"] for body in rig.fake.answers]


def asked(rig: TapRig) -> tuple[ActionId, str]:
    """A tainted create, its confirmation shown, and the confirm token."""
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))
    return proposed.proposal.action_id, rig.buttons_on()[KIND.CONFIRM]


def removed(message_id: int = 9001) -> dict[str, object]:
    return {"chat_id": USER_ID, "message_id": message_id, "reply_markup": {"inline_keyboard": []}}


def supervisor_sends_after_consume(
    monkeypatch: pytest.MonkeyPatch, rig: TapRig, before: Callable[[], None] | None = None
) -> None:
    """The supervisor's `dispatch_approved` claims the action in the moment between the owner's
    consume and the tap's own dispatch."""
    real = ApprovalService.consume_confirmation

    def consume(self: ApprovalService, ctx, token_id, now):  # type: ignore[no-untyped-def]  # a patch of the method
        receipt = real(self, ctx, token_id, now)
        if before is not None:
            before()
        Outbox(rig.w.store).dispatch(rig.w.ctx, receipt.action_id, rig.w.calendar, now)
        return receipt

    monkeypatch.setattr(ApprovalService, "consume_confirmation", consume)


# --- S1: the supervisor sent first -----------------------------------------------------------


def test_a_change_the_supervisor_sent_first_is_reported_as_sent_not_as_a_failure(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    action_id, confirm = asked(rig)
    supervisor_sends_after_consume(monkeypatch, rig)

    rig.tap(confirm)
    rig.poll()

    assert calendar_creates(rig) == 1  # sent once, by the supervisor
    assert rig.fake.sent[-1]["text"] == ADDED
    assert answers(rig) == [WORKING] and rig.fake.keyboards == [removed()]
    assert action_state(rig.w.store, action_id) == "confirmed"


def test_a_claim_refused_because_the_supervisor_won_the_race_is_read_again_and_reported(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    action_id, confirm = asked(rig)
    real = Outbox.dispatch
    lost: list[int] = []

    def racing(self, ctx, aid, adapter, now):  # type: ignore[no-untyped-def]  # a patch of the method
        if not lost:
            lost.append(1)
            real(self, rig.w.ctx, aid, adapter, now)  # the supervisor claims and sends first
            raise PaError(ErrorCategory.PERMISSION_DENIED, "already claimed")
        return real(self, ctx, aid, adapter, now)

    monkeypatch.setattr(Outbox, "dispatch", racing)

    rig.tap(confirm)
    rig.poll()

    assert lost and calendar_creates(rig) == 1
    assert rig.fake.sent[-1]["text"] == ADDED  # not "\u274c Not done: I am not allowed to do that"
    assert answers(rig) == [WORKING] and action_state(rig.w.store, action_id) == "confirmed"


def test_a_change_whose_answer_was_lost_is_reported_as_unknown_and_not_retried(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    action_id, confirm = asked(rig)
    supervisor_sends_after_consume(monkeypatch, rig, before=rig.w.calendar.timeout_next)

    rig.tap(confirm)
    rig.poll()

    assert action_state(rig.w.store, action_id) == "unknown"
    assert rig.fake.sent[-1]["text"] == UNKNOWN_LINE
    assert calendar_creates(rig) == 0 and answers(rig) == [WORKING]


def test_a_change_still_being_sent_is_reported_in_progress_and_not_sent_again(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    action_id, confirm = asked(rig)
    real = ApprovalService.consume_confirmation

    def consume(self: ApprovalService, ctx, token_id, now):  # type: ignore[no-untyped-def]  # a patch of the method
        receipt = real(self, ctx, token_id, now)
        with rig.w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE actions SET state = 'dispatching' WHERE action_id = ?", (action_id,)
            )
        return receipt

    monkeypatch.setattr(ApprovalService, "consume_confirmation", consume)

    rig.tap(confirm)
    rig.poll()

    assert rig.fake.sent[-1]["text"] == IN_PROGRESS_LINE
    assert (
        calendar_creates(rig) == 0
        and count(rig.w.store, "dispatch_attempts", "action_id = ?", action_id) == 0
    )
    assert answers(rig) == [WORKING]


def test_the_terminal_reports_a_change_the_supervisor_sent_first(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposed = rig.tainted_create(ctx=CLI)
    calendar: FakeCalendar = rig.w.calendar
    real = ApprovalService.consume_confirmation

    def consume(self: ApprovalService, ctx, token_id, now):  # type: ignore[no-untyped-def]  # a patch of the method
        receipt = real(self, ctx, token_id, now)
        Outbox(rig.w.store).dispatch(rig.w.ctx, receipt.action_id, calendar, now)
        return receipt

    monkeypatch.setattr(ApprovalService, "consume_confirmation", consume)
    port = CliConfirmations(
        CLI,
        rig.w.store,
        rig.w.clock,
        {CapabilityId.CALENDAR_CREATE_EVENT: calendar},
        prompt=lambda _text: "y",
        interactive=True,
    )

    result = port.present(confirmation_request(proposed))

    assert (result.status, result.line) == (ConfirmationStatus.CONFIRMED, ADDED)
    assert calendar.creates == 1


def test_a_batch_read_again_after_a_locked_database_reports_the_real_state(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    action_id, confirm = asked(rig)
    real = tap_handler.deliver_owner_answer
    locked: list[int] = []

    def deliver(*args, **kwargs):  # type: ignore[no-untyped-def]  # a patch of the function
        if not locked:
            locked.append(1)
            raise sqlite3.OperationalError("database is locked")  # after the change was sent
        return real(*args, **kwargs)

    monkeypatch.setattr(tap_handler, "deliver_owner_answer", deliver)
    rig.tap(confirm)

    with pytest.raises(sqlite3.OperationalError):
        rig.poll()  # the offset is not written: Telegram hands the tap over again
    assert calendar_creates(rig) == 1 and answers(rig) == [WORKING]
    rig.poll()

    assert calendar_creates(rig) == 1  # never sent twice
    assert [b["text"] for b in rig.fake.sent if "Added" in b["text"]] == [ADDED]
    assert answers(rig) == [WORKING]  # one answer for the callback, and never a cross
    assert action_state(rig.w.store, action_id) == "confirmed"
    assert rig.fake.keyboards == [removed()]


# --- S2: the preview belongs to the action ---------------------------------------------------


def test_a_request_cannot_carry_a_preview(rig: TapRig) -> None:
    with pytest.raises(TypeError):
        ConfirmationRequest("act_1", "Add: something else")  # type: ignore[call-arg]  # the point


def cli(
    rig: TapRig, answer: str = "y", *, language: str = "en"
) -> tuple[CliConfirmations, list[str]]:
    prompts: list[str] = []
    calendar: FakeCalendar = rig.w.calendar

    def prompt(text: str) -> str:
        prompts.append(text)
        return answer

    port = CliConfirmations(
        CLI,
        rig.w.store,
        rig.w.clock,
        {CapabilityId.CALENDAR_CREATE_EVENT: calendar},
        prompt=prompt,
        interactive=True,
        language=language,
    )
    return port, prompts


def test_the_terminal_shows_the_stored_preview_of_the_action(rig: TapRig) -> None:
    proposed = rig.tainted_create(ctx=CLI)
    port, prompts = cli(rig, "n")

    port.present(ConfirmationRequest(str(proposed.proposal.action_id)))

    assert prompts[0].startswith(proposed.proposal.preview + "\n")


def test_the_terminal_cleans_control_and_bidi_characters_from_the_preview(rig: TapRig) -> None:
    proposed = rig.tainted_create(ctx=CLI)
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET preview = ? WHERE action_id = ?",
            ("Add: Den\x1b[2Jtist‮ txet​ hidden\r\nline two", proposed.proposal.action_id),
        )
    port, prompts = cli(rig, "n")

    port.present(ConfirmationRequest(str(proposed.proposal.action_id)))

    shown = prompts[0].split("\nConfirm?")[0]
    assert shown == "Add: Den [2Jtist txet hidden line two"
    assert not any(ord(ch) < 32 or ch in "‮​" for ch in shown)


@pytest.mark.parametrize("which", ["unknown", "done", "other_owner"])
def test_a_request_for_an_action_that_is_not_waiting_shows_and_asks_nothing(
    rig: TapRig, which: str
) -> None:
    proposed = rig.tainted_create(ctx=CLI)
    target = str(proposed.proposal.action_id)
    if which == "unknown":
        target = "act_nope"
    elif which == "done":
        with rig.w.store.writer.transaction() as conn:
            conn.execute("UPDATE actions SET state = 'cancelled' WHERE action_id = ?", (target,))
    else:
        other = issue_trusted_context(
            type(OWNER)("owner_b"), TrustedChannel.CLI, RuntimeMode.FIXTURE
        )
        port = CliConfirmations(
            other, rig.w.store, rig.w.clock, {}, prompt=lambda _t: "y", interactive=True
        )
        assert port.present(ConfirmationRequest(target)).status is ConfirmationStatus.NOT_DONE
        return
    port, prompts = cli(rig)

    result = port.present(ConfirmationRequest(target))

    assert result.status is ConfirmationStatus.NOT_DONE and prompts == []
    assert result.line == "\u274c Not done: that was not valid"
    assert rig.w.calendar.creates == 0 and count(rig.w.store, "confirmation_tokens") == 0


def test_the_telegram_notice_shows_the_stored_preview_and_refuses_an_action_that_is_not_waiting(
    rig: TapRig,
) -> None:
    proposed = rig.tainted_create()
    result = rig.confirmations().present(ConfirmationRequest(str(proposed.proposal.action_id)))
    assert rig.fake.sent[0]["text"] == (
        "\U0001f4c5 Add to your calendar?\nDentist\n2026-10-30 15:00\u201316:00"
    )
    assert result.line == f"\U0001f449 Needs confirmation: {proposed.proposal.preview}"

    again = rig.confirmations().present(ConfirmationRequest("act_nope"))
    assert again.status is ConfirmationStatus.NOT_DONE and len(rig.fake.sent) == 1


# --- S3: the confirmation notice does not outlive its confirmation ---------------------------


def no_trace(rig: TapRig, action_id: str, token: str) -> None:
    """The clear token is nowhere in the database; the title is only in the calendar change's own
    row (the change itself keeps its event), never in a notice, a message or a receipt."""
    assert occurrences(rig, token) == []
    assert {row for row in occurrences(rig, "Dentist")} <= {("actions", action_id)}
    assert occurrences(rig, "Needs confirmation") == []


def test_after_confirm_no_title_or_token_is_left_in_the_confirmation_notice(rig: TapRig) -> None:
    action_id, confirm = asked(rig)
    assert occurrences(rig, confirm)  # it was there while the confirmation was waiting

    rig.tap(confirm)
    rig.poll()

    no_trace(rig, action_id, confirm)
    redacted = rows(
        rig.w.store,
        "SELECT payload_json, preview, redacted, payload_hash FROM actions a JOIN sent_messages m"
        " ON m.action_id = a.action_id WHERE m.provider_message_id = ?",
        f"{USER_ID}:9001",
    )
    (row,) = redacted
    assert (row["payload_json"], row["preview"], row["redacted"]) == (None, None, 1)
    assert row["payload_hash"].startswith("sha256:")


def test_after_cancel_no_title_or_token_is_left_in_the_confirmation_notice(rig: TapRig) -> None:
    action_id, confirm = asked(rig)

    rig.tap(rig.buttons_on()[KIND.CANCEL])
    rig.poll()

    assert action_state(rig.w.store, action_id) == "denied"
    no_trace(rig, action_id, confirm)


def test_after_a_late_confirm_no_title_or_token_is_left_and_the_change_is_not_sent(
    rig: TapRig,
) -> None:
    action_id, confirm = asked(rig)
    rig.w.clock.advance(timedelta(minutes=11))

    rig.tap(confirm)
    rig.poll()

    assert calendar_creates(rig) == 0 and answers(rig) == [NO]
    no_trace(rig, action_id, confirm)


def test_the_sweep_redacts_an_expired_notice_nobody_tapped_and_spares_a_live_one(
    rig: TapRig,
) -> None:
    action_id, confirm = asked(rig)
    service = ActionService(rig.w.store)

    assert service.redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now()) == 0
    assert occurrences(rig, confirm)  # still waiting: untouched

    rig.w.clock.advance(timedelta(minutes=11))
    assert service.redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now()) == 1
    assert service.redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now()) == 0

    no_trace(rig, action_id, confirm)
    rig.tap(confirm)  # a late tap on the dead keyboard
    rig.poll()
    assert answers(rig) == [NO] and calendar_creates(rig) == 0


def test_the_sweep_redacts_a_notice_that_itself_expired_even_if_its_token_is_still_good(
    rig: TapRig,
) -> None:
    action_id, confirm = asked(rig)
    (notice,) = rows(
        rig.w.store,
        "SELECT action_id FROM actions WHERE json_extract(payload_json, '$.arguments.template')"
        " = ?",
        CONFIRMATION_TEMPLATE,
    )
    soon = (rig.w.clock.now() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET expires_at = ? WHERE action_id = ?", (soon, notice["action_id"])
        )
    service = ActionService(rig.w.store)
    assert service.redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now()) == 0

    rig.w.clock.advance(timedelta(minutes=2))  # past the notice, inside the token's ten minutes

    assert service.redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now()) == 1
    no_trace(rig, action_id, confirm)


def test_the_sweep_redacts_a_notice_whose_change_was_settled_some_other_way(rig: TapRig) -> None:
    action_id, confirm = asked(rig)
    with rig.w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'cancelled' WHERE action_id = ?", (action_id,))

    redacted = ActionService(rig.w.store).redact_ended_confirmation_notices(
        rig.ctx, rig.w.clock.now()
    )

    assert redacted == 1
    no_trace(rig, action_id, confirm)


def test_a_notice_that_was_never_delivered_is_cancelled_when_its_confirmation_ends(
    rig: TapRig,
) -> None:
    proposed = rig.tainted_create()
    rig.fake.next["sendMessage"] = lambda _request: __import__("httpx").Response(
        400, json={"ok": False, "error_code": 400, "description": "Bad Request"}
    )
    result = rig.confirmations().present(confirmation_request(proposed))
    assert result.status is ConfirmationStatus.NOT_DONE
    (notice,) = rows(
        rig.w.store,
        "SELECT action_id, state FROM actions WHERE capability = 'notify_owner'"
        " AND json_extract(payload_json, '$.arguments.template') = ?",
        CONFIRMATION_TEMPLATE,
    )
    assert notice["state"] == "known_not_sent"
    rig.w.clock.advance(timedelta(minutes=11))

    assert (
        ActionService(rig.w.store).redact_ended_confirmation_notices(rig.ctx, rig.w.clock.now())
        == 1
    )
    (after,) = rows(
        rig.w.store,
        "SELECT state, payload_json, redacted FROM actions WHERE action_id = ?",
        notice["action_id"],
    )
    assert (after["state"], after["payload_json"], after["redacted"]) == ("cancelled", None, 1)


# --- S4 and N1: the keyboard stays when nothing was spent ------------------------------------


def test_a_transient_refusal_keeps_the_keyboard_and_the_next_tap_works(
    rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.deliver_reminder()
    done = rig.buttons_on()[KIND.DONE]
    real = rig.handler.decide
    failing = [True]

    def decide(ctx, decision, now):  # type: ignore[no-untyped-def]  # a patch of the method
        if failing:
            failing.clear()
            raise PaError(ErrorCategory.STALE_REVISION, "moved while it was read")
        return real(ctx, decision, now)

    monkeypatch.setattr(rig.handler, "decide", decide)

    rig.tap(done)
    rig.poll()
    assert answers(rig) == [NO] and rig.fake.keyboards == []  # nothing spent: nothing edited

    rig.tap(done)
    rig.poll()
    assert answers(rig) == [NO, OK]
    task = rig.w.obligations.get_obligation(rig.w.ctx, rig.w.obligation_id)
    assert task is not None and task.state is ObligationState.CLOSED


def test_a_spent_or_unknown_token_removes_the_keyboard(rig: TapRig) -> None:
    rig.deliver_reminder()
    rig.tap("unknown_token_0123456789")
    rig.poll()
    assert answers(rig) == [NO] and rig.fake.keyboards == [removed()]


def test_a_change_with_no_writer_for_its_kind_is_not_consumed_and_the_buttons_stay(
    tmp_path: Path,
) -> None:
    built = build_tap_rig(
        tmp_path, effects=lambda calendar: {CapabilityId.CALENDAR_MOVE_EVENT: calendar}
    )
    try:
        action_id, confirm = asked(built)

        built.tap(confirm)
        built.poll()

        assert answers(built) == [NO] and built.fake.keyboards == []
        assert action_state(built.w.store, action_id) == "awaiting_approval"
        (token,) = rows(built.w.store, "SELECT outcome FROM confirmation_tokens")
        assert token["outcome"] is None
        assert occurrences(built, confirm)  # the notice is still live
    finally:
        built.close()


# --- N2: the task changed since the notice ---------------------------------------------------


def test_done_on_a_notice_for_an_older_version_of_the_task_changes_nothing_and_says_so(
    rig: TapRig,
) -> None:
    rig.deliver_reminder()
    done = rig.buttons_on()[KIND.DONE]
    bump_revision(rig.w)

    rig.tap(done)
    rig.poll()

    task = rig.w.obligations.get_obligation(rig.w.ctx, rig.w.obligation_id)
    assert task is not None and task.state is ObligationState.ACTIVE
    assert answers(rig) == [NO] and rig.fake.sent[-1]["text"] == TASK_CHANGED_LINE
    assert rig.fake.keyboards == [removed()]


# --- N4: the callback is answered first ------------------------------------------------------


def test_the_callback_is_answered_before_the_slow_dispatch_and_only_once(rig: TapRig) -> None:
    _action_id, confirm = asked(rig)
    seen: list[list[str]] = []
    real = FakeCalendar.execute

    def spy(self, payload, correlation):  # type: ignore[no-untyped-def]  # a patch of the method
        seen.append([name for name, _ in rig.fake.calls])
        return real(self, payload, correlation)

    FakeCalendar.execute = spy  # type: ignore[method-assign]  # restored below
    try:
        rig.tap(confirm)
        rig.poll()
    finally:
        FakeCalendar.execute = real  # type: ignore[method-assign]

    assert len(seen) == 1 and "answerCallbackQuery" in seen[0]  # answered before it was sent
    assert answers(rig) == [WORKING] and rig.fake.count("answerCallbackQuery") == 1
    assert rig.fake.sent[-1]["text"] == ADDED  # the result came afterwards, as a message


# --- N5: the y/N answer is tagged with the transport language --------------------------------


@pytest.mark.parametrize(
    ("language", "yes", "letter"),
    [
        ("en", ["y", "yes", " YES "], "y"),
        ("pt", ["s", "sim", "SIM"], "s"),
        ("fr", ["o", "oui"], "o"),
        ("de", ["j", "ja"], "j"),
        ("es", ["s", "si", "sí", "SÍ"], "s"),
        ("nl", ["j", "ja"], "j"),
        ("zh", ["y", "yes"], "y"),  # any other language uses English
    ],
)
def test_the_yes_answers_follow_the_transport_language(
    tmp_path: Path, language: str, yes: list[str], letter: str
) -> None:
    for number, answer in enumerate(yes):
        (tmp_path / f"{language}{number}").mkdir()
        built = build_tap_rig(tmp_path / f"{language}{number}")
        try:
            proposed = built.tainted_create(ctx=CLI)
            port, prompts = cli(built, answer, language=language)
            result = port.present(confirmation_request(proposed))
            assert result.status is ConfirmationStatus.CONFIRMED, (language, answer)
            assert f"[{letter}/N]" in prompts[0]
        finally:
            built.close()


@pytest.mark.parametrize(
    ("language", "no"),
    [
        ("pt", ["y", "yes", "n", "nao", ""]),  # the English words do not confirm in Portuguese
        ("fr", ["y", "s", "non"]),
        ("de", ["y", "ja ", "jaa", "nein"]),
        ("es", ["y", "yes", "no"]),
        ("en", ["s", "sim", "oui", "ja", "j", "o"]),
    ],
)
def test_any_other_answer_declines(tmp_path: Path, language: str, no: list[str]) -> None:
    for number, answer in enumerate(no):
        (tmp_path / f"{language}{number}").mkdir()
        built = build_tap_rig(tmp_path / f"{language}{number}")
        try:
            proposed = built.tainted_create(ctx=CLI)
            port, _ = cli(built, answer, language=language)
            result = port.present(confirmation_request(proposed))
            if answer == "ja ":
                assert result.status is ConfirmationStatus.CONFIRMED  # trailing space is trimmed
            else:
                assert result.status is ConfirmationStatus.DECLINED, (language, answer)
                assert built.w.calendar.creates == 0
        finally:
            built.close()


# --- invitation buttons ----------------------------------------------------------------------


class Invitation:
    """An invited task whose notice was sent: its ID, the notice's message number and tokens."""

    def __init__(self, rig: TapRig) -> None:
        self.id = invite(rig)
        assert deliver_new_task_notices(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock).delivered
        (index,) = [i for i, m in enumerate(rig.fake.sent) if "Dana invites you" in m["text"]]
        self.message_id = 9001 + index
        self.tokens = {b.kind: b.token_id for b in notice_buttons_of(rig, index)}


def state_of(rig: TapRig, obligation_id: str) -> str:
    found = rig.w.obligations.get_obligation(rig.w.ctx, obligation_id)
    assert found is not None
    return found.state.value


def test_accept_keeps_an_invited_task_through_the_accept_service(rig: TapRig) -> None:
    invited = Invitation(rig)
    assert set(invited.tokens) == {KIND.ACCEPT, KIND.DISMISS, KIND.WHY}

    rig.tap(invited.tokens[KIND.ACCEPT], message_id=invited.message_id)
    rig.poll()

    assert state_of(rig, invited.id) == "active"
    assert answers(rig) == [OK] and rig.fake.keyboards == [removed(invited.message_id)]


def test_dismiss_drops_an_invited_task_and_a_second_tap_changes_nothing(rig: TapRig) -> None:
    invited = Invitation(rig)

    for _ in range(2):
        rig.tap(invited.tokens[KIND.DISMISS], message_id=invited.message_id)
        rig.poll()

    assert state_of(rig, invited.id) == "cancelled"
    assert answers(rig) == [OK, NO]


def test_dismiss_drops_an_open_task_that_is_still_at_the_notices_revision(rig: TapRig) -> None:
    """DR1a (deep review F6, security M2): the button reaches the service `/dismiss` uses, which
    takes back any open task. A task that is no longer proposed but was not revised since the
    notice (its state changed without a new revision) is dismissed; a replay changes nothing."""
    invited = Invitation(rig)
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'active' WHERE obligation_id = ?", (invited.id,)
        )

    for _ in range(2):
        rig.tap(invited.tokens[KIND.DISMISS], message_id=invited.message_id)
        rig.poll()

    assert state_of(rig, invited.id) == "cancelled"
    assert answers(rig) == [OK, NO]


def test_dismiss_on_a_task_revised_since_the_notice_changes_nothing_and_is_not_sticky(
    rig: TapRig,
) -> None:
    """Security M2: the notice described an older version. Accepting revises the task, so a
    Dismiss tap on the old notice no longer carries its pin and is refused."""
    invited = Invitation(rig)
    task = rig.w.obligations.get_obligation(rig.w.ctx, invited.id)
    assert task is not None
    rig.w.obligations.decide_proposed(
        rig.ctx, invited.id, accept=True, expected_revision=task.revision, now=rig.w.clock.now()
    )
    before = rig.w.obligations.get_obligation(rig.w.ctx, invited.id)

    rig.tap(invited.tokens[KIND.DISMISS], message_id=invited.message_id)
    rig.poll()

    assert answers(rig) == [NO]
    assert rig.w.obligations.get_obligation(rig.w.ctx, invited.id) == before
    reasons = [e.reason for e in rig.w.obligations.history(rig.w.ctx, invited.id)]
    assert "owner_dismissed" not in reasons


def test_why_on_an_invitation_keeps_accept_and_dismiss(rig: TapRig) -> None:
    invited = Invitation(rig)

    rig.tap(invited.tokens[KIND.WHY], message_id=invited.message_id)
    rig.poll()

    assert state_of(rig, invited.id) == "proposed"
    (row,) = rig.fake.keyboards[0]["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for b in row] == [
        invited.tokens[KIND.ACCEPT],
        invited.tokens[KIND.DISMISS],
    ]


def test_a_stranger_cannot_accept_an_invitation(rig: TapRig) -> None:
    invited = Invitation(rig)

    rig.tap(invited.tokens[KIND.ACCEPT], message_id=invited.message_id, sender=user(OTHER_USER_ID))
    rig.poll()

    assert state_of(rig, invited.id) == "proposed" and rig.fake.answers == []


# --- the task title on a new-task notice -----------------------------------------------------


def test_a_new_task_notice_leads_with_the_title_then_what_it_is(rig: TapRig) -> None:
    deliver_new_task_notices(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)

    first, second, *rest = rig.fake.sent[0]["text"].split("\n")
    assert first == "\u2708\ufe0f Travel home for Christmas"  # no handle or ID line (9 Nov)
    assert second == "New task \u00b7 date unclear"
    assert all("obl_" not in line for line in rest)


def test_minimal_reply_mode_sends_the_code_only_line_only(tmp_path: Path) -> None:
    built = build_tap_rig(tmp_path, minimal=True)
    try:
        deliver_new_task_notices(built.w.ctx, built.w.store, built.adapter, built.w.clock)
        (text,) = [m["text"] for m in built.fake.sent]
        assert text == "New task \u00b7 date unclear"  # no title, no handle, no source
        assert "Travel home" not in text and "obl_" not in text
        assert "reply_markup" in built.fake.sent[0]  # the buttons stay
    finally:
        built.close()


def test_a_reminder_still_shows_its_title_in_minimal_mode(tmp_path: Path) -> None:
    built = build_tap_rig(tmp_path, minimal=True)
    try:
        built.deliver_reminder()
        assert "Travel home for Christmas" in built.fake.sent[0]["text"]
    finally:
        built.close()


# --- the supervisor's outbox pass runs the sweep ------------------------------------------


@pytest.mark.anyio
async def test_the_supervisor_redacts_an_expired_confirmation_notice_nobody_tapped(
    tmp_path: Path,
) -> None:
    rig, world, channel = world_rig(tmp_path)
    store = open_store(tmp_path / "pa.db")
    ensure_calendar(store, world.ctx, T0)
    clock = VirtualClock(world.clock.now())
    chat = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    payload = calendar_create_payload(
        OWNER,
        calendar_id="cal_primary",
        intent_key="chat:1",
        title="Dentist",
        start=START,
        end=START + timedelta(hours=1),
    )
    proposed = TargetedActionService(store).propose(
        chat,
        payload,
        intent_key="chat:1",
        now=clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id="turn_1",
        tainted=True,
    )
    shown = TelegramConfirmations(chat, store, channel.adapter, clock).present(
        confirmation_request(proposed)
    )
    assert shown.status is ConfirmationStatus.ASKED
    (notice,) = rows(
        store,
        "SELECT action_id, payload_json FROM actions WHERE capability = 'notify_owner'"
        " AND json_extract(payload_json, '$.arguments.template') = ?",
        CONFIRMATION_TEMPLATE,
    )
    assert "Dentist" in notice["payload_json"]
    store.close()

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=3))
        live = open_store(tmp_path / "pa.db")
        assert (
            rows(live, "SELECT redacted FROM actions WHERE action_id = ?", notice["action_id"])[0][
                "redacted"
            ]
            == 0
        )  # still waiting after three minutes
        live.close()
        await rig.vt.run_for(timedelta(minutes=10))

    final = open_store(tmp_path / "pa.db")
    try:
        (after,) = rows(
            final,
            "SELECT payload_json, preview, redacted FROM actions WHERE action_id = ?",
            notice["action_id"],
        )
        assert (after["payload_json"], after["preview"], after["redacted"]) == (None, None, 1)
    finally:
        final.close()


def test_a_refusal_phrase_on_the_tap_path_keeps_its_category_in_the_activity_log(
    rig: TapRig, caplog: pytest.LogCaptureFixture
) -> None:
    from pa.channel.confirmations import dispatch_confirmed

    caplog.set_level("INFO", logger="pa.activity")
    ctx, store = rig.w.ctx, rig.w.store
    done = dispatch_confirmed(ctx, store, ActionId("act_missing"), {}, START)
    assert "Not done" in done.line
    assert "area=refused code=source_unavailable" in caplog.text


@pytest.mark.anyio
async def test_a_briefing_follow_up_in_minimal_mode_sends_the_code_only_line_only(
    tmp_path: Path,
) -> None:
    """The briefing reuses the new-task renderer; its follow-up notice (a different template
    from the new-task one) must lose the source title in minimal mode too (9 Nov)."""
    from datetime import UTC, datetime, time

    from pa.channel.briefing import BriefingOutcome, deliver_briefing
    from pa.channel.quiet_hours import QuietHours
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context

    built = build_tap_rig(tmp_path, minimal=True)
    try:
        invite(built)
        built.w.clock.set_wall(datetime(2026, 10, 26, 7, 30, tzinfo=UTC))  # 08:30 CET
        ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
        report = await deliver_briefing(
            ctx,
            built.w.store,
            built.adapter,
            built.w.clock,
            quiet=QuietHours(time(22, 0), time(8, 0)),
            model=None,
        )
        assert (report.outcome, report.follow_ups) == (BriefingOutcome.SENT, 1)
        follow_up = built.fake.sent[-1]
        # The briefing text itself is the code list; the follow-up is the one with buttons.
        assert follow_up["text"] == "Suggested task · due 2026-10-30"
        assert "Dana" not in follow_up["text"] and "obl_" not in follow_up["text"]
        assert "reply_markup" in follow_up  # the buttons stay
    finally:
        built.close()
