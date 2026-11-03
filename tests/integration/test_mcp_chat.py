"""D11.7e acceptance, the chat's share: `/mcp` lists, shows, disables and turns off; every other
verb gets the fixed reply naming the command that runs on the owner's computer. Telegram, the local
channel (the `john` session) and `john mcp` say the same. Also the limits, the JSON, the doctor
check and the activity phrases.

Servers are seeded straight into the registry (no program starts here); the live program is in
`test_mcp_registry.py`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.channel import tools_text
from pa.channel.owner_router import ToolsAction
from pa.cli.views import activity_entries
from pa.core.results import ErrorCategory, PaError
from pa.mcp_client.runner import Discovery
from pa.mcp_client.service import CALLS_PER_HOUR, McpService
from pa.ops.doctor import Status, check_mcp_servers
from pa.ops.logging import parse_activity_line
from tests.integration.d6_support import rows
from tests.integration.mcp_support import john_mcp, registry, when
from tests.integration.test_command_parity import Rig, build, telegram_says
from tests.integration.test_mcp_registry import seed, tools_of

WORDS = re.compile(r"\s+")


def flat(text: str) -> str:
    return WORDS.sub(" ", text).strip()


@pytest.fixture
def worlds(tmp_path: Path) -> Iterator[tuple[Rig, Rig]]:
    chat, cli = build(tmp_path, "telegram"), build(tmp_path, "cli")
    for rig in (chat, cli):
        seed(rig, rig.db.parent)
    yield chat, cli
    for rig in (chat, cli):
        rig.w.store.close()


def turn_on(rig: Rig, tool: str = "forecast") -> None:
    registry(rig).enable_tool(rig.w.ctx, "weather", tool, "the weather forecast", when())


# --- the list and the detail ----------------------------------------------------------------------


def test_the_chat_lists_the_built_in_and_the_owner_added_servers(
    worlds: tuple[Rig, Rig],
) -> None:
    chat, _ = worlds
    turn_on(chat)

    text, refused = telegram_says(chat, "/mcp")

    assert not refused
    assert "John AI context: built in, 3 tools that only read" in text
    assert "weather: added by you, 1 of 3 tools on" in text
    assert tools_text.word("mcp_hint") in text
    detail, refused = telegram_says(chat, "/mcp weather")
    assert not refused
    for line in (
        "weather: MCP server added by you, ready.",
        "forecast: on, used for the weather forecast",
        "alerts: off",
        "set_location: refused, its name says set; tools from other programs may only read",
    ):
        assert line in detail
    assert "forecast description" not in detail  # the program's own text never reaches the chat


def test_the_chat_and_the_terminal_show_the_same_tools_and_states(
    worlds: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, cli = worlds
    turn_on(chat)
    turn_on(cli)

    said, _ = telegram_says(chat, "/mcp weather")
    local = cli.local.run("/mcp weather")
    shell = john_mcp(cli, tmp_path, monkeypatch, "weather")
    assert shell.code == 0, shell.out

    assert local.category is None and local.text == said  # one service, one set of words
    table = {
        match[0]: match[1]
        for match in re.findall(r"^\s+(\w+)\s+(on|off|refused|changed)\b", shell.out, re.M)
    }
    assert table == {"forecast": "on", "alerts": "off", "set_location": "refused"}
    assert "never: it looks like it changes something" in flat(shell.out)
    assert "the weather forecast" in shell.out


def test_the_terminal_list_marks_attention_and_names_the_first_fix(
    worlds: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = worlds
    turn_on(cli)
    with cli.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE mcp_tools SET state='changed', pending_hash=descriptor_hash,"
            " pending_json=descriptor_json WHERE name='forecast'"
        )

    listing = john_mcp(cli, tmp_path, monkeypatch)
    tools = john_mcp(cli, tmp_path, monkeypatch, "--ascii")

    text = flat(listing.out)
    assert "1 thing needs attention. Start with: john mcp review weather" in text
    assert "0 tools on, 1 changed since you turned it on" in text
    assert tools.code == 0
    chat_text = cli.local.run("/mcp").text
    assert "On your computer: john mcp review weather" in chat_text


def test_off_shows_in_the_list_and_on_brings_the_tools_back(
    worlds: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, cli = worlds
    turn_on(cli)

    off, refused = telegram_says(chat, "/mcp off weather")
    assert not refused and "John AI stops using the tools of weather." in off
    assert "john mcp on weather" in off
    assert telegram_says(chat, "/mcp off weather")[0] == tools_text.word(
        "mcp_off_already", server="weather"
    )
    assert cli.local.run("/mcp off weather").category is None
    listing = john_mcp(cli, tmp_path, monkeypatch)
    assert "off since" in flat(listing.out) and "john mcp on weather" in flat(listing.out)
    assert "off since" in telegram_says(chat, "/mcp")[0]
    assert tools_of(cli)["forecast"] == "on"  # the switches are kept

    back = john_mcp(cli, tmp_path, monkeypatch, "on", "weather")
    assert back.code == 0 and "weather is on again." in back.out
    assert "off since" not in john_mcp(cli, tmp_path, monkeypatch).out


# --- disable works from the chat; the rest is refused with the local command ----------------------


def test_disable_works_from_telegram_and_the_local_channel(worlds: tuple[Rig, Rig]) -> None:
    chat, cli = worlds
    turn_on(chat)
    turn_on(cli)

    said, refused = telegram_says(chat, "/mcp disable weather forecast")
    local = cli.local.run("/mcp disable weather forecast")

    assert not refused and local.category is None
    assert said == local.text == "forecast from weather is off. John AI will not use it."
    assert tools_of(chat)["forecast"] == tools_of(cli)["forecast"] == "off"
    again, refused = telegram_says(chat, "/mcp disable weather forecast")
    assert not refused and again == "forecast from weather was not on. Nothing changed."


@pytest.mark.parametrize(
    ("line", "command"),
    [
        (
            "/mcp add weather -- powershell -File x.ps1",
            "john mcp add <name> -- <program> [arguments]",
        ),
        ("/mcp enable weather forecast", "john mcp enable <server> <tool>"),
        ("/mcp on weather", "john mcp on <server>"),
        ("/mcp review weather", "john mcp review <server>"),
        ("/mcp try weather forecast city=Ghent", "john mcp try <server> <tool> [name=value ...]"),
        ("/mcp forget weather", "john mcp forget <server>"),
    ],
)
def test_the_verbs_that_need_the_keyboard_get_the_fixed_reply_and_change_nothing(
    worlds: tuple[Rig, Rig], line: str, command: str
) -> None:
    chat, cli = worlds
    before = rows(chat.w.store, "SELECT name, state FROM mcp_tools ORDER BY name")

    said, refused = telegram_says(chat, line)
    local = cli.local.run(line)

    assert refused and local.category is not None
    assert said == local.text == tools_text.word("mcp_local", command=command)
    assert "powershell" not in said and "Ghent" not in said  # the tail is never echoed
    assert rows(chat.w.store, "SELECT name, state FROM mcp_tools ORDER BY name") == before
    assert [r[0] for r in rows(chat.w.store, "SELECT name FROM mcp_servers")] == ["weather"]


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("/mcp disable", "mcp_disable_usage"),
        ("/mcp disable weather", "mcp_disable_usage"),
        ("/mcp off", "mcp_off_usage"),
        ("/mcp disable nothing forecast", "unknown_server"),
        ("/mcp disable weather nothing", "mcp_unknown_tool"),
        ("/mcp off nothing", "unknown_server"),
        ("/mcp disable context calendar_busy", "mcp_builtin_fixed"),
        ("/mcp off context", "mcp_builtin_fixed"),
        ("/mcp nothing", "unknown_server"),
    ],
)
def test_malformed_unknown_and_built_in_targets_are_refused_in_fixed_words(
    worlds: tuple[Rig, Rig], line: str, key: str
) -> None:
    chat, cli = worlds
    fields = {"server": "weather", "name": "John AI context"}

    said, refused = telegram_says(chat, line)
    local = cli.local.run(line)

    assert refused and local.category is not None
    expected = tools_text.TEXT["en"][key].format(**fields)
    assert said == local.text == expected


def test_a_text_that_only_looks_like_a_command_is_not_one(worlds: tuple[Rig, Rig]) -> None:
    chat, _ = worlds
    for line in ("/mcp disable weather forecast; rm", "/mcp  disable weather forecast"):
        _, refused = telegram_says(chat, line)
        assert refused  # unknown or malformed: the router's grammar is matched exactly
    assert ToolsAction.MCP_LOCAL.value == "mcp_local"


# --- JSON, doctor, activity, limits ---------------------------------------------------------------


def test_json_lists_servers_with_states_and_no_program_text(
    worlds: tuple[Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cli = worlds
    turn_on(cli)

    everything = john_mcp(cli, tmp_path, monkeypatch, "--json")
    one = john_mcp(cli, tmp_path, monkeypatch, "weather", "--json")
    missing = john_mcp(cli, tmp_path, monkeypatch, "nothing", "--json")

    document = json.loads(everything.out)
    assert document["schema"] == 1
    assert [s["key"] for s in document["servers"]] == ["context", "weather"]
    weather = json.loads(one.out)["servers"][0]
    assert weather["origin"] == "owner" and weather["transport"] == "stdio"
    assert weather["state"] == "ready" and weather["program_unchanged"] is True
    assert weather["says_it_is"] == {"name": "seed-mcp", "version": "1.0"}
    assert {t["name"]: t["state"] for t in weather["tools"]} == {
        "forecast": "on",
        "alerts": "off",
        "set_location": "refused",
    }
    refusal = next(t for t in weather["tools"] if t["name"] == "set_location")["refusal"]
    assert refusal == "changes_by_name"
    assert "description" not in everything.out
    assert missing.code == 1 and json.loads(missing.out)["error"] == "not_found"


def test_the_doctor_check_is_ok_while_programs_are_unchanged_and_absent_without_servers(
    worlds: tuple[Rig, Rig], tmp_path: Path
) -> None:
    chat, cli = worlds
    ok = check_mcp_servers(cli.db)
    assert ok is not None and ok.status is Status.OK and ok.name == "MCP servers"
    assert "1 added by you" in ok.detail
    (tmp_path / "cli" / "weather-prog.exe").write_bytes(b"swapped")
    bad = check_mcp_servers(cli.db)
    assert bad is not None and bad.status is Status.WARN
    assert "weather" in bad.detail and bad.fix == "`john mcp review weather`"
    with chat.w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM mcp_servers")
    assert check_mcp_servers(chat.db) is None
    assert check_mcp_servers(tmp_path / "missing.db") is None


def test_the_activity_log_phrases_name_the_server_and_tool_and_nothing_else() -> None:
    stamp = "2026-11-03T09:00:00Z INFO pa.activity area=mcp"
    lines = [
        f"{stamp} code=answered ref=tool_forecast src=weather",
        f"{stamp} code=no_answer ref=tool_forecast src=weather",
        f"{stamp} code=refused ref=tool_forecast src=notes-search",
    ]
    records = [parse_activity_line(line) for line in lines]
    assert all(r is not None for r in records)

    phrases = [e.phrase for e in activity_entries([r for r in records if r is not None])]

    assert phrases == [
        "weather: forecast answered",
        "weather: forecast did not answer",
        "notes-search: a call was refused",
    ]


def test_more_than_30_calls_an_hour_are_rate_limited_before_anything_starts(
    worlds: tuple[Rig, Rig],
) -> None:
    _, cli = worlds
    turn_on(cli)
    for _ in range(CALLS_PER_HOUR):
        registry(cli).record_call(
            cli.w.ctx,
            "weather",
            "forecast",
            at=cli.w.clock.now(),
            outcome="answered",
            duration_ms=5,
            size=10,
            output_sha256="sha256:" + "a" * 64,
            args_sha256="sha256:" + "b" * 64,
        )
    service = McpService(cli.w.store, cli.w.clock, data_dir=cli.db.parent, secrets=None)

    with pytest.raises(PaError) as caught:
        service.call(cli.w.ctx, "weather", "forecast", {"city": "Ghent"}, record_call=True)

    assert caught.value.category is ErrorCategory.RATE_LIMITED
    assert registry(cli).calls_last_hour(cli.w.ctx, cli.w.clock.now()) == CALLS_PER_HOUR


def test_a_call_to_a_tool_that_is_off_or_refused_is_refused_before_anything_starts(
    worlds: tuple[Rig, Rig],
) -> None:
    _, cli = worlds
    service = McpService(cli.w.store, cli.w.clock, data_dir=cli.db.parent, secrets=None)

    for tool in ("forecast", "set_location", "nothing"):  # off, refused, unknown
        with pytest.raises(PaError) as caught:
            service.call(cli.w.ctx, "weather", tool, {"city": "x"}, record_call=True)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    turn_on(cli)
    registry(cli).set_enabled(cli.w.ctx, "weather", False, when())
    with pytest.raises(PaError) as caught:
        service.call(cli.w.ctx, "weather", "forecast", {"city": "x"}, record_call=True)
    assert "turned off" in str(caught.value)
    assert rows(cli.w.store, "SELECT COUNT(*) FROM mcp_calls")[0][0] == 0


def test_discovery_is_what_reads_changed_and_gone_never_a_silent_overwrite(
    worlds: tuple[Rig, Rig],
) -> None:
    _, cli = worlds
    turn_on(cli)
    reg = registry(cli)
    base = {
        "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    }
    listing = Discovery(
        "2026-07-28",
        "seed-mcp",
        "1.0",
        (
            {"name": "forecast", "description": "A different text.", **base},
            {"name": "wind", "description": "New tool.", **base},
        ),
        10,
        0,
    )

    changes = reg.apply_discovery(cli.w.ctx, "weather", listing, when())

    states = tools_of(cli)
    assert states["forecast"] == "changed" and states["wind"] == "off"  # new tools start off
    assert states["alerts"] == "gone" and states["set_location"] == "gone"
    assert [c.tool for c in changes] == ["forecast"]
    kept = reg.tool(cli.w.ctx, "weather", "forecast")
    assert kept is not None and kept.descriptor["description"] == "forecast description"
    assert kept.pending is not None and kept.pending["description"] == "A different text."
    # A tool that is `changed` cannot be turned on, and a gone tool cannot either.
    for tool in ("forecast", "alerts"):
        with pytest.raises(PaError):
            reg.enable_tool(cli.w.ctx, "weather", tool, "words", when())
