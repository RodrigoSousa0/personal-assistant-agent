"""The fixed scenario behind the lexical-profile golden (D4.9 acceptance 5).

It uses only APIs that existed before D4.9 (`ContextBuilder(store, clock)`, `build_with_trace`),
so the same file runs unchanged against the pre-D4.9 tree. The golden in
`golden/lexical_context_golden.json` was produced that way: this file, run with the pre-D4.9 source
on the path, wrote it. A change to the lexical selection now fails the comparison instead of
slipping through as "both profiles agree with each other". Synthetic text only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pa.agents.context_builder import ContextBuilder
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store

NOW = datetime(2026, 10, 23, 12, tzinfo=UTC)
OWNER = OwnerId("golden_owner")
CONNECTION = ConnectionId("golden_connection")
BODIES = {
    "trigger": "Where is the golden appointment?",
    "north": "Golden appointment location is north of the river.",
    "south": "The golden appointment moved south last week.",
    "other": "Unrelated note about groceries and milk.",
    "legacy": "Golden appointment: bring the documents.",
}


def run(db_path: Path) -> list[dict[str, object]]:
    """Build the contexts of the scenario; the result is JSON-serialisable and deterministic."""
    ctx = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(db_path) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=CONNECTION,
                owner_id=OWNER,
                provider="fixture",
                provider_principal="golden_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        ids: dict[str, EventId] = {}
        for minute, (name, body) in enumerate(BODIES.items()):
            at = NOW.replace(hour=11, minute=minute)
            ids[name] = EventId(f"golden_{name}")
            store.events.record_source_event(
                ctx,
                SourceEvent(
                    event_id=ids[name],
                    owner_id=OWNER,
                    connection_id=CONNECTION,
                    connection_generation=1,
                    provider_id=f"provider_{name}",
                    revision="1",
                    revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                    event_kind=EventKind.MESSAGE,
                    provider_principal="golden_principal",
                    resource_id="golden_thread",
                    observed_at=at,
                    content_hash=content_hash(body),
                    anchor=TemporalAnchor(
                        precision=TemporalPrecision.INSTANT,
                        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                        at=at,
                        zone="Europe/Brussels",
                    ),
                ),
                body,
            )
        builder = ContextBuilder(store, VirtualClock(NOW.replace(hour=13)))
        requests = {
            "term": dict(history_query="appointment"),
            "two_terms": dict(history_query="golden appointment"),
            "no_match": dict(history_query="zebracorn"),
            "exact_only": dict(history_exact_ids=(ids["other"],)),
            "term_and_exact": dict(history_query="appointment", history_exact_ids=(ids["other"],)),
            "limited": dict(history_query="appointment", history_limit=1),
        }
        results: list[dict[str, object]] = []
        for label, fields in requests.items():
            built = builder.build_with_trace(
                ctx,
                ContextRequest(
                    condition=ContextCondition.B0,
                    connection_ids=(CONNECTION,),
                    trigger_event_ids=(ids["trigger"],),
                    cutoff=NOW,
                    valid_at=NOW,
                    **fields,  # type: ignore[arg-type]  # a fixed table of ContextRequest fields
                ),
            )
            results.append({"request": label, "built": json.loads(built.model_dump_json())})
    return results
