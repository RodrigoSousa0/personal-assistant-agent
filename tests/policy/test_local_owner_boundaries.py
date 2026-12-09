"""H1a-2: the local owner connection is the interface's identity, never a source.

A fixture with the local row beside Gmail and Telegram shows that no listing, sync discovery,
recovery hold or source reading offers it, and a classification of every raw read of the
`connections` table fails on one nobody looked at, so a later listing cannot expose it silently.
Synthetic data only."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.agents.ask_sources import SourceKind, SourceState, SourceStatusReader
from pa.channel.bare_commands import _connections  # pyright: ignore[reportPrivateUsage]
from pa.channel.status import read_status
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PROVIDER,
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import Store, open_store
from pa.memory.conversation import ensure_local_owner_connection
from pa.ops.move_planner import active_calendar_connection
from pa.ops.recovery import RecoveryReason
from pa.ops.runtime import is_non_sync_provider

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[2] / "src" / "pa"


def ctx():
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW)
    for connection_id, provider in (
        ("conn_mail", "gmail"),
        ("conn_tg", "telegram"),
        ("conn_cal", "google_calendar"),
    ):
        opened.connections.register_connection(
            ctx(),
            Connection(
                connection_id=ConnectionId(connection_id),
                owner_id=OWNER,
                provider=provider,
                provider_principal="p",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
    from pa.core.clock import VirtualClock

    ensure_local_owner_connection(opened, ctx(), VirtualClock(NOW))
    yield opened
    opened.close()


def test_h1a2_the_local_connection_is_in_the_fixture_but_in_no_default_listing(
    store: Store,
) -> None:
    assert LOCAL_OWNER_CONNECTION_ID in {
        c.connection_id for c in store.connections.list_connections(ctx(), include_local=True)
    }
    assert LOCAL_OWNER_CONNECTION_ID not in {
        c.connection_id for c in store.connections.list_connections(ctx())
    }


def test_h1a2_status_hides_the_local_connection(store: Store) -> None:
    shown = {c.connection_id for c in read_status(store, ctx(), NOW).connections}
    assert shown == {"conn_mail", "conn_tg", "conn_cal"}


def test_h1a2_the_pause_and_resume_choices_do_not_offer_it(store: Store) -> None:
    lines = _connections(ctx(), store, ConnectionState.ACTIVE, "pause") or []
    assert lines and not any(str(LOCAL_OWNER_CONNECTION_ID) in line for line in lines)


def test_h1a2_the_local_provider_is_no_message_source_and_no_sync_source(store: Store) -> None:
    reader = SourceStatusReader(store)
    assert reader.connection_ids(ctx(), SourceKind.MESSAGES, ConnectionState.ACTIVE) == [
        "conn_mail"
    ]
    assert is_non_sync_provider(LOCAL_OWNER_PROVIDER)
    # Even with the row listed by hand, the provider is not a message source.
    assert not reader._is_kind(LOCAL_OWNER_PROVIDER, SourceKind.MESSAGES)  # pyright: ignore[reportPrivateUsage]
    only_local = SourceStatusReader(store).report(ctx(), SourceKind.WHATSAPP)
    assert only_local.state is SourceState.NOT_CONNECTED


def test_h1a2_the_move_planner_does_not_see_it(store: Store) -> None:
    assert active_calendar_connection(store, ctx(), ("google_calendar",)) == "conn_cal"
    assert active_calendar_connection(store, ctx(), (LOCAL_OWNER_PROVIDER,)) is None


def test_h1a2_recovery_holds_nothing_for_it(store: Store) -> None:
    store.recovery.enter(RecoveryReason.RESTORE, NOW)
    held = {h.scope_id for h in store.recovery.open_holds(ctx())}
    assert str(LOCAL_OWNER_CONNECTION_ID) not in held
    assert {"conn_mail", "conn_tg", "conn_cal"} <= held


# --- every raw read of the connections table is classified ---------------------------------------

FILTERED = "filtered here: the SQL or the provider denylist leaves the local provider out"
HIDDEN = "list_connections: hidden by default (include_local is False)"
KEYED = "keyed by one known connection id, or joined on an event's own connection"
REPOSITORY = "the repository: owns the include_local rule and the refusal"
DOCTOR = "reads it on purpose (doctor says whether app and terminal can ask)"

CLASSIFIED: dict[str, tuple[int, str]] = {
    "agents/ask_sources.py": (3, HIDDEN),
    "agents/chat_context.py": (2, f"{HIDDEN}; {KEYED}"),
    "agents/chat_tools.py": (3, HIDDEN),
    "channel/bare_commands.py": (1, HIDDEN),
    "channel/status.py": (1, FILTERED),
    "channel/telegram.py": (1, KEYED),
    "channel/tools_commands.py": (1, f"{HIDDEN} (by provider)"),
    "channel/consent_notice.py": (1, KEYED),
    "cli/program.py": (1, f"{HIDDEN} (provider gmail)"),
    "cli/views.py": (1, f"{KEYED}: id to provider map of rows read_status already filtered"),
    "connectors/calendar_write.py": (1, f"{HIDDEN} (by provider)"),
    "connectors/google_auth.py": (1, f"{HIDDEN} (by provider)"),
    "db/repositories.py": (6, REPOSITORY),
    "memory/conversation.py": (1, KEYED),
    "ops/app_setup.py": (1, f"{HIDDEN} (provider gmail)"),
    "ops/doctor.py": (1, DOCTOR),
    "ops/mail_filter.py": (3, f"{HIDDEN} (by provider); {KEYED}"),
    "ops/move_planner.py": (1, HIDDEN),
    "ops/onboard.py": (1, f"{KEYED}: names its own providers"),
    "ops/onboarding.py": (3, f"{HIDDEN} (by provider); {KEYED}"),
    "ops/recovery.py": (1, FILTERED),
    "ops/runtime.py": (2, FILTERED),
    "ops/source_admin.py": (2, f"{HIDDEN} (by provider)"),
    "ops/tools_catalog.py": (1, f"{KEYED}: id to provider map of rows read_status filtered"),
    "web/cli.py": (1, f"{HIDDEN} (by provider whatsapp)"),
}
# Everything else below is a state, generation or existence read of one known connection, or a
# join from an event to its own connection (chat events are told apart by their reserved
# provider-id prefix, not by the connection's provider).
OTHER_KEYED = {
    "actions/outbox.py": 2,
    "actions/proposals.py": 1,
    "agents/context_builder.py": 1,
    "appserver/chat.py": 1,
    "appserver/views.py": 1,
    "browser/sites.py": 1,  # joined on the site's own connection (AD-42)
    "channel/new_task_notices.py": 1,  # TGUX: an evidence event to its own provider name
    "db/erasure_reach.py": 1,
    "db/jobs.py": 2,
    "db/obligations.py": 1,
    "db/retention.py": 2,
    "db/runs.py": 1,
    "db/sync.py": 5,
    "ingest/digest.py": 1,
    "ingest/publication.py": 1,
    "ingest/triage_job.py": 1,
    "memory/calendar_projection.py": 5,
    "memory/chunk_index.py": 4,
    "memory/core_projection.py": 1,
    "memory/dense.py": 1,
    "memory/digest.py": 1,
    "memory/evidence.py": 2,
    "memory/retrieval.py": 2,
    "memory/source_labels.py": 1,
    "obligations/service.py": 1,
    "obligations/trail.py": 1,
    "ops/deletion_manifest.py": 5,
}


def test_h1a2_every_raw_read_of_the_connections_table_is_classified() -> None:
    pattern = re.compile(r"(?:FROM|JOIN) connections\b|(?<!def )list_connections\(")
    found = {
        p.relative_to(SRC).as_posix(): len(pattern.findall(p.read_text(encoding="utf-8")))
        for p in SRC.rglob("*.py")
    }
    found = {k: v for k, v in found.items() if v}
    expected = {**{k: n for k, (n, _) in CLASSIFIED.items()}, **OTHER_KEYED}
    assert found == expected, (
        "classify the new or changed read of `connections` in tests/policy/"
        "test_local_owner_boundaries.py: does it show the local owner connection as a source?"
    )
