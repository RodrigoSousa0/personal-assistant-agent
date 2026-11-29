"""Synthetic rows for the follow-through trail tests (H4a).

The D6 world gives one owner, one travel obligation with an evidence message, and the services.
The trail reads many tables, so these helpers insert rows directly and keep the stored shapes the
real writers produce; the real services are used where the test is about their behaviour. Marker
strings are planted in every column the trail must never select, so an absence assertion is
evidence and not a coincidence. Every name, handle and text is synthetic.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pa.core.ids import OwnerId
from pa.core.models import ObligationState
from pa.db.codec import to_text
from pa.db.runs import episode_id_for_key
from tests.integration.d6_support import OWNER, T0, World

# Planted in columns the trail must never select. None of them may reach any form.
SECRET_RUN_OUTPUT = "RUN-OUTPUT-SECRET-7f3a"  # pragma: allowlist secret
SECRET_FAILURE = "FAILURE-MESSAGE-SECRET-91bc"  # pragma: allowlist secret
SECRET_PAYLOAD = "PAYLOAD-BODY-SECRET-44de"  # pragma: allowlist secret
SECRET_PREVIEW = "PREVIEW-SECRET-03aa"  # pragma: allowlist secret
SECRET_NONCE_HASH = "sha256:" + "5e" * 32  # pragma: allowlist secret
SECRET_TOKEN_HASH = "sha256:" + "7b" * 32  # pragma: allowlist secret
SECRET_REPLACED_NONCE = "sha256:" + "9d" * 32  # pragma: allowlist secret
SECRET_CLAIM = "CLAIM-TOKEN-SECRET-52f1"  # pragma: allowlist secret
SECRET_PROVIDER_REF = "PROVIDER-REF-SECRET-18c2"  # pragma: allowlist secret
SECRET_REPLY = "REPLY-TEXT-SECRET-6a90"  # pragma: allowlist secret
FULL_HASH = "sha256:" + "ab12" * 16

SECRETS = (
    SECRET_RUN_OUTPUT,
    SECRET_FAILURE,
    SECRET_PAYLOAD,
    SECRET_PREVIEW,
    SECRET_NONCE_HASH,
    SECRET_TOKEN_HASH,
    SECRET_REPLACED_NONCE,
    SECRET_CLAIM,
    SECRET_PROVIDER_REF,
    SECRET_REPLY,
    FULL_HASH,
    FULL_HASH.removeprefix("sha256:"),
)


def at(minutes: float = 0, *, base: datetime = T0) -> datetime:
    """`minutes` after the world's first message (24 Oct 2026, 17:05Z)."""
    return base + timedelta(minutes=minutes)


def run_sql(w: World, sql: str, *args: Any) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(sql, args)


def many(w: World, sql: str, rows: list[tuple[Any, ...]]) -> None:
    with w.store.writer.transaction() as conn:
        conn.executemany(sql, rows)


# --- windows, links, revisions ------------------------------------------------------------------


def add_window(
    w: World, window_id: str, *, owner: OwnerId = OWNER, conn_id: str | None = None
) -> None:
    from tests.integration.d6_support import FAMILY, SOURCE_CONN

    run_sql(
        w,
        "INSERT OR IGNORE INTO conversation_windows (window_id, owner_id, connection_id,"
        " resource_id, state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
        " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
        window_id,
        owner,
        conn_id or SOURCE_CONN,
        FAMILY,
        to_text(T0),
        to_text(T0),
        to_text(T0),
    )


def add_link(
    w: World,
    window_id: str,
    *,
    outcome: str = "linked",
    intent: str = "upsert",
    revision: int = 1,
    minutes: float = 0,
    obligation_id: str | None = None,
) -> None:
    add_window(w, window_id)
    run_sql(
        w,
        "INSERT OR REPLACE INTO obligation_links (owner_id, window_id, intent, outcome,"
        " obligation_id, revision, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        OWNER,
        window_id,
        intent,
        outcome,
        obligation_id or w.obligation_id,
        revision,
        to_text(at(minutes)),
    )


def add_revision(
    w: World,
    revision: int,
    to_state: str,
    reason: str,
    *,
    from_state: str | None = None,
    window_id: str | None = None,
    minutes: float = 0,
    evidence: list[dict[str, Any]] | None = None,
    obligation_id: str | None = None,
) -> None:
    if window_id is not None:
        add_window(w, window_id)
    run_sql(
        w,
        "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state, to_state,"
        " reason, window_id, evidence_json, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        OWNER,
        obligation_id or w.obligation_id,
        revision,
        from_state,
        to_state,
        reason,
        window_id,
        json.dumps(evidence or []),
        to_text(at(minutes)),
    )


def set_obligation(w: World, **columns: Any) -> None:
    """Change columns of the world's obligation row directly (state, revision, receipt_id)."""
    sets = ", ".join(f"{name} = ?" for name in columns)
    run_sql(
        w,
        f"UPDATE obligations SET {sets} WHERE owner_id = ? AND obligation_id = ?",  # noqa: S608 - names come from the test
        *columns.values(),
        OWNER,
        w.obligation_id,
    )


def close_with_receipt(w: World, receipt_id: str, *, minutes: float = 30) -> None:
    rev = 2
    add_revision(
        w, rev, "closed", "receipt_verified", from_state="active", minutes=minutes, window_id=None
    )
    set_obligation(w, state=ObligationState.CLOSED.value, revision=rev, receipt_id=receipt_id)


# --- runs ---------------------------------------------------------------------------------------


def add_episode(
    w: World,
    episode_id: str,
    *,
    calls_used: int = 4,
    max_calls: int = 8,
    active_ms: int = 31000,
    max_ms: int = 120000,
    owner: OwnerId = OWNER,
) -> None:
    run_sql(
        w,
        "INSERT OR IGNORE INTO episodes (episode_id, owner_id, max_calls, max_active_ms,"
        " max_repairs, calls_used, active_ms_used, repairs_used, cancelled, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, 2, ?, ?, 0, 0, ?, ?)",
        episode_id,
        owner,
        max_calls,
        max_ms,
        calls_used,
        active_ms,
        to_text(T0),
        to_text(T0),
    )


def add_run(
    w: World,
    run_id: str,
    label: str,
    *,
    episode_id: str | None = None,
    window_id: str | None = None,
    stage: str | None = None,
    status: str = "completed",
    failure: str | None = None,
    calls: int = 4,
    minutes: float = 0,
    seconds: int = 31,
    owner: OwnerId = OWNER,
    model: str = "pa-qwen3.5-4b:8k",
) -> str:
    """One `runs` row, with its episode. A completed run has no failure and no stage, as the
    preparation writes it. Returns the episode ID."""
    episode = episode_id or f"episode_{run_id}"
    add_episode(w, episode, calls_used=calls, owner=owner)
    if window_id is not None:
        add_window(w, window_id, owner=owner, conn_id=None)
    started = at(minutes)
    run_sql(
        w,
        "INSERT INTO runs (run_id, owner_id, episode_id, job_id, window_id, status, model_id,"
        " prompt_version, model_calls, started_at, ended_at, failure_category, failure_message,"
        " failure_stage, output_json) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        run_id,
        owner,
        episode,
        window_id,
        status,
        model,
        label,
        calls,
        to_text(started),
        to_text(started + timedelta(seconds=seconds)),
        failure,
        SECRET_FAILURE if failure else None,
        stage,
        json.dumps({"secret": SECRET_RUN_OUTPUT}),
    )
    return episode


def episode_of(key: str) -> str:
    return str(episode_id_for_key(key))


def add_claim(w: World, request_key: str, *, owner: OwnerId = OWNER) -> str:
    """A specialist claim for `request_key`, in the episode that key maps to."""
    episode = episode_of(request_key)
    add_episode(w, episode, owner=owner)
    run_sql(
        w,
        "INSERT OR IGNORE INTO specialist_runs (owner_id, request_key, request_hash, episode_id,"
        " owner_epoch, state, output_json) VALUES (?, ?, 'sha256:x', ?, 0, 'pending', NULL)",
        owner,
        request_key,
        episode,
    )
    return episode


def add_preparation(
    w: World, proposal_id: str, revision: int, *, state: str = "ready", minutes: float = 0
) -> None:
    run_sql(
        w,
        "INSERT INTO preparations (proposal_id, owner_id, request_key, obligation_id,"
        " obligation_revision, owner_epoch, payload_hash, payload_json, state, created_at)"
        " VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
        proposal_id,
        OWNER,
        f"prepkey-{proposal_id}",
        w.obligation_id,
        revision,
        FULL_HASH,
        json.dumps({"secret": SECRET_PAYLOAD}) if state == "ready" else None,
        state,
        to_text(at(minutes)),
    )


# --- steps and reminders ------------------------------------------------------------------------


def clear_steps(w: World) -> None:
    """The world's obligation starts with the travel template's five steps; a test that wants
    to control the steps removes them first."""
    run_sql(w, "DELETE FROM obligation_steps WHERE owner_id = ?", OWNER)


def add_step(
    w: World,
    ordinal: int,
    kind: str,
    origin: str,
    *,
    state: str = "todo",
    label: str | None = None,
    revision: int = 1,
    minutes: float = 0,
    updated_minutes: float | None = None,
) -> None:
    created = at(minutes)
    updated = at(updated_minutes if updated_minutes is not None else minutes)
    run_sql(
        w,
        "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind, label,"
        " due_offset_days, state, origin, obligation_revision, revision, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, 1, ?, ?)",
        f"step_{w.obligation_id}_{ordinal}",
        OWNER,
        w.obligation_id,
        ordinal,
        kind,
        label,
        state,
        origin,
        revision,
        to_text(created),
        to_text(updated),
    )


def add_reminder_job(
    w: World,
    key: str,
    *,
    state: str = "pending",
    revision: int = 1,
    run_minutes: float = 60,
    minutes: float = 0,
    obligation_id: str | None = None,
) -> None:
    leased = state == "leased"
    run_sql(
        w,
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, attempt,"
        " obligation_id, obligation_revision, created_at, lease_owner, lease_until)"
        " VALUES (?, ?, 'obligation_reminder', ?, ?, ?, 0, ?, ?, ?, ?, ?)",
        f"job_{abs(hash(key)) % 10**9}",
        OWNER,
        key,
        to_text(at(run_minutes)),
        state,
        obligation_id or w.obligation_id,
        revision,
        to_text(at(minutes)),
        "worker_1" if leased else None,
        to_text(at(minutes + 5)) if leased else None,
    )


# --- actions and their ledger -------------------------------------------------------------------


def add_action(
    w: World,
    action_id: str,
    *,
    capability: str = "notify_owner",
    template: str | None = "prepared",
    state: str = "confirmed",
    mode: str = "automatic",
    origin: str = "notification",
    redacted: bool = False,
    minutes: float = 0,
    pinned: bool = True,
    task_ref: str | None = None,
    revision: int = 1,
    payload_hash: str = FULL_HASH,
    owner: OwnerId = OWNER,
    cancel_reason: str | None = None,
) -> None:
    payload = json.dumps(
        {"arguments": {"template": template, "text": SECRET_PAYLOAD}, "target": "chat_secret"}
    )
    created = at(minutes)
    awaiting = state == "awaiting_approval"
    owner_turn = mode in ("direct", "confirm_token")
    run_sql(
        w,
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, obligation_id, obligation_revision,"
        " state, nonce_hash, attempts, redacted, created_at, expires_at, updated_at,"
        " cancel_reason, origin, turn_id, tainted, has_other_attendees, approval_mode, task_ref)"
        " VALUES (?, ?, ?, 1, 1, 3, ?, 1, ?, ?, ?, '[]', ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 0,"
        " 0, ?, ?)",
        owner,
        action_id,
        capability,
        "sha256:" + format(abs(hash(action_id)) % 16**8, "08x") * 8,
        payload_hash,
        None if redacted else payload,
        None if redacted else SECRET_PREVIEW,
        w.obligation_id if pinned else None,
        revision if pinned else None,
        state,
        SECRET_NONCE_HASH if awaiting else None,
        1 if redacted else 0,
        to_text(created),
        to_text(created + timedelta(days=1)),
        to_text(created),
        cancel_reason,
        "owner_chat" if owner_turn else origin,
        "turn_1" if owner_turn else None,
        mode,
        task_ref,
    )


def add_decision(
    w: World,
    action_id: str,
    *,
    decision: str = "approve",
    channel: str = "owner_chat",
    payload_hash: str | None = FULL_HASH,
    minutes: float = 1,
) -> None:
    run_sql(
        w,
        "INSERT INTO approval_decisions (owner_id, action_id, decision, channel,"
        " provider_message_id, payload_hash, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        OWNER,
        action_id,
        decision,
        channel,
        f"pm_{action_id}",
        payload_hash,
        to_text(at(minutes)),
    )


def add_token(
    w: World,
    action_id: str,
    outcome: str | None,
    *,
    channel: str = "owner_chat",
    token: str = "a",  # noqa: S107 - a fixture digit, not a secret
    payload_hash: str = FULL_HASH,
    minutes: float = 1,
) -> None:
    run_sql(
        w,
        "INSERT INTO confirmation_tokens (token_hash, owner_id, action_id, payload_hash, channel,"
        " issued_at, expires_at, consumed_at, outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        "sha256:" + token * 64,
        OWNER,
        action_id,
        payload_hash,
        channel,
        to_text(at(minutes - 0.5)),
        to_text(at(minutes + 10)),
        None if outcome is None else to_text(at(minutes)),
        outcome,
    )


def add_reissue(w: World, action_id: str, *, minutes: float = 2) -> None:
    run_sql(
        w,
        "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
        " new_expires_at, reissued_at) VALUES (?, ?, 'cli', ?, ?, ?)",
        OWNER,
        action_id,
        SECRET_REPLACED_NONCE,
        to_text(at(minutes + 60)),
        to_text(at(minutes)),
    )


def add_attempt(
    w: World,
    action_id: str,
    attempt: int,
    outcome: str | None,
    *,
    minutes: float = 3,
) -> None:
    failure = {"known_not_sent": "known_not_sent", "unknown": "unknown_after_dispatch"}.get(
        outcome or ""
    )
    run_sql(
        w,
        "INSERT INTO dispatch_attempts (owner_id, action_id, attempt, claim_token, claimed_at,"
        " outcome, provider_reference, failure_category, finished_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        OWNER,
        action_id,
        attempt,
        f"{SECRET_CLAIM}-{action_id}-{attempt}",
        to_text(at(minutes)),
        outcome,
        SECRET_PROVIDER_REF if outcome == "confirmed" else None,
        failure,
        None if outcome is None else to_text(at(minutes + 0.1)),
    )


def add_receipt(
    w: World,
    receipt_id: str,
    action_id: str,
    *,
    capability: str = "calendar_move_event",
    phase: str = "domain_completed",
    minutes: float = 4,
) -> None:
    run_sql(
        w,
        "INSERT INTO action_receipts (receipt_id, owner_id, action_id, payload_hash, capability,"
        " phase, origin, provider_reference, verifier, observed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 'action_caused', ?, 'calendar_readback', ?)",
        receipt_id,
        OWNER,
        action_id,
        FULL_HASH,
        capability,
        phase,
        SECRET_PROVIDER_REF,
        to_text(at(minutes)),
    )


# --- conversation turns -------------------------------------------------------------------------


def add_reply_citing(
    w: World,
    refs: tuple[str, ...],
    *,
    chat_id: str = "chat_owner_control",
    provider_message_id: str = "tg_q1",
    owner: OwnerId = OWNER,
    connection_id: str | None = None,
) -> int:
    """An owner question and John's reply that cites `refs`. Returns the reply's sequence."""
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
    from pa.memory.conversation import ConversationLog
    from tests.integration.d6_support import CONTROL_CONN

    log = ConversationLog(w.store, w.clock)
    ctx = issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    question = log.record_owner_message(
        ctx,
        connection_id=connection_id or CONTROL_CONN,
        chat_id=chat_id,
        provider_message_id=provider_message_id,
        text="Synthetic question about the trip",
    )
    reply = log.record_reply(ctx, question, SECRET_REPLY, cited=refs)
    assert reply is not None
    return reply.seq


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# --- source events and citations ----------------------------------------------------------------


def add_event(
    w: World,
    event_id: str,
    body: str,
    *,
    provider_id: str | None = None,
    resource_id: str = "chat_family",
    connection_id: str = "conn_family_chat",
    zone: str | None = "Europe/Brussels",
    sent: datetime = T0,
    observed: datetime = T0,
    from_me: bool = False,
    forwarded: bool = False,
) -> str:
    """One retained message with its body. Returns the provider ID."""
    from pa.core.canonical import content_hash
    from pa.core.ids import ConnectionId, EventId
    from pa.core.models import (
        AnchorProvenance,
        EventKind,
        RevisionAuthority,
        SourceEvent,
        TemporalAnchor,
        TemporalPrecision,
    )

    provider = provider_id or f"msg_{event_id}"
    w.store.events.record_source_event(
        w.ctx,
        SourceEvent(
            event_id=EventId(event_id),
            owner_id=OWNER,
            connection_id=ConnectionId(connection_id),
            connection_generation=1,
            provider_id=provider,
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id=resource_id,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=sent,
                zone=zone,
            ),
            observed_at=observed,
            content_hash=content_hash(body),
            from_me=from_me,
            forwarded=forwarded,
        ),
        body,
    )
    return provider


def ref(
    event_id: str, provider_id: str, *, end: int = 9, observed: datetime = T0
) -> dict[str, Any]:
    """An evidence reference as the obligation stores it."""
    return {
        "source_event_id": event_id,
        "revision": "1",
        "provider_id": provider_id,
        "span_start": 0,
        "span_end": end,
        "observed_at": to_text(observed),
        "url": None,
    }


def cite(w: World, *refs: dict[str, Any]) -> None:
    """Make the world's obligation cite exactly `refs`."""
    set_obligation(w, evidence_json=json.dumps(list(refs)))


# --- the flagship task --------------------------------------------------------------------------


def build_flagship(w: World) -> tuple[str, str]:
    """The Christmas trip: a message became the task (the world), a triage run read it, a
    preparation (completed, so it has no stage) and a planner run worked on it, a `prepared`
    notice went out, a calendar move was proposed in exact mode, approved from Telegram,
    dispatched, verified by a read-back receipt, and the task closed on that receipt.

    Returns the move's action ID and its full payload hash."""
    from pa.obligations.trail import plan_stage, request_key
    from tests.integration.d6_support import approve, propose_move

    oid = w.obligation_id
    add_run(w, "run_triage", "triage-v1.3", window_id="win_1", minutes=1, calls=1, seconds=2)
    episode = add_claim(w, request_key(oid, 1, 1))
    add_run(w, "run_prepare", "prepare-v1", episode_id=episode, minutes=5, calls=4, seconds=31)
    add_preparation(w, "prop_1", 1, minutes=6)
    add_run(w, "run_plan", "plan-v1", stage=plan_stage(oid, 1), minutes=7, calls=1, seconds=3)
    add_action(w, "act_notice", template="prepared", mode="automatic", minutes=8, task_ref=oid)
    add_attempt(w, "act_notice", 1, "confirmed", minutes=8.5)
    proposed = propose_move(w)  # exact mode, awaiting approval, pinned to the task
    action_id = str(proposed.proposal.action_id)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    # the proposal and approval were stored at the world's clock (25 Oct, 07:00Z); what follows
    # comes after them
    add_attempt(w, action_id, 1, "confirmed", minutes=840)
    run_sql(w, "UPDATE actions SET state = 'confirmed' WHERE action_id = ?", action_id)
    add_receipt(w, "rcpt_move", action_id, minutes=845)
    close_with_receipt(w, "rcpt_move", minutes=850)
    return action_id, str(proposed.proposal.payload_hash)


# --- watching the reader --------------------------------------------------------------------------


def trace_readers(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[Any]]:
    """Make every `Database.reader()` connection record the statements it runs and keep itself,
    so a test can look at what a build executed and at each connection's `total_changes`, read
    just before it closes. Returns both lists."""
    from collections.abc import Iterator
    from contextlib import contextmanager

    from pa.db.connection import Database

    statements: list[str] = []
    changes: list[int] = []
    original = Database.reader

    @contextmanager
    def traced(self: Database) -> Iterator[Any]:
        with original(self) as conn:
            conn.set_trace_callback(statements.append)
            yield conn
            changes.append(conn.total_changes)

    monkeypatch.setattr(Database, "reader", traced)
    return statements, changes
