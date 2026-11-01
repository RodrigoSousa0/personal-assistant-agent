"""Shared synthetic world for the Ask John AI tests (D4.11 part a).

Built on the D6 world (one owner, a chat connection, an obligation) plus a calendar connection,
calendar events with titles, messages and obligations with resolved dues. Models are scripted
`FunctionModel`s that record every request. All names and texts are synthetic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.connectors.calendar import CalendarEvent, render_body
from pa.connectors.fake_calendar import timed
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    normalise_when,
)
from pa.db.codec import to_text
from pa.db.store import Store
from tests.integration.d6_support import (
    CALENDAR_CONN,
    FAMILY,
    OTHER,
    OWNER,
    SOURCE_CONN,
    World,
    build_world,
    ctx,
    ensure_calendar,
)

__all__ = [
    "CALENDAR_CONN",
    "OTHER",
    "OTHER_CALENDAR",
    "OWNER",
    "Script",
    "World",
    "add_task",
    "answer",
    "build_world",
    "fingerprint",
    "general",
    "put_event",
    "put_message",
    "start_world",
]

UPDATED = datetime(2026, 10, 20, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
_ALIAS = re.compile(r"^(E\d+) \| ", re.MULTILINE)


OTHER_CALENDAR = ConnectionId("conn_calendar_other_owner")


def start_world(world: World) -> World:
    """Add the calendar connection (and the other owner's) to a D6 world and return it."""
    ensure_calendar(world.store, world.ctx, UPDATED)
    world.store.connections.register_connection(
        ctx(OTHER),
        Connection(
            connection_id=OTHER_CALENDAR,
            owner_id=OTHER,
            provider="calendar_fixture",
            provider_principal="principal_calendar",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        UPDATED,
    )
    return world


def put_event(
    world: World,
    provider_id: str,
    title: str,
    start: str,
    end: str,
    *,
    description: str = "",
    revision: str = "1",
    status: str = "confirmed",
    owner: OwnerId = OWNER,
    connection: ConnectionId = CALENDAR_CONN,
    updated_minute: int = 0,
    kind: EventKind = EventKind.CALENDAR_CHANGE,
) -> EventId:
    """Store a calendar change (the adapter's own rendering) and project it."""
    caller = ctx(owner)
    event = CalendarEvent(
        id=provider_id,
        etag=revision,
        status=status,
        summary=title,
        description=description,
        start=timed(start, "Europe/Brussels"),
        end=timed(end, "Europe/Brussels"),
    )
    text = "" if kind is EventKind.DELETE else render_body(event)
    event_id = EventId(f"evt_cal_{owner}_{provider_id}_{revision}")
    source = SourceEvent(
        event_id=event_id,
        owner_id=owner,
        connection_id=connection,
        connection_generation=1,
        provider_id=provider_id,
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=kind,
        provider_principal="principal_calendar",
        resource_id="cal_primary",
        occurrence_key=f"cal_primary|{provider_id}|",
        source_revision_at=UPDATED + updated_minute * MINUTE,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=UPDATED + updated_minute * MINUTE,
        ),
        observed_at=UPDATED + updated_minute * MINUTE,
        content_hash=content_hash(text),
    )
    world.store.events.record_source_event(caller, source, text)
    world.store.jobs.materialize_jobs(caller, UPDATED + 60 * MINUTE)
    return event_id


def put_message(world: World, key: str, body: str, observed: datetime) -> EventId:
    event_id = EventId(f"evt_msg_{key}")
    world.store.events.record_source_event(
        world.ctx,
        SourceEvent(
            event_id=event_id,
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            connection_generation=1,
            provider_id=f"msg_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id=FAMILY,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=observed,
                zone="Europe/Brussels",
            ),
            observed_at=observed,
            content_hash=content_hash(body),
        ),
        body,
    )
    return event_id


def add_task(
    world: World, title: str, due: TimeWindow, *, key: str, state: ObligationState | None = None
) -> ObligationId:
    """An obligation with a resolved due, over a message of its own as evidence."""
    message = put_message(world, f"task_{key}", f"Please deal with: {title}", UPDATED)
    window_id = f"win_{key}"
    with world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (
                window_id,
                OWNER,
                SOURCE_CONN,
                FAMILY,
                to_text(UPDATED),
                to_text(UPDATED),
                to_text(UPDATED),
            ),
        )
    result = world.obligations.create_or_link(
        world.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id=window_id,
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.DEADLINE,
            state=state or ObligationState.ACTIVE,
            tentative=False,
            title=title,
            due=due,
            when_key=normalise_when(key),
            evidence=(
                EvidenceRef(
                    source_event_id=message,
                    revision="1",
                    provider_id=f"msg_task_{key}",
                    span_start=0,
                    span_end=5,
                    observed_at=UPDATED,
                ),
            ),
            requested_at=UPDATED,
        ),
    )
    assert result.obligation_id is not None
    return result.obligation_id


def fingerprint(store: Store) -> dict[str, tuple[int, str]]:
    """Row count and a content digest of every table: equal before and after proves no write."""
    out: dict[str, tuple[int, str]] = {}
    with store.db.reader() as conn:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                " AND name NOT LIKE '%_fts%' ORDER BY name"
            )
        ]
        for table in tables:
            rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY 1, 2').fetchall()  # noqa: S608 - names from sqlite_master
            digest = content_hash(json.dumps([list(map(str, r)) for r in rows]))
            out[table] = (len(rows), digest)
    return out


@dataclass
class Script:
    """A scripted FunctionModel. Each response is a JSON string, an `Exception`, or a callable
    taking the rendered prompt and returning the JSON string. Every request is recorded."""

    responses: Sequence[str | Exception | Callable[[str], str]]
    on_call: Callable[[], None] | None = None
    prompts: list[str] = field(default_factory=list)
    systems: list[str] = field(default_factory=list)
    tool_counts: list[int] = field(default_factory=list)

    @property
    def calls(self) -> int:
        return len(self.prompts)

    @property
    def model(self) -> FunctionModel:
        async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            prompt = _user_text(messages)
            self.prompts.append(prompt)
            self.systems.append(info.instructions or "")
            self.tool_counts.append(len(info.function_tools) + len(info.output_tools))
            if self.on_call is not None:
                self.on_call()
            value = self.responses[min(len(self.prompts) - 1, len(self.responses) - 1)]
            if isinstance(value, Exception):
                raise value
            text = value(prompt) if callable(value) else value
            return ModelResponse(
                parts=[TextPart(text)], usage=RequestUsage(input_tokens=400, output_tokens=40)
            )

        return FunctionModel(
            fn,
            model_name="synthetic-ask",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )


def _user_text(messages: list[ModelMessage]) -> str:
    out: list[str] = []
    for message in messages:
        for part in getattr(message, "parts", ()):
            content: Any = getattr(part, "content", None)
            if getattr(part, "part_kind", "") == "user-prompt" and isinstance(content, str):
                out.append(content)
    return "\n".join(out)


def answer(text: str, *ids: str, abstained: bool = False, kind: str | None = None) -> str:
    """One model reply as JSON. `kind` defaults to what the old two-state flag meant: abstained,
    or grounded (an answer that must cite)."""
    chosen = kind or ("abstained" if abstained else "grounded")
    return json.dumps({"text": text, "evidence_ids": list(ids), "kind": chosen})


def general(text: str) -> str:
    """A general-chat reply: it cites nothing."""
    return answer(text, kind="general")


def aliases(prompt: str) -> list[str]:
    """The evidence aliases a rendered prompt supplies, in order."""
    return _ALIAS.findall(prompt)
