"""A stateful stand-in for the Google Calendar events API, for `httpx.MockTransport` (D4.15).

Synthetic only. It inserts (409 on a taken id, as Google does for a client-supplied id), reads,
patches and deletes with an `If-Match` ETag (412 when stale; 410 for an event that was already
deleted, as Google answers). A knob loses the answer once after the provider acted, which is the
failure that makes an outcome unknown.
"""

from __future__ import annotations

import json

import httpx


class FakeCalendarServer:
    def __init__(self, calendar_id: str = "primary") -> None:
        self.base = f"/calendar/v3/calendars/{calendar_id}/events"
        self.events: dict[str, dict[str, object]] = {}
        self.requests: list[httpx.Request] = []
        self.lose_answer_once = False
        self.gone: set[str] = set()  # deleted earlier: 410 on delete, read back as cancelled
        self._revision = 0

    def _etag(self) -> str:
        self._revision += 1
        return f'"etag-{self._revision}"'

    def seed(self, event_id: str, summary: str, start: str, end: str, etag: str) -> None:
        self.events[event_id] = {
            "id": event_id,
            "summary": summary,
            "start": {"dateTime": start},
            "end": {"dateTime": end},
            "etag": etag,
            "status": "confirmed",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        assert path.startswith(self.base), path
        event_id = path.removeprefix(self.base).strip("/")
        if request.method == "POST":
            body = json.loads(request.content)
            if body["id"] in self.events:
                return httpx.Response(409, json={"error": {"errors": [{"reason": "duplicate"}]}})
            self.events[body["id"]] = {**body, "etag": self._etag(), "status": "confirmed"}
            if self.lose_answer_once:
                self.lose_answer_once = False
                raise httpx.ReadTimeout("the answer was lost", request=request)
            return httpx.Response(200, json=self.events[body["id"]])
        if request.method == "PATCH":
            held = self.events.get(event_id)
            if held is None:
                return httpx.Response(404, json={})
            if request.headers.get("If-Match") != held["etag"]:
                return httpx.Response(412, json={})
            held.update(json.loads(request.content))
            held["etag"] = self._etag()
            return httpx.Response(200, json=held)
        if request.method == "DELETE":
            if event_id in self.gone:
                return httpx.Response(410, json={"error": {"errors": [{"reason": "deleted"}]}})
            held = self.events.get(event_id)
            if held is None:
                return httpx.Response(404, json={})
            if request.headers.get("If-Match") != held["etag"]:
                return httpx.Response(412, json={})
            del self.events[event_id]
            self.gone.add(event_id)
            if self.lose_answer_once:
                self.lose_answer_once = False
                raise httpx.ReadTimeout("the answer was lost", request=request)
            return httpx.Response(204)
        if request.method == "GET":
            if event_id in self.gone:
                return httpx.Response(410, json={})
            found = self.events.get(event_id)
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={})
        return httpx.Response(405)
