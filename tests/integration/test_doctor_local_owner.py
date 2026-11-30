"""H1a-2: `john doctor` reports the local owner connection; Telegram is information, not a
failure. Real databases in `tmp_path`; synthetic identifiers only."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PRINCIPAL,
    LOCAL_OWNER_PROVIDER,
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store
from pa.ops.doctor import Status, check_local_owner, checks_to_json, has_failures

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def world(
    tmp_path: Path, *, local: bool = False, telegram: bool = False, provider: str | None = None
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "pa.db"
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        if local:
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=LOCAL_OWNER_CONNECTION_ID,
                    owner_id=OWNER,
                    provider=provider or LOCAL_OWNER_PROVIDER,
                    provider_principal=LOCAL_OWNER_PRINCIPAL,
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                NOW,
            )
        if telegram:
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=ConnectionId("conn_tg"),
                    owner_id=OWNER,
                    provider="telegram",
                    provider_principal="1",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                NOW,
            )
    return db


def test_h1a2_doctor_no_telegram_and_no_row_is_ok_and_says_both(tmp_path: Path) -> None:
    check = check_local_owner(world(tmp_path))
    assert check.status is Status.OK
    assert "can ask" in check.detail and "Telegram: not paired" in check.detail


def test_h1a2_doctor_paired_telegram_with_the_row_reports_both(tmp_path: Path) -> None:
    check = check_local_owner(world(tmp_path, local=True, telegram=True))
    assert check.status is Status.OK and "Telegram: paired" in check.detail


def test_h1a2_doctor_a_paused_row_fails_with_a_fix_line(tmp_path: Path) -> None:
    db = world(tmp_path, local=True)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE connections SET state = 'paused'")
    check = check_local_owner(db)
    assert check.status is Status.FAIL and check.fix and "backup" in check.fix


def test_h1a2_doctor_the_local_id_under_another_provider_fails(tmp_path: Path) -> None:
    check = check_local_owner(world(tmp_path, local=True, provider="gmail"))
    assert check.status is Status.FAIL and check.fix


def test_h1a2_doctor_json_carries_the_check_and_fails_only_in_the_fail_world(
    tmp_path: Path,
) -> None:
    good = check_local_owner(world(tmp_path / "ok"))
    bad_db = world(tmp_path / "bad", local=True)
    with sqlite3.connect(bad_db) as conn:
        conn.execute("UPDATE connections SET state = 'revoked'")
    document = checks_to_json([good])
    assert document["schema"] == 1 and document["ok"] is True
    assert [c["name"] for c in document["checks"]] == ["app and terminal"]  # type: ignore[attr-defined]  # a list of dicts
    assert not has_failures([good])
    assert has_failures([check_local_owner(bad_db)])
