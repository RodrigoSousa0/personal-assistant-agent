"""Only authenticated owner channels can create identities or confirm source handles."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    EvidenceRef,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store


@pytest.mark.parametrize(
    ("channel", "mode"),
    [
        (TrustedChannel.WORKER, RuntimeMode.FIXTURE),
        (TrustedChannel.WORKER, RuntimeMode.PERSONAL),
        (TrustedChannel.FIXTURE, RuntimeMode.PERSONAL),
    ],
)
def test_untrusted_channel_cannot_create_or_confirm(
    tmp_path: Path, channel: TrustedChannel, mode: RuntimeMode
) -> None:
    from pa.memory.identity import IdentityService

    now = datetime(2026, 10, 23, tzinfo=UTC)
    ctx = issue_trusted_context(OwnerId("owner_a"), channel, mode)
    ref = EvidenceRef(
        source_event_id=EventId("evt_missing"),
        provider_id="message_missing",
        revision="1",
        observed_at=now,
        span_start=0,
        span_end=1,
    )
    with open_store(tmp_path / "identity.db") as store:
        service = IdentityService(store, VirtualClock(now))
        with pytest.raises(PaError) as exc:
            service.create_entity(ctx, "Synthetic Person")
        assert exc.value.category is ErrorCategory.PERMISSION_DENIED
        with pytest.raises(PaError) as exc:
            service.confirm_alias(
                ctx, EntityId("entity_missing"), ConnectionId("conn_missing"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.PERMISSION_DENIED
        with store.db.reader() as db:
            assert db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0
