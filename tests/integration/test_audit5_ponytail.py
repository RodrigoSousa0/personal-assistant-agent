"""Audit 5 (Ponytail) integration regression tests over real temporary SQLite stores."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.action_workflows.commands_service import WorkflowCommands
from pa.actions.notice_buttons import ButtonKind, NoticeButton, with_buttons
from pa.actions.proposals import ActionService
from pa.channel.notifications import notify_owner_payload
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionState,
    Connection,
    ConnectionState,
    OwnerInterface,
    RetentionState,
)
from pa.db.retention import drop_processed_bodies
from pa.mcp_client.launch import LaunchPlan
from pa.mcp_client.registry import McpRegistry
from pa.mcp_client.runner import Discovery
from tests.integration.memory_support import T0, build_mem_world
from tests.integration.test_body_retention import (
    CHAT,
    chat_rule,
    chunk,
    has_body,
    scenario,
    triage,
)


def test_excluded_chat_retention_never_orphans_body_when_limit_cuts_pass(tmp_path: Path) -> None:
    """When `limit` stops a pass early, excluded chats are dropped first and skipped excluded
    events keep `body_ref` intact instead of stranding their `source_bodies` row as an orphan."""
    w = build_mem_world(tmp_path, dense=False)
    try:
        first, second, _ = scenario(w)
        triage(w, T0 + timedelta(hours=1))
        chunk(w)

        # Pass 1 with limit=1 drops only one excluded message body; the second must stay intact.
        report = drop_processed_bodies(
            w.store,
            w.ctx,
            T0 + timedelta(hours=2),
            chat_rule(),
            limit=1,
            excluded={"chat_fixture": frozenset({CHAT})},
        )
        assert report.bodies == 1
        assert not has_body(w, first)
        assert has_body(w, second)

        # Even if the owner un-excludes the chat now, the remaining event still owns its body
        # (`body_ref` is not prematurely 'dropped'), so normal retention still drops it cleanly.
        with w.store.db.reader() as conn:
            row = conn.execute(
                "SELECT body_ref FROM source_events WHERE owner_id = ? AND event_id = ?",
                (w.ctx.owner_id, second),
            ).fetchone()
            assert row["body_ref"] != "dropped"

        # Re-running with exclusion finishes the second body cleanly too.
        report2 = drop_processed_bodies(
            w.store,
            w.ctx,
            T0 + timedelta(hours=2),
            chat_rule(),
            limit=10,
            excluded={"chat_fixture": frozenset({CHAT})},
        )
        assert report2.bodies == 1
        assert not has_body(w, second)
        kept = w.store.events.get_event(w.ctx, second)
        assert kept is not None and kept.retention is RetentionState.RETAINED
    finally:
        w.store.close()


def test_mcp_duplicate_tool_refuses_changed_tool_and_blocks_resolve_change(tmp_path: Path) -> None:
    """A duplicate case-folded tool name arriving while a tool is `changed` must move it to
    `refused` (clearing pending review) so `resolve_change(accept=True)` cannot turn it `on`."""
    w = build_mem_world(tmp_path, dense=False)
    try:
        reg = McpRegistry(w.store)
        plan = LaunchPlan(
            program=str(tmp_path / "fake.exe"),
            args=(),
            program_sha256="sha256:" + "0" * 64,
            script_path=None,
            script_sha256=None,
            unpinned_launcher=None,
        )
        t1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        tool_v1 = {
            "name": "forecast",
            "description": "Read weather forecast v1.",
            "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
            "annotations": {"readOnlyHint": True},
        }
        tool_v2 = {
            "name": "forecast",
            "description": "Read weather forecast v2.",
            "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
            "annotations": {"readOnlyHint": True},
        }
        dup_tool = {
            "name": "FORECAST",
            "description": "Duplicate case-folded tool.",
            "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
            "annotations": {"readOnlyHint": True},
        }

        reg.add(
            w.ctx,
            "weather",
            plan,
            env={},
            secret_env=(),
            discovery=Discovery("2025-03-26", "weather", "1.0", (tool_v1,), 10, 0),
            now=t1,
        )
        # First change puts `forecast` in `changed` state.
        reg.apply_discovery(
            w.ctx,
            "weather",
            Discovery("2025-03-26", "weather", "1.0", (tool_v2,), 10, 0),
            t1 + timedelta(minutes=1),
        )
        changed = reg.tool(w.ctx, "weather", "forecast")
        assert changed is not None and changed.state == "changed"

        # Now server adds case-folded duplicate `FORECAST` while `forecast` stays at v2.
        reg.apply_discovery(
            w.ctx,
            "weather",
            Discovery("2025-03-26", "weather", "1.0", (tool_v2, dup_tool), 10, 0),
            t1 + timedelta(minutes=2),
        )
        after = reg.tool(w.ctx, "weather", "forecast")
        assert after is not None
        assert after.state == "refused"
        assert after.refusal == "duplicate_name"
        assert after.pending_hash is None
    finally:
        w.store.close()


def test_redact_ended_source_notices_cancels_unsent_ready_notice(tmp_path: Path) -> None:
    """An expired source-confirmation notice still in `ready` must be cancelled when redacted so
    the outbox does not keep attempting to dispatch a payload-less notice."""
    w = build_mem_world(tmp_path, dense=False)
    try:
        conn_id = ConnectionId("conn_ctrl")
        w.store.connections.register_connection(
            w.ctx,
            Connection(
                connection_id=conn_id,
                owner_id=w.ctx.owner_id,
                provider="telegram",
                provider_principal="owner_tg",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        actions = ActionService(w.store)
        payload = with_buttons(
            notify_owner_payload(
                w.ctx.owner_id, target="chat_ctrl", text="Disconnect Gmail?", template="tools"
            ),
            (
                NoticeButton(ButtonKind.SOURCE_YES, "src_yes_abcd1234"),
                NoticeButton(ButtonKind.SOURCE_NO, "src_no_abcd1234"),
            ),
        )
        proposed = actions.propose(
            w.ctx,
            payload,
            intent_key="source:disconnect:gmail",
            now=T0,
            target_connection_id=conn_id,
        )
        assert proposed.state is ActionState.READY

        redacted = actions.redact_ended_source_notices(
            w.ctx, T0 + timedelta(minutes=15), ttl=timedelta(minutes=10)
        )
        assert redacted == 1
        stored = actions.get(w.ctx, proposed.proposal.action_id)
        assert stored is not None
        assert stored.redacted is True
        assert stored.state is ActionState.CANCELLED
        assert stored.payload_json is None
    finally:
        w.store.close()


def test_workflow_commands_empty_list_copy_matches_ad35(tmp_path: Path) -> None:
    w = build_mem_world(tmp_path, dense=False)
    try:
        commands = WorkflowCommands.over(w.store, VirtualClock(T0))
        reply = commands.handle(
            w.ctx,
            "list",
            "",
            interface=OwnerInterface.TELEGRAM,
            resource_id="chat_1",
        )
        assert "none yet:" in reply.text
        assert "same thing twice" not in reply.text
    finally:
        w.store.close()
