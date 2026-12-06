"""Deadlines read from a watched site become obligations, by code (AD-42 rule 5).

A watched site publishes one source event per deadline (provider `browser_site`), through the same
staging, publication and change gate as mail. Its body is the typed `LehoItem` the replay
validated, so no model reads it: when job materialization reaches a new revision it calls
`project_site_event_in` in its own transaction. A new deadline proposes an obligation (the owner
accepts or dismisses it, and the new-task notice tells them); a changed one revises the same
obligation (keyed on the site and the item, never on the text), with its reminders derived again;
an unchanged replay publishes nothing, so nothing here runs. A removed deadline is a delete event,
which the existing retraction route handles (the obligation is flagged for review).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from pydantic import ValidationError

from pa.core.canonical import canonical_json, stable_key
from pa.core.ids import EventId, ObligationId, OwnerId, new_id
from pa.core.models import (
    CLOSURE_FOR_KIND,
    EvidenceRef,
    LehoItem,
    LinkOutcome,
    Obligation,
    ObligationKind,
    ObligationState,
    RetentionState,
)
from pa.db.codec import from_text
from pa.db.jobs import SITE_PROVIDER
from pa.db.obligations import ObligationRepository
from pa.obligations.service import derive_reminder_in, is_open, merge_evidence
from pa.workflows.model import has_hidden_characters

__all__ = ["SITE_PROVIDER", "project_site_event_in", "site_item_body", "site_item_title"]

MAX_TITLE = 200


def site_item_body(item: LehoItem) -> str:
    """The stored text of one deadline: its typed record as canonical JSON."""
    return canonical_json(item.model_dump(mode="json")).decode("utf-8")


def site_item_title(item: LehoItem) -> str:
    title = item.title if item.course is None else f"{item.title} ({item.course})"
    return title[:MAX_TITLE]


def project_site_event_in(
    conn: sqlite3.Connection, owner_id: str, event_id: str, now: datetime
) -> str:
    """Create or revise the obligation of one published deadline revision, in the caller's
    transaction. Returns the route reason (content-free)."""
    row = conn.execute(
        "SELECT e.event_id, e.connection_id, e.resource_id, e.provider_id, e.revision,"
        " e.observed_at, b.body FROM source_events e JOIN source_bodies b"
        " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
        " WHERE e.owner_id = ? AND e.event_id = ? AND e.retention = ?"
        " AND e.body_ref IS NOT 'dropped'",
        (owner_id, event_id, RetentionState.RETAINED.value),
    ).fetchone()
    if row is None:
        return "site_unreadable"
    try:
        item = LehoItem.model_validate_json(row["body"])
    except ValidationError:
        return "site_unreadable"
    if has_hidden_characters(site_item_title(item)):
        return "site_unreadable"  # the replay drops such rows; a stored body does not skip that
    body: str = row["body"]
    evidence = EvidenceRef(
        source_event_id=EventId(row["event_id"]),
        revision=row["revision"],
        provider_id=row["provider_id"],
        span_start=0,
        span_end=len(body),
        observed_at=from_text(row["observed_at"]),
    )
    owner = OwnerId(owner_id)
    key = stable_key("site_item", owner_id, row["connection_id"], row["provider_id"])
    title = site_item_title(item)
    current = ObligationRepository.by_creation_key(conn, owner, key)
    if current is None:
        created = Obligation(
            obligation_id=ObligationId(new_id("obl")),
            owner_id=owner,
            creation_key=key,
            kind=ObligationKind.DEADLINE,
            title=title,
            state=ObligationState.PROPOSED,
            due=item.due,
            tentative=False,
            evidence=(evidence,),
            revision=1,
            closure=CLOSURE_FOR_KIND[ObligationKind.DEADLINE],
            created_at=now,
            updated_at=now,
        )
        ObligationRepository.insert(conn, created, row["connection_id"], row["resource_id"])
        # "created" is the reason the new-task notice scan announces.
        ObligationRepository.insert_event(
            conn, created, None, LinkOutcome.CREATED.value, None, created.evidence
        )
        derive_reminder_in(conn, created, now)
        return "site_created"
    if not is_open(current.state):
        return "site_closed"  # the owner finished or dismissed it: a later read does not reopen
    if current.title == title and current.due == item.due:
        return "site_unchanged"
    revised = current.model_copy(
        update={
            "title": title,
            "due": item.due,
            "evidence": merge_evidence(current.evidence, (evidence,)),
            "revision": current.revision + 1,
            "updated_at": max(now, current.updated_at),
        }
    )
    ObligationRepository.update(conn, revised, current.revision)
    ObligationRepository.update_details(conn, revised, revised.revision)
    ObligationRepository.insert_event(
        conn, revised, current.state, "site_revised", None, (evidence,)
    )
    derive_reminder_in(conn, revised, revised.updated_at)
    return "site_revised"
