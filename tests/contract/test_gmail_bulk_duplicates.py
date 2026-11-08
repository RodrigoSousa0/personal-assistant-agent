"""A repeated header cannot hide behind its first copy in the live client (D3.x review)."""

from __future__ import annotations

import httpx
import pytest
from tests.contract.test_gmail_bulk_http import Tokens, message_json

from pa.connectors.gmail_filter import classify_bulk
from pa.connectors.gmail_http import HttpGmailApi
from pa.connectors.google_auth import build_google_client


def api_with(headers: list[dict[str, str]]) -> HttpGmailApi:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=message_json(headers))

    return HttpGmailApi(Tokens(), build_google_client(httpx.MockTransport(route)))


FROM = {"name": "From", "value": "Shop <deals@shop.example.test>"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "extra",
    [
        [("Precedence", "first-class"), ("Precedence", "bulk")],
        [("precedence", "bulk"), ("Precedence", "first-class")],
        [("Auto-Submitted", "no"), ("Auto-Submitted", "auto-generated")],
        [("List-Id", "<a.example.test>"), ("List-Id", "<b.example.test>")],
    ],
)
async def test_a_duplicate_header_still_marks_the_message_bulk(
    extra: list[tuple[str, str]],
) -> None:
    api = api_with([FROM, *({"name": n, "value": v} for n, v in extra)])

    assert classify_bulk((await api.get_message("m1")).bulk) is not None
    assert classify_bulk((await api.get_message_headers("m1")).bulk) is not None


@pytest.mark.anyio
async def test_harmless_duplicates_stay_harmless() -> None:
    api = api_with(
        [
            FROM,
            {"name": "Precedence", "value": "first-class"},
            {"name": "Precedence", "value": "normal"},
            {"name": "Auto-Submitted", "value": "no"},
            {"name": "Auto-Submitted", "value": "No"},
        ]
    )
    assert classify_bulk((await api.get_message("m1")).bulk) is None
    assert classify_bulk((await api.get_message_headers("m1")).bulk) is None
