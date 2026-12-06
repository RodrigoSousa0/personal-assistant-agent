"""Writes the `preference.profile.<section>` fact an older database may hold (one fact per
section, `label=value` lines, each cited to the owner chat message that states it).

Production no longer writes these rows (the owner-profile recorder was removed in Audit 4), but
the memory index and `/forget chat` must still find and erase them, so those tests build the row
here, with the same `FeedbackService` call the recorder used.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.core.canonical import stable_key
from pa.core.clock import Clock
from pa.core.ids import EntityId, EventId, FactId
from pa.core.models import (
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactReceipt,
    FeedbackCommand,
    FeedbackKind,
    TimeWindow,
    TrustedContext,
)
from pa.db.store import Store
from pa.memory.feedback import FeedbackService
from pa.memory.owner_profile import PROFILE_PREDICATE_PREFIX


def write_profile_section(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    entity: EntityId,
    section: str,
    lines: Sequence[tuple[object, str, str]],
) -> FactReceipt:
    """One fact for `section` from `(event_id, label, value)` lines; each value must appear in
    its message."""
    refs: list[EvidenceRef] = []
    lines_key = [f"{e}|{label}|{value}" for e, label, value in lines]
    for event_id, _label, value in lines:
        event = store.events.get_event(ctx, EventId(str(event_id)))
        body = store.events.get_body(ctx, EventId(str(event_id)))
        assert event is not None and body is not None
        start = body.index(value)
        refs.append(
            EvidenceRef(
                source_event_id=event.event_id,
                revision=event.revision,
                provider_id=event.provider_id,
                span_start=start,
                span_end=start + len(value),
                observed_at=event.observed_at,
            )
        )
    observed = max(ref.observed_at for ref in refs)
    predicate = f"{PROFILE_PREDICATE_PREFIX}{section}"
    key = "profile_rows:" + stable_key(ctx.owner_id, section, *lines_key)[:32]
    with store.db.reader() as conn:
        heads = conn.execute(
            "SELECT c.fact_id FROM fact_changes c WHERE c.owner_id = ? AND c.subject_id = ?"
            " AND c.predicate = ? AND c.operation = 'assert' AND NOT EXISTS ("
            "SELECT 1 FROM fact_supersessions s WHERE s.owner_id = c.owner_id"
            " AND s.target_fact_id = c.fact_id)",
            (ctx.owner_id, entity, predicate),
        ).fetchall()
        slot = conn.execute(
            "SELECT revision FROM fact_slots WHERE owner_id = ? AND subject_id = ?"
            " AND predicate = ?",
            (ctx.owner_id, entity, predicate),
        ).fetchone()
    delta = FactDelta(
        mutation_key=key,
        subject_id=entity,
        predicate=predicate,
        operation=FactOperation.ASSERT,
        value="\n".join(f"{label}={value}" for _e, label, value in lines),
        effective=TimeWindow(start=observed, uncertain=False),
        observed_at=observed,
        evidence=tuple(dict.fromkeys(refs)),
        authority=FactAuthority.OWNER,
        supersedes=tuple(FactId(r["fact_id"]) for r in heads),
        expected_revision=0 if slot is None else slot["revision"],
    )
    return (
        FeedbackService(store, clock)
        .apply(ctx, FeedbackCommand(feedback_key=key, kind=FeedbackKind.PREFERENCE, delta=delta))
        .fact
    )
