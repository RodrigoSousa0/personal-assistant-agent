"""Shared synthetic world for the D6 effects-gateway tests.

One owner with a source chat connection, an owner control connection, one active travel
obligation (so a real reminder job exists), the fake owner channel and the fake calendar. All
names, handles and texts are synthetic. Helpers here are plain functions; each test module
defines its own pytest fixture around `build_world`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import PreparedDelete
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.channel.notifications import notify_owner_payload
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    AnchorProvenance,
    ApprovalDecision,
    ApprovalDecisionKind,
    CapabilityId,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    LinkAuthor,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    ProposalOrigin,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
    normalise_when,
)
from pa.db.codec import to_text
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService

OWNER = OwnerId("owner_a")
OTHER = OwnerId("owner_b")
SOURCE_CONN = ConnectionId("conn_family_chat")
CONTROL_CONN = ConnectionId("conn_owner_control")
OTHER_CONN = ConnectionId("conn_other_owner")
CALENDAR_CONN = ConnectionId("conn_calendar")
CONTROL_CHAT = "chat_owner_control"
FAMILY = "chat_family"
OWNER_HANDLE = "+00 000 000 002"
CONTACT_HANDLE = "+00 000 000 001"
# 24 Oct 2026 19:05 in Brussels (CEST): the evening before the clocks go back.
T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
# 25 Oct 08:00 CET = 07:00Z, the first digest time the obligation service derives.
DUE = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)
CALENDAR_ID = "cal_primary"
EVENT_ID = "evt_dinner"
EVENT_START = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
EVENT_END = datetime(2026, 12, 24, 20, 0, tzinfo=UTC)
NEW_START = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
NEW_END = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)


def ctx(owner: OwnerId = OWNER, channel: TrustedChannel = TrustedChannel.FIXTURE) -> TrustedContext:
    return issue_trusted_context(owner, channel, RuntimeMode.FIXTURE)


def _evidence(n: int) -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(f"evt_{n}"),
        revision="1",
        provider_id=f"msg_{n}",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )


class _DefaultTarget:
    """Marks "the caller said nothing about the target", as opposed to an explicit None."""


DEFAULT_TARGET = _DefaultTarget()


def default_target(payload: ActionPayload) -> ConnectionId:
    """The connection a synthetic world's action acts on: the owner's control connection for a
    notice, the calendar connection for a move (what the real proposers pass)."""
    if payload.capability is CapabilityId.NOTIFY_OWNER:
        return CONTROL_CONN
    return CALENDAR_CONN


def ensure_calendar(store: Store, ctx: TrustedContext, now: datetime) -> None:
    """Register the synthetic calendar connection once. It is not part of the base world, so the
    connection counts and recovery holds of the older tests stay what they were."""
    if store.connections.get_connection(ctx, CALENDAR_CONN) is None:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=CALENDAR_CONN,
                owner_id=ctx.owner_id,
                provider="calendar_fixture",
                provider_principal="principal_calendar",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            now,
        )


class TargetedActionService(ActionService):
    """`ActionService` for the synthetic world: a proposal that does not name its target gets
    the one its real proposer would pass. An explicit `target_connection_id=None` still reaches
    the service, which refuses it (D6.6, fail-closed)."""

    def propose(
        self,
        ctx: TrustedContext,
        payload: ActionPayload,
        *,
        intent_key: str,
        evidence: tuple[EvidenceRef, ...] = (),
        now: datetime,
        target_connection_id: ConnectionId | _DefaultTarget | None = DEFAULT_TARGET,
        origin: ProposalOrigin | None = None,
        tainted: bool | None = None,
        has_other_attendees: bool | None = None,
        prepared_delete: PreparedDelete | None = None,
        turn_id: str | None = None,
        task_ref: str | None = None,
    ) -> ProposedAction:
        if isinstance(target_connection_id, _DefaultTarget):
            target_connection_id = default_target(payload)
            if target_connection_id == CALENDAR_CONN:
                ensure_calendar(self._store, ctx, now)
        return super().propose(
            ctx,
            payload,
            intent_key=intent_key,
            evidence=evidence,
            now=now,
            target_connection_id=target_connection_id,
            origin=origin,
            tainted=tainted,
            has_other_attendees=has_other_attendees,
            prepared_delete=prepared_delete,
            turn_id=turn_id,
            task_ref=task_ref,
        )


@dataclass(frozen=True, slots=True)
class World:
    store: Store
    clock: VirtualClock
    ctx: TrustedContext
    obligation_id: ObligationId
    obligations: ObligationService
    actions: ActionService
    approvals: ApprovalService
    outbox: Outbox
    channel: FakeOwnerChannel
    calendar: FakeCalendar


def build_world(tmp_path: Path) -> World:
    store = open_store(tmp_path / "pa.db")
    for owner, conn_id in (
        (OWNER, SOURCE_CONN),
        (OWNER, CONTROL_CONN),
        (OTHER, OTHER_CONN),
    ):
        store.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    for n in (1, 2, 3):
        ref = _evidence(n)
        body = f"Synthetic source fixture number {n}"
        store.events.record_source_event(
            ctx(),
            SourceEvent(
                event_id=ref.source_event_id,
                owner_id=OWNER,
                connection_id=SOURCE_CONN,
                connection_generation=1,
                provider_id=ref.provider_id,
                revision=ref.revision,
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="principal_1",
                resource_id=FAMILY,
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.CONVENTION,
                    at=T0,
                    zone="Europe/Brussels",
                ),
                observed_at=T0,
                content_hash=content_hash(body),
            ),
            body,
        )
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_1', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    obligations = ObligationService(store)
    result = obligations.create_or_link(
        ctx(),
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_1",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.TRAVEL,
            state=ObligationState.ACTIVE,
            tentative=True,
            title="Travel home for Christmas",
            due=TimeWindow(label="Natal", uncertain=True),
            when_key=normalise_when("natal"),
            evidence=(_evidence(1),),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    clock = VirtualClock(DUE)
    calendar = FakeCalendar(clock, CALENDAR_CONN)
    calendar.add_event(EVENT_ID, EVENT_START, EVENT_END, etag="etag-1")
    return World(
        store=store,
        clock=clock,
        ctx=ctx(),
        obligation_id=result.obligation_id,
        obligations=obligations,
        actions=TargetedActionService(store),
        approvals=ApprovalService(store),
        outbox=Outbox(store),
        channel=FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, clock, owner_handle=OWNER_HANDLE),
        calendar=calendar,
    )


def rows(store: Store, sql: str, *args: Any) -> list[sqlite3.Row]:
    with store.db.reader() as conn:
        return conn.execute(sql, args).fetchall()


def count(store: Store, table: str, where: str = "1 = 1", *args: Any) -> int:
    return rows(store, f"SELECT COUNT(*) FROM {table} WHERE {where}", *args)[0][0]  # noqa: S608 - fixed names


def action_state(store: Store, action_id: ActionId) -> str:
    return rows(store, "SELECT state FROM actions WHERE action_id = ?", action_id)[0]["state"]


def notice_payload(
    w: World, text: str = "Synthetic notice", *, pinned: bool = False, revision: int = 1
) -> ActionPayload:
    return notify_owner_payload(
        OWNER,
        target=CONTROL_CHAT,
        text=text,
        template="custom",
        obligation_id=w.obligation_id if pinned else None,
        obligation_revision=revision if pinned else None,
    )


def move_payload(
    w: World,
    *,
    etag: str = "etag-1",
    start: datetime = NEW_START,
    end: datetime = NEW_END,
    pinned: bool = True,
    revision: int = 1,
) -> ActionPayload:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    return ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=CALENDAR_ID,
        arguments={
            "calendar_id": CALENDAR_ID,
            "event_id": EVENT_ID,
            "etag": etag,
            "title": "Dinner",
            "start": to_text(start),
            "end": to_text(end),
        },
        obligation_id=w.obligation_id if pinned else None,
        obligation_revision=revision if pinned else None,
        policy_revision=POLICY_REVISION,
    )


def propose_move(w: World, **changes: Any) -> ProposedAction:
    """A calendar-move proposal awaiting approval. The intent is the event plus the ETag the
    move was planned against, so a re-plan against a newer ETag is a new intent."""
    payload = move_payload(w, **changes)
    return w.actions.propose(
        w.ctx, payload, intent_key=f"move:{EVENT_ID}:{payload.arguments['etag']}", now=w.clock.now()
    )


def approve(
    w: World, proposed: ProposedAction, *, message_id: str = "pm_approve", **changes: Any
) -> ApprovalDecision:
    """The exact decision the owner would send for this preview."""
    fields: dict[str, Any] = {
        "owner_id": OWNER,
        "channel": TrustedChannel.OWNER_CHAT,
        "provider_message_id": message_id,
        "action_id": proposed.proposal.action_id,
        "decision": ApprovalDecisionKind.APPROVE,
        "payload_hash": proposed.proposal.payload_hash,
        "nonce": proposed.nonce,
        "received_at": w.clock.now(),
    }
    fields.update(changes)
    return ApprovalDecision(**fields)


def approved_move(w: World) -> ActionId:
    """Propose a calendar move and approve it exactly; returns the `ready` action's ID."""
    proposed = propose_move(w)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


def advance(w: World, delta: timedelta) -> None:
    w.clock.advance(delta)


class ProcessDied(BaseException):
    """Raised by an adapter to model the process dying: `except Exception` must not catch it."""


class DiesBeforeProvider:
    """An adapter whose process dies right after the claim, before any provider call. It serves
    the calendar connection, the target of every move the tests dispatch through it."""

    connection_id = CALENDAR_CONN

    def execute(self, payload: ActionPayload, correlation: str) -> Any:
        raise ProcessDied

    def lookup(self, correlation: str) -> tuple[Any, ...]:
        return ()


def bump_revision(w: World) -> None:
    """Revise the obligation behind a pinned action (a new revision, as a link would make)."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET revision = revision + 1 WHERE obligation_id = ?",
            (w.obligation_id,),
        )


def cancel_obligation(w: World) -> None:
    """Cancel the obligation through the real service (window 2 carries the cancellation)."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_2', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_2",
            intent=LinkIntent.CANCEL,
            kind=ObligationKind.TRAVEL,
            state=ObligationState.ACTIVE,
            tentative=True,
            title="Travel home for Christmas",
            due=TimeWindow(label="Natal", uncertain=True),
            when_key=normalise_when("no natal"),
            evidence=(_evidence(2),),
            requested_at=T0 + timedelta(hours=1),
            author=LinkAuthor.OWNER,  # "Afinal no Natal...": the owner's own cancel (DR1a)
        ),
    )
    assert result.obligation_id == w.obligation_id
