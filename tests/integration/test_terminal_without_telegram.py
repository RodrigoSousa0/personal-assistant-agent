"""H1a-2: the terminal of an owner without Telegram can ask, and its turns and commands are stored
on the local owner connection.

The production wiring of `john` (`_runtime_parts`, `open_world`, the session) over a scripted
model and an owner who ran `setup` but never paired Telegram. Synthetic data only.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from pa import app
from pa.app import RuntimeSeams, _runtime_parts
from pa.channel.inbound import HELP_TEXT
from pa.cli.local_channel import LocalOwnerChannel
from pa.cli.program import ProgramSeams, open_world
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.models import LOCAL_OWNER_CONNECTION_ID, RuntimeMode
from pa.db.store import Store
from pa.memory.conversation import CLI_CHAT_ID
from pa.ops.onboarding import OnboardingSeams, run_onboarding_command
from pa.ops.runtime import AskDeps, database_path
from tests.cli_support import make_ui
from tests.integration.test_ask_john import OWNER, Models
from tests.integration.test_end_to_end import FakeGoogle
from tests.integration.test_john_cli_session import Script
from tests.integration.test_onboarding import FakePrincipals, consented
from tests.integration.test_run_supervisor import START, VirtualTime, settings_for

LOCAL = str(LOCAL_OWNER_CONNECTION_ID)


class Unpaired:
    """`setup` has run; Telegram was never paired, so the keyring holds no binding."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "must-stay-empty"))
        monkeypatch.setenv("PA_RUN_OWNER", str(OWNER))
        self.settings = settings_for(tmp_path, run_owner=str(OWNER))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PA_MODE", "fixture")
        monkeypatch.setenv("PA_DATA_DIR", str(self.settings.data_dir))
        self.vt = VirtualTime(START)
        self.secrets = consented()
        seams = OnboardingSeams(
            secrets=self.secrets,
            principals=FakePrincipals({}),
            clock=self.vt.clock,
            synthetic=True,
        )
        lines: list[str] = []
        code = run_onboarding_command(
            app.build_parser().parse_args(["setup", "--owner", str(OWNER)]),
            self.settings,
            lines.append,
            seams,
        )
        assert code == 0, lines
        self.models = Models(ask=lambda prompt: "Nothing is due today.")
        model = self.models.build()
        self.parts, self.close = _runtime_parts(
            self.settings,
            OWNER,
            RuntimeSeams(
                secrets=self.secrets,
                google=FakeGoogle(FakeGmailApi()),
                model=lambda: model,
                clock=self.vt.clock,
            ),
        )
        self.db = database_path(self.settings)

    def deps(self, _s: Any, _o: Any, store: Store, _secrets: Any) -> tuple[AskDeps | None, Any]:
        assert self.parts.ask is not None

        async def closer() -> None:
            return None

        return self.parts.ask(store), closer

    def seams(self, out: io.StringIO, *lines: str) -> ProgramSeams:
        return ProgramSeams(
            stdout=out,
            env={"NO_COLOR": "1"},
            read=Script(*lines),
            stdin_tty=lambda: False,
            secrets=self.secrets,
            clock=self.vt.clock,
            history=False,
            ask_deps=self.deps,
        )

    def rows(self, sql: str) -> list[sqlite3.Row]:
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()


def test_h1a2_the_production_ask_path_is_built_without_a_telegram_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Unpaired(tmp_path, monkeypatch)
    from pa.channel.telegram import load_binding
    from pa.db.store import open_store

    assert load_binding(world.secrets) is None
    with open_store(world.db) as store:
        assert world.deps(None, None, store, None)[0] is not None


def test_h1a2_the_terminal_without_telegram_asks_and_stores_on_the_local_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Unpaired(tmp_path, monkeypatch)
    assert world.rows("SELECT 1 FROM connections WHERE provider = 'local_owner'") == []
    out = io.StringIO()
    seams = world.seams(out, "what is due today?", "/quit")
    with contextlib.redirect_stdout(out):
        assert app.main([], prog="john", seams=seams) == 0
    assert "Nothing is due today." in out.getvalue()
    assert "answers only in the terminal" not in out.getvalue()
    assert world.models.kinds().count("ask") == 1
    (turn,) = world.rows(
        "SELECT e.connection_id, e.resource_id, o.provider_message_id FROM conversation_turns o"
        " JOIN source_events e ON e.event_id = o.event_id WHERE o.role = 'owner'"
    )
    assert turn["connection_id"] == LOCAL and turn["resource_id"] == CLI_CHAT_ID
    assert turn["provider_message_id"].startswith("cli_")
    assert len(world.rows("SELECT 1 FROM connections WHERE provider = 'local_owner'")) == 1
    assert world.rows("SELECT 1 FROM connections WHERE provider = 'telegram'") == []


def test_h1a2_open_world_without_telegram_can_ask_and_a_command_stores_its_event_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Unpaired(tmp_path, monkeypatch)
    out = io.StringIO()
    ui, _ = make_ui("ascii80")
    opened = open_world(
        argparse.Namespace(owner=str(OWNER), db=world.db), world.settings, ui, world.seams(out)
    )
    assert opened is not None
    try:
        assert opened.channel.can_ask  # no `available=False`, no `john-cli` fallback
        result = opened.channel.run("/correct my dentist moved to Tuesday")
        assert not result.refused, result.text
    finally:
        opened.close()
    stored = world.rows(
        "SELECT connection_id FROM source_events WHERE provider_id LIKE 'owner_command:%'"
        " AND provider_id NOT LIKE 'owner_command:chat:%'"
    )
    assert stored and {r["connection_id"] for r in stored} == {LOCAL}


def test_h1a2_a_channel_with_no_ask_path_still_answers_the_help_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.db.store import open_store

    world = Unpaired(tmp_path, monkeypatch)
    with open_store(world.db) as store:
        bare = LocalOwnerChannel(store, OWNER, world.vt.clock, RuntimeMode.FIXTURE)
        assert bare.run("what is due?").text == HELP_TEXT and not bare.can_ask
