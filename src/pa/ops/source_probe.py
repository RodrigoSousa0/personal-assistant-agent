"""`sources test`: how much of a source John AI can see right now, stored nowhere (D11.7a).

The probe builds the connection's read-only adapter (the same factory the supervisor uses), asks
it for the first page of a throw-away batch and counts the items. The batch is never written, the
items are dropped, and only the count leaves this module: no title, sender or body. A source that
is paused, disconnected or not ready is refused with that state's own words before any provider
is asked, so a test can never read from an account the owner switched off.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import anyio

from pa.core.ids import BatchId, new_id
from pa.core.models import (
    BatchState,
    Connection,
    ConnectionState,
    CursorExpired,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.sources import SourceRegistry

_FINGERPRINT_FALLBACK = "sha256:" + "0" * 64


@dataclass(frozen=True, slots=True)
class ProbeResult:
    items: int
    more: bool  # the provider has further pages: the count is a lower bound


def refusal(connection: Connection | None) -> str | None:
    """Why a test would not run, in the source row's own words, or None when it may."""
    if connection is None:
        return "not connected"
    if connection.state is ConnectionState.ACTIVE:
        return None
    if connection.state in {ConnectionState.REVOKED, ConnectionState.FORGOTTEN}:
        return "disconnected"
    return "paused"


def probe(registry: SourceRegistry, connection: Connection, now: datetime) -> ProbeResult:
    """Count the first page. Raises `PaError` (`source_unavailable`) when the source is not ready
    or the provider cannot be reached; nothing is stored either way."""
    why = refusal(connection)
    if why is not None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, f"the source is {why}")
    adapter = registry.build(connection)
    if adapter is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the source is not ready")
    batch = SyncBatch(
        batch_id=BatchId(new_id("bat")),
        owner_id=connection.owner_id,
        connection_id=connection.connection_id,
        connection_generation=connection.generation,
        query_fingerprint=adapter.query_fingerprint() or _FINGERPRINT_FALLBACK,
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=now,
        updated_at=now,
    )

    async def first_page() -> ProbeResult:
        page = await adapter.fetch_page(batch, None, None)
        if isinstance(page, CursorExpired):
            return ProbeResult(0, False)
        return ProbeResult(len(page.items), page.next_page is not None)

    try:
        return anyio.run(first_page)
    except PaError:
        raise
    except Exception:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the provider could not be reached"
        ) from None
