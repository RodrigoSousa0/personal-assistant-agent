"""The live Gmail client reads the headers the bulk gate needs (D3.x). Synthetic data only.

`messages.get` in the full format already carries every header; the metadata read used by the
one-time re-check asks for the gate's headers only, so no subject and no body part comes back.
"""

from __future__ import annotations

import httpx
import pytest

from pa.connectors.gmail import GmailMessageNotFound
from pa.connectors.gmail_filter import BULK_HEADER_NAMES, BulkHeaders
from pa.connectors.gmail_http import HttpGmailApi
from pa.connectors.google_auth import build_google_client

HEADERS = [
    {"name": "From", "value": "Shop <deals@shop.example.test>"},
    {"name": "list-unsubscribe", "value": "<https://shop.example.test/u>"},
    {"name": "List-Id", "value": "<deals.shop.example.test>"},
    {"name": "Precedence", "value": "bulk"},
    {"name": "Auto-Submitted", "value": "auto-generated"},
    {"name": "X-Auto-Response-Suppress", "value": "All"},
]


class Tokens:
    async def access_token(self) -> str:
        return "synthetic-token"

    def invalidate(self, rejected: str | None = None) -> None:
        return None


def message_json(headers: list[dict[str, str]]) -> dict[str, object]:
    return {
        "id": "m1",
        "threadId": "t1",
        "labelIds": ["INBOX"],
        "historyId": "4999",
        "internalDate": "1792000000000",
        "payload": {"mimeType": "text/plain", "headers": headers, "body": {"size": 0}},
    }


def client(seen: list[httpx.Request], status: int = 200) -> HttpGmailApi:
    def route(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=message_json(HEADERS))

    return HttpGmailApi(Tokens(), build_google_client(httpx.MockTransport(route)))


@pytest.mark.anyio
async def test_the_full_and_the_metadata_reads_map_the_same_bulk_headers() -> None:
    seen: list[httpx.Request] = []
    api = client(seen)

    full = await api.get_message("m1")
    meta = await api.get_message_headers("m1")

    expected = BulkHeaders(
        list_unsubscribe="<https://shop.example.test/u>",
        list_id="<deals.shop.example.test>",
        precedence="bulk",
        auto_submitted="auto-generated",
        auto_response_suppress="All",
    )
    assert full.bulk == meta.bulk == expected
    assert meta.from_ == "Shop <deals@shop.example.test>"
    assert meta.label_ids == ("INBOX",)


@pytest.mark.anyio
async def test_the_metadata_read_asks_for_the_gate_headers_and_nothing_else() -> None:
    seen: list[httpx.Request] = []
    api = client(seen)

    await api.get_message("m1")
    await api.get_message_headers("m1")

    assert seen[0].url.params["format"] == "full"
    assert seen[1].url.params["format"] == "metadata"
    asked = seen[1].url.params.get_list("metadataHeaders")
    assert asked == list(BULK_HEADER_NAMES)
    assert "Subject" not in asked


@pytest.mark.anyio
async def test_a_missing_message_is_not_found_on_the_metadata_read() -> None:
    seen: list[httpx.Request] = []
    api = client(seen, status=404)

    with pytest.raises(GmailMessageNotFound):
        await api.get_message_headers("m1")
