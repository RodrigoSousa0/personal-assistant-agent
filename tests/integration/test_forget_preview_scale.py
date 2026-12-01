"""H5a part B1, acceptance item 17: the dry run is set-based.

A 10,000-message owner chat: the number of statements the dry run runs, counted with
`sqlite3.Connection.set_trace_callback`, grows only with the number of chunks of 500 identities, no
statement creates a temporary table (the reader is `query_only`), and it finishes in a few seconds.
`K` and `C` are the constants of the bound `K + C * ceil(n / 500)`, measured on two sizes and
recorded here and in the slice report. Every fixture is synthetic.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

from pa.core.canonical import content_hash
from pa.db.erasure_reach import ReachExtras, reach_of_events
from pa.db.store import Store, open_store
from pa.memory.conversation import owner_chat_event_ids, sweep_owner_turns
from pa.memory.owner_profile import sweep_owner_answers, sweep_profile_pages
from tests.integration.forget_world import ANCHOR, CTRL, CTRL_CHAT, OWNER, STAMP, owner_ctx

# Measured with `measure()` below on 2,000 and 10,000 messages (see the slice report).
# Measured: K = 15, C = 21 (435 statements for 10,000 messages). The bound keeps a small margin so
# one extra lookup does not break the test, but not so much that a per-message loop would pass.
K = 25
C = 24
SECONDS = 5.0


def big_chat(tmp_path: Path, n: int, name: str) -> Store:
    store = open_store(tmp_path / f"{name}.db")
    with store.writer.transaction() as c:
        c.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
        c.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (CTRL, OWNER, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO conversation_sessions (owner_id, session_id, started_at)"
            " VALUES (?, 'ses_scale', ?)",
            (OWNER, STAMP),
        )
        texts = [f"SENTINEL-body scale message {i}" for i in range(n)]
        hashes = [content_hash(t) for t in texts]
        c.executemany(
            "INSERT INTO source_bodies VALUES (?, ?, ?)",
            [(OWNER, h, t) for h, t in zip(hashes, texts, strict=True)],
        )
        c.executemany(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1,"
            " ?, '1', 'provider_ordered', 'message', 'principal', ?, ?, ?, ?, 'retained')",
            [
                (
                    f"evt_s{i}",
                    OWNER,
                    CTRL,
                    f"owner_command:chat:evt_s{i}",
                    CTRL_CHAT,
                    ANCHOR,
                    STAMP,
                    h,
                )
                for i, h in enumerate(hashes)
            ],
        )
        c.executemany(
            "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
            " created_at) VALUES (?, 'ses_scale', 'owner', 'SENTINEL-reply q', ?, ?)",
            [(OWNER, f"evt_s{i}", STAMP) for i in range(n)],
        )
    return store


def statements(store: Store, n: int) -> tuple[list[str], float]:
    ctx = owner_ctx()
    seen: list[str] = []
    started = time.perf_counter()
    with store.db.reader() as conn:
        conn.set_trace_callback(seen.append)
        reach = reach_of_events(
            conn,
            ctx,
            lambda c: owner_chat_event_ids(c, ctx),
            extras=lambda c: ReachExtras(
                turns=sweep_owner_turns(c, ctx, apply=False),
                pages=sweep_profile_pages(c, ctx, apply=False),
                answers=sweep_owner_answers(c, ctx, apply=False),
            ),
        )
        conn.set_trace_callback(None)
    elapsed = time.perf_counter() - started
    assert len(reach.events) == n
    return seen, elapsed


def measure(tmp_path: Path) -> tuple[int, int]:
    """The `K` and `C` of the bound, from two sizes (kept as a helper: run it to refresh them)."""
    small, big = 2_000, 10_000
    s1 = len(statements(big_chat(tmp_path, small, "m1"), small)[0])
    s2 = len(statements(big_chat(tmp_path, big, "m2"), big)[0])
    chunks_small, chunks_big = math.ceil(small / 500), math.ceil(big / 500)
    c = math.ceil((s2 - s1) / (chunks_big - chunks_small))
    return s1 - c * chunks_small, c


def test_ten_thousand_messages_cost_a_number_of_statements_that_grows_with_the_chunks(
    tmp_path: Path, time_factor: float
) -> None:
    n = 10_000
    seen, elapsed = statements(big_chat(tmp_path, n, "big"), n)
    bound = K + C * math.ceil(n / 500)
    assert len(seen) <= bound, (len(seen), bound)
    assert not [s for s in seen if "CREATE TEMP" in s.upper()]
    assert not [s for s in seen if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert elapsed < SECONDS * time_factor, elapsed  # `time_factor` is 3 on CI (tests/conftest.py)


def test_the_statement_count_is_linear_in_the_chunks_not_in_the_messages(tmp_path: Path) -> None:
    """Doubling the messages adds a bounded number of statements per chunk: not one per message."""
    small = len(statements(big_chat(tmp_path, 1_000, "a"), 1_000)[0])
    large = len(statements(big_chat(tmp_path, 4_000, "b"), 4_000)[0])
    assert large - small <= C * (math.ceil(4_000 / 500) - math.ceil(1_000 / 500))
    assert large < 4_000  # a per-message loop would need thousands


def test_the_constants_in_this_file_still_describe_the_code(tmp_path: Path) -> None:
    k, c = measure(tmp_path)
    assert c <= C and k <= K, (k, c)
