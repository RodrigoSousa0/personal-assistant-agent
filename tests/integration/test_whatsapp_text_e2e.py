"""D3.21 / AD-31 end to end: the flagship chat, read in full over the production wiring, processed,
then forgotten.

The wiring is `pa.app._runtime_parts` (the real source registry, the real triage linker and the
real retention and digest steps); only the edges are fakes: a bridge with three chats (one the
owner excluded), a scripted local model that answers triage and the digest, a scripted Telegram
and a virtual clock. The Christmas chat is the flagship: a relative asks in Portuguese, the owner
answers, a travel task appears, the digest keeps who Ana is and what is planned, and the raw
text goes. Synthetic data only.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.fake_whatsapp import FakeChatBridge
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.memory.digest import DigestKind, Relation, digest_items
from pa.ops.runtime import database_path
from tests.integration.test_end_to_end import (
    CHAT_OTHER,
    CHAT_SELECTED,
    OWNER,
    World,
    prepare,
    register_whatsapp,
    start_world,
)
from tests.integration.test_run_supervisor import running

MARKER = "qwx7marker"
GROUP = "chat_group_0003@g.us"
ASK = f"Vens cá a casa no Natal? A Ana, a tua irmã, também vem. {MARKER}"
REPLY = f"Sim, depois dos exames. Vejo voos amanhã. {MARKER}"
GROUP_TEXT = f"Jantar de grupo na sexta, quem vem? {MARKER}"
EXCLUDED_TEXT = f"zq-never-read-matter {MARKER}"
OWNER_HANDLE = "snd_owner_synthetic"


def triage_answer(prompt: str) -> str:
    flagship = "tua irmã" in prompt
    return json.dumps(
        dict(
            kind="travel" if flagship else "meeting",
            commitment="invited" if flagship else "none",
            owner_must_act=flagship,
            when_quote="Natal" if flagship else None,
            destination_quote=None,
            origin_airport_quote=None,
            title="Natal",
        )
    )


def digest_answer(prompt: str) -> str:
    items: list[dict[str, Any]] = []
    if "tua irmã" in prompt:
        items = [
            {"kind": "person", "text": "Ana", "relation": "family", "messages": [1]},
            {
                "kind": "plan",
                "text": "Natal em casa",
                "when": "no Natal",
                "with_whom": "Ana",
                "messages": [1, 2],
            },
        ]
    return json.dumps({"items": items})


class Scripted:
    """A model that answers triage and the digest by what its prompt shows, and records them."""

    def __init__(self) -> None:
        self.triage: list[str] = []
        self.digest: list[str] = []
        self.model = FunctionModel(
            self._respond,
            model_name="synthetic-e2e",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )

    def _respond(self, messages: Any, info: Any) -> ModelResponse:
        prompt = repr(messages)
        if "# Digest" in prompt:
            self.digest.append(prompt)
            text = digest_answer(prompt)
        else:
            self.triage.append(prompt)
            text = triage_answer(prompt)
        return ModelResponse(
            parts=[TextPart(text)], usage=RequestUsage(input_tokens=300, output_tokens=60)
        )

    @property
    def prompts(self) -> str:
        return "\n".join(self.triage + self.digest)


def build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: Any
) -> tuple[World, Scripted]:
    cfg, vt, secrets, _, _ = prepare(tmp_path, monkeypatch, **settings)
    bridge = FakeChatBridge()
    owner_sent = bridge.add_message(CHAT_SELECTED, "wa1", ASK, sender="351000000001@s.whatsapp.net")
    del owner_sent
    bridge.add_message(CHAT_SELECTED, "wa2", REPLY, sender=OWNER_HANDLE, from_me=True)
    bridge.add_message(GROUP, "wa3", GROUP_TEXT, sender="351000000002@s.whatsapp.net")
    bridge.add_message(CHAT_OTHER, "wa4", EXCLUDED_TEXT)
    register_whatsapp(cfg)  # the connection, and CHAT_OTHER on the owner's exclusion list
    scripted = Scripted()
    world = start_world(
        cfg, vt, secrets, FakeGmailApi(), bridge=bridge, model=scripted.model, retention=True
    )
    return world, scripted


def texts_in_database(db: Path) -> list[str]:
    """Where the marker is found, in every table (full-text shadow tables included) and in the
    bytes of the file after a full checkpoint."""
    found: list[str] = []
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall():
            try:
                rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()  # noqa: S608 - names from sqlite_master
            except sqlite3.Error:
                continue
            for row in rows:
                for value in row:
                    if (isinstance(value, str) and MARKER in value) or (
                        isinstance(value, bytes) and MARKER.encode() in value
                    ):
                        found.append(table)
    if MARKER.encode() in db.read_bytes():
        found.append("file")
    return found


@pytest.fixture
def grace_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[World, Scripted]:
    return build(tmp_path, monkeypatch, chat_body_days=0)


@pytest.fixture
def grace_one_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[World, Scripted]:
    return build(tmp_path, monkeypatch, chat_body_days=1)


@pytest.mark.anyio
async def test_the_flagship_chat_is_read_processed_and_its_raw_text_forgotten(
    grace_zero: tuple[World, Scripted], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    world, scripted = grace_zero

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=15))
        health = sup.health.status_lines()
    db = database_path(world.settings)

    # Every chat but the excluded one was read and went through the model once per window.
    chats = {row[0] for row in world.query("SELECT DISTINCT resource_id FROM source_events")}
    assert chats == {CHAT_SELECTED, GROUP}
    assert EXCLUDED_TEXT not in scripted.prompts and "zq-never-read" not in scripted.prompts
    assert len(scripted.triage) == 2 and len(scripted.digest) == 2
    # The task, the people and the plan are what stays.
    assert world.query("SELECT title, state FROM obligations") == [("Natal", "proposed")]
    with open_store(db) as store:
        ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
        (ana,) = digest_items(store, ctx, kinds={DigestKind.PERSON})
        (plan,) = digest_items(store, ctx, kinds={DigestKind.PLAN})
    assert (ana.text, ana.relation) == ("Ana", Relation.FAMILY)
    assert (plan.text, plan.when, plan.with_whom) == ("Natal em casa", "no Natal", "Ana")
    # The grace period is 0: the text of every processed message is gone, and so are its raw
    # chunks and full-text rows. Nothing readable is left, anywhere in the file.
    assert world.query("SELECT COUNT(*) FROM source_bodies") == [(0,)]
    assert world.query("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus = 'personal'") == [(0,)]
    assert texts_in_database(db) == []
    # The events remain with their identity, and nothing logged carries a word of the chats.
    assert world.query("SELECT COUNT(*) FROM source_events WHERE retention = 'retained'") == [(3,)]
    assert MARKER not in caplog.text and "zq-never-read" not in caplog.text
    assert not any("failing" in line for line in health), health
    await world.close()


@pytest.mark.anyio
async def test_within_the_grace_the_raw_text_is_kept_and_it_goes_after_it(
    grace_one_day: tuple[World, Scripted],
) -> None:
    world, _ = grace_one_day

    async with running(world.supervisor):
        await world.vt.run_for(timedelta(minutes=15))
        db = database_path(world.settings)
        assert world.query("SELECT COUNT(*) FROM source_bodies") == [(3,)]  # processed, kept
        assert (
            world.query("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus = 'personal'")[0][0] > 0
        )
        assert texts_in_database(db)  # readable, within the grace
        assert world.query("SELECT COUNT(*) FROM owner_notes WHERE kind = 'info'")[0][0] == 2

        await world.vt.fast_forward(timedelta(hours=25))
        await world.vt.run_for(timedelta(minutes=5))

        assert world.query("SELECT COUNT(*) FROM source_bodies") == [(0,)]
        assert texts_in_database(db) == []
        assert world.query("SELECT COUNT(*) FROM owner_notes WHERE kind = 'info'")[0][0] == 2
    await world.close()


# --- the personal-mode wiring ---------------------------------------------------------------


def test_personal_mode_reads_whatsapp_only_once_paired_and_turns_retention_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.app import RuntimeSeams, _runtime_parts
    from pa.connectors.neonize_bridge import session_path
    from pa.core.ids import ConnectionId
    from pa.core.models import Connection, ConnectionState
    from tests.integration.telegram_support import memory_secrets
    from tests.integration.test_run_supervisor import settings_for

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "must-stay-empty"))
    settings = settings_for(tmp_path, mode=RuntimeMode.PERSONAL, chat_body_days=3)
    parts, _ = _runtime_parts(settings, OWNER, RuntimeSeams(secrets=memory_secrets()))
    connection = Connection(
        connection_id=ConnectionId("conn_wa_personal"),
        owner_id=OWNER,
        provider="whatsapp",
        provider_principal="snd_owner_synthetic",
        state=ConnectionState.ACTIVE,
        generation=1,
    )
    with open_store(tmp_path / "wiring.db") as store:
        assert parts.on_store is not None and parts.retention is not None
        parts.on_store(store)

        assert parts.registry.build(connection) is None  # not paired: no session, not ready
        session = session_path(settings.data_dir)
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_bytes(b"")  # what `john whatsapp pair` leaves behind (content is Neonize's)
        adapter = parts.registry.build(connection)
        assert adapter is not None and adapter.provider == "whatsapp"

        deps = parts.retention(store)
        # Mail is digested too (MEM-MAIL): its text waits for the same digest version, and its
        # raw chunks stay searchable (only a chat's raw chunks go with the body, AD-31).
        assert deps is not None and deps.digest_providers == {"whatsapp", "gmail"}
        assert deps.rules["whatsapp"].days == 3 and deps.rules["whatsapp"].drop_chunks
        assert deps.rules["whatsapp"].digest_version and deps.rules["gmail"].days == 90
        assert deps.rules["gmail"].digest_version == deps.rules["whatsapp"].digest_version
        assert not deps.rules["gmail"].drop_chunks and deps.scrub_log is not None


def test_fixture_mode_keeps_all_text_unless_a_test_asks_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.app import RuntimeSeams, _runtime_parts
    from tests.integration.telegram_support import memory_secrets
    from tests.integration.test_run_supervisor import settings_for

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "must-stay-empty"))
    settings = settings_for(tmp_path)
    parts, _ = _runtime_parts(settings, OWNER, RuntimeSeams(secrets=memory_secrets()))
    with open_store(tmp_path / "fixture.db") as store:
        assert parts.retention is not None and parts.retention(store) is None


@pytest.fixture
def logged_out_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    from pa.connectors.whatsapp import BridgeLoggedOut

    cfg, vt, secrets, _, _ = prepare(tmp_path, monkeypatch)
    register_whatsapp(cfg)
    bridge = FakeChatBridge(fail_with=BridgeLoggedOut())
    return start_world(cfg, vt, secrets, FakeGmailApi(), bridge=bridge, retention=True)


@pytest.mark.anyio
async def test_a_logged_out_session_shows_one_status_line_with_the_fix(
    logged_out_world: World,
) -> None:
    world = logged_out_world

    async with running(world.supervisor) as sup:
        await world.vt.run_for(timedelta(minutes=10))
        lines = sup.health.status_lines()

    shown = [line for line in lines if line.startswith("sync:whatsapp")]
    assert len(shown) == 1, lines
    assert "logged out" in shown[0] and "john whatsapp pair" in shown[0], shown
    assert world.query("SELECT COUNT(*) FROM source_events") == [(0,)]
    await world.close()
