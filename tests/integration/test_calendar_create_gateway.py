"""D4.15 acceptance at the gateway: a calendar create (and a move through the live writer) goes
proposal -> exact one-use approval -> atomic dispatch -> read-back receipt over a real database,
and survives the three failure shapes of plan 24.2.

The create cases need the `actions` and `action_receipts` tables to allow the new capability.
Migration 011 pins `capability` with a CHECK listing only `notify_owner` and
`calendar_move_event`, so until the integration owner adds the migration (reported with this
slice) those cases cannot store a row. They are marked as strict expected failures: the day the
migration lands they pass, strict mode turns that into a failure, and the marker is removed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from pa.actions.adapters import FakeCalendar
from pa.actions.calendar_events import calendar_create_payload
from pa.connectors.calendar_write import GoogleCalendarWriter, build_google_sync_client
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    DispatchOutcome,
    ReceiptPhase,
)
from pa.core.results import ErrorCategory, PaError
from tests.calendar_server import FakeCalendarServer
from tests.integration.d6_support import (
    CALENDAR_CONN,
    EVENT_ID,
    NEW_END,
    NEW_START,
    OWNER,
    World,
    action_state,
    approve,
    build_world,
    count,
    propose_move,
    rows,
)

needs_migration = pytest.mark.xfail(
    strict=True,
    reason="migration 011 limits actions.capability and action_receipts.capability to the two "
    "original capabilities; the integration owner adds the migration (D4.15 report)",
)

START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # Friday 15:00 Brussels
END = START + timedelta(hours=1)
CALENDAR = "cal_primary"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def create_payload(title: str = "Dentist", intent: str = "chat:1") -> ActionPayload:
    return calendar_create_payload(
        OWNER, calendar_id=CALENDAR, intent_key=intent, title=title, start=START, end=END
    )


def propose_create(w: World, payload: ActionPayload | None = None, intent: str = "chat:1"):
    return w.actions.propose(
        w.ctx, payload or create_payload(intent=intent), intent_key=intent, now=w.clock.now()
    )


def approved_create(w: World) -> ActionId:
    proposed = propose_create(w)
    assert proposed.state is ActionState.AWAITING_APPROVAL
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


def approved_quoted_move(w: World) -> ActionId:
    """A move planned against a real, quoted Google ETag."""
    proposed = propose_move(w, etag='"etag-1"')
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


def receipts_of(w: World, action_id: ActionId) -> list[tuple[str, str, str]]:
    found = rows(
        w.store,
        "SELECT capability, phase, verifier FROM action_receipts WHERE action_id = ?",
        action_id,
    )
    return [(r["capability"], r["phase"], r["verifier"]) for r in found]


# --- the proposal is refused before anything is stored (no migration needed) ------------------


def test_an_invented_attendee_or_extra_argument_is_refused_and_nothing_is_stored(
    w: World,
) -> None:
    good = create_payload()
    for extra in ("attendees", "location", "description", "recipient", "url", "conference"):
        forged = good.model_copy(update={"arguments": {**good.arguments, extra: "x@example.test"}})
        with pytest.raises(PaError) as caught:
            w.actions.propose(w.ctx, forged, intent_key="chat:1", now=w.clock.now())
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "actions") == 0


def test_a_create_that_names_no_target_connection_is_refused(w: World) -> None:
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            w.ctx,
            create_payload(),
            intent_key="chat:1",
            now=w.clock.now(),
            target_connection_id=None,
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "actions") == 0


def test_a_payload_built_for_the_old_policy_revision_is_refused(w: World) -> None:
    old = create_payload().model_copy(update={"policy_revision": 1})
    with pytest.raises(PaError) as caught:
        w.actions.propose(w.ctx, old, intent_key="chat:1", now=w.clock.now())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- the fake calendar, through the real gateway --------------------------------------------------


@needs_migration
def test_a_create_waits_for_the_exact_approval_then_dispatches_once_and_is_receipted(
    w: World,
) -> None:
    proposed = propose_create(w)
    assert proposed.state is ActionState.AWAITING_APPROVAL
    assert proposed.proposal.preview == (
        "Add to your calendar: Dentist on 2026-10-30 15:00 CET until 2026-10-30 16:00 CET "
        "(Europe/Brussels)."
    )
    action_id = proposed.proposal.action_id
    # Nothing is sent before approval, and an unapproved action cannot be dispatched.
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert w.calendar.creates == 0 and count(w.store, "dispatch_attempts") == 0

    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.creates == 1
    created = w.calendar.readback(str(proposed.proposal.payload.arguments["event_key"]))
    assert created is not None
    assert (created.summary, created.start, created.end) == ("Dentist", START, END)
    assert receipts_of(w, action_id) == [
        ("calendar_create_event", ReceiptPhase.DOMAIN_COMPLETED.value, "calendar.readback_created")
    ]

    # The same approval line a second time is a no-op: one event, one receipt.
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert w.calendar.creates == 1
    assert len(receipts_of(w, action_id)) == 1
    assert action_state(w.store, action_id) == "confirmed"


@needs_migration
def test_a_redelivered_request_proposes_nothing_new(w: World) -> None:
    first = propose_create(w)
    again = propose_create(w)
    assert again.linked is True and again.nonce is None
    assert again.proposal.action_id == first.proposal.action_id
    assert count(w.store, "actions") == 1


@needs_migration
def test_a_wrong_nonce_or_hash_approves_nothing(w: World) -> None:
    proposed = propose_create(w)
    for changes in ({"nonce": "wrong-nonce-0000"}, {"payload_hash": "sha256:" + "0" * 64}):
        with pytest.raises(PaError):
            w.approvals.record(w.ctx, approve(w, proposed, **changes), w.clock.now())
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert w.calendar.creates == 0


@needs_migration
def test_a_crash_after_the_provider_accepted_is_unknown_and_reconcile_finds_the_one_event(
    w: World,
) -> None:
    action_id = approved_create(w)
    w.calendar.crash_after_accept_next()
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    assert w.calendar.creates == 1
    assert receipts_of(w, action_id) == []
    with pytest.raises(PaError):  # an unknown action is never dispatched again by code
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    reconciled = w.outbox.reconcile(w.ctx, action_id, w.calendar, w.clock.now())
    assert reconciled.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.creates == 1 and w.calendar.event_count == 2  # the seeded dinner + this one
    assert len(receipts_of(w, action_id)) == 1


@needs_migration
def test_a_timeout_is_unknown_never_retried_and_reconcile_without_a_record_stays_unknown(
    w: World,
) -> None:
    action_id = approved_create(w)
    w.calendar.timeout_next()
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    again = w.outbox.reconcile(w.ctx, action_id, w.calendar, w.clock.now())
    assert again.outcome is DispatchOutcome.UNKNOWN
    assert action_state(w.store, action_id) == "unknown"
    assert w.calendar.creates == 0


@needs_migration
def test_a_different_event_at_the_id_is_not_confirmed_and_is_never_retried(w: World) -> None:
    proposed = propose_create(w)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    key = str(proposed.proposal.payload.arguments["event_key"])
    w.calendar.add_event(key, START, END, summary="Somebody else's event")
    result = w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert w.calendar.creates == 0
    assert receipts_of(w, proposed.proposal.action_id) == []
    with pytest.raises(PaError):  # the spec forbids an automatic second attempt
        w.outbox.retry_known_not_sent(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())


@needs_migration
def test_a_create_cannot_be_dispatched_through_the_wrong_connection(w: World) -> None:
    action_id = approved_create(w)
    other = FakeCalendar(VirtualClock(w.clock.now()), "conn_somewhere_else")
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, other, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert other.creates == 0


# --- the live writer, through the real gateway ----------------------------------------------------


def live_writer(
    w: World, server: Callable[[httpx.Request], httpx.Response]
) -> GoogleCalendarWriter:
    class Tokens:
        def access_token(self) -> str:
            return "synthetic-access-token"

        def invalidate(self) -> None:
            return None

    def payload_of(correlation: str) -> ActionPayload | None:
        stored = w.actions.get(w.ctx, correlation)
        return None if stored is None else stored.payload

    return GoogleCalendarWriter(
        Tokens(),
        build_google_sync_client(httpx.MockTransport(server)),
        calendar_id=CALENDAR,
        connection_id=CALENDAR_CONN,
        payload_of=payload_of,
        clock=VirtualClock(w.clock.now()),
    )


@needs_migration
def test_the_live_writer_creates_once_and_a_lost_answer_is_reconciled_from_the_provider(
    w: World,
) -> None:
    server = FakeCalendarServer(calendar_id=CALENDAR)
    writer = live_writer(w, server)
    action_id = approved_create(w)
    server.lose_answer_once = True
    result = w.outbox.dispatch(w.ctx, action_id, writer, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN  # the provider acted, the answer was lost
    assert len(server.events) == 1
    assert [r.method for r in server.requests] == ["POST"]  # no automatic retry

    reconciled = w.outbox.reconcile(w.ctx, action_id, live_writer(w, server), w.clock.now())
    assert reconciled.outcome is DispatchOutcome.CONFIRMED
    assert len(server.events) == 1  # still one event
    assert len(receipts_of(w, action_id)) == 1


@needs_migration
def test_the_live_writer_confirms_and_receipts_a_create(w: World) -> None:
    server = FakeCalendarServer(calendar_id=CALENDAR)
    action_id = approved_create(w)
    result = w.outbox.dispatch(w.ctx, action_id, live_writer(w, server), w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    (post, get) = server.requests
    assert (post.method, get.method) == ("POST", "GET")  # the receipt check read it back
    body = json.loads(post.content)
    assert set(body) == {"id", "summary", "start", "end"}
    assert receipts_of(w, action_id)[0][2] == "calendar.readback_created"


# --- a move through the live writer (no migration needed) ----------------------------------------


def test_the_live_writer_moves_an_event_through_the_gateway_with_a_readback_receipt(
    w: World,
) -> None:
    server = FakeCalendarServer(calendar_id="cal_primary")
    server.seed(EVENT_ID, "Dinner", "2026-12-24T18:00:00Z", "2026-12-24T20:00:00Z", '"etag-1"')
    action_id = approved_quoted_move(w)
    result = w.outbox.dispatch(w.ctx, action_id, live_writer(w, server), w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert [r.method for r in server.requests] == ["PATCH", "GET"]
    assert server.requests[0].headers["If-Match"] == '"etag-1"'
    held = server.events[EVENT_ID]
    assert held["start"] == {"dateTime": NEW_START.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert held["end"] == {"dateTime": NEW_END.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert receipts_of(w, action_id) == [
        ("calendar_move_event", ReceiptPhase.DOMAIN_COMPLETED.value, "calendar.readback")
    ]


def test_a_stale_move_is_known_not_sent_and_needs_a_new_preview_not_a_blind_retry(
    w: World,
) -> None:
    server = FakeCalendarServer(calendar_id="cal_primary")
    server.seed(EVENT_ID, "Dinner", "2026-12-24T18:00:00Z", "2026-12-24T20:00:00Z", '"etag-2"')
    action_id = approved_quoted_move(w)  # planned against etag-1; the event has since changed
    result = w.outbox.dispatch(w.ctx, action_id, live_writer(w, server), w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert action_state(w.store, action_id) == "known_not_sent"
    assert [r.method for r in server.requests] == ["PATCH"]
    with pytest.raises(PaError):
        w.outbox.retry_known_not_sent(w.ctx, action_id, live_writer(w, server), w.clock.now())
    assert [r.method for r in server.requests] == ["PATCH"]  # still exactly one request
    assert receipts_of(w, action_id) == []
