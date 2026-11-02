"""Prepared flight options, read from storage (D4.17d).

The preparation step (`pa.ops.prepare`) stores a completed `SpecialistPublication` per task
revision; its `result.offers` are the typed flight options the ladder read. These two readers
serve the chat agent's pack (which tasks have options: ids only) and the `offers` tool (the
options). Both are read-only: nothing is run, no model is asked, and the options are observed web
data that the caller must treat as untrusted.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from pydantic import ValidationError

from pa.agents.handoff import request_key_prefix
from pa.core.models import FlightOption, Obligation, SpecialistPublication, TrustedContext
from pa.db.store import Store
from pa.obligations.service import is_owner_authored

__all__ = ["prepared_task_ids", "stored_offers"]


def stored_offers(
    store: Store, ctx: TrustedContext, obligation: Obligation
) -> tuple[FlightOption, ...] | None:
    """The options of the stored preparation of exactly this revision of the task, or None when
    there is none (not prepared yet, or the preparation was invalidated). Read-only: nothing is
    run and no model is asked."""
    prefix = request_key_prefix(obligation)
    try:
        with store.db.reader() as conn:
            row = conn.execute(
                "SELECT output_json FROM specialist_runs WHERE owner_id = ?"
                " AND substr(request_key, 1, ?) = ? AND state = 'completed'"
                " AND output_json IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                (ctx.owner_id, len(prefix), prefix),
            ).fetchone()
        if row is None:
            return None
        publication = SpecialistPublication.model_validate_json(row["output_json"])
    except (sqlite3.Error, ValidationError):
        return None
    return publication.result.offers or None


def prepared_task_ids(
    store: Store, ctx: TrustedContext, obligations: Sequence[Obligation]
) -> list[str]:
    """The ids of the owner's own tasks among `obligations` that have prepared options. A count
    and ids only: the pack never shows an option, because they are web text."""
    found: list[str] = []
    for obligation in obligations:
        if not is_owner_authored(obligation):
            continue
        prefix = request_key_prefix(obligation)
        try:
            with store.db.reader() as conn:
                row = conn.execute(
                    "SELECT 1 FROM specialist_runs WHERE owner_id = ?"
                    " AND substr(request_key, 1, ?) = ? AND state = 'completed'"
                    " AND output_json IS NOT NULL"
                    " AND json_array_length(json_extract(output_json, '$.result.offers')) > 0"
                    " LIMIT 1",
                    (ctx.owner_id, len(prefix), prefix),
                ).fetchone()
        except sqlite3.Error:
            return found
        if row is not None:
            found.append(obligation.obligation_id)
    return found
