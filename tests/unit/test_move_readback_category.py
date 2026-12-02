"""A move whose read-back fails is verifier_failed whatever the read failed with (Audit2-2)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.receipts import verify
from pa.connectors.calendar_write import GoogleCalendarWriter, build_google_sync_client
from pa.core.ids import ActionId, OwnerId
from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text


class Tokens:
    def access_token(self) -> str:
        return "tok"  # pragma: allowlist secret

    def invalidate(self) -> None: ...

    def problem(self) -> str | None:
        return None


def writer(status_on_get: int) -> GoogleCalendarWriter:
    def route(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(status_on_get, json={})
        return httpx.Response(200, json={"etag": '"2"'})

    return GoogleCalendarWriter(
        Tokens(),
        build_google_sync_client(httpx.MockTransport(route)),
        calendar_id="primary",
        connection_id="c1",
        payload_of=lambda _: None,
    )


def move_payload() -> ActionPayload:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    return ActionPayload(
        owner_id=OwnerId("o1"),
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="primary",
        arguments={
            "calendar_id": "primary",
            "event_id": "evt1",
            "etag": '"1"',
            "title": "x",
            "start": to_text(datetime(2026, 10, 25, 1, tzinfo=UTC)),
            "end": to_text(datetime(2026, 10, 25, 2, tzinfo=UTC)),
        },
        policy_revision=POLICY_REVISION,
    )


@pytest.mark.parametrize("status", [503, 429, 401])
def test_move_readback_failure_category(status: int) -> None:
    w = writer(status)
    payload = move_payload()
    ack = w.execute(payload, "a1")  # the PATCH succeeded: the event moved
    with pytest.raises(PaError) as moved:
        verify(payload, ack, w, action_id=ActionId("a1"))
    # The chat then reports "unknown, check the calendar" (settle_calendar_action maps
    # verifier_failed to it), never "Not done" for a move that happened.
    assert moved.value.category is ErrorCategory.VERIFIER_FAILED
