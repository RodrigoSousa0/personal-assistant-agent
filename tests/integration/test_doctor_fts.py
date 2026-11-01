"""D4.14a: `john doctor` checks the lexical indexes against their content; `--fix` rebuilds them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.app import build_parser
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.connection import connect
from pa.db.store import open_store
from pa.ops.backup import instance_lock
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, check_fts, run_checks

T0 = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)
OWNER = OwnerId("owner_a")
CTX = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


@pytest.fixture
def db_path(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "doctor.db"
    with open_store(path) as store:
        store.connections.register_connection(
            CTX,
            Connection(
                owner_id=OWNER,
                connection_id=ConnectionId("conn_a"),
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        for number, text in enumerate(["Vamos ao dentista na terca", "Pagar a renda em novembro"]):
            store.events.record_source_event(
                CTX,
                SourceEvent(
                    event_id=EventId(f"event_{number}"),
                    owner_id=OWNER,
                    connection_id=ConnectionId("conn_a"),
                    connection_generation=1,
                    provider_id=f"message_{number}",
                    revision="1",
                    revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                    event_kind=EventKind.MESSAGE,
                    provider_principal="synthetic",
                    resource_id="chat_a",
                    author_handle="contact",
                    observed_at=T0,
                    content_hash=content_hash(text),
                    anchor=TemporalAnchor(
                        precision=TemporalPrecision.INSTANT,
                        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                        at=T0,
                        zone="Europe/Brussels",
                    ),
                ),
                text,
            )
    yield path


def hits(path: Path, word: str) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT count(*) FROM evidence_fts WHERE evidence_fts MATCH ?", (word,)
        ).fetchone()[0]
    finally:
        conn.close()


def drop_index_rows(path: Path) -> None:
    """The audit's reproduction: the index loses its entries while the content stays."""
    conn = connect(path)
    try:
        for seq, body in conn.execute("SELECT event_seq, body FROM retrieval_documents").fetchall():
            conn.execute(
                "INSERT INTO evidence_fts(evidence_fts, rowid, body) VALUES('delete', ?, ?)",
                (seq, body),
            )
    finally:
        conn.close()


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_a_consistent_database_reports_each_index_ok(db_path: Path) -> None:
    checks = by_name(check_fts(db_path))
    assert checks["index evidence_fts"].status is Status.OK
    assert checks["index retrieval_chunks_fts"].status is Status.OK
    # Migration 025 (D4.11) adds the conversation index; it is checked like the others.
    assert checks["index conversation_turns_fts"].status is Status.OK


def test_a_drifted_index_is_reported_with_its_fix_and_fix_restores_search(db_path: Path) -> None:
    assert hits(db_path, "dentista") == 1
    drop_index_rows(db_path)
    assert hits(db_path, "dentista") == 0  # search is silently blind

    report = by_name(check_fts(db_path))["index evidence_fts"]
    assert report.status is Status.FAIL
    assert "john doctor --fix" in report.detail
    assert hits(db_path, "dentista") == 0  # checking alone changes nothing

    fixed = by_name(check_fts(db_path, fix=True))["index evidence_fts"]
    assert fixed.status is Status.OK and "rebuilt" in fixed.detail
    assert hits(db_path, "dentista") == 1 and hits(db_path, "renda") == 1
    assert by_name(check_fts(db_path))["index evidence_fts"].status is Status.OK


def test_an_index_entry_without_content_is_drift_too(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO retrieval_chunks_fts(rowid, header, text) VALUES (999, 'h', 't')")
    finally:
        conn.close()
    assert by_name(check_fts(db_path))["index retrieval_chunks_fts"].status is Status.FAIL
    assert by_name(check_fts(db_path, fix=True))["index retrieval_chunks_fts"].status is Status.OK


def test_the_rebuild_keeps_the_secure_delete_option_of_the_chunk_index(db_path: Path) -> None:
    def option() -> object:
        conn = connect(db_path)
        try:
            row = conn.execute(
                "SELECT v FROM retrieval_chunks_fts_config WHERE k = 'secure-delete'"
            ).fetchone()
            return None if row is None else row[0]
        finally:
            conn.close()

    before = option()
    assert before is not None
    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO retrieval_chunks_fts(rowid, header, text) VALUES (999, 'h', 't')")
    finally:
        conn.close()
    check_fts(db_path, fix=True)
    assert option() == before


def test_fix_does_not_touch_the_database_while_pa_run_holds_the_lock(db_path: Path) -> None:
    drop_index_rows(db_path)
    with instance_lock(db_path):
        refused = by_name(check_fts(db_path, fix=True))["index evidence_fts"]
    assert refused.status is Status.FAIL and "instance lock" in refused.detail
    assert hits(db_path, "dentista") == 0
    assert by_name(check_fts(db_path, fix=True))["index evidence_fts"].status is Status.OK


def test_a_missing_database_is_skipped_and_not_created(tmp_path: Path) -> None:
    path = tmp_path / "absent.db"
    assert check_fts(path)[0].status is Status.SKIP
    assert check_fts(None)[0].status is Status.SKIP
    assert not path.exists()


def test_run_checks_carries_the_index_checks_and_the_fix_flag(
    db_path: Path, tmp_path: Path
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    drop_index_rows(db_path)
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", db_path=db_path, fix=False))
    assert checks["index evidence_fts"].status is Status.FAIL
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", db_path=db_path, fix=True))
    assert checks["index evidence_fts"].status is Status.OK


def test_the_doctor_command_accepts_fix() -> None:
    parser = build_parser()
    assert parser.parse_args(["doctor", "--fix"]).fix is True
    assert parser.parse_args(["doctor"]).fix is False
