"""H4a: the follow-through trail builder (`pa.obligations.trail`).

The world is the D6 synthetic one: one owner, one travel obligation made from a family chat
message, the services, and a second owner. Rows the trail joins are inserted directly through
`trail_support`; the real services are used where the test is about their behaviour. Each test
names the defect it catches.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.models import (
    CapabilityId,
    OwnerInterface,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import connect
from pa.obligations.reminders import FOLLOW_UP_KEY_PREFIX, REMIND_KEY_PREFIX, SNOOZE_KEY_PREFIX
from pa.obligations.service import OWNER_DONE_RECEIPT_PREFIX
from pa.obligations.trail import (
    ActionEntry,
    Actor,
    ChatReplyEntry,
    ClosureEntry,
    ClosureHow,
    DecisionEntry,
    DecisionHow,
    DispatchEntry,
    EntryKind,
    LinkEntry,
    ReceiptEntry,
    ReminderEntry,
    ReminderKind,
    ReminderState,
    RevisionEntry,
    RunEntry,
    SourceEntry,
    StepEntry,
    Trail,
    build_trail,
    plan_stage,
    request_key,
)
from tests.integration.d6_support import (
    OTHER,
    OTHER_CONN,
    OWNER,
    T0,
    World,
    build_world,
    cancel_obligation,
)
from tests.integration.trail_support import (
    add_action,
    add_attempt,
    add_claim,
    add_decision,
    add_link,
    add_receipt,
    add_reissue,
    add_reminder_job,
    add_reply_citing,
    add_revision,
    add_run,
    add_step,
    add_token,
    at,
    build_flagship,
    clear_steps,
    close_with_receipt,
    episode_of,
    many,
    run_sql,
    set_obligation,
    trace_readers,
)

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def trail_of(w: World, *, minimal: bool = False, **caps: int) -> Trail:
    built = build_trail(w.store, w.ctx, w.obligation_id, NOW, minimal=minimal, **caps)
    assert built is not None
    return built


def kinds(trail: Trail) -> list[EntryKind]:
    return [entry.kind for entry in trail.entries]


def of_kind[T](trail: Trail, cls: type[T]) -> list[T]:
    return [entry for entry in trail.entries if isinstance(entry, cls)]


def owner_chat_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


# --- 1. the flagship trail ----------------------------------------------------------------------


def test_flagship_trail_joins_every_kind_in_time_order_with_roles_and_abbreviated_hash(
    w: World,
) -> None:
    """A message becomes a task, is prepared and planned, a calendar move is approved from
    Telegram, dispatched and verified, and the task closes on the receipt. *Catches: a missing
    join; the completed preparation lost because it has no stage; `prepare-v1` and `plan-v1`
    with no role.*"""
    action_id, payload_hash = build_flagship(w)

    trail = trail_of(w)

    present = set(kinds(trail))
    assert {
        EntryKind.SOURCE,
        EntryKind.LINK,
        EntryKind.REVISION,
        EntryKind.RUN,
        EntryKind.PREPARATION,
        EntryKind.STEP,
        EntryKind.ACTION,
        EntryKind.DECISION,
        EntryKind.DISPATCH,
        EntryKind.RECEIPT,
        EntryKind.CLOSURE,
    } <= present
    stamps = [entry.at for entry in trail.entries]
    assert stamps == sorted(stamps)
    runs = {r.label: r for r in of_kind(trail, RunEntry)}
    assert runs["triage-v1.3"].role == "triage" and runs["triage-v1.3"].model_calls == 1
    assert runs["prepare-v1"].role == "specialist"
    assert runs["prepare-v1"].model_calls == 4 and runs["prepare-v1"].seconds == 31
    assert runs["prepare-v1"].revision == 1 and runs["prepare-v1"].attempt == 1
    assert runs["plan-v1"].role == "planner" and runs["plan-v1"].revision == 1
    assert runs["prepare-v1"].budget is not None and runs["prepare-v1"].budget.max_calls == 8
    move = next(a for a in of_kind(trail, ActionEntry) if a.action_id == action_id)
    assert move.capability is CapabilityId.CALENDAR_MOVE_EVENT
    assert move.payload_hash is not None and move.payload_hash.endswith("…")
    assert move.payload_hash == payload_hash[:19] + "…"
    decision = next(d for d in of_kind(trail, DecisionEntry) if d.action_id == action_id)
    assert decision.how is DecisionHow.APPROVED and decision.channel is TrustedChannel.OWNER_CHAT
    assert decision.for_this_payload is True
    closing = of_kind(trail, ClosureEntry)[0]
    assert closing.how is ClosureHow.RECEIPT and closing.action_id == action_id
    assert closing.capability is CapabilityId.CALENDAR_MOVE_EVENT
    assert closing.phase == "domain_completed"


def test_building_twice_gives_equal_records(w: World) -> None:
    add_run(w, "run_triage", "triage-v1.3", window_id="win_1", minutes=1)
    add_action(w, "act_notice", task_ref=w.obligation_id, minutes=3)
    assert trail_of(w) == trail_of(w)


# --- 2. another owner, a worker context ---------------------------------------------------------


def test_another_owners_task_is_none_and_their_rows_never_enter_this_trail(w: World) -> None:
    """Owner B's rows name A's obligation in free text (a task_ref, a run stage, a request key, a
    reply that cites it). None of them is in A's trail. *Catches: a cross-owner leak through text
    keys.*"""
    oid = w.obligation_id
    other_ctx = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    assert build_trail(w.store, other_ctx, oid, NOW, minimal=False) is None
    add_action(w, "act_foreign", pinned=False, task_ref=oid, owner=OTHER)
    add_run(w, "run_foreign_plan", "plan-v1", stage=plan_stage(oid, 1), owner=OTHER)
    add_claim(w, request_key(oid, 1, 1), owner=OTHER)
    add_run(
        w,
        "run_foreign_prep",
        "prepare-v1",
        episode_id=episode_of(request_key(oid, 1, 1)),
        owner=OTHER,
    )
    add_reply_citing(
        w,
        (f"obligation:{oid}",),
        owner=OTHER,
        connection_id=str(OTHER_CONN),
        provider_message_id="tg_foreign",
    )

    trail = trail_of(w)

    assert of_kind(trail, ActionEntry) == []
    assert of_kind(trail, RunEntry) == []
    assert of_kind(trail, ChatReplyEntry) == []
    # and the foreign trail view of the same id from the right owner is built from the owner's own
    assert build_trail(w.store, other_ctx, "obl_missing", NOW, minimal=False) is None


def test_a_worker_context_is_permission_denied(w: World) -> None:
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with pytest.raises(PaError) as caught:
        build_trail(w.store, worker, w.obligation_id, NOW, minimal=False)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- 3. IDs that share a prefix -----------------------------------------------------------------


def seed_sibling(w: World, obligation_id: str, number: int) -> None:
    """A second obligation of the same owner whose ID starts with the first's. It copies the
    world's obligation (evidence included) under a new ID, key and revision."""
    run_sql(
        w,
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision, closure,"
        " created_at, updated_at) SELECT ?, owner_id, ?, connection_id, ?, kind, title, state,"
        " tentative, due_json, evidence_json, 11, closure, created_at, updated_at"
        " FROM obligations WHERE obligation_id = ?",
        obligation_id,
        f"sha256:sibling{number}",
        f"chat_sibling_{number}",
        w.obligation_id,
    )


def test_ids_and_revisions_that_share_a_prefix_never_borrow_each_others_rows(
    tmp_path: Path,
) -> None:
    """`obl_ab12` and `obl_ab123`, revisions 1, 10 and 11. *Catches: `LIKE` with `_` as a
    wildcard; `plan:<obl>:1` matching `plan:<obl>:10`; a key prefix taken for the whole key.*"""
    world = build_world(tmp_path)
    try:
        short, long = "obl_ab12", "obl_ab123"
        for number, oid in enumerate((short, long)):
            seed_sibling(world, oid, number)
        set_obligation_of(world, short, revision=11)
        for revision in (1, 10, 11):
            add_run(world, f"run_plan_long_{revision}", "plan-v1", stage=plan_stage(long, revision))
        add_run(world, "run_plan_short_1", "plan-v1", stage=plan_stage(short, 1))
        add_claim(world, request_key(long, 1, 1))
        add_run(
            world,
            "run_prep_long",
            "prepare-v1",
            episode_id=episode_of(request_key(long, 1, 1)),
        )
        add_run(
            world,
            "run_retry_long",
            "prepare-v1",
            status="failed",
            failure="stale_revision",
            stage=f"prepare-retry:{long}:10:2",
        )
        add_action(world, "act_long", pinned=False, task_ref=long)
        add_reminder_job(world, f"{SNOOZE_KEY_PREFIX}{long}:r11", revision=11, obligation_id=long)
        trail = build_trail(world.store, world.ctx, short, NOW, minimal=False)
        assert trail is not None
        labels = sorted((r.label, r.revision) for r in of_kind(trail, RunEntry))
        assert labels == [("plan-v1", 1)]  # only the short ID's own plan run
        assert of_kind(trail, ActionEntry) == []
        assert of_kind(trail, ReminderEntry) == []  # the long ID's snooze is not the short's
        long_trail = build_trail(world.store, world.ctx, long, NOW, minimal=False)
        assert long_trail is not None
        revisions = sorted((r.label, r.revision, r.attempt) for r in of_kind(long_trail, RunEntry))
        assert revisions == [
            ("plan-v1", 1, None),
            ("plan-v1", 10, None),
            ("plan-v1", 11, None),
            ("prepare-v1", 1, 1),
            ("prepare-v1", 10, 2),
        ]
        assert [a.action_id for a in of_kind(long_trail, ActionEntry)] == ["act_long"]
        assert [r.reminder for r in of_kind(long_trail, ReminderEntry)] == [ReminderKind.SNOOZE]
    finally:
        world.store.close()


def set_obligation_of(w: World, obligation_id: str, **columns: object) -> None:
    sets = ", ".join(f"{name} = ?" for name in columns)
    run_sql(
        w,
        f"UPDATE obligations SET {sets} WHERE owner_id = ? AND obligation_id = ?",  # noqa: S608 - names come from the test
        *columns.values(),
        OWNER,
        obligation_id,
    )


# --- 4. roles are never guessed -----------------------------------------------------------------


def test_roles_come_from_labels_and_a_digest_run_or_unknown_label_is_never_guessed(
    w: World,
) -> None:
    """*Catches: invented roles.* A digest run on a linked window is not shown; an older
    `triage-` label is `triage`; an unknown label is "a model run" with no role."""
    add_run(w, "run_old_triage", "triage-v1.0", window_id="win_1", minutes=1)
    add_run(w, "run_digest", "digest-v1", window_id="win_1", minutes=2)
    add_run(w, "run_odd", "plan-v1", stage=plan_stage(w.obligation_id, 1), minutes=3)
    add_run(w, "run_odd_label", "prepare-v9", stage=f"prepare:{w.obligation_id}:1", minutes=4)

    runs = {r.label: r for r in of_kind(trail_of(w), RunEntry)}

    assert runs["triage-v1.0"].role == "triage"
    assert "digest-v1" not in runs
    assert runs["plan-v1"].role == "planner"
    assert "prepare-v9" not in runs  # not the preparation's label: the stage alone proves nothing


# --- 5. read only -------------------------------------------------------------------------------


def test_building_never_writes_and_survives_a_writer_holding_the_lock(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """*Catches: a hidden write in a read path.* The database's change counter does not move,
    and a second connection holding `BEGIN IMMEDIATE` does not block the build."""
    add_run(w, "run_triage", "triage-v1.3", window_id="win_1", minutes=1)
    add_action(w, "act_notice", task_ref=w.obligation_id, minutes=3)
    _, changes = trace_readers(monkeypatch)
    other = connect(w.store.db.path)
    try:
        before = other.execute("PRAGMA data_version").fetchone()[0]
        other.execute("BEGIN IMMEDIATE")
        trail = trail_of(w)
        other.execute("ROLLBACK")
        after = other.execute("PRAGMA data_version").fetchone()[0]
    finally:
        other.close()
    assert trail.entries
    assert before == after
    assert changes and all(count == 0 for count in changes)


# --- 13. unknown is never sent ------------------------------------------------------------------


def test_unknown_stays_unknown_and_distinct_from_in_flight_and_not_sent(w: World) -> None:
    """*Catches: an overclaimed effect.* The record keeps `unknown` as `unknown`, an attempt in
    flight with no outcome, and `known_not_sent` apart; the task stays open."""
    add_action(w, "act_unknown", state="unknown", mode="exact", origin="worker", minutes=1)
    add_attempt(w, "act_unknown", 1, "unknown")
    add_action(w, "act_flight", state="dispatching", mode="exact", origin="worker", minutes=2)
    add_attempt(w, "act_flight", 1, None)
    add_action(w, "act_notsent", state="known_not_sent", mode="exact", origin="worker", minutes=3)
    add_attempt(w, "act_notsent", 1, "known_not_sent")

    trail = trail_of(w)

    outcomes = {d.action_id: d.outcome for d in of_kind(trail, DispatchEntry)}
    assert outcomes == {
        "act_unknown": "unknown",
        "act_flight": None,
        "act_notsent": "known_not_sent",
    }
    assert of_kind(trail, ClosureEntry) == []
    assert trail.state.value == "active"


# --- 14. decisions and interfaces ---------------------------------------------------------------


def test_every_kind_of_decision_is_recorded_with_its_stored_channel(w: World) -> None:
    """*Catches: an overclaimed interface; invented decisions.* `cli` stays `cli` (the terminal
    and the app cannot be told apart); automatic and direct actions get a derived entry and no
    stored decision; a hash that differs from the action's is flagged."""
    add_action(w, "act_a", state="ready", mode="exact", origin="worker", minutes=1)
    add_decision(w, "act_a", channel="owner_chat")
    add_action(w, "act_b", state="ready", mode="exact", origin="worker", minutes=2)
    add_decision(w, "act_b", channel="cli")
    add_action(w, "act_c", state="denied", mode="exact", origin="worker", minutes=3)
    add_decision(w, "act_c", decision="deny", payload_hash=None, channel="owner_chat")
    add_action(w, "act_d", state="ready", mode="exact", origin="worker", minutes=4)
    add_decision(w, "act_d", payload_hash="sha256:" + "ee" * 32)  # not the action's hash
    for number, outcome in enumerate(("approved", "declined", "expired", "superseded")):
        action = f"act_t{number}"
        add_action(
            w,
            action,
            capability="calendar_move_event",
            template=None,
            state="ready",
            mode="confirm_token",
            origin="owner_chat",
            minutes=5,
        )
        add_token(w, action, outcome, token=str(number))
    add_action(
        w,
        "act_pending_token",
        capability="calendar_move_event",
        template=None,
        mode="confirm_token",
        origin="owner_chat",
        minutes=5,
    )
    add_token(w, "act_pending_token", None, token="f")  # not consumed: no decision yet
    add_action(w, "act_r", state="awaiting_approval", mode="exact", origin="worker", minutes=6)
    add_reissue(w, "act_r")
    add_action(w, "act_auto", mode="automatic", minutes=7)
    add_action(
        w,
        "act_direct",
        capability="calendar_create_event",
        template=None,
        mode="direct",
        origin="owner_chat",
        minutes=8,
        state="confirmed",
    )

    decisions = {(d.action_id, d.how): d for d in of_kind(trail_of(w), DecisionEntry)}

    assert decisions[("act_a", DecisionHow.APPROVED)].channel is TrustedChannel.OWNER_CHAT
    assert decisions[("act_b", DecisionHow.APPROVED)].channel is TrustedChannel.CLI
    assert decisions[("act_c", DecisionHow.DENIED)].for_this_payload is None
    assert decisions[("act_d", DecisionHow.APPROVED)].for_this_payload is False
    assert decisions[("act_a", DecisionHow.APPROVED)].for_this_payload is True
    for number, how in enumerate(
        (DecisionHow.CONFIRMED, DecisionHow.DECLINED, DecisionHow.EXPIRED, DecisionHow.SUPERSEDED)
    ):
        assert (f"act_t{number}", how) in decisions
    assert not any(action == "act_pending_token" for action, _ in decisions)
    assert decisions[("act_r", DecisionHow.REISSUED)].channel is TrustedChannel.CLI
    assert decisions[("act_auto", DecisionHow.AUTOMATIC)].channel is None
    assert decisions[("act_direct", DecisionHow.DIRECT)].channel is None
    # no invented row: only approvals that exist in the table
    assert ("act_auto", DecisionHow.APPROVED) not in decisions


# --- 16 to 20. closure and cancellation ---------------------------------------------------------


def test_closed_on_a_receipt_names_the_action_capability_and_phase(w: World) -> None:
    """*Catches: a closure with no proof shown.*"""
    add_action(
        w,
        "act_move",
        capability="calendar_move_event",
        template=None,
        state="confirmed",
        mode="exact",
        origin="worker",
        minutes=1,
    )
    add_receipt(w, "rcpt_1", "act_move", phase="domain_completed")
    close_with_receipt(w, "rcpt_1", minutes=20)

    trail = trail_of(w)

    closing = of_kind(trail, ClosureEntry)
    assert len(closing) == 1
    assert (closing[0].how, closing[0].action_id, closing[0].phase) == (
        ClosureHow.RECEIPT,
        "act_move",
        "domain_completed",
    )
    last = of_kind(trail, RevisionEntry)[-1]
    assert last.actor is Actor.RECEIPT and last.to_state.value == "closed"
    assert [r.phase for r in of_kind(trail, ReceiptEntry)] == ["domain_completed"]


def test_closed_by_the_owner_never_shows_the_transport_key(w: World) -> None:
    """*Catches: the owner's word shown as a provider receipt, or a transport key leaked.*"""
    key = f"{OWNER_DONE_RECEIPT_PREFIX}tg_message_99"
    add_revision(w, 2, "closed", "owner_completed", from_state="active", minutes=20)
    set_obligation(w, state="closed", revision=2, receipt_id=key)

    trail = trail_of(w)

    closing = of_kind(trail, ClosureEntry)[0]
    assert closing.how is ClosureHow.OWNER and closing.action_id is None
    assert of_kind(trail, RevisionEntry)[-1].actor is Actor.OWNER
    assert "tg_message_99" not in repr(trail)


def test_a_receipt_id_that_is_neither_is_unreadable_never_receipt_or_owner(w: World) -> None:
    """*Catches: a guessed closure.*"""
    add_revision(w, 2, "closed", "receipt_verified", from_state="active", minutes=20)
    set_obligation(w, state="closed", revision=2, receipt_id="rcpt_nobody_knows")

    assert of_kind(trail_of(w), ClosureEntry)[0].how is ClosureHow.UNREADABLE


def test_a_cancel_from_a_contact_is_the_sources_never_the_owners(w: World) -> None:
    """*Catches: every cancel shown as the owner's.* The real service applies a cancel window of
    the family chat; its link author is not stored, so the trail says "not recorded"."""
    cancel_obligation(w)

    trail = trail_of(w)

    cancel_links = [x for x in of_kind(trail, LinkEntry) if x.intent.value == "cancel"]
    assert len(cancel_links) == 1 and cancel_links[0].outcome.value == "cancelled"
    assert cancel_links[0].author is None
    last = of_kind(trail, RevisionEntry)[-1]
    assert last.to_state.value == "cancelled" and last.actor is Actor.SOURCE
    assert last.from_message is True
    assert of_kind(trail, ClosureEntry)[0].how is ClosureHow.SOURCE
    sources = {s.ident for s in of_kind(trail, SourceEntry)}
    assert sources  # the quoted message is there to see
    assert all(
        s.interface is None and not s.from_owner_account for s in of_kind(trail, SourceEntry)
    )


def test_a_task_the_owner_dismissed_reads_as_the_owners(w: World) -> None:
    add_revision(w, 2, "cancelled", "owner_dismissed", from_state="active", minutes=10)
    set_obligation(w, state="cancelled", revision=2)

    trail = trail_of(w)

    assert of_kind(trail, RevisionEntry)[-1].actor is Actor.OWNER
    assert of_kind(trail, ClosureEntry)[0].how is ClosureHow.OWNER


def test_set_aside_by_john_is_the_sweep_and_a_later_message_reopens(w: World) -> None:
    """*Catches: a sweep shown as the owner's word.*"""
    add_revision(w, 2, "cancelled", "expired_unanswered", from_state="active", minutes=10)
    add_revision(w, 3, "active", "reopened", from_state="cancelled", window_id="win_9", minutes=20)
    add_link(w, "win_9", outcome="reopened", revision=3, minutes=20)
    set_obligation(w, state="active", revision=3)

    trail = trail_of(w)

    revisions = {r.revision: r for r in of_kind(trail, RevisionEntry)}
    assert revisions[2].actor is Actor.SWEEP and revisions[3].actor is Actor.SOURCE
    assert any(x.outcome.value == "reopened" for x in of_kind(trail, LinkEntry))
    assert of_kind(trail, ClosureEntry) == []  # open again: nothing closed it


# --- 21. steps by origin ------------------------------------------------------------------------


def test_steps_keep_their_origin_and_a_changed_step_shows_when(w: World) -> None:
    """*Catches: a planner step shown as the owner's, or a step history invented.*"""
    clear_steps(w)
    add_step(w, 1, "check_calendar", "template", minutes=1)
    add_step(w, 2, "research", "planner", revision=2, minutes=50)
    add_step(w, 3, "custom", "owner", label="Ask Sam about the dates", minutes=60)
    add_step(w, 4, "decide", "template", state="done", minutes=1, updated_minutes=90)

    trail = trail_of(w)

    steps = {s.ordinal: s for s in of_kind(trail, StepEntry)}
    assert steps[1].origin.value == "template" and steps[1].changed_at is None
    assert steps[2].origin.value == "planner" and steps[2].added_in == 2
    assert steps[3].origin.value == "owner" and steps[3].label == "Ask Sam about the dates"
    assert steps[4].state.value == "done" and steps[4].changed_at == at(90)
    assert "step_history" in trail.not_recorded


def test_minimal_replies_hide_the_owners_step_text(w: World) -> None:
    clear_steps(w)
    add_step(w, 1, "custom", "owner", label="Ask Sam about the dates", minutes=1)
    step = of_kind(trail_of(w, minimal=True), StepEntry)[0]
    assert step.label is None and step.label_erased is False


# --- 22. reminder kinds -------------------------------------------------------------------------


def test_reminders_are_classified_by_the_owners_key_prefixes_with_their_states(w: World) -> None:
    """*Catches: re-spelled prefixes drifting from TV2-a.* The unit test pins the constants."""
    run_sql(w, "DELETE FROM jobs WHERE obligation_id = ?", w.obligation_id)  # the derived one
    add_reminder_job(w, "sha256:" + "d1" * 32, state="succeeded", minutes=1)
    add_reminder_job(w, f"{SNOOZE_KEY_PREFIX}{w.obligation_id}:r1", state="pending", minutes=2)
    add_reminder_job(w, f"{REMIND_KEY_PREFIX}{w.obligation_id}:r1", state="cancelled", minutes=3)
    add_reminder_job(w, f"{FOLLOW_UP_KEY_PREFIX}{w.obligation_id}:r1", state="failed", minutes=4)
    add_reminder_job(w, "sha256:" + "d2" * 32, state="leased", minutes=5)

    found = [(r.reminder, r.state) for r in of_kind(trail_of(w), ReminderEntry)]

    assert found == [
        (ReminderKind.DERIVED, ReminderState.DONE),
        (ReminderKind.SNOOZE, ReminderState.PENDING),
        (ReminderKind.REMIND, ReminderState.CANCELLED),
        (ReminderKind.FOLLOW_UP, ReminderState.HELD),
        (ReminderKind.DERIVED, ReminderState.PENDING),
    ]


# --- 23 and 28. size, caps and honesty ----------------------------------------------------------


def populate(w: World, revisions: int, links: int, runs: int, actions: int) -> None:
    """Many rows by direct insert (one transaction each table)."""
    stamp = lambda minutes: at(minutes).strftime("%Y-%m-%dT%H:%M:%S.000000Z")  # noqa: E731
    oid = w.obligation_id
    many(
        w,
        "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state, to_state,"
        " reason, window_id, evidence_json, recorded_at) VALUES (?, ?, ?, 'active', 'active',"
        " 'revised', NULL, '[]', ?)",
        [(OWNER, oid, n, stamp(n)) for n in range(2, revisions + 2)],
    )
    set_obligation(w, revision=revisions + 1)
    many(
        w,
        "INSERT OR IGNORE INTO conversation_windows (window_id, owner_id, connection_id,"
        " resource_id, state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
        " VALUES (?, ?, 'conn_family_chat', 'chat_family', 'closed', ?, ?, 10, ?, 'quiet')",
        [(f"win_x{n}", OWNER, stamp(0), stamp(0), stamp(0)) for n in range(links)],
    )
    many(
        w,
        "INSERT INTO obligation_links (owner_id, window_id, intent, outcome, obligation_id,"
        " revision, recorded_at) VALUES (?, ?, 'upsert', 'linked', ?, 1, ?)",
        [(OWNER, f"win_x{n}", oid, stamp(1000 + n)) for n in range(links)],
    )
    for n in range(runs):
        add_run(
            w,
            f"run_bulk_{n}",
            "plan-v1",
            stage=plan_stage(oid, 1 + n % 5),
            minutes=3000 + n,
            calls=1,
            seconds=2,
        )
    for n in range(actions):
        add_action(w, f"act_bulk_{n}", task_ref=oid, minutes=4000 + n)


def test_a_few_hundred_events_are_all_kept_when_they_fit_the_view_model_cap(w: World) -> None:
    populate(w, revisions=150, links=150, runs=30, actions=10)

    trail = trail_of(w)

    assert trail.complete is True and trail.omitted == 0
    assert len(of_kind(trail, RevisionEntry)) == 151  # the first revision and 150 more
    assert len(of_kind(trail, LinkEntry)) == 151  # the world's own link and 150 more
    assert len(of_kind(trail, RunEntry)) == 30
    assert len(of_kind(trail, ActionEntry)) == 10


def test_over_the_view_cap_the_head_and_the_newest_are_kept_with_an_exact_count(
    w: World,
) -> None:
    """200 revisions, 200 links, 30 runs and 10 actions are 440 entries: more than the 400 the
    view model keeps (the brief's item 23 numbers overshoot decision D6's own cap). *Catches: a
    dishonest count.*"""
    populate(w, revisions=200, links=200, runs=30, actions=10)

    everything = trail_of(w, max_entries=10_000)
    capped = trail_of(w)

    assert everything.omitted == 0 and everything.complete is True
    assert len(capped.entries) == 400
    assert capped.omitted == len(everything.entries) - 400
    assert capped.entries[:10] == everything.entries[:10]
    assert capped.entries[10:] == everything.entries[-390:]


def test_a_table_past_the_read_cap_marks_the_trail_incomplete(w: World) -> None:
    """*Catches: an overclaimed count after the read stopped.* With a small read cap, 51
    revisions read newest-first plus the first one; the count of what was not read is exact and
    `complete` is False."""
    populate(w, revisions=50, links=0, runs=0, actions=0)  # revisions 1..51

    trail = trail_of(w, read_cap=40)

    revisions = of_kind(trail, RevisionEntry)
    assert trail.complete is False
    assert len(revisions) == 40
    assert min(r.revision for r in revisions) == 1  # the first revision is always read
    assert max(r.revision for r in revisions) == 51
    assert trail.omitted == 51 - 40


def test_the_first_evidence_ref_is_always_read_even_over_the_cap(w: World) -> None:
    refs = []
    for n in range(1, 6):
        run_sql(
            w,
            "INSERT OR IGNORE INTO source_events (event_id, owner_id, connection_id,"
            " connection_generation, provider_id, revision, revision_authority, event_kind,"
            " provider_principal, resource_id, anchor_json, observed_at, content_hash,"
            " retention) SELECT ?, owner_id, connection_id, connection_generation, ?, '1',"
            " revision_authority, event_kind, provider_principal, resource_id, anchor_json,"
            " observed_at, content_hash, retention FROM source_events WHERE event_id = 'evt_1'",
            f"evt_more_{n}",
            f"msg_more_{n}",
        )
        refs.append(
            {
                "source_event_id": f"evt_more_{n}",
                "revision": "1",
                "provider_id": f"msg_more_{n}",
                "span_start": 0,
                "span_end": 5,
                "observed_at": "2026-10-24T17:05:00.000000Z",
                "url": None,
            }
        )
    with w.store.db.reader() as conn:
        original = json.loads(
            conn.execute(
                "SELECT evidence_json FROM obligations WHERE obligation_id = ?",
                (w.obligation_id,),
            ).fetchone()[0]
        )
    set_obligation(w, evidence_json=json.dumps(original + refs))

    trail = trail_of(w, read_cap=3)

    sources = of_kind(trail, SourceEntry)
    assert len(sources) == 3 and any(s.ident == "evt_1" for s in sources)
    assert trail.complete is False and trail.omitted >= 3


# --- 29. named gaps -----------------------------------------------------------------------------


def test_every_trail_names_the_four_roles_with_no_run_record_and_no_run_has_one(w: World) -> None:
    """*Catches: invented runs, or a silent omission.* A briefing notice about the task is an
    action entry only."""
    add_action(w, "act_brief", template="briefing_item", task_ref=w.obligation_id, minutes=5)
    add_run(w, "run_t", "triage-v1.3", window_id="win_1", minutes=1)

    trail = trail_of(w)

    assert [(g.role, g.reason) for g in trail.gaps] == [
        ("chat", "no_run_record"),
        ("owner_facts", "no_run_record"),
        ("skill_learner", "no_run_record"),
        ("briefer", "no_run_record"),
    ]
    assert {r.role for r in of_kind(trail, RunEntry)} <= {"triage", "specialist", "planner"}
    notice = of_kind(trail, ActionEntry)[0]
    assert notice.notice == "follow_up"
    assert set(trail.not_recorded) == {"link_author", "step_history", "edit_interface"}


def test_a_new_task_with_nothing_else_still_has_the_gaps(w: World) -> None:
    assert len(trail_of(w).gaps) == 4


# --- chat replies and interfaces ----------------------------------------------------------------


def test_a_reply_that_cited_the_task_is_listed_with_its_questions_interface(w: World) -> None:
    add_reply_citing(
        w, (f"obligation:{w.obligation_id}",), chat_id="john-cli", provider_message_id="cli_1"
    )
    add_reply_citing(
        w, (f"obligation:{w.obligation_id}",), chat_id="john-app", provider_message_id="app_1"
    )
    add_reply_citing(w, (f"obligation:{w.obligation_id}",), provider_message_id="tg_1")
    add_reply_citing(w, ("obligation:obl_someone_else",), provider_message_id="tg_other")

    replies = of_kind(trail_of(w), ChatReplyEntry)

    assert sorted(r.interface.value for r in replies) == ["app", "telegram", "terminal"]


def test_the_owners_own_message_names_its_interface(w: World) -> None:
    """*Catches: every owner message labelled Telegram.*"""
    from pa.core.models import EvidenceRef
    from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID

    refs: list[dict[str, object]] = []
    for number, chat in enumerate(("chat_owner_control", CLI_CHAT_ID, APP_CHAT_ID)):
        event = f"evt_owner_{number}"
        run_sql(
            w,
            "INSERT INTO source_events (event_id, owner_id, connection_id,"
            " connection_generation, provider_id, revision, revision_authority, event_kind,"
            " provider_principal, resource_id, anchor_json, observed_at, content_hash, retention)"
            " SELECT ?, owner_id, connection_id, connection_generation, ?, '1',"
            " revision_authority, event_kind, provider_principal, ?, anchor_json, observed_at,"
            " content_hash, retention FROM source_events WHERE event_id = 'evt_1'",
            event,
            f"owner_command:task:{number}",
            chat,
        )
        refs.append(
            json.loads(
                EvidenceRef(
                    source_event_id=event,  # pyright: ignore[reportArgumentType] - an EventId is a str
                    revision="1",
                    provider_id=f"owner_command:task:{number}",
                    span_start=0,
                    span_end=5,
                    observed_at=T0,
                ).model_dump_json()
            )
        )
    set_obligation(w, evidence_json=json.dumps(refs))

    sources = {s.ident: s for s in of_kind(trail_of(w), SourceEntry)}

    assert sources["evt_owner_0"].interface is OwnerInterface.TELEGRAM
    assert sources["evt_owner_1"].interface is OwnerInterface.TERMINAL
    assert sources["evt_owner_2"].interface is OwnerInterface.APP


# --- review fixes -------------------------------------------------------------------------------

# A statement that selects a message body (`SELECT body` or `SELECT b.body`, the event-keyed form).
BODY_SELECT = r"\bSELECT\s+(?:b\.)?body\b"


def test_a_minimal_build_decides_from_stored_facts_and_reads_no_body(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """*Catches: a body read for a build that shows no words.* A minimal build runs no statement
    that selects `body` and never calls `validate_evidence`; a full build still quotes."""
    import pa.obligations.trail as module

    statements, _ = trace_readers(monkeypatch)
    real = module.validate_evidence
    calls: list[int] = []

    def counting(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return real(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(module, "validate_evidence", counting)

    minimal = trail_of(w, minimal=True)

    reads_body = [x for x in statements if re.search(BODY_SELECT, x, re.IGNORECASE)]
    assert reads_body == [] and calls == []
    source = of_kind(minimal, SourceEntry)[0]
    assert source.text.value == "kept" and source.quote is None

    full = trail_of(w, minimal=False)

    assert calls and any(re.search(BODY_SELECT, x, re.IGNORECASE) for x in statements)
    assert of_kind(full, SourceEntry)[0].quote == "Synth"


def test_the_attempt_window_that_misses_revision_one_makes_the_trail_incomplete(w: World) -> None:
    """*Catches: a claim of completeness after the walk over revisions stopped short.*"""
    set_obligation(w, revision=60)

    short = trail_of(w, read_cap=10)
    whole = trail_of(w)

    assert short.complete is False and short.omitted >= 50
    assert whole.complete is True and whole.omitted == 0
