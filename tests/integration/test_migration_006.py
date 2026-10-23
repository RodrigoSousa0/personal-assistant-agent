from __future__ import annotations

from pathlib import Path

from pa.db.store import open_store


def test_output_buffer_schema_exists(tmp_path: Path) -> None:
    with open_store(tmp_path / "buffer.db") as store, store.db.reader() as conn:
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='context_buffers'").fetchone()
            is not None
        )
