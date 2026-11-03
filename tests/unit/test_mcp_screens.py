"""D11.7e: the `/mcp` list and detail screens (design 4.5) in the plain, narrow and ASCII profiles.

The overview is built by hand from synthetic entries, so no database or program is involved. The
snapshots in `tests/snapshots/cli/` hold the rendering; the assertions below pin the sentences the
design fixes.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tests.cli_support import NOW, assert_snapshot, make_ui

from pa.cli import screens
from pa.ops.tools_catalog import McpServerEntry, McpToolEntry, ToolsOverview

BUILTIN = McpServerEntry(
    "John AI context",
    True,
    ("calendar_busy", "current_context", "schedule_candidates"),
    key="context",
)
ADDED = datetime(2026, 10, 26, 8, 10, tzinfo=UTC)
WEATHER = McpServerEntry(
    "weather",
    False,
    ("forecast", "alerts", "set_location"),
    key="weather",
    program="C:\\Tools\\weather-mcp\\weather-mcp.exe",
    args=("--units", "metric"),
    says_it_is=("weather-mcp", "0.4.1"),
    secret_env=("WEATHER_API_KEY",),
    added_at=ADDED,
    last_start=datetime(2026, 10, 28, 11, 31, tzinfo=UTC),
    last_start_ms=800,
    calls_7d=4,
    folder="C:\\Users\\demo\\AppData\\Local\\personal-assistant-agent\\mcp\\weather",
    tool_entries=(
        McpToolEntry("forecast", "on", "reads", "the weather forecast for a city"),
        McpToolEntry("alerts", "changed", "reads"),
        McpToolEntry("set_location", "refused", "changes", None, "changes_by_name", "set"),
    ),
)
NOTES = McpServerEntry(
    "notes-search",
    False,
    ("search",),
    key="notes-search",
    state="off",
    off_since=datetime(2026, 10, 27, 10, 0, tzinfo=UTC),
    tool_entries=(McpToolEntry("search", "off", "reads"),),
)


def overview(*servers: McpServerEntry) -> ToolsOverview:
    return ToolsOverview("personal", "owner_a", (), (), (BUILTIN, *servers))


PROFILES = ("plain80", "plain60", "ascii80")


@pytest.mark.parametrize("profile", PROFILES)
def test_the_list_with_servers_names_the_first_fix(profile: str) -> None:
    ui, out = make_ui(profile)
    screens.draw_mcp(ui, overview(WEATHER, NOTES), NOW)
    text = " ".join(out.getvalue().split())

    assert "1 thing needs attention. Start with: john mcp review weather" in text
    assert "1 tool on, 1 changed since you turned it on" in text
    assert "off since Tue 27 Oct" in text and "john mcp on notes-search" in text
    assert "Add one: john mcp add <name> -- <program> [arguments]" in text
    assert "Details: john mcp <server>" in text
    assert_snapshot("mcp_list", out.getvalue(), profile)


@pytest.mark.parametrize("profile", PROFILES)
def test_the_empty_list_explains_what_a_server_is(profile: str) -> None:
    ui, out = make_ui(profile)
    screens.draw_mcp(ui, overview(), NOW)
    text = " ".join(out.getvalue().split())

    assert "Only the built-in server. You have not added one." in text
    assert "An MCP server is a program on this computer" in text
    assert "Add one you trust: john mcp add <name> -- <program> [arguments]" in text
    assert_snapshot("mcp_list_empty", out.getvalue(), profile)


@pytest.mark.parametrize("profile", PROFILES)
def test_the_owner_added_detail(profile: str) -> None:
    ui, out = make_ui(profile)
    assert screens.draw_mcp_server(ui, overview(WEATHER), "weather", NOW)
    text = " ".join(out.getvalue().split())

    assert (
        "weather · MCP server added by you" in text or "weather | MCP server added by you" in text
    )
    assert "1 tool changed since you turned it on. Start with: john mcp review weather" in text
    assert "WEATHER_API_KEY, in the Windows Credential Manager" in text
    assert "weather-mcp 0.4.1" in text and "Used 4 times in the last 7 days" in text
    assert "never: it looks" in text  # the narrow profile cuts the last column
    assert "off until you review it" in text
    assert "What it answers is information from another program." in text
    assert "john mcp forget weather" in text and "remove it and everything John AI kept" in text
    assert_snapshot("mcp_server", out.getvalue(), profile)


def test_the_built_in_detail_and_an_unknown_server() -> None:
    ui, out = make_ui("plain80")
    assert screens.draw_mcp_server(ui, overview(), "context", NOW)
    text = " ".join(out.getvalue().split())
    assert "Part of John AI. Always on; it cannot be turned off." in text
    assert "pa-context-v1, inside John AI (no program is started)" in text
    assert not screens.draw_mcp_server(ui, overview(), "nothing", NOW)
    assert_snapshot("mcp_builtin", out.getvalue(), "plain80")


def test_a_program_that_changed_is_the_first_thing_to_look_at() -> None:
    changed = McpServerEntry(
        "weather",
        False,
        ("forecast",),
        key="weather",
        state="changed",
        added_at=ADDED,
        tool_entries=(McpToolEntry("forecast", "off", "reads"),),
    )
    ui, out = make_ui("plain80")
    screens.draw_mcp(ui, overview(changed), NOW)
    assert "its program changed since you added it" in " ".join(out.getvalue().split())
    ui, out = make_ui("plain80")
    screens.draw_mcp_server(ui, overview(changed), "weather", NOW)
    text = " ".join(out.getvalue().split())
    assert "Its program changed since you added it. Start with: john mcp review weather" in text
    assert "changed since you added it on Mon 26 Oct: it is a different file now" in text
