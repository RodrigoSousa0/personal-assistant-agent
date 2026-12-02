"""D4.15: the live Google Calendar writer, against `httpx.MockTransport` only.

Pinned here: the exact request shapes (method, path, query, headers, body keys), the three
outcomes of plan 24.2 (a 4xx is `known_not_sent`; a timeout, reset or 5xx after sending is
unknown; a replay of a create is a 409 that is confirmed only for the same content), the absence
of retries, and that no response body ever reaches an exception, a repr or a log line.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
from tests.calendar_server import FakeCalendarServer

from pa.actions.adapters import KnownNotSent, effect_content_hash
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.policy import POLICY_REVISION
from pa.actions.receipts import verify
from pa.connectors.calendar_write import (
    NO_WRITE_SCOPE_REPLY,
    GoogleCalendarWriter,
    SyncGoogleTokens,
    build_google_sync_client,
    configure_calendar_writer,
)
from pa.connectors.google_auth import (
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_SCOPE,
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GMAIL_SCOPE,
    GOOGLE_SCOPES,
    GRANTED_SCOPES_KEY,
    PRINCIPAL_KEY,
    REFRESH_TOKEN_KEY,
)
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, OwnerId
from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)
END = START + timedelta(hours=1)
CALENDAR = "primary"
TOKEN = "synthetic-access-token-5521"  # pragma: allowlist secret
REFRESH = "synthetic-refresh-token-8830"  # pragma: allowlist secret
CLIENT_ID = "synthetic-client.apps.example.test"
CLIENT_SECRET = "synthetic-client-secret"  # pragma: allowlist secret
LEAK = "SYNTHETIC-EVENT-TITLE-DO-NOT-ECHO"
BASE = "/calendar/v3/calendars/primary/events"


def create(title: str = "Dentist", intent: str = "chat:1") -> ActionPayload:
    return calendar_create_payload(
        OWNER, calendar_id=CALENDAR, intent_key=intent, title=title, start=START, end=END
    )


def move(
    event_id: str = "evt_dinner", etag: str = '"etag-1"', *, start: str | None = None
) -> ActionPayload:
    return ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=1,
        payload_schema_version=1,
        target=CALENDAR,
        arguments={
            "calendar_id": CALENDAR,
            "event_id": event_id,
            "etag": etag,
            "title": "Dinner",
            "start": start or "2026-12-26T18:00:00.000000Z",
            "end": "2026-12-26T20:00:00.000000Z",
        },
        policy_revision=POLICY_REVISION,
    )


class Tokens:
    """A synchronous token source that records invalidation."""

    def __init__(self, failure: PaError | None = None) -> None:
        self.failure = failure
        self.invalidated = 0
        self.issued = 0

    def access_token(self) -> str:
        if self.failure is not None:
            raise self.failure
        self.issued += 1
        return TOKEN

    def invalidate(self) -> None:
        self.invalidated += 1

    def problem(self) -> str | None:
        return None if self.failure is None else self.failure.failure.message


Server = FakeCalendarServer


def make_writer(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    payloads: dict[str, ActionPayload] | None = None,
    tokens: Tokens | None = None,
) -> tuple[GoogleCalendarWriter, Tokens]:
    tokens = tokens or Tokens()
    known = payloads or {}
    client = build_google_sync_client(httpx.MockTransport(handler))
    writer = GoogleCalendarWriter(
        tokens,
        client,
        calendar_id=CALENDAR,
        connection_id="conn_calendar",
        payload_of=known.get,
        clock=VirtualClock(NOW),
    )
    return writer, tokens


def answering(status: int, body: object = None) -> tuple[Callable[..., httpx.Response], list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status, json=body if body is not None else {"leak": LEAK})

    return handler, calls


def raising(error: Exception) -> tuple[Callable[..., httpx.Response], list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise error

    return handler, calls


# --- create: the request shape --------------------------------------------------------------------


def test_a_create_is_one_post_with_exactly_the_four_body_keys_and_no_notifications() -> None:
    server = Server()
    writer, _ = make_writer(server)
    payload = create()
    ack = writer.execute(payload, "act_1")

    (request,) = server.requests
    assert request.method == "POST"
    assert request.url.scheme == "https" and request.url.host == "www.googleapis.com"
    assert request.url.path == BASE
    assert dict(request.url.params) == {"sendUpdates": "none"}
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Content-Type"] == "application/json"
    assert "If-Match" not in request.headers
    body = json.loads(request.content)
    assert set(body) == {"id", "summary", "start", "end"}  # no attendees, reminders, description
    assert body["id"] == payload.arguments["event_key"]
    assert body["summary"] == "Dentist"
    assert body["start"] == {"dateTime": "2026-10-30T14:00:00Z"}
    assert body["end"] == {"dateTime": "2026-10-30T15:00:00Z"}
    assert ack.provider_reference.startswith(str(payload.arguments["event_key"]))
    assert ack.content_hash == effect_content_hash(payload)
    assert ack.observed_at == NOW


def test_the_writer_serves_one_connection_and_has_the_protocol_surface() -> None:
    writer, _ = make_writer(Server())
    assert writer.connection_id == "conn_calendar"
    assert callable(writer.execute) and callable(writer.lookup) and callable(writer.readback)
    assert TOKEN not in repr(writer)


# --- create: outcomes -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429])
def test_a_4xx_answer_to_a_create_is_known_not_sent_and_is_sent_once(status: int) -> None:
    handler, calls = answering(status)
    writer, tokens = make_writer(handler)
    with pytest.raises(KnownNotSent) as caught:
        writer.execute(create(), "act_1")
    assert caught.value.stale is False
    assert len(calls) == 1  # no retry
    assert LEAK not in str(caught.value) and LEAK not in repr(caught.value)
    assert tokens.invalidated == (1 if status == 401 else 0)


@pytest.mark.parametrize("status", [500, 502, 503, 302])
def test_a_5xx_or_a_redirect_after_sending_is_an_unknown_outcome_never_repeated(
    status: int,
) -> None:
    handler, calls = answering(status)
    writer, _ = make_writer(handler)
    with pytest.raises(PaError) as caught:
        writer.execute(create(), "act_1")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert not isinstance(caught.value, KnownNotSent)
    assert len(calls) == 1
    assert LEAK not in str(caught.value)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("slow"),
        httpx.WriteTimeout("slow"),
        httpx.ReadError("reset"),
        httpx.RemoteProtocolError("closed"),
    ],
)
def test_a_timeout_or_reset_after_the_request_left_is_unknown(error: httpx.HTTPError) -> None:
    handler, calls = raising(error)
    writer, _ = make_writer(handler)
    with pytest.raises(PaError) as caught:
        writer.execute(create(), "act_1")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert len(calls) == 1
    assert type(error).__name__ in str(caught.value)


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("refused"), httpx.ConnectTimeout("no route"), httpx.PoolTimeout("x")],
)
def test_a_failure_before_any_connection_existed_is_known_not_sent(error: httpx.HTTPError) -> None:
    handler, calls = raising(error)
    writer, _ = make_writer(handler)
    with pytest.raises(KnownNotSent):
        writer.execute(create(), "act_1")
    assert len(calls) == 1


def test_a_token_that_cannot_be_had_is_known_not_sent_and_nothing_is_sent() -> None:
    server = Server()
    failure = PaError(ErrorCategory.PERMISSION_DENIED, NO_WRITE_SCOPE_REPLY)
    writer, _ = make_writer(server, tokens=Tokens(failure))
    with pytest.raises(KnownNotSent):
        writer.execute(create(), "act_1")
    assert server.requests == []


# --- create: idempotency by event id ------------------------------------------------------------


def test_a_replayed_create_is_a_409_confirmed_only_for_the_same_content_and_makes_one_event() -> (
    None
):
    server = Server()
    writer, _ = make_writer(server)
    payload = create()
    writer.execute(payload, "act_1")
    ack = writer.execute(payload, "act_1")  # the second insert of the same id
    assert [r.method for r in server.requests] == ["POST", "POST", "GET"]
    assert server.requests[2].url.path == f"{BASE}/{payload.arguments['event_key']}"
    assert len(server.events) == 1
    assert ack.content_hash == effect_content_hash(payload)


@pytest.mark.parametrize(
    "held",
    [
        {"summary": "Somebody else's event"},
        {"start": {"dateTime": "2026-10-30T16:00:00Z"}},
        {"end": {"dateTime": "2026-10-30T18:00:00Z"}},
        {"status": "cancelled"},
        {"start": {"date": "2026-10-30"}, "end": {"date": "2026-10-31"}},  # an all-day event
    ],
)
def test_a_409_with_a_different_event_at_that_id_is_not_confirmed(held: dict[str, object]) -> None:
    server = Server()
    writer, _ = make_writer(server)
    payload = create()
    key = str(payload.arguments["event_key"])
    server.events[key] = {
        "id": key,
        "summary": "Dentist",
        "start": {"dateTime": "2026-10-30T14:00:00Z"},
        "end": {"dateTime": "2026-10-30T15:00:00Z"},
        "etag": '"x"',
        "status": "confirmed",
        **held,
    }
    with pytest.raises(KnownNotSent):
        writer.execute(payload, "act_1")


def test_a_409_that_cannot_be_checked_is_unknown_not_a_guess() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409 if request.method == "POST" else 500, json={})

    writer, _ = make_writer(handler)
    with pytest.raises(PaError) as caught:
        writer.execute(create(), "act_1")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH


def test_a_lost_answer_leaves_one_event_that_lookup_finds_and_a_replay_confirms() -> None:
    server = Server()
    payload = create()
    writer, _ = make_writer(server, payloads={"act_1": payload})
    server.lose_answer_once = True
    with pytest.raises(PaError) as caught:
        writer.execute(payload, "act_1")  # the provider acted, the answer never came
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert len(server.events) == 1

    (record,) = writer.lookup("act_1")  # what `reconcile` reads
    assert record.content_hash == effect_content_hash(payload)
    receipt = verify(payload, record, writer, action_id=ActionId("act_1"))
    assert receipt.capability is CapabilityId.CALENDAR_CREATE_EVENT
    assert len(server.events) == 1


# --- create: payloads code would not build --------------------------------------------------------


def test_a_create_for_another_calendar_or_a_forged_payload_sends_nothing() -> None:
    server = Server()
    writer, _ = make_writer(server)
    good = create()
    other_calendar = calendar_create_payload(
        OWNER, calendar_id="somebody_else", intent_key="k", title="x", start=START, end=END
    )
    forged_title = good.model_copy(update={"arguments": {**good.arguments, "title": "a\nb"}})
    forged_key = good.model_copy(update={"arguments": {**good.arguments, "event_key": "BAD KEY"}})
    for payload in (other_calendar, forged_title, forged_key):
        with pytest.raises(KnownNotSent):
            writer.execute(payload, "act_1")
    assert server.requests == []


def test_a_capability_the_writer_does_not_serve_is_refused() -> None:
    server = Server()
    writer, _ = make_writer(server)
    notice = ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.NOTIFY_OWNER,
        capability_version=1,
        payload_schema_version=1,
        target="chat",
        arguments={"template": "t", "text": "hello"},
        policy_revision=POLICY_REVISION,
    )
    with pytest.raises(KnownNotSent):
        writer.execute(notice, "act_1")
    assert server.requests == []


# --- move ----------------------------------------------------------


def test_a_move_is_one_patch_with_if_match_and_only_start_and_end() -> None:
    server = Server()
    server.events["evt_dinner"] = {
        "id": "evt_dinner",
        "summary": "Dinner",
        "start": {"dateTime": "2026-12-24T18:00:00Z"},
        "end": {"dateTime": "2026-12-24T20:00:00Z"},
        "etag": '"etag-1"',
        "status": "confirmed",
    }
    writer, _ = make_writer(server)
    ack = writer.execute(move(), "act_1")

    (request,) = server.requests
    assert request.method == "PATCH"
    assert request.url.host == "www.googleapis.com"
    assert request.url.path == f"{BASE}/evt_dinner"
    assert dict(request.url.params) == {"sendUpdates": "none"}
    assert request.headers["If-Match"] == '"etag-1"'
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    body = json.loads(request.content)
    assert body == {
        "start": {"dateTime": "2026-12-26T18:00:00Z"},
        "end": {"dateTime": "2026-12-26T20:00:00Z"},
    }
    assert ack.provider_reference.startswith("evt_dinner:")
    assert server.events["evt_dinner"]["summary"] == "Dinner"  # the title is never touched


def test_a_stale_etag_is_a_412_known_not_sent_with_the_stale_marker_and_no_second_try() -> None:
    server = Server()
    server.events["evt_dinner"] = {
        "id": "evt_dinner",
        "etag": '"changed-by-somebody"',
        "start": {"dateTime": "2026-12-24T18:00:00Z"},
        "end": {"dateTime": "2026-12-24T20:00:00Z"},
    }
    writer, _ = make_writer(server)
    with pytest.raises(KnownNotSent) as caught:
        writer.execute(move(), "act_1")
    assert caught.value.stale is True
    assert len(server.requests) == 1  # no blind retry with a refreshed ETag
    assert server.events["evt_dinner"]["start"] == {"dateTime": "2026-12-24T18:00:00Z"}


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_other_4xx_answers_to_a_move_are_known_not_sent_but_not_stale(status: int) -> None:
    handler, calls = answering(status)
    writer, _ = make_writer(handler)
    with pytest.raises(KnownNotSent) as caught:
        writer.execute(move(), "act_1")
    assert caught.value.stale is False
    assert len(calls) == 1


def test_a_move_that_times_out_or_hits_a_5xx_is_unknown() -> None:
    handler, calls = raising(httpx.ReadTimeout("slow"))
    writer, _ = make_writer(handler)
    with pytest.raises(PaError) as caught:
        writer.execute(move(), "act_1")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert len(calls) == 1
    handler500, calls500 = answering(503)
    writer500, _ = make_writer(handler500)
    with pytest.raises(PaError):
        writer500.execute(move(), "act_1")
    assert len(calls500) == 1


def test_a_move_the_writer_would_not_have_built_sends_nothing() -> None:
    server = Server()
    writer, _ = make_writer(server)
    bad_times = [
        move(start="2026-12-26T18:00:00.500000Z"),  # sub-second
        move(start="2026-12-26T21:00:00.000000Z"),  # after its end
        move(start="1900-01-01T00:00:00.000000Z"),  # outside the band
        move(start="2026-12-26T18:00:00"),  # naive
    ]
    for payload in bad_times:
        with pytest.raises(KnownNotSent):
            writer.execute(payload, "act_1")
    elsewhere = move().model_copy(update={"target": "somebody_else"})
    with pytest.raises(KnownNotSent):
        writer.execute(elsewhere, "act_1")
    assert server.requests == []


BAD_EVENT_IDS = [".", "..", "a.b", "", "a/b", "a/../../other", "a b", "a%2Fb", "x" * 1025, "é"]


@pytest.mark.parametrize("event_id", BAD_EVENT_IDS)
def test_an_event_id_outside_googles_alphabet_never_reaches_a_url(event_id: str) -> None:
    """`.` and `..` are path segments: httpx resolves `/events/..` to the calendar itself, so a
    move would patch (or read) the calendar's events collection instead of one event."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404, json={})

    writer, _ = make_writer(handler, payloads={"act_1": move(event_id=event_id)})
    with pytest.raises(KnownNotSent):
        writer.execute(move(event_id=event_id), "act_1")
    with pytest.raises(PaError) as caught:
        writer.readback(event_id)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert writer.lookup("act_1") == ()
    assert seen == []


@pytest.mark.parametrize("event_id", ["evt_dinner", "A-b_9", "x" * 1024, "0"])
def test_an_event_id_in_googles_alphabet_is_sent_as_one_path_segment(event_id: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404, json={})

    writer, _ = make_writer(handler)
    with pytest.raises(KnownNotSent):
        writer.execute(move(event_id=event_id), "act_1")
    assert seen[0].url.raw_path.split(b"?")[0] == f"{BASE}/{event_id}".encode()


# --- readback and lookup ----------------------------------------------------------


def test_readback_returns_title_times_and_etag_or_none() -> None:
    server = Server()
    writer, _ = make_writer(server)
    payload = create()
    writer.execute(payload, "act_1")
    event = writer.readback(str(payload.arguments["event_key"]))
    assert event is not None
    assert (event.summary, event.start, event.end) == ("Dentist", START, END)
    assert event.etag.startswith('"etag-')
    assert writer.readback("nothing_here") is None


def test_readback_treats_cancelled_and_all_day_events_as_absent_and_raises_on_errors() -> None:
    server = Server()
    writer, _ = make_writer(server)
    server.events["gone"] = {"id": "gone", "status": "cancelled", "etag": '"e"'}
    server.events["allday"] = {
        "id": "allday",
        "etag": '"e"',
        "start": {"date": "2026-10-30"},
        "end": {"date": "2026-10-31"},
    }
    assert writer.readback("gone") is None
    assert writer.readback("allday") is None
    handler, _ = answering(500)
    broken, _ = make_writer(handler)
    with pytest.raises(PaError) as caught:
        broken.readback("anything")
    assert LEAK not in str(caught.value)


def test_readback_ignores_an_out_of_range_provider_date() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "etag": '"e"',
                "summary": "x",
                "start": {"dateTime": "0001-01-01T00:00:00Z"},
                "end": {"dateTime": "9999-12-31T23:59:59Z"},
            },
        )

    writer, _ = make_writer(handler)
    assert writer.readback("evt") is None


def test_lookup_reads_the_event_by_id_and_reports_what_the_provider_holds() -> None:
    server = Server()
    payload = create()
    writer, _ = make_writer(server, payloads={"act_1": payload})
    assert writer.lookup("act_1") == ()  # nothing there yet
    assert writer.lookup("act_unknown") == ()  # no stored payload for it
    writer.execute(payload, "act_1")
    (record,) = writer.lookup("act_1")
    assert record.content_hash == effect_content_hash(payload)
    assert server.requests[-1].method == "GET"
    assert server.requests[-1].url.path == f"{BASE}/{payload.arguments['event_key']}"


def test_lookup_of_a_different_event_does_not_match_the_approved_content() -> None:
    server = Server()
    payload = create()
    writer, _ = make_writer(server, payloads={"act_1": payload})
    key = str(payload.arguments["event_key"])
    server.events[key] = {
        "id": key,
        "summary": "Somebody else's event",
        "start": {"dateTime": "2026-10-30T14:00:00Z"},
        "end": {"dateTime": "2026-10-30T15:00:00Z"},
        "etag": '"x"',
    }
    (record,) = writer.lookup("act_1")
    assert record.content_hash != effect_content_hash(payload)  # reconcile will not confirm it


def seeded_dinner(
    server: Server, etag: str = '"seed-1"', start: str = "2026-12-24T18:00:00Z"
) -> None:
    server.seed("evt_dinner", "Dinner", start, "2026-12-24T20:00:00Z", etag)


def test_lookup_of_a_move_confirms_only_an_event_at_the_new_times_with_a_changed_etag() -> None:
    server = Server()
    payload = move(etag='"seed-1"')  # planned against the seeded ETag, to 26 December 18:00
    writer, _ = make_writer(server, payloads={"act_1": payload})
    seeded_dinner(server)
    assert writer.lookup("act_1") == ()  # untouched: still the old times
    writer.execute(payload, "act_1")  # the provider moves it and issues a new ETag
    (record,) = writer.lookup("act_1")
    assert record.content_hash == effect_content_hash(payload)


def test_a_move_is_not_confirmed_by_an_event_that_already_sat_at_the_target_times() -> None:
    """The owner moved it by hand, or the request changed nothing: the ETag is the one the move
    was planned against, so nothing shows that this action did it, and it stays unknown."""
    server = Server()
    payload = move(etag='"etag-1"')
    writer, _ = make_writer(server, payloads={"act_1": payload})
    seeded_dinner(server, etag='"etag-1"', start="2026-12-26T18:00:00Z")
    server.events["evt_dinner"]["end"] = {"dateTime": "2026-12-26T20:00:00Z"}
    assert writer.lookup("act_1") == ()


def test_a_move_is_not_confirmed_when_the_etag_changed_but_the_times_did_not_match() -> None:
    server = Server()
    payload = move(etag='"seed-1"')
    writer, _ = make_writer(server, payloads={"act_1": payload})
    seeded_dinner(server, etag='"etag-9"', start="2026-12-25T10:00:00Z")  # edited by somebody
    assert writer.lookup("act_1") == ()


def test_a_failing_lookup_raises_so_the_action_stays_unknown() -> None:
    handler, _ = answering(500)
    payload = create()
    writer, _ = make_writer(handler, payloads={"act_1": payload})
    with pytest.raises(PaError):
        writer.lookup("act_1")


# --- no response body anywhere ----------------------------------------------------------


def test_no_failure_path_echoes_the_response_body_into_an_exception_or_a_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for status in (400, 401, 403, 404, 409, 412, 429, 500, 503):
        handler, _ = answering(status, {"error": {"message": LEAK}, "summary": LEAK})
        writer, _ = make_writer(handler, payloads={"act_1": create()})
        for payload in (create(), move()):
            try:
                writer.execute(payload, "act_1")
            except (KnownNotSent, PaError) as exc:
                assert LEAK not in str(exc) and LEAK not in repr(exc)
                assert exc.__cause__ is None or LEAK not in str(exc.__cause__)
        try:
            writer.lookup("act_1")
            writer.readback("evt")
        except PaError as exc:
            assert LEAK not in str(exc)
    assert LEAK not in caplog.text
    assert TOKEN not in caplog.text


# --- the client ----------------------------------------------------------


def test_the_client_refuses_other_hosts_plain_http_and_does_not_follow_redirects() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    client = build_google_sync_client(httpx.MockTransport(handler))
    with pytest.raises(PaError) as wrong_host:
        client.get("https://evil.example/x")
    assert wrong_host.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        client.get("http://www.googleapis.com/calendar/v3/calendars/primary/events")
    redirected = client.get("https://www.googleapis.com/calendar/v3/anything")
    assert redirected.status_code == 302 and len(seen) == 1  # the redirect was not followed
    assert client.trust_env is False


# --- the client must be the guarded one -----------------------------------------------------


def guarded_variants() -> list[tuple[str, httpx.Client]]:
    transport = httpx.MockTransport(Server())
    return [
        ("a plain client", httpx.Client(transport=transport)),
        (
            "redirects followed",
            httpx.Client(
                transport=transport,
                follow_redirects=True,
                trust_env=False,
                event_hooks=build_google_sync_client(transport).event_hooks,
            ),
        ),
        ("no host guard", httpx.Client(transport=transport, trust_env=False)),
        (
            "proxy variables read",
            httpx.Client(
                transport=transport,
                trust_env=True,
                event_hooks=build_google_sync_client(transport).event_hooks,
            ),
        ),
    ]


@pytest.mark.parametrize("index", range(4))
def test_the_writer_and_its_tokens_refuse_a_client_that_is_not_the_guarded_one(index: int) -> None:
    label, client = guarded_variants()[index]
    with pytest.raises(PaError) as caught:
        GoogleCalendarWriter(
            Tokens(),
            client,
            calendar_id=CALENDAR,
            connection_id="conn_calendar",
            payload_of=lambda _: None,
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED, label
    with pytest.raises(PaError):
        SyncGoogleTokens(store_with(GOOGLE_SCOPES), client)
    with pytest.raises(PaError):
        configure_calendar_writer(
            store_with(GOOGLE_SCOPES),
            client,
            calendar_id=CALENDAR,
            connection_id="conn_calendar",
            payload_of=lambda _: None,
        )


def test_a_client_changed_after_it_was_built_is_refused_too() -> None:
    client = build_google_sync_client(httpx.MockTransport(Server()))
    client.follow_redirects = True
    with pytest.raises(PaError):
        GoogleCalendarWriter(
            Tokens(),
            client,
            calendar_id=CALENDAR,
            connection_id="conn_calendar",
            payload_of=lambda _: None,
        )


# --- tokens and the write scope ----------------------------------------------------------


class MemoryBackend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def store_with(scopes: tuple[str, ...] | None) -> SecretStore:
    store = SecretStore(MemoryBackend())
    store.set(CLIENT_ID_KEY, CLIENT_ID)
    store.set(CLIENT_SECRET_KEY, CLIENT_SECRET)
    store.set(REFRESH_TOKEN_KEY, REFRESH)
    if scopes is not None:
        store.set(GRANTED_SCOPES_KEY, " ".join(scopes))
    return store


READ_ONLY = (GMAIL_SCOPE, CALENDAR_SCOPE)


def token_endpoint(
    scope: str | None = None,
) -> tuple[Callable[..., httpx.Response], list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body: dict[str, object] = {"access_token": TOKEN, "expires_in": 3599}
        if scope is not None:
            body["scope"] = scope
        return httpx.Response(200, json=body)

    return handler, seen


def sync_tokens(
    store: SecretStore, handler: Callable[..., httpx.Response]
) -> tuple[SyncGoogleTokens, VirtualClock]:
    clock = VirtualClock(NOW)
    client = build_google_sync_client(httpx.MockTransport(handler))
    return SyncGoogleTokens(store, client, clock=clock), clock


def test_no_writer_is_built_without_the_stored_write_scope() -> None:
    client = build_google_sync_client(httpx.MockTransport(Server()))

    def build(store: SecretStore) -> GoogleCalendarWriter | None:
        return configure_calendar_writer(
            store,
            client,
            calendar_id=CALENDAR,
            connection_id="conn_calendar",
            payload_of=lambda _: None,
        )

    assert build(store_with(READ_ONLY)) is None
    assert build(store_with(None)) is None
    assert build(store_with((CALENDAR_EVENTS_SCOPE,))) is not None  # the scope is what counts
    assert build(store_with(GOOGLE_SCOPES)) is not None
    assert "john google consent" in NO_WRITE_SCOPE_REPLY


def test_the_sync_token_source_refreshes_once_and_caches_in_memory() -> None:
    handler, seen = token_endpoint(" ".join(GOOGLE_SCOPES))
    tokens, clock = sync_tokens(store_with(GOOGLE_SCOPES), handler)
    assert tokens.access_token() == TOKEN
    assert tokens.access_token() == TOKEN
    assert len(seen) == 1
    form = dict(httpx.QueryParams(seen[0].content.decode()))
    assert form["grant_type"] == "refresh_token" and form["refresh_token"] == REFRESH
    assert seen[0].url.host == "oauth2.googleapis.com"
    clock.advance(timedelta(seconds=3600))
    tokens.access_token()
    assert len(seen) == 2
    assert TOKEN not in repr(tokens) and REFRESH not in repr(tokens)


def test_the_sync_token_source_refuses_when_the_stored_grant_has_no_write_scope() -> None:
    handler, seen = token_endpoint()
    tokens, _ = sync_tokens(store_with(READ_ONLY), handler)
    with pytest.raises(PaError) as caught:
        tokens.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "john google consent" in str(caught.value)
    assert seen == []  # not even a refresh request


def test_the_write_scope_is_checked_again_before_every_token_not_once_at_start_up() -> None:
    handler, _ = token_endpoint()
    store = store_with(GOOGLE_SCOPES)
    tokens, _ = sync_tokens(store, handler)
    assert tokens.access_token() == TOKEN  # cached from here on
    store.set(GRANTED_SCOPES_KEY, " ".join(READ_ONLY))  # the owner consented again, narrower
    with pytest.raises(PaError):
        tokens.access_token()


def test_a_refresh_reply_without_the_write_scope_or_with_an_extra_one_is_refused() -> None:
    narrower, _ = token_endpoint(" ".join(READ_ONLY))
    tokens, _ = sync_tokens(store_with(GOOGLE_SCOPES), narrower)
    with pytest.raises(PaError):
        tokens.access_token()
    wider, _ = token_endpoint(
        " ".join((*GOOGLE_SCOPES, "https://www.googleapis.com/auth/gmail.send"))
    )
    tokens, _ = sync_tokens(store_with(GOOGLE_SCOPES), wider)
    with pytest.raises(PaError) as caught:
        tokens.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_token_endpoint_failure_never_echoes_its_body_or_the_secrets() -> None:
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": LEAK})

    tokens, _ = sync_tokens(store_with(GOOGLE_SCOPES), reject)
    with pytest.raises(PaError) as caught:
        tokens.access_token()
    text = str(caught.value)
    assert LEAK not in text and REFRESH not in text and CLIENT_SECRET not in text


def test_a_write_through_the_configured_writer_uses_a_refreshed_token_end_to_end() -> None:
    server = Server()
    handler, seen = token_endpoint(" ".join(GOOGLE_SCOPES))

    def route(request: httpx.Request) -> httpx.Response:
        return handler(request) if request.url.host == "oauth2.googleapis.com" else server(request)

    client = build_google_sync_client(httpx.MockTransport(route))
    writer = configure_calendar_writer(
        store_with(GOOGLE_SCOPES),
        client,
        calendar_id=CALENDAR,
        connection_id="conn_calendar",
        payload_of=lambda _: None,
        clock=VirtualClock(NOW),
    )
    assert writer is not None
    writer.execute(create(), "act_1")
    assert len(seen) == 1
    assert server.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_the_writer_never_builds_a_url_from_the_payload() -> None:
    """Whatever the payload says, requests go to the Calendar API of the configured calendar."""
    server = Server()
    writer, _ = make_writer(server)
    payload = create()
    hostile = payload.model_copy(
        update={"arguments": {**payload.arguments, "title": "https://evil.example/ pwn"}}
    )
    writer.execute(hostile, "act_1")
    assert {r.url.host for r in server.requests} == {"www.googleapis.com"}
    assert cast("str", json.loads(server.requests[0].content)["summary"]).startswith("https://")


# --- the account can change underneath the writer (lessons: D3.14a) ------------------------------

ACCOUNT_A = "owner.a@example.test"
ACCOUNT_B = "owner.b@example.test"


def store_for(account: str | None) -> SecretStore:
    store = store_with(GOOGLE_SCOPES)
    if account is not None:
        store.set(PRINCIPAL_KEY, account)
    return store


def configured_writer(store: SecretStore, server: Server, **extra: str) -> GoogleCalendarWriter:
    handler, _ = token_endpoint(" ".join(GOOGLE_SCOPES))

    def route(request: httpx.Request) -> httpx.Response:
        return handler(request) if request.url.host == "oauth2.googleapis.com" else server(request)

    writer = configure_calendar_writer(
        store,
        build_google_sync_client(httpx.MockTransport(route)),
        calendar_id=CALENDAR,
        connection_id="conn_calendar",
        payload_of=lambda _: None,
        clock=VirtualClock(NOW),
        **extra,
    )
    assert writer is not None
    return writer


def test_a_write_after_the_account_switched_from_a_to_b_is_refused_before_any_request() -> None:
    store, server = store_for(ACCOUNT_A), Server()
    writer = configured_writer(store, server)
    writer.execute(create(), "act_1")  # account A: fine, and a token is now cached
    assert writer.health() is None
    sent = len(server.requests)

    store.set(PRINCIPAL_KEY, ACCOUNT_B)  # a consent as another account replaced the credential
    with pytest.raises(KnownNotSent) as caught:
        writer.execute(create("Another", intent="chat:2"), "act_2")
    assert "account" in str(caught.value)
    with pytest.raises(PaError):
        writer.readback("evt_dinner")
    assert len(server.requests) == sent  # not a single request with B's credential
    problem = writer.health()
    assert problem is not None and "john google consent" in problem
    assert ACCOUNT_B not in problem and ACCOUNT_A not in problem


def test_the_account_check_compares_the_configured_principal_not_a_snapshot_of_the_store() -> None:
    store, server = store_for(ACCOUNT_B), Server()
    writer = configured_writer(store, server, principal=ACCOUNT_A)  # set up for A, keyring says B
    with pytest.raises(KnownNotSent):
        writer.execute(create(), "act_1")
    assert server.requests == []
    store.set(PRINCIPAL_KEY, ACCOUNT_A.upper())  # the same account, spelled differently
    assert writer.health() is None
    writer.execute(create(), "act_1")
    assert len(server.requests) == 1


def test_an_account_that_appears_or_vanishes_after_set_up_is_a_change() -> None:
    server = Server()
    store = store_for(None)  # no verified account was recorded when the writer was built
    writer = configured_writer(store, server)
    writer.execute(create(), "act_1")
    store.set(PRINCIPAL_KEY, ACCOUNT_A)
    with pytest.raises(KnownNotSent):
        writer.execute(create("Another", intent="chat:2"), "act_2")
    other = store_for(ACCOUNT_A)
    writer = configured_writer(other, server)
    other.delete(PRINCIPAL_KEY)
    with pytest.raises(KnownNotSent):
        writer.execute(create("Third", intent="chat:3"), "act_3")


def test_health_reports_a_withdrawn_write_scope() -> None:
    store = store_for(ACCOUNT_A)
    writer = configured_writer(store, Server())
    assert writer.health() is None
    store.set(GRANTED_SCOPES_KEY, " ".join(READ_ONLY))
    assert writer.health() == NO_WRITE_SCOPE_REPLY


def test_a_new_refresh_token_drops_the_read_only_scope_a_refresh_latched() -> None:
    """After `john google consent` grants writes again, the old read-only reply must not keep
    refusing them until restart (Audit3-5)."""
    state = {"scope": " ".join(READ_ONLY)}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": TOKEN, "expires_in": 3599, "scope": state["scope"]}
        )

    store = store_with(GOOGLE_SCOPES)
    tokens, _ = sync_tokens(store, handler)
    with pytest.raises(PaError):
        tokens.access_token()  # the refresh stated read-only scopes: latched
    store.set(REFRESH_TOKEN_KEY, "refresh-after-reconsent")
    state["scope"] = " ".join(GOOGLE_SCOPES)
    assert tokens.access_token() == TOKEN
