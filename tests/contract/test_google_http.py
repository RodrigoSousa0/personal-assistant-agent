"""D1.4 acceptance 4-7: the live Gmail and Calendar clients and the two probes, offline.

`httpx.MockTransport` plays Google with realistic payloads (extra fields included). No test
contacts Google, and `tests/conftest.py` keeps blocking non-loopback network. Values are
synthetic; addresses use example.test.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from pa import app
from pa.connectors import gmail_http, google_auth
from pa.connectors.base import AccessDenied, RateLimited
from pa.connectors.calendar import (
    CalendarAdapter,
    CalendarBadRequest,
    CalendarSyncTokenExpired,
)
from pa.connectors.calendar_http import HttpCalendarApi
from pa.connectors.gmail import (
    GmailAdapter,
    GmailHistoryExpired,
    GmailMessageNotFound,
    GmailMessageUnusable,
)
from pa.connectors.gmail_http import HttpGmailApi
from pa.connectors.google_auth import CALENDAR_SCOPE, GMAIL_SCOPE, build_google_client
from pa.core.canonical import payload_hash
from pa.core.clock import VirtualClock
from pa.core.ids import BatchId, ConnectionId, OwnerId
from pa.core.models import (
    BatchState,
    CursorExpired,
    ProviderPage,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.sync import DELETE_REJECT_PREFIX
from pa.ops import live_probes
from pa.ops.live_probes import calendar_probe, gmail_probe, run_live_probe

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
MAILBOX = "owner@example.test"
BEARER = "synthetic-bearer-3310"  # pragma: allowlist secret
SCOPES = [CALENDAR_SCOPE, GMAIL_SCOPE]

# Content markers that must never reach a probe report.
SUBJECT_MARKER = "SUBJ-MARKER-Natal-voos"
BODY_MARKER = "BODY-MARKER-bilhetes-para-lisboa"
SENDER_MARKER = "sender-marker@example.test"
SUMMARY_MARKER = "SUMMARY-MARKER-jantar"
DESCRIPTION_MARKER = "DESC-MARKER-trazer-vinho"
THREAD_MARKER = "thread9marker"
MESSAGE_MARKER = "msg9marker"
EVENT_MARKER = "evt9marker"
MARKERS = (
    SUBJECT_MARKER,
    BODY_MARKER,
    SENDER_MARKER,
    SUMMARY_MARKER,
    DESCRIPTION_MARKER,
    THREAD_MARKER,
    MESSAGE_MARKER,
    EVENT_MARKER,
    MAILBOX,
)


class StaticTokens:
    def __init__(self) -> None:
        self.invalidated = 0

    async def access_token(self) -> str:
        return BEARER

    def invalidate(self, rejected: str | None = None) -> None:
        self.invalidated += 1


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class Recorder:
    """A MockTransport handler that records requests and delegates to a routing function."""

    def __init__(self, route: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._route = route

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._route(request)

    def client(self) -> httpx.AsyncClient:
        return build_google_client(httpx.MockTransport(self))

    def params(self, index: int = -1) -> dict[str, list[str]]:
        return parse_qs(self.requests[index].url.query.decode())


def gmail_api(
    route: Callable[[httpx.Request], httpx.Response], **kwargs: int
) -> tuple[HttpGmailApi, StaticTokens, Recorder]:
    recorder, tokens = Recorder(route), StaticTokens()
    return HttpGmailApi(tokens, recorder.client(), **kwargs), tokens, recorder


def profile_response(history_id: str = "5000") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "emailAddress": MAILBOX,
            "messagesTotal": 1234,
            "threadsTotal": 800,
            "historyId": history_id,
        },
    )


def message_json(
    message_id: str = MESSAGE_MARKER,
    *,
    internal_date: int = int(datetime(2026, 10, 26, 6, tzinfo=UTC).timestamp() * 1000),
    labels: tuple[str, ...] = ("INBOX", "UNREAD"),
    payload: dict[str, object] | None = None,
) -> dict[str, object]:
    if payload is None:
        payload = {
            "partId": "",
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "Delivered-To", "value": MAILBOX},
                {"name": "Received", "value": "by 2002:a05:6a00 with SMTP id x"},
                {"name": "From", "value": f"Ana <{SENDER_MARKER}>"},
                {"name": "To", "value": f"Owner <{MAILBOX}>, other@example.test"},
                {"name": "Subject", "value": SUBJECT_MARKER},
                {"name": "Date", "value": "Mon, 26 Oct 2026 07:00:00 +0100"},
            ],
            "body": {"size": 0},
            "parts": [
                {
                    "partId": "0",
                    "mimeType": "text/plain",
                    "filename": "",
                    "headers": [{"name": "Content-Type", "value": 'text/plain; charset="UTF-8"'}],
                    "body": {"size": 40, "data": b64(f"{BODY_MARKER} ação")},
                },
                {
                    "partId": "1",
                    "mimeType": "text/html",
                    "filename": "",
                    "headers": [{"name": "Content-Type", "value": "text/html; charset=UTF-8"}],
                    "body": {"size": 90, "data": b64("<p>HTML-ONLY-COPY</p>")},
                },
            ],
        }
    return {
        "id": message_id,
        "threadId": THREAD_MARKER,
        "labelIds": list(labels),
        "snippet": "a snippet the client ignores",
        "historyId": "4999",
        "internalDate": str(internal_date),
        "sizeEstimate": 4321,
        "payload": payload,
    }


def gmail_route(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/profile"):
        return profile_response()
    if path.endswith("/history"):
        return httpx.Response(
            200,
            json={
                "history": [
                    {
                        "id": "4001",
                        "messages": [{"id": "a1", "threadId": "t1"}],
                        "messagesAdded": [
                            {"message": {"id": "a1", "threadId": "t1", "labelIds": ["INBOX"]}}
                        ],
                    },
                    {
                        "id": "4002",
                        "messagesDeleted": [{"message": {"id": "d1", "threadId": "t2"}}],
                    },
                    {
                        "id": "4003",
                        "labelsAdded": [
                            {
                                "message": {
                                    "id": "l1",
                                    "threadId": "t3",
                                    "labelIds": ["INBOX", "STARRED"],
                                },
                                "labelIds": ["STARRED"],
                            }
                        ],
                    },
                    {
                        "id": "4004",
                        "labelsRemoved": [
                            {
                                "message": {"id": "l2", "threadId": "t4", "labelIds": ["STARRED"]},
                                "labelIds": ["INBOX"],
                            }
                        ],
                    },
                ],
                "nextPageToken": "hist-next",
                "historyId": "5002",
            },
        )
    if path.endswith("/messages"):
        return httpx.Response(
            200,
            json={
                "messages": [
                    {"id": MESSAGE_MARKER, "threadId": THREAD_MARKER},
                    {"id": "m2", "threadId": "t2"},
                ],
                "nextPageToken": "list-next",
                "resultSizeEstimate": 201,
            },
        )
    return httpx.Response(200, json=message_json(path.rsplit("/", 1)[-1]))


# --- acceptance 4: Gmail -----------------------------------------------------------------------


async def test_list_messages_maps_to_the_dataclasses_with_the_profile_anchor() -> None:
    api, tokens, recorder = gmail_api(gmail_route, page_size=25)
    listing = await api.list_messages(["INBOX", "CATEGORY_PRIMARY"], "page-1")
    assert [(m.id, m.thread_id, m.label_ids) for m in listing.messages] == [
        (MESSAGE_MARKER, THREAD_MARKER, ()),
        ("m2", "t2", ()),
    ]
    assert listing.next_page_token == "list-next"
    assert listing.history_id == "5000"  # from getProfile: the listing carries no historyId
    paths = [r.url.path for r in recorder.requests]
    assert paths[0].endswith("/users/me/profile")  # anchor first, then the listing
    assert paths[1].endswith("/users/me/messages")
    assert recorder.params(1) == {
        "labelIds": ["INBOX", "CATEGORY_PRIMARY"],
        "maxResults": ["25"],
        "pageToken": ["page-1"],
    }
    assert all(r.headers["Authorization"] == f"Bearer {BEARER}" for r in recorder.requests)
    assert all(r.method == "GET" for r in recorder.requests)
    assert tokens.invalidated == 0


async def test_an_empty_mailbox_lists_no_messages() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/profile"):
            return profile_response()
        return httpx.Response(200, json={"resultSizeEstimate": 0})

    api, _, _ = gmail_api(route)
    listing = await api.list_messages(["INBOX"], None)
    assert listing.messages == ()
    assert listing.next_page_token is None


def test_page_size_is_bounded_at_a_hundred() -> None:
    with pytest.raises(ValueError, match="page_size"):
        HttpGmailApi(StaticTokens(), build_google_client(), page_size=101)
    with pytest.raises(ValueError, match="page_size"):
        HttpGmailApi(StaticTokens(), build_google_client(), page_size=0)


async def test_get_message_decodes_the_plain_part_and_maps_the_headers() -> None:
    api, _, recorder = gmail_api(gmail_route)
    message = await api.get_message(MESSAGE_MARKER)
    assert message.body == f"{BODY_MARKER} ação"  # text/plain wins over the html copy
    assert message.subject == SUBJECT_MARKER
    assert message.from_ == f"Ana <{SENDER_MARKER}>"
    assert message.to == (MAILBOX, "other@example.test")
    assert message.id == MESSAGE_MARKER
    assert message.thread_id == THREAD_MARKER
    assert message.label_ids == ("INBOX", "UNREAD")
    assert message.history_id == "4999"
    assert message.internal_date_ms == int(datetime(2026, 10, 26, 6, tzinfo=UTC).timestamp() * 1000)
    assert message.zone is None
    assert recorder.params() == {"format": ["full"]}


async def test_get_message_honours_a_declared_charset() -> None:
    payload = {
        "mimeType": "text/plain",
        "headers": [
            {"name": "Subject", "value": "s"},
            {"name": "Content-Type", "value": "text/plain; charset=iso-8859-1"},
        ],
        "body": {"data": base64.urlsafe_b64encode("caf\xe9".encode("latin-1")).decode()},
    }
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    assert (await api.get_message("m1")).body == "café"


async def test_a_blank_plain_part_does_not_hide_the_html_body() -> None:
    payload = {
        "mimeType": "multipart/alternative",
        "headers": [],
        "parts": [
            {"mimeType": "text/plain", "body": {"data": b64(" \r\n\n ")}},
            {"mimeType": "text/html", "body": {"data": b64("<p>Real HTML body</p>")}},
        ],
    }
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    assert "Real HTML body" in (await api.get_message("m1")).body


async def test_get_message_falls_back_to_stripped_html() -> None:
    html = (
        "<html><head><style>p{color:red}</style><script>var x='SCRIPT-TEXT'</script></head>"
        "<body><p>Olá&nbsp;mundo</p><div>segunda <b>linha</b></div><br>fim</body></html>"
    )
    payload = {
        "mimeType": "multipart/mixed",
        "headers": [],
        "parts": [
            {"mimeType": "text/html", "body": {"data": b64(html)}},
            {
                "mimeType": "application/pdf",
                "filename": "ticket.pdf",
                "body": {"attachmentId": "att1", "size": 9},
            },
        ],
    }
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    body = (await api.get_message("m1")).body
    assert "SCRIPT-TEXT" not in body
    assert "color:red" not in body
    assert "<" not in body
    # block tags break lines; runs of blank lines collapse to one
    assert body.splitlines() == ["Olá mundo", "", "segunda linha", "", "fim"]


async def test_nested_multipart_finds_the_plain_text() -> None:
    inner = {
        "mimeType": "multipart/alternative",
        "parts": [{"mimeType": "text/plain", "body": {"data": b64("nested plain")}}],
    }
    payload = {"mimeType": "multipart/mixed", "headers": [], "parts": [inner]}
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    assert (await api.get_message("m1")).body == "nested plain"


async def test_a_message_without_a_text_part_has_an_empty_body() -> None:
    payload = {"mimeType": "image/png", "headers": [], "body": {"attachmentId": "a", "size": 3}}
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    assert (await api.get_message("m1")).body == ""


async def test_a_message_over_the_part_bound_is_unusable_not_a_provider_failure() -> None:
    """D3.20b B4: this used to be `source_unavailable`, which pinned the batch to the page that
    listed the message; it is one item's problem, so the adapter quarantines it."""
    parts = [{"mimeType": "text/plain", "body": {"data": b64("x")}} for _ in range(501)]
    payload = {"mimeType": "multipart/mixed", "headers": [], "parts": parts}
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    with pytest.raises(GmailMessageUnusable) as caught:
        await api.get_message("m1")
    assert "500" not in str(caught.value) and BODY_MARKER not in str(caught.value)


async def test_a_message_over_the_nesting_bound_is_unusable() -> None:
    payload: dict[str, object] = {"mimeType": "text/plain", "body": {"data": b64("deep")}}
    for _ in range(21):
        payload = {"mimeType": "multipart/mixed", "headers": [], "parts": [payload]}
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    with pytest.raises(GmailMessageUnusable):
        await api.get_message("m1")


async def test_a_message_at_the_part_bound_is_still_read() -> None:
    parts = [{"mimeType": "text/plain", "body": {"data": b64("a")}} for _ in range(499)]
    payload = {"mimeType": "multipart/mixed", "headers": [], "parts": parts}  # 500 with the root
    api, _, _ = gmail_api(lambda r: httpx.Response(200, json=message_json(payload=payload)))
    assert (await api.get_message("m1")).body == "\n".join(["a"] * 499)


async def test_history_maps_added_deleted_and_the_cursor_fields() -> None:
    api, _, recorder = gmail_api(gmail_route)
    page = await api.list_history("4000", "cursor-1")
    assert page.history[0].messages_added[0].id == "a1"
    assert page.history[0].messages_added[0].label_ids == ("INBOX",)
    assert page.history[1].messages_deleted[0].id == "d1"
    added = page.history[2].labels_added[0]
    assert (added.message.id, added.message.label_ids, added.label_ids) == (
        "l1",
        ("INBOX", "STARRED"),
        ("STARRED",),
    )
    removed = page.history[3].labels_removed[0]
    assert (removed.message.id, removed.message.label_ids, removed.label_ids) == (
        "l2",
        ("STARRED",),
        ("INBOX",),
    )
    assert page.next_page_token == "hist-next"
    assert page.history_id == "5002"
    assert recorder.params() == {
        "startHistoryId": ["4000"],
        "historyTypes": ["messageAdded", "messageDeleted", "labelAdded", "labelRemoved"],
        "maxResults": ["100"],
        "pageToken": ["cursor-1"],
    }


async def test_history_404_is_history_expired_and_does_not_invalidate_the_token() -> None:
    api, tokens, recorder = gmail_api(lambda r: httpx.Response(404, json={"error": {"code": 404}}))
    with pytest.raises(GmailHistoryExpired):
        await api.list_history("1", None)
    assert len(recorder.requests) == 1
    assert tokens.invalidated == 0


async def test_message_404_is_not_found() -> None:
    api, _, _ = gmail_api(lambda r: httpx.Response(404))
    with pytest.raises(GmailMessageNotFound):
        await api.get_message("gone")


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, ErrorCategory.PERMISSION_DENIED),
        (403, ErrorCategory.PERMISSION_DENIED),
        (429, ErrorCategory.RATE_LIMITED),
        (500, ErrorCategory.SOURCE_UNAVAILABLE),
        (503, ErrorCategory.SOURCE_UNAVAILABLE),
        (400, ErrorCategory.INVALID_INPUT),
    ],
)
async def test_statuses_map_to_categories_and_the_body_is_never_echoed(
    status: int, category: ErrorCategory
) -> None:
    api, tokens, recorder = gmail_api(lambda r: httpx.Response(status, text=BODY_MARKER))
    with pytest.raises(PaError) as caught:
        await api.get_message("m1")
    assert caught.value.category is category
    assert BODY_MARKER not in str(caught.value)
    assert BEARER not in str(caught.value)
    # A read retries a 401 exactly once, after a refresh (D3.20b S4); nothing else is retried.
    assert len(recorder.requests) == (2 if status == 401 else 1)
    assert tokens.invalidated == (2 if status == 401 else 0)  # a rejected token is dropped


@pytest.mark.parametrize(
    "reason",
    [
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",  # D3.20b S7: these three used to read as a rejected sign-in
        "dailyLimitExceeded",
        "backendError",
    ],
)
async def test_a_403_quota_or_rate_reason_is_rate_limited_not_a_rejected_sign_in(
    reason: str,
) -> None:
    body = {"error": {"code": 403, "errors": [{"reason": reason}]}}
    api, tokens, recorder = gmail_api(lambda r: httpx.Response(403, json=body))
    with pytest.raises(PaError) as caught:
        await api.list_history("4000", None)
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    assert not isinstance(caught.value, AccessDenied)
    assert len(recorder.requests) == 1 and tokens.invalidated == 0


@pytest.mark.parametrize("reason", ["insufficientPermissions", "accessNotConfigured", "forbidden"])
async def test_any_other_403_reason_is_a_refusal_that_keeps_the_batch(reason: str) -> None:
    body = {"error": {"code": 403, "errors": [{"reason": reason}]}}
    api, _, recorder = gmail_api(lambda r: httpx.Response(403, json=body))
    with pytest.raises(AccessDenied) as caught:
        await api.list_history("4000", None)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert len(recorder.requests) == 1  # a 403 is not a stale token: no retry


@pytest.mark.parametrize("reason", ["quotaExceeded", "dailyLimitExceeded", "backendError"])
async def test_calendar_403_quota_reasons_are_rate_limited(reason: str) -> None:
    body = {"error": {"code": 403, "errors": [{"reason": reason}]}}
    api, _, _ = calendar_api(lambda r: httpx.Response(403, json=body))
    with pytest.raises(PaError) as caught:
        await api.list_events("primary", sync_token=None, page_token=None)
    assert caught.value.category is ErrorCategory.RATE_LIMITED


class RotatingTokens:
    """Hands out `bearer-1`, then `bearer-2` after an `invalidate`, like a real refresh."""

    def __init__(self) -> None:
        self.generation = 1
        self.invalidated = 0

    async def access_token(self) -> str:
        return f"bearer-{self.generation}"  # pragma: allowlist secret

    def invalidate(self, rejected: str | None = None) -> None:
        self.invalidated += 1
        self.generation += 1


def stale_once(good: Callable[[httpx.Request], httpx.Response]) -> Callable[..., httpx.Response]:
    def route(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer bearer-1":
            return httpx.Response(401, text=BODY_MARKER)
        return good(request)

    return route


async def test_a_gmail_read_that_meets_a_stale_token_is_asked_again_once_with_a_fresh_one() -> None:
    """D3.20b S4: a token the clock had already expired used to fail the read as a rejected
    sign-in, abandoning a rebuild half way. The read now refreshes and asks once more."""
    recorder, tokens = Recorder(stale_once(gmail_route)), RotatingTokens()
    api = HttpGmailApi(tokens, recorder.client())
    message = await api.get_message(MESSAGE_MARKER)
    assert message.id == MESSAGE_MARKER
    assert [r.headers["Authorization"] for r in recorder.requests] == [
        "Bearer bearer-1",
        "Bearer bearer-2",
    ]
    assert tokens.invalidated == 1


async def test_a_calendar_read_that_meets_a_stale_token_is_asked_again_once() -> None:
    recorder, tokens = (
        Recorder(stale_once(lambda r: httpx.Response(200, json=calendar_listing()))),
        RotatingTokens(),
    )
    api = HttpCalendarApi(tokens, recorder.client())
    page = await api.list_events("primary", sync_token=None, page_token=None)
    assert page.next_sync_token == "sync-1"
    assert len(recorder.requests) == 2 and tokens.invalidated == 1


async def test_a_401_that_survives_the_refresh_is_a_refusal_after_exactly_one_retry() -> None:
    recorder, tokens = Recorder(lambda r: httpx.Response(401, text=BODY_MARKER)), RotatingTokens()
    api = HttpGmailApi(tokens, recorder.client())
    with pytest.raises(AccessDenied) as caught:
        await api.get_message("m1")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert len(recorder.requests) == 2
    assert BODY_MARKER not in str(caught.value) and "bearer-" not in str(caught.value)


async def test_a_failed_refresh_during_the_retry_is_not_swallowed() -> None:
    class DeadGrant(RotatingTokens):
        async def access_token(self) -> str:
            if self.generation > 1:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "consent expired or revoked")
            return await super().access_token()

    recorder, tokens = Recorder(lambda r: httpx.Response(401)), DeadGrant()
    api = HttpGmailApi(tokens, recorder.client())
    with pytest.raises(PaError) as caught:
        await api.get_message("m1")
    assert not isinstance(caught.value, AccessDenied)  # the revocation, which does abandon
    assert len(recorder.requests) == 1


async def test_a_redirect_is_not_followed() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.test/steal"})

    api, _, recorder = gmail_api(route)
    with pytest.raises(PaError) as caught:
        await api.get_message("m1")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert [r.url.host for r in recorder.requests] == ["gmail.googleapis.com"]


async def test_a_non_allow_listed_host_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the base URL were ever pointed elsewhere, the client still refuses to send."""
    api, _, recorder = gmail_api(gmail_route)
    monkeypatch.setattr(gmail_http, "GMAIL_BASE", "https://evil.example.test/gmail/v1/users/me")
    with pytest.raises(PaError) as caught:
        await api.get_profile()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert recorder.requests == []


async def test_a_network_failure_is_source_unavailable() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"{BODY_MARKER} {request.url}")

    api, _, _ = gmail_api(route)
    with pytest.raises(PaError) as caught:
        await api.get_message("m1")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert BODY_MARKER not in str(caught.value)
    assert "ReadTimeout" in str(caught.value)


@pytest.mark.parametrize("body", ["not json", "[]"])
async def test_an_undecodable_reply_is_a_typed_error_without_the_body(body: str) -> None:
    api, _, _ = gmail_api(lambda r: httpx.Response(200, text=body))
    with pytest.raises(PaError) as caught:
        await api.get_message("m1")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


async def test_a_message_resource_of_the_wrong_shape_is_unusable_not_a_provider_failure() -> None:
    """A decoded JSON object that is not a message is that one message's problem (D3.20b B4);
    a body that does not decode at all stays a transient provider failure."""
    api, _, _ = gmail_api(lambda r: httpx.Response(200, text='{"id": 5}'))
    with pytest.raises(GmailMessageUnusable):
        await api.get_message("m1")


def gmail_batch() -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId("batch_http"),
        owner_id=OwnerId("owner_http"),
        connection_id=ConnectionId("conn_http"),
        connection_generation=1,
        query_fingerprint=payload_hash("q"),
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=NOW,
        updated_at=NOW,
    )


def gmail_adapter(api: HttpGmailApi) -> GmailAdapter:
    return GmailAdapter(
        api,
        owner_id=OwnerId("owner_http"),
        connection_id=ConnectionId("conn_http"),
        mailbox=MAILBOX,
        clock=VirtualClock(NOW),
    )


async def test_the_adapter_rebuilds_and_replays_through_the_http_client() -> None:
    api, _, _ = gmail_api(gmail_route)
    adapter = gmail_adapter(api)
    result = await adapter.fetch_page(gmail_batch(), None, None)
    assert isinstance(result, ProviderPage)
    assert [item.event.provider_id for item in result.items] == [MESSAGE_MARKER, "m2"]
    assert result.items[0].body.endswith(f"{BODY_MARKER} ação")
    assert result.next_page is not None  # the listing named a next page
    incremental = await adapter.fetch_page(gmail_batch(), "4000", None)
    assert isinstance(incremental, ProviderPage)
    # a1 added, d1 deleted, l2 lost INBOX (a DELETE revision); l1 only gained STARRED: ignored.
    assert {item.event.provider_id: item.event.event_kind.value for item in incremental.items} == {
        "a1": "email",
        "d1": "delete",
        "l2": "delete",
    }


async def test_the_adapter_reports_cursor_expired_on_a_404_history() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    api, _, _ = gmail_api(route)
    result = await gmail_adapter(api).fetch_page(gmail_batch(), "1", None)
    assert isinstance(result, CursorExpired)


# --- acceptance 5: Calendar --------------------------------------------------------------------


def calendar_api(
    route: Callable[[httpx.Request], httpx.Response],
) -> tuple[HttpCalendarApi, StaticTokens, Recorder]:
    recorder, tokens = Recorder(route), StaticTokens()
    return HttpCalendarApi(tokens, recorder.client()), tokens, recorder


def calendar_listing(*, next_page: str | None = None, final: bool = True) -> dict[str, object]:
    listing: dict[str, object] = {
        "kind": "calendar#events",
        "etag": '"p33abc"',
        "summary": "Owner",
        "updated": "2026-10-26T08:00:00.000Z",
        "timeZone": "Europe/Brussels",
        "accessRole": "owner",
        "defaultReminders": [{"method": "popup", "minutes": 10}],
        "items": [
            {
                "kind": "calendar#event",
                "etag": '"3501"',
                "id": EVENT_MARKER,
                "status": "confirmed",
                "htmlLink": "https://www.example.test/calendar/event?eid=x",
                "created": "2026-10-01T10:00:00.000Z",
                "updated": "2026-10-26T07:30:00.000Z",
                "summary": SUMMARY_MARKER,
                "description": DESCRIPTION_MARKER,
                "location": "Somewhere",
                "creator": {"email": SENDER_MARKER},
                "organizer": {"email": SENDER_MARKER, "self": True},
                "start": {"dateTime": "2026-12-24T19:00:00+01:00", "timeZone": "Europe/Brussels"},
                "end": {"dateTime": "2026-12-24T22:00:00+01:00", "timeZone": "Europe/Brussels"},
                "iCalUID": "evt9marker@example.test",
                "sequence": 2,
                "attendees": [{"email": MAILBOX, "responseStatus": "accepted"}],
                "reminders": {"useDefault": True},
                "eventType": "default",
                "conferenceData": {"entryPoints": [{"uri": "https://meet.example.test/x"}]},
            },
            {"kind": "calendar#event", "etag": '"3502"', "id": "cancelled1", "status": "cancelled"},
            {
                "etag": '"3503"',
                "id": "allday1",
                "status": "confirmed",
                "summary": "Feriado",
                "start": {"date": "2026-12-25"},
                "end": {"date": "2026-12-26"},
                "updated": "2026-10-20T00:00:00.000Z",
            },
        ],
    }
    if next_page is not None:
        listing["nextPageToken"] = next_page
    if final:
        listing["nextSyncToken"] = "sync-1"
    return listing


async def test_a_realistic_payload_with_extra_fields_parses() -> None:
    api, _, recorder = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    page = await api.list_events("primary", sync_token=None, page_token=None)
    assert [e.id for e in page.items] == [EVENT_MARKER, "cancelled1", "allday1"]
    assert page.items[0].summary == SUMMARY_MARKER
    assert page.items[0].start is not None
    assert page.items[0].start.time_zone == "Europe/Brussels"
    assert page.items[2].start is not None
    assert page.items[2].start.date == "2026-12-25"
    assert page.next_sync_token == "sync-1"
    assert page.next_page_token is None
    assert recorder.requests[0].url.path == "/calendar/v3/calendars/primary/events"


async def test_every_call_repeats_the_same_parameters() -> None:
    api, _, recorder = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    await api.list_events("primary", sync_token=None, page_token=None)
    await api.list_events("primary", sync_token=None, page_token="p2")
    await api.list_events("primary", sync_token="sync-0", page_token=None)
    await api.list_events("primary", sync_token="sync-0", page_token="p2")
    fixed = {"maxResults": ["100"], "showDeleted": ["true"], "singleEvents": ["false"]}
    assert recorder.params(0) == fixed
    assert recorder.params(1) == {**fixed, "pageToken": ["p2"]}
    assert recorder.params(2) == {**fixed, "syncToken": ["sync-0"]}
    assert recorder.params(3) == {**fixed, "syncToken": ["sync-0"], "pageToken": ["p2"]}


async def test_a_time_bound_is_sent_as_utc_time_min_on_every_page_of_the_listing() -> None:
    api, _, recorder = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    bound = datetime(2026, 7, 28, 8, 0, 5, 123456, tzinfo=UTC)
    await api.list_events("primary", sync_token=None, page_token=None, time_min=bound)
    await api.list_events("primary", sync_token=None, page_token="p2", time_min=bound)
    assert recorder.params(0)["timeMin"] == ["2026-07-28T08:00:05Z"]
    assert recorder.params(1)["timeMin"] == ["2026-07-28T08:00:05Z"]
    assert recorder.params(1)["pageToken"] == ["p2"]


async def test_no_time_bound_means_no_time_min_parameter() -> None:
    api, _, recorder = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    await api.list_events("primary", sync_token="sync-0", page_token=None)
    assert "timeMin" not in recorder.params()


async def test_the_calendar_id_is_one_path_segment() -> None:
    api, _, recorder = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    await api.list_events("a/b@example.test", sync_token=None, page_token=None)
    assert recorder.requests[0].url.raw_path.split(b"?")[0] == (
        b"/calendar/v3/calendars/a%2Fb%40example.test/events"
    )


async def test_410_is_sync_token_expired() -> None:
    api, tokens, _ = calendar_api(lambda r: httpx.Response(410, json={"error": {"code": 410}}))
    with pytest.raises(CalendarSyncTokenExpired):
        await api.list_events("primary", sync_token="old", page_token=None)
    assert tokens.invalidated == 0


async def test_400_is_bad_request() -> None:
    api, _, _ = calendar_api(lambda r: httpx.Response(400))
    with pytest.raises(CalendarBadRequest):
        await api.list_events("primary", sync_token=None, page_token="stale")


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, ErrorCategory.PERMISSION_DENIED),
        (429, ErrorCategory.RATE_LIMITED),
        (500, ErrorCategory.SOURCE_UNAVAILABLE),
        (404, ErrorCategory.SOURCE_UNAVAILABLE),
    ],
)
async def test_calendar_statuses_map_to_categories_without_echoing_the_body(
    status: int, category: ErrorCategory
) -> None:
    api, tokens, recorder = calendar_api(lambda r: httpx.Response(status, text=SUMMARY_MARKER))
    with pytest.raises(PaError) as caught:
        await api.list_events("primary", sync_token=None, page_token=None)
    assert caught.value.category is category
    assert SUMMARY_MARKER not in str(caught.value)
    assert len(recorder.requests) == (2 if status == 401 else 1)  # one retry of a 401, no more
    assert tokens.invalidated == (2 if status == 401 else 0)


async def test_an_invalid_event_page_is_typed_and_does_not_quote_event_text() -> None:
    body = calendar_listing()
    body["items"] = [{"id": EVENT_MARKER, "summary": SUMMARY_MARKER}]  # no etag
    api, _, _ = calendar_api(lambda r: httpx.Response(200, json=body))
    with pytest.raises(PaError) as caught:
        await api.list_events("primary", sync_token=None, page_token=None)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert SUMMARY_MARKER not in str(caught.value)
    assert EVENT_MARKER not in str(caught.value)


async def test_one_unparseable_event_is_a_rejected_item_not_a_failed_page() -> None:
    """D3.20b B4: a single event whose dates do not parse used to fail the whole page, so the
    calendar stopped syncing on it for good. It carries an ID and an ETag, which is all a
    quarantine row needs, and the page's other events are read."""
    body = calendar_listing()
    items = body["items"]
    assert isinstance(items, list)
    items.append(
        {
            "id": "broken1",
            "etag": '"9001"',
            "status": "confirmed",
            "summary": SUMMARY_MARKER,
            "start": {"dateTime": "next tuesday"},
            "end": {"dateTime": "2026-12-24T22:00:00+01:00"},
        }
    )
    api, _, _ = calendar_api(lambda r: httpx.Response(200, json=body))
    page = await api.list_events("primary", sync_token=None, page_token=None)
    assert [e.id for e in page.items] == [EVENT_MARKER, "cancelled1", "allday1"]
    (rejected,) = page.rejected
    assert (rejected.provider_id, rejected.revision) == ("broken1", '"9001"')
    assert rejected.reason.value == "invalid_item"
    assert SUMMARY_MARKER not in repr(page.rejected) and "tuesday" not in repr(page.rejected)


async def test_an_unparseable_tombstone_is_a_rejected_delete() -> None:
    body = calendar_listing()
    items = body["items"]
    assert isinstance(items, list)
    items.append(
        {"id": "gone1", "etag": '"9002"', "status": "cancelled", "start": {"dateTime": "never"}}
    )
    api, _, _ = calendar_api(lambda r: httpx.Response(200, json=body))
    page = await api.list_events("primary", sync_token=None, page_token=None)
    (rejected,) = page.rejected
    assert rejected.revision == f'{DELETE_REJECT_PREFIX}"9002"'


async def test_a_provider_cannot_smuggle_a_rejected_list_through_the_page_json() -> None:
    body = calendar_listing()
    body["rejected"] = [
        {"provider_id": "owner_command:x", "revision": "1", "reason": "invalid_item"}
    ]
    api, _, _ = calendar_api(lambda r: httpx.Response(200, json=body))
    page = await api.list_events("primary", sync_token=None, page_token=None)
    assert page.rejected == ()


async def test_a_calendar_redirect_is_not_followed() -> None:
    api, _, recorder = calendar_api(
        lambda r: httpx.Response(307, headers={"Location": "https://evil.example.test/x"})
    )
    with pytest.raises(PaError):
        await api.list_events("primary", sync_token=None, page_token=None)
    assert len(recorder.requests) == 1


async def test_get_calendar_id_reads_the_id_field() -> None:
    api, _, recorder = calendar_api(
        lambda r: httpx.Response(200, json={"id": MAILBOX, "summary": "x"})
    )
    assert await api.get_calendar_id("primary") == MAILBOX
    assert recorder.requests[0].url.path == "/calendar/v3/calendars/primary"


async def test_the_calendar_adapter_runs_over_the_http_client() -> None:
    api, _, _ = calendar_api(lambda r: httpx.Response(200, json=calendar_listing()))
    adapter = CalendarAdapter(api, "primary", principal=MAILBOX, now=lambda: NOW)
    result = await adapter.fetch_page(gmail_batch(), None, None)
    assert isinstance(result, ProviderPage)
    assert len(result.items) == 3
    assert result.final_token == "sync-1"


async def test_the_calendar_adapter_reports_cursor_expired_on_410() -> None:
    api, _, _ = calendar_api(lambda r: httpx.Response(410))
    adapter = CalendarAdapter(api, "primary", principal=MAILBOX, now=lambda: NOW)
    assert isinstance(await adapter.fetch_page(gmail_batch(), "old", None), CursorExpired)


# --- acceptance 6: probes ----------------------------------------------------------------------


def probe_route(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    query = parse_qs(request.url.query.decode())
    if request.url.host == "gmail.googleapis.com":
        if path.endswith("/history"):
            return httpx.Response(404)
        if path.endswith("/messages") and "pageToken" not in query:
            return httpx.Response(
                200,
                json={
                    "messages": [{"id": MESSAGE_MARKER, "threadId": THREAD_MARKER}],
                    "nextPageToken": "p2",
                },
            )
        if path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "m2", "threadId": "t2"}]})
        return gmail_route(request)
    if path.endswith("/calendars/primary"):
        return httpx.Response(200, json={"id": MAILBOX})
    if "syncToken" in query:
        return httpx.Response(410)
    return httpx.Response(200, json=calendar_listing())


def gmail_probe_inputs() -> tuple[HttpGmailApi, Recorder]:
    recorder = Recorder(probe_route)
    return HttpGmailApi(StaticTokens(), recorder.client(), page_size=25), recorder


async def test_the_gmail_probe_reports_facts_and_no_content() -> None:
    api, recorder = gmail_probe_inputs()
    report = await gmail_probe(api, SCOPES, clock=VirtualClock(NOW))
    text = json.dumps(report, sort_keys=True)
    for marker in MARKERS:
        assert marker not in text
    assert report["probe"] == "gmail"
    assert report["granted_scopes"] == sorted(SCOPES)
    # no account identifier of any kind, not even a hash (an address hash is guessable)
    assert "mailbox_hash" not in report
    assert payload_hash(MAILBOX) not in text
    assert not any("hash" in key for key in report)
    assert report["pages_read"] == 2
    assert report["messages_counted"] == 2
    assert report["last_page_reached"] is True
    assert report["incremental_token_obtained"] is True
    assert report["expired_history_check"] == "history_expired"
    assert report["newest_item_age_hours"] == 6.0  # message at 06:00, now 12:00
    seconds = report["page_seconds"]
    assert isinstance(seconds, list)
    assert len(seconds) == 2
    assert all(isinstance(s, float) and s >= 0 for s in seconds)
    # the expired-history check really asked Gmail for history ID 1
    history = [r for r in recorder.requests if r.url.path.endswith("/history")]
    assert parse_qs(history[0].url.query.decode())["startHistoryId"] == ["1"]
    assert report["recorded_at"] == NOW.isoformat()


async def test_the_gmail_probe_stops_after_two_pages() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            asked = parse_qs(request.url.query.decode()).get("pageToken", ["start"])[0]
            return httpx.Response(
                200,
                json={
                    "messages": [{"id": "m1", "threadId": "t1"}],
                    "nextPageToken": f"after-{asked}",
                },
            )
        if request.url.path.endswith("/history"):
            return httpx.Response(404)
        return gmail_route(request)

    recorder = Recorder(route)
    api = HttpGmailApi(StaticTokens(), recorder.client(), page_size=25)
    report = await gmail_probe(api, SCOPES, clock=VirtualClock(NOW))
    assert report["pages_read"] == 2
    assert report["last_page_reached"] is False
    listings = [r for r in recorder.requests if r.url.path.endswith("/messages")]
    assert len(listings) == 2


async def test_the_gmail_probe_reports_an_unmapped_history_answer_honestly() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/history"):
            return httpx.Response(200, json={"historyId": "5000"})
        return probe_route(request)

    recorder = Recorder(route)
    api = HttpGmailApi(StaticTokens(), recorder.client(), page_size=25)
    report = await gmail_probe(api, SCOPES, clock=VirtualClock(NOW))
    assert report["expired_history_check"] == "no_error"


async def test_the_calendar_probe_reports_facts_and_no_content() -> None:
    recorder = Recorder(probe_route)
    api = HttpCalendarApi(StaticTokens(), recorder.client())
    report = await calendar_probe(api, SCOPES, clock=VirtualClock(NOW))
    text = json.dumps(report, sort_keys=True)
    for marker in MARKERS:
        assert marker not in text
    assert report["probe"] == "calendar"
    assert "calendar_hash" not in report
    assert payload_hash(MAILBOX) not in text
    assert not any("hash" in key for key in report)
    assert report["pages_read"] == 1
    assert report["events_counted"] == 3
    assert report["last_page_reached"] is True
    assert report["incremental_token_obtained"] is True
    assert report["expired_sync_token_check"] == "sync_token_expired"
    # newest `updated` is 07:30, now 12:00
    assert report["newest_item_age_hours"] == 4.5
    assert report["granted_scopes"] == sorted(SCOPES)
    bogus = [r for r in recorder.requests if "syncToken" in r.url.query.decode()]
    assert len(bogus) == 1


async def test_the_calendar_probe_has_no_token_when_the_listing_does_not_end() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/calendars/primary"):
            return httpx.Response(200, json={"id": MAILBOX})
        if "syncToken" in request.url.query.decode():
            return httpx.Response(410)
        return httpx.Response(200, json=calendar_listing(next_page="more", final=False))

    api = HttpCalendarApi(StaticTokens(), Recorder(route).client())
    report = await calendar_probe(api, SCOPES, clock=VirtualClock(NOW))
    assert report["pages_read"] == 2
    assert report["last_page_reached"] is False
    assert report["incremental_token_obtained"] is False


class _Backend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def consented_store():
    from pa.connectors.google_auth import (
        CLIENT_ID_KEY,
        CLIENT_SECRET_KEY,
        GRANTED_SCOPES_KEY,
        REFRESH_TOKEN_KEY,
    )
    from pa.ops.secrets import SecretStore

    store = SecretStore(_Backend())
    store.set(CLIENT_ID_KEY, "synthetic-id.example.test")
    store.set(CLIENT_SECRET_KEY, "synthetic-secret")  # pragma: allowlist secret
    store.set(REFRESH_TOKEN_KEY, "synthetic-refresh")  # pragma: allowlist secret
    store.set(GRANTED_SCOPES_KEY, " ".join(SCOPES))
    return store


async def test_run_live_probe_refreshes_then_probes_and_reports_scopes() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(
                200,
                json={"access_token": BEARER, "expires_in": 3599, "scope": " ".join(SCOPES)},
            )
        assert request.headers["Authorization"] == f"Bearer {BEARER}"
        return probe_route(request)

    report = await run_live_probe(
        "calendar", consented_store(), transport=httpx.MockTransport(route), clock=VirtualClock(NOW)
    )
    assert report["probe"] == "calendar"
    assert report["granted_scopes"] == sorted(SCOPES)
    assert "error" not in report
    assert BEARER not in json.dumps(report)


async def test_run_live_probe_turns_a_revoked_consent_into_an_error_entry() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    report = await run_live_probe(
        "gmail", consented_store(), transport=httpx.MockTransport(route), clock=VirtualClock(NOW)
    )
    assert report["error"] == "permission_denied"
    assert "john google consent" in str(report["detail"])
    assert set(report) == {"probe", "recorded_at", "error", "detail"}


# --- where reports go: outside the repository ----------------------------------------------------


def repo_root() -> Path:
    return Path(live_probes.__file__).resolve().parents[3]


def stub_probe(monkeypatch: pytest.MonkeyPatch, report: dict[str, object]) -> list[str]:
    calls: list[str] = []

    async def fake(name: str, store: object, **kwargs: object) -> dict[str, object]:
        calls.append(name)
        return {"probe": name, "recorded_at": NOW.isoformat(), **report}

    monkeypatch.setattr(google_auth, "_open_store", consented_store)
    monkeypatch.setattr(live_probes, "run_live_probe", fake)
    return calls


def test_a_failed_probe_is_printed_and_not_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    stub_probe(monkeypatch, {"error": "permission_denied", "detail": "x"})
    assert app.main(["probe", "gmail"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "permission_denied"
    assert not (tmp_path / "probes").exists()  # an error never replaces the day's good report


def test_the_default_report_folder_is_the_data_dir_not_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    stub_probe(monkeypatch, {"pages_read": 1})
    assert app.main(["probe", "gmail"]) == 0
    written = tmp_path / "probes" / "gmail-2026-10-26.json"
    assert json.loads(written.read_text(encoding="utf-8"))["pages_read"] == 1
    assert repo_root() not in written.resolve().parents
    assert "wrote" in capsys.readouterr().out


def test_an_explicit_out_outside_the_repository_is_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    stub_probe(monkeypatch, {"pages_read": 1})
    out = tmp_path / "reports"
    assert app.main(["probe", "calendar", "--out", str(out)]) == 0
    assert (out / "calendar-2026-10-26.json").is_file()
    assert not (tmp_path / "data" / "probes").exists()


@pytest.mark.parametrize("inside", ["docs/probes", "docs/probes/sub", "."])
def test_an_out_inside_the_repository_is_refused_before_anything_runs(
    inside: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    calls = stub_probe(monkeypatch, {"pages_read": 1})
    target = repo_root() / inside
    existed = target.exists()
    assert app.main(["probe", "gmail", "--out", str(target)]) == 1
    assert "invalid_input" in capsys.readouterr().out
    assert calls == []  # no keyring read, no network
    assert target.exists() == existed
    assert not list((repo_root() / "docs" / "probes").glob("gmail-*.json"))


def test_a_relative_out_that_resolves_into_the_repository_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(repo_root())
    with pytest.raises(PaError) as caught:
        live_probes.ensure_outside_repository(Path("docs/probes"))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_an_out_inside_any_other_git_working_tree_is_refused(tmp_path: Path) -> None:
    (tmp_path / "clone" / ".git").mkdir(parents=True)
    with pytest.raises(PaError) as caught:
        live_probes.ensure_outside_repository(tmp_path / "clone" / "reports")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    # a worktree's `.git` is a file, not a folder
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    with pytest.raises(PaError):
        live_probes.ensure_outside_repository(tmp_path / "wt" / "x")


def test_gitignore_keeps_live_probe_reports_out_as_a_second_guard() -> None:
    lines = (repo_root() / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docs/probes/gmail-*.json" in lines
    assert "docs/probes/calendar-*.json" in lines


# --- D3.10: query, anchor once, label history ---------------------------------------------------

SCALE_QUERY = "newer_than:90d -category:promotions -category:social"


async def test_list_messages_sends_the_query_as_q_exactly() -> None:
    api, _, recorder = gmail_api(gmail_route, page_size=25)
    await api.list_messages(["INBOX"], None, query=SCALE_QUERY)
    assert recorder.params(1) == {
        "labelIds": ["INBOX"],
        "q": [SCALE_QUERY],
        "maxResults": ["25"],
    }


async def test_a_listing_without_a_query_sends_no_q() -> None:
    api, _, recorder = gmail_api(gmail_route)
    await api.list_messages(["INBOX"], None)
    assert "q" not in recorder.params(1)


async def test_a_listing_that_does_not_need_the_anchor_skips_getprofile() -> None:
    api, _, recorder = gmail_api(gmail_route)
    listing = await api.list_messages(["INBOX"], "page-2", query=SCALE_QUERY, need_anchor=False)
    assert [r.url.path.rsplit("/", 1)[-1] for r in recorder.requests] == ["messages"]
    assert listing.history_id == ""
    assert recorder.params(0)["pageToken"] == ["page-2"]


async def test_the_adapter_reads_the_profile_once_over_a_two_page_rebuild() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/profile"):
            return profile_response("7000")
        if path.endswith("/messages"):
            if "pageToken" in parse_qs(request.url.query.decode()):
                return httpx.Response(200, json={"messages": [{"id": "p2", "threadId": "t2"}]})
            return httpx.Response(
                200, json={"messages": [{"id": "p1", "threadId": "t1"}], "nextPageToken": "next"}
            )
        return httpx.Response(200, json=message_json(path.rsplit("/", 1)[-1]))

    api, _, recorder = gmail_api(route)
    adapter = gmail_adapter(api)
    first = await adapter.fetch_page(gmail_batch(), None, None)
    assert isinstance(first, ProviderPage) and first.next_page is not None
    second = await adapter.fetch_page(gmail_batch(), None, first.next_page)
    assert isinstance(second, ProviderPage)
    assert second.final_token == "7000"  # the anchor read before page one
    paths = [r.url.path.rsplit("/", 1)[-1] for r in recorder.requests]
    assert paths.count("profile") == 1
    listing_params = [recorder.params(i) for i, p in enumerate(paths) if p == "messages"]
    assert [p["q"] for p in listing_params] == [[SCALE_QUERY], [SCALE_QUERY]]
    assert all(r.method == "GET" for r in recorder.requests)


# --- D3.3 diagnostics: which call, which reason, whether Retry-After came -----------------------


@pytest.mark.parametrize(
    ("call", "invoke"),
    [
        ("getProfile", lambda api: api.get_profile()),
        ("messages.list", lambda api: api.list_messages(("INBOX",), None, need_anchor=False)),
        ("history.list", lambda api: api.list_history("4000", None)),
        ("messages.get", lambda api: api.get_message("m1")),
    ],
)
@pytest.mark.parametrize(
    ("headers", "tail"), [({}, "no Retry-After"), ({"Retry-After": "7"}, "Retry-After present")]
)
async def test_a_rate_limit_names_the_call_the_reason_and_the_header_and_nothing_else(
    call: str, invoke: Any, headers: dict[str, str], tail: str
) -> None:
    body = {
        "error": {
            "code": 403,
            "message": "SECRET-TEXT mail subject",
            "errors": [{"reason": "userRateLimitExceeded", "message": "SECRET-TEXT"}],
        }
    }
    api, _, _ = gmail_api(lambda r: httpx.Response(403, json=body, headers=headers))
    with pytest.raises(RateLimited) as caught:
        await invoke(api)
    assert caught.value.failure.message == (
        f"gmail api rate limited on {call} (HTTP 403, reason userRateLimitExceeded, {tail})"
    )
    assert (caught.value.call, caught.value.reason) == (call, "userRateLimitExceeded")
    assert caught.value.retry_after_present is bool(headers)
    assert "SECRET" not in str(caught.value)


async def test_a_429_without_a_reason_body_says_so() -> None:
    api, _, _ = gmail_api(lambda r: httpx.Response(429, text="not json"))
    with pytest.raises(RateLimited) as caught:
        await api.get_message("m1")
    assert caught.value.failure.message == (
        "gmail api rate limited on messages.get (HTTP 429, reason no reason code, no Retry-After)"
    )


@pytest.mark.parametrize("charset", ["zlib", "hex", "base64", "rot13", "idna"])
async def test_a_non_text_charset_label_is_read_as_utf8_and_never_fails_the_page(
    charset: str,
) -> None:
    """Audit2-3: codecs.lookup accepts non-text codecs, whose decode raised and pinned the sync."""
    payload = {
        "mimeType": "text/plain",
        "filename": "",
        "headers": [
            {"name": "Content-Type", "value": f"text/plain; charset={charset}"},
            {"name": "From", "value": SENDER_MARKER},
        ],
        "body": {"data": b64("hello poison")},
    }

    def route(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/profile"):
            return profile_response()
        if path.endswith("/messages"):
            return httpx.Response(
                200,
                json={
                    "messages": [
                        {"id": "good1", "threadId": "t1"},
                        {"id": "bad1", "threadId": "t2"},
                    ]
                },
            )
        mid = path.rsplit("/", 1)[-1]
        return httpx.Response(
            200, json=message_json(mid, payload=payload if mid == "bad1" else None)
        )

    api, _, _ = gmail_api(route)
    assert (await api.get_message("bad1")).body == "hello poison"
    result = await gmail_adapter(api).fetch_page(gmail_batch(), None, None)
    assert isinstance(result, ProviderPage)
    assert [item.event.provider_id for item in result.items] == ["good1", "bad1"]
