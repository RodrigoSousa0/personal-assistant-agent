"""S0b acceptance (AD-30 5.2): `calendar_delete_event` through the real gateway.

The owner asks in chat, code reads the event live, the delete goes out once with `If-Match`, and the
receipt check reads the event back and expects it gone. A stale ETag, an event that is already gone,
a lost answer and an event with guests are the cases that matter.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.actions.adapters import AdapterAck, CalendarEvent, FakeCalendar, KnownNotSent
from pa.actions.calendar_events import (
    EventReader,
    PreparedDelete,
    calendar_delete_payload,
    prepare_calendar_delete,
    render_delete_preview,
    render_delete_receipt,
)
from pa.connectors.calendar_write import GoogleCalendarWriter, build_google_sync_client
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ApprovalMode,
    DispatchOutcome,
    ProposalOrigin,
    TrustedChannel,
)
from pa.core.results import ErrorCategory, PaError
from tests.calendar_server import FakeCalendarServer
from tests.integration.d6_support import (
    CALENDAR_CONN,
    OWNER,
    World,
    action_state,
    build_world,
    count,
    ctx,
    rows,
)

START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # Friday 15:00 Brussels (CET)
END = START + timedelta(hours=1)
CALENDAR = "cal_primary"
KEY = "evt_dentist"
CHAT = ctx(OWNER, TrustedChannel.OWNER_CHAT)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.calendar.add_event(KEY, START, END, etag="etag-9", summary="Dentist")
    yield world
    world.store.close()


def prepared(w: World, *, reader: EventReader | None = None) -> PreparedDelete:
    return prepare_calendar_delete(
        OWNER,
        reader or w.calendar,
        calendar_id=CALENDAR,
        event_key=KEY,
        known_etag="etag-seen-earlier",
        known_title="Dentist",
        known_start=START,
    )


def propose_delete(w: World, prep: PreparedDelete, *, tainted: bool = False, turn: str = "turn_1"):
    return w.actions.propose(
        CHAT,
        prep.payload,
        intent_key=f"delete:{KEY}:{prep.payload.arguments['etag']}",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id=turn,
        tainted=tainted,
        prepared_delete=prep,
    )


def receipts_of(w: World, action_id: ActionId) -> list[tuple[str, str, str]]:
    found = rows(
        w.store,
        "SELECT capability, phase, verifier FROM action_receipts WHERE action_id = ?",
        action_id,
    )
    return [(r["capability"], r["phase"], r["verifier"]) for r in found]


# --- the payload is built from a live read ---------------------------------------------


def test_the_payload_takes_etag_title_and_start_from_the_live_event(w: World) -> None:
    prep = prepared(w)
    assert prep.read_live is True and prep.has_other_attendees is False
    assert prep.payload.arguments == {
        "calendar_id": CALENDAR,
        "event_key": KEY,
        "etag": "etag-9",  # not the stale one the turn had seen
        "title": "Dentist",
        "start": "2026-10-30T14:00:00.000000Z",
    }
    assert (
        render_delete_preview(prep.payload)
        == "Delete: Dentist · 2026-10-30 15:00 (Europe/Brussels)"
    )
    assert render_delete_receipt(prep.payload) == (
        "Deleted: Dentist · 2026-10-30 15:00 (Europe/Brussels)"
    )


def test_an_event_with_guests_is_a_confirm_token_delete(w: World) -> None:
    w.calendar.add_event(KEY, START, END, etag="etag-9", summary="Dentist", other_attendees=True)
    prep = prepared(w)
    assert prep.read_live is True and prep.has_other_attendees is True
    proposed = propose_delete(w, prep)
    assert proposed.proposal.approval_mode is ApprovalMode.CONFIRM_TOKEN
    assert proposed.state is ActionState.AWAITING_APPROVAL
    with pytest.raises(PaError):
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert w.calendar.deletes == 0

    token = w.approvals.issue_confirmation(CHAT, proposed.proposal.action_id, w.clock.now())
    w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED and w.calendar.deletes == 1


@dataclass(frozen=True)
class _Seen:
    start: datetime
    etag: str
    summary: str | None
    other_attendees: bool | None


class _Reader:
    def __init__(self, answer: object) -> None:
        self._answer = answer
        self.reads = 0

    def readback(self, event_id: str) -> Any:
        self.reads += 1
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def test_a_failed_read_builds_from_what_the_turn_knew_and_asks_first(w: World) -> None:
    reader = _Reader(TimeoutError("the calendar did not answer"))
    prep = prepared(w, reader=reader)
    assert reader.reads == 1
    assert prep.read_live is False and prep.has_other_attendees is True  # fail closed
    assert prep.payload.arguments["etag"] == "etag-seen-earlier"
    proposed = propose_delete(w, prep)
    assert proposed.proposal.approval_mode is ApprovalMode.CONFIRM_TOKEN


def test_guests_that_cannot_be_seen_count_as_guests(w: World) -> None:
    reader = _Reader(_Seen(START, "etag-9", "Dentist", None))
    prep = prepared(w, reader=reader)
    assert prep.read_live is True and prep.has_other_attendees is True


def test_an_event_that_is_no_longer_there_builds_nothing(w: World) -> None:
    w.calendar.remove_externally(KEY)
    with pytest.raises(PaError) as caught:
        prepared(w)
    assert caught.value.category is ErrorCategory.STALE_REVISION


def test_an_event_id_that_cannot_stand_in_a_url_is_refused_before_any_read(w: World) -> None:
    reader = _Reader(_Seen(START, "etag-9", "Dentist", False))
    for bad in ("..", "a/b", "", "x" * 2000):
        with pytest.raises(PaError) as caught:
            prepare_calendar_delete(
                OWNER,
                reader,
                calendar_id=CALENDAR,
                event_key=bad,
                known_etag="e",
                known_title="Dentist",
                known_start=START,
            )
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert reader.reads == 0


# --- the fake calendar, through the gateway ----------------------------------------------------


def test_an_untainted_owner_chat_delete_is_direct_confirmed_and_receipted(w: World) -> None:
    prep = prepared(w)
    proposed = propose_delete(w, prep)
    assert proposed.state is ActionState.READY
    assert proposed.proposal.approval_mode is ApprovalMode.DIRECT
    assert proposed.proposal.preview == "Delete: Dentist · 2026-10-30 15:00 (Europe/Brussels)"
    action_id = proposed.proposal.action_id
    result = w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.deletes == 1 and w.calendar.readback(KEY) is None
    assert count(w.store, "approval_decisions") == 0
    assert receipts_of(w, action_id) == [
        ("calendar_delete_event", "domain_completed", "calendar.readback_deleted")
    ]
    with pytest.raises(PaError):  # one use
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert w.calendar.deletes == 1


def test_a_worker_proposed_delete_still_needs_the_exact_approval_line(w: World) -> None:
    prep = prepared(w)
    proposed = w.actions.propose(w.ctx, prep.payload, intent_key="delete:worker", now=w.clock.now())
    assert proposed.state is ActionState.AWAITING_APPROVAL
    assert proposed.proposal.approval_mode is ApprovalMode.EXACT
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert w.calendar.deletes == 0


def test_a_stale_etag_is_known_not_sent_with_the_stale_marker_and_nothing_is_removed(
    w: World,
) -> None:
    proposed = propose_delete(w, prepared(w))
    w.calendar.change_externally(KEY, START + timedelta(hours=1), END + timedelta(hours=1))
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert result.failure is not None and "stale" in result.failure.message
    assert action_state(w.store, proposed.proposal.action_id) == "known_not_sent"
    assert w.calendar.deletes == 0 and w.calendar.readback(KEY) is not None
    with pytest.raises(PaError):  # a refreshed ETag needs a fresh look, not a blind retry
        w.outbox.retry_known_not_sent(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert receipts_of(w, proposed.proposal.action_id) == []


def test_an_event_that_is_already_gone_before_dispatch_says_so_and_changes_nothing(
    w: World,
) -> None:
    proposed = propose_delete(w, prepared(w))
    w.calendar.remove_externally(KEY)
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert result.failure is not None and "already gone" in result.failure.message
    assert w.calendar.deletes == 0
    assert receipts_of(w, proposed.proposal.action_id) == []


def test_a_lost_answer_after_the_delete_is_unknown_and_never_retried(w: World) -> None:
    proposed = propose_delete(w, prepared(w))
    action_id = proposed.proposal.action_id
    w.calendar.crash_after_accept_next()
    result = w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert w.calendar.deletes == 1
    for attempt in (w.outbox.dispatch, w.outbox.retry_known_not_sent):
        with pytest.raises(PaError):
            attempt(CHAT, action_id, w.calendar, w.clock.now())
    assert w.calendar.deletes == 1 and action_state(w.store, action_id) == "unknown"
    # The same message processed again finds the event gone: there is nothing to delete, and
    # nothing new is proposed or sent.
    with pytest.raises(PaError) as caught:
        prepared(w)
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert count(w.store, "actions") == 1 and w.calendar.deletes == 1
    # The fake behaves like the live writer: a delete leaves no provider record to confirm from.
    assert w.calendar.lookup(action_id) == ()
    with pytest.raises(PaError):  # and the settled delete kept no title or time to reconcile with
        w.outbox.reconcile(CHAT, action_id, w.calendar, w.clock.now())
    assert action_state(w.store, action_id) == "unknown"


def test_a_timeout_before_an_answer_is_unknown_too(w: World) -> None:
    proposed = propose_delete(w, prepared(w))
    w.calendar.timeout_next()
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    with pytest.raises(PaError):
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())


class _StillThere(FakeCalendar):
    def is_gone(self, event_id: str) -> bool:
        return False


def test_a_delete_whose_readback_still_shows_the_event_fails_the_receipt_check(
    w: World,
) -> None:
    liar = _StillThere(VirtualClock(w.clock.now()), CALENDAR_CONN)
    liar.add_event(KEY, START, END, etag="etag-9", summary="Dentist")
    proposed = propose_delete(w, prepared(w, reader=liar))
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, liar, w.clock.now())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert receipts_of(w, proposed.proposal.action_id) == []
    assert action_state(w.store, proposed.proposal.action_id) == "confirmed"  # recorded, not hidden


class _NoGoneCheck:
    """An adapter that deletes but can only read an event back, not tell "gone" from "absent"."""

    connection_id = CALENDAR_CONN

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        return AdapterAck("ref", "hash", datetime(2026, 10, 25, 7, 0, tzinfo=UTC))

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        return ()

    def readback(self, event_id: str) -> CalendarEvent | None:
        return None


def test_an_adapter_that_cannot_tell_gone_from_absent_is_not_proof(w: World) -> None:
    proposed = propose_delete(w, prepared(w))
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, _NoGoneCheck(), w.clock.now())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


# --- the live writer ------------------------------------------------------------------------


def live_writer(
    w: World, server: Callable[[httpx.Request], httpx.Response]
) -> GoogleCalendarWriter:
    class Tokens:
        def access_token(self) -> str:
            return "synthetic-access-token"

        def invalidate(self) -> None:
            return None

        def problem(self) -> str | None:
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


def seeded_server() -> FakeCalendarServer:
    server = FakeCalendarServer(calendar_id=CALENDAR)
    server.seed(KEY, "Dentist", "2026-10-30T14:00:00Z", "2026-10-30T15:00:00Z", '"etag-9"')
    return server


def live_prep(w: World, server: FakeCalendarServer) -> PreparedDelete:
    return prepared(w, reader=live_writer(w, server))


def test_the_live_writer_deletes_with_if_match_and_no_notifications_then_reads_back(
    w: World,
) -> None:
    server = seeded_server()
    writer = live_writer(w, server)
    prep = prepared(w, reader=writer)
    assert prep.read_live is True and prep.has_other_attendees is False  # no attendees key
    server.requests.clear()
    proposed = propose_delete(w, prep)
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, writer, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    delete, get = server.requests
    assert (delete.method, get.method) == ("DELETE", "GET")  # the receipt check read it back
    assert delete.headers["If-Match"] == '"etag-9"'
    assert delete.url.params["sendUpdates"] == "none"
    assert delete.content == b""  # no body: nothing to leak, nothing to invent
    assert delete.url.path.endswith(f"/events/{KEY}")
    assert KEY not in server.events
    assert receipts_of(w, proposed.proposal.action_id)[0][2] == "calendar.readback_deleted"


def test_the_live_writer_reports_guests_from_the_attendee_list(w: World) -> None:
    server = seeded_server()
    server.events[KEY]["attendees"] = [{"email": "owner@example.test", "self": True}]
    assert live_prep(w, server).has_other_attendees is False
    server.events[KEY]["attendees"] = [
        {"email": "owner@example.test", "self": True},
        {"email": "guest@example.test"},
    ]
    assert live_prep(w, server).has_other_attendees is True
    server.events[KEY]["attendees"] = "not a list"
    assert live_prep(w, server).has_other_attendees is True  # unknown shape: ask


def test_the_live_writer_maps_412_to_stale_and_404_and_410_to_already_gone(w: World) -> None:
    server = seeded_server()
    writer = live_writer(w, server)
    stale = propose_delete(w, prepared(w, reader=writer))
    server.events[KEY]["etag"] = '"etag-10"'  # somebody edited it since
    result = w.outbox.dispatch(CHAT, stale.proposal.action_id, writer, w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert result.failure is not None and "stale" in result.failure.message
    assert KEY in server.events

    del server.events[KEY]  # now it is simply not there: 404
    gone = propose_delete(w, _prep_with_etag(w, "etag-10"), turn="turn_2")
    result = w.outbox.dispatch(CHAT, gone.proposal.action_id, writer, w.clock.now())
    assert result.failure is not None and "already gone" in result.failure.message

    server.gone.add(KEY)  # deleted earlier: 410
    again = propose_delete(w, _prep_with_etag(w, "etag-11"), turn="turn_3")
    result = w.outbox.dispatch(CHAT, again.proposal.action_id, writer, w.clock.now())
    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert result.failure is not None and "already gone" in result.failure.message
    assert [r.method for r in server.requests if r.method == "DELETE"] == ["DELETE"] * 3


def _prep_with_etag(w: World, etag: str) -> PreparedDelete:
    reader = _Reader(_Seen(START, etag, "Dentist", False))
    return prepared(w, reader=reader)


def test_a_lost_answer_from_google_is_unknown_sent_once_and_reconcile_finds_no_record(
    w: World,
) -> None:
    server = seeded_server()
    writer = live_writer(w, server)
    proposed = propose_delete(w, prepared(w, reader=writer))
    server.lose_answer_once = True
    result = w.outbox.dispatch(CHAT, proposed.proposal.action_id, writer, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    assert [r.method for r in server.requests if r.method == "DELETE"] == ["DELETE"]
    assert KEY not in server.events  # the provider acted, the answer was lost
    before = len(server.requests)
    assert writer.lookup(proposed.proposal.action_id) == ()  # no record: who removed it is unknown
    with pytest.raises(PaError):  # reconcile has neither a record nor the erased content
        w.outbox.reconcile(CHAT, proposed.proposal.action_id, writer, w.clock.now())
    assert action_state(w.store, proposed.proposal.action_id) == "unknown"
    assert "DELETE" not in [r.method for r in server.requests[before:]]  # nothing sent again


def test_is_gone_is_true_for_404_410_and_cancelled_and_false_for_an_event_that_is_there(
    w: World,
) -> None:
    server = seeded_server()
    writer = live_writer(w, server)
    assert writer.is_gone(KEY) is False
    server.events[KEY]["status"] = "cancelled"
    assert writer.is_gone(KEY) is True
    del server.events[KEY]
    assert writer.is_gone(KEY) is True  # 404
    server.gone.add(KEY)
    assert writer.is_gone(KEY) is True  # 410


def test_an_all_day_event_that_is_still_there_is_not_gone(w: World) -> None:
    """`readback` reads an all-day event as absent; the delete check must not."""
    server = seeded_server()
    server.events[KEY]["start"] = {"date": "2026-10-30"}
    server.events[KEY]["end"] = {"date": "2026-10-31"}
    writer = live_writer(w, server)
    assert writer.readback(KEY) is None
    assert writer.is_gone(KEY) is False


def test_an_answer_other_than_gone_or_there_raises_instead_of_counting_as_gone(w: World) -> None:
    def server(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(PaError):
        live_writer(w, server).is_gone(KEY)


def test_the_live_writer_refuses_another_calendar_and_a_malformed_delete(w: World) -> None:
    writer = live_writer(w, seeded_server())
    good = prepared(w).payload
    other = good.model_copy(
        update={"target": "cal_other", "arguments": {**good.arguments, "calendar_id": "cal_other"}}
    )
    with pytest.raises(KnownNotSent):
        writer.execute(other, "act_x")
    forged = good.model_copy(update={"arguments": {**good.arguments, "event_key": "../x"}})
    with pytest.raises(KnownNotSent):
        writer.execute(forged, "act_x")
    body = json.dumps(good.arguments)
    assert "attendees" not in body and "url" not in body


# --- the fix round ----------------------------------------------------------------------------


def test_a_delete_without_the_live_read_can_never_become_direct(w: World) -> None:
    prep = prepared(w)
    key = f"delete:{KEY}"
    common: dict[str, Any] = {
        "intent_key": key,
        "now": w.clock.now(),
        "origin": ProposalOrigin.OWNER_CHAT,
        "turn_id": "turn_1",
        "tainted": False,
    }
    claims: tuple[dict[str, Any], ...] = ({}, {"has_other_attendees": False})
    for extra in claims:  # a raw payload, with and without a convenient claim
        with pytest.raises(PaError) as caught:
            w.actions.propose(CHAT, prep.payload, **common, **extra)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert "live read" in caught.value.failure.message
    other = calendar_delete_payload(
        OWNER, calendar_id=CALENDAR, event_key=KEY, etag="etag-other", title="Dentist", start=START
    )
    with pytest.raises(PaError):  # a read of a different payload does not vouch for this one
        w.actions.propose(CHAT, other, **common, prepared_delete=prep)
    assert count(w.store, "actions") == 0


def test_a_prepared_delete_cannot_be_made_by_hand(w: World) -> None:
    prep = prepared(w)
    with pytest.raises(PaError) as caught:
        PreparedDelete(prep.payload, False, True)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        PreparedDelete(prep.payload, False, True, _seal=object())


def test_a_callers_claim_of_guests_can_only_make_a_delete_stricter(w: World) -> None:
    prep = prepared(w)  # the live read showed no guests
    proposed = w.actions.propose(
        CHAT,
        prep.payload,
        intent_key="delete:strict",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id="turn_1",
        tainted=False,
        has_other_attendees=True,
        prepared_delete=prep,
    )
    assert proposed.proposal.approval_mode is ApprovalMode.CONFIRM_TOKEN


def test_an_owner_chat_delete_must_state_the_taint_too(w: World) -> None:
    prep = prepared(w)
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            CHAT,
            prep.payload,
            intent_key="delete:x",
            now=w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id="turn_1",
            prepared_delete=prep,
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def stored_text(w: World, needle: str) -> bool:
    with w.store.db.reader() as conn:
        return any(
            needle in " ".join(str(v) for v in tuple(row))
            for row in conn.execute("SELECT * FROM actions")
        )


def test_a_settled_delete_keeps_no_title_and_no_time_in_the_action_log(w: World) -> None:
    for outcome in ("confirmed", "unknown", "known_not_sent"):
        world_event = f"evt_{outcome}"
        w.calendar.add_event(world_event, START, END, etag="etag-9", summary=f"Secret {outcome}")
        prep = prepare_calendar_delete(
            OWNER,
            w.calendar,
            calendar_id=CALENDAR,
            event_key=world_event,
            known_etag="e",
            known_title="x",
            known_start=START,
        )
        proposed = w.actions.propose(
            CHAT,
            prep.payload,
            intent_key=f"delete:{world_event}",
            now=w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id=f"turn_{outcome}",
            tainted=False,
            prepared_delete=prep,
        )
        assert stored_text(w, f"Secret {outcome}")  # while it is pending, it is stored
        if outcome == "unknown":
            w.calendar.crash_after_accept_next()
        if outcome == "known_not_sent":
            w.calendar.change_externally(world_event, START, END)
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
        row = rows(
            w.store,
            "SELECT payload_json, preview, redacted FROM actions WHERE action_id = ?",
            proposed.proposal.action_id,
        )[0]
        assert (row["payload_json"], row["preview"], row["redacted"]) == (None, None, 1), outcome
        assert not stored_text(w, f"Secret {outcome}")
        assert render_delete_receipt(prep.payload).startswith(f"Deleted: Secret {outcome}")


def test_erasing_the_calendar_event_the_delete_was_read_from_erases_the_pending_action(
    w: World,
) -> None:
    from tests.integration.d6_support import _evidence  # pyright: ignore[reportPrivateUsage]

    w.calendar.add_event(KEY, START, END, etag="etag-9", summary="Dentist", other_attendees=True)
    ref = _evidence(1)
    prep = prepare_calendar_delete(
        OWNER,
        w.calendar,
        calendar_id=CALENDAR,
        event_key=KEY,
        known_etag="e",
        known_title="Dentist",
        known_start=START,
        evidence=(ref,),
    )
    proposed = propose_delete(w, prep)
    assert proposed.proposal.evidence == (ref,)
    assert proposed.state is ActionState.AWAITING_APPROVAL
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_1'")
    row = rows(
        w.store,
        "SELECT state, payload_json, preview FROM actions WHERE action_id = ?",
        proposed.proposal.action_id,
    )[0]
    assert (row["state"], row["payload_json"], row["preview"]) == ("cancelled", None, None)


def test_an_evidence_that_is_gone_refuses_the_delete(w: World) -> None:
    from tests.integration.d6_support import _evidence  # pyright: ignore[reportPrivateUsage]

    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_1'")
    prep = prepare_calendar_delete(
        OWNER,
        w.calendar,
        calendar_id=CALENDAR,
        event_key=KEY,
        known_etag="e",
        known_title="Dentist",
        known_start=START,
        evidence=(_evidence(1),),
    )
    with pytest.raises(PaError) as caught:
        propose_delete(w, prep)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_asking_again_after_an_unknown_delete_gets_the_unknown_reply_not_ambiguous(
    w: World,
) -> None:
    first = propose_delete(w, prepared(w), turn="turn_1")
    w.calendar.timeout_next()  # no answer, nothing removed: the event is still there
    assert (
        w.outbox.dispatch(CHAT, first.proposal.action_id, w.calendar, w.clock.now()).outcome
        is DispatchOutcome.UNKNOWN
    )
    with pytest.raises(PaError) as caught:
        propose_delete(w, prepared(w), turn="turn_2")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert "check Google Calendar" in caught.value.failure.message
    assert w.calendar.deletes == 0
