"""`john mcp --json` and `john mcp <server> --json` (design 4.8, schema 1).

Values are content-free: names, states, counts, times and the owner's own words for a tool. The
document is built from the same `ToolsOverview` entries the screens and the Telegram text use, so
the three cannot disagree.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pa.ops.tools_catalog import McpServerEntry, ToolsOverview

__all__ = ["mcp_to_json"]


def _utc(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _server(entry: McpServerEntry) -> dict[str, object]:
    if entry.builtin:
        return {
            "key": entry.key,
            "origin": "built_in",
            "transport": "in_process",
            "state": "ready",
            "tools_on": len(entry.tools),
            "attention": False,
            "tools": [
                {"name": n, "state": "on", "looks_like": "reads", "label": None, "refusal": None}
                for n in entry.tools
            ],
        }
    says = (
        None
        if entry.says_it_is is None
        else {"name": entry.says_it_is[0], "version": entry.says_it_is[1]}
    )
    return {
        "key": entry.key,
        "origin": "owner",
        "transport": "stdio",
        "state": entry.state,
        "program": entry.program,
        "arguments": list(entry.args),
        "program_unchanged": entry.state != "changed",
        "says_it_is": says,
        "secret_env": list(entry.secret_env),
        "added_at": _utc(entry.added_at),
        "last_start": _utc(entry.last_start),
        "calls_7d": entry.calls_7d,
        "tools_on": entry.tools_on,
        "attention": entry.needs_attention,
        "fix": None if entry.fix is None else {"command": entry.fix, "note": None},
        "tools": [
            {
                "name": tool.name,
                "state": tool.state,
                "looks_like": tool.looks_like,
                "label": tool.label,
                "refusal": tool.refusal,
            }
            for tool in entry.tool_entries
        ],
    }


def mcp_to_json(overview: ToolsOverview, key: str | None) -> dict[str, object]:
    """All servers, or the one named `key`; an unknown name is an error document (exit 1)."""
    servers = [m for m in overview.mcp if key is None or m.key == key]
    if key is not None and not servers:
        return {"schema": 1, "error": "not_found", "servers": []}
    return {"schema": 1, "servers": [_server(m) for m in servers]}
