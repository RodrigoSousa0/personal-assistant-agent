"""The dense lane's vector cache on its own (D4.14b): what it holds, what it serves, what it drops.
The scope itself is decided by SQL in the chunk index; these tests pin only the cache's contract."""

from __future__ import annotations

import sqlite3

import numpy as np
import pytest

from pa.memory.dense import VectorCache, order_by_score

DIM = 4


@pytest.fixture
def conn() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE chunk_vectors (owner_id TEXT, generation_id INTEGER, chunk_id TEXT, "
        "content_hash TEXT, vector BLOB, PRIMARY KEY (generation_id, chunk_id))"
    )
    connection.execute(
        "CREATE TABLE retrieval_chunks "
        "(seq INTEGER PRIMARY KEY AUTOINCREMENT, chunk_id TEXT UNIQUE)"
    )
    return connection


def unit(*values: float) -> bytes:
    vector = np.asarray(values, dtype=np.float32)
    return (vector / np.linalg.norm(vector)).astype("<f4").tobytes()


def put(
    conn: sqlite3.Connection, chunk_id: str, digest: str, blob: bytes, generation: int = 1
) -> None:
    conn.execute("INSERT OR IGNORE INTO retrieval_chunks (chunk_id) VALUES (?)", (chunk_id,))
    conn.execute(
        "INSERT OR REPLACE INTO chunk_vectors VALUES ('owner', ?, ?, ?, ?)",
        (generation, chunk_id, digest, blob),
    )


QUERY = np.asarray([1, 0, 0, 0], dtype=np.float32)


def test_cosines_follow_the_wanted_order_and_only_matching_hashes_are_served(
    conn: sqlite3.Connection,
) -> None:
    put(conn, "a", "h1", unit(1, 0, 0, 0))
    put(conn, "b", "h2", unit(1, 1, 0, 0))
    put(conn, "c", "h3", unit(0, 1, 0, 0))
    cache = VectorCache()

    ids, scores = cache.score(
        conn, "owner", 1, DIM, [("b", "h2"), ("a", "h1"), ("c", "OTHER")], QUERY
    )

    assert ids == ["b", "a"]
    assert scores.tolist() == pytest.approx([0.707107, 1.0], abs=1e-6)


def test_a_chunk_not_in_the_wanted_list_is_never_served_whatever_the_cache_holds(
    conn: sqlite3.Connection,
) -> None:
    put(conn, "a", "h1", unit(1, 0, 0, 0))
    put(conn, "b", "h2", unit(1, 0, 0, 0))
    cache = VectorCache()
    cache.score(conn, "owner", 1, DIM, [("a", "h1"), ("b", "h2")], QUERY)

    ids, _ = cache.score(conn, "owner", 1, DIM, [("a", "h1")], QUERY)

    assert ids == ["a"]
    assert cache.cached("owner", 1) == 2


def test_a_malformed_vector_is_rejected_once_and_not_fetched_again(
    conn: sqlite3.Connection,
) -> None:
    put(conn, "short", "h1", b"\x00" * 8)
    put(conn, "loud", "h2", np.asarray([2, 0, 0, 0], dtype="<f4").tobytes())
    put(conn, "nan", "h3", np.asarray([np.nan, 0, 0, 0], dtype="<f4").tobytes())
    put(conn, "good", "h4", unit(1, 0, 0, 0))
    cache = VectorCache()
    wanted = [("short", "h1"), ("loud", "h2"), ("nan", "h3"), ("good", "h4")]

    ids, _ = cache.score(conn, "owner", 1, DIM, wanted, QUERY)
    conn.execute("DELETE FROM chunk_vectors WHERE chunk_id IN ('short','loud','nan')")
    again, _ = cache.score(conn, "owner", 1, DIM, wanted, QUERY)

    assert ids == again == ["good"]


def test_a_changed_chunk_hash_reloads_its_vector(conn: sqlite3.Connection) -> None:
    put(conn, "a", "h1", unit(1, 0, 0, 0))
    cache = VectorCache()
    cache.score(conn, "owner", 1, DIM, [("a", "h1")], QUERY)
    put(conn, "a", "h2", unit(0, 1, 0, 0))

    ids, scores = cache.score(conn, "owner", 1, DIM, [("a", "h2")], QUERY)

    assert ids == ["a"]
    assert scores.tolist() == [0.0]
    # The stored vector is now h2's: a chunk that still says h1 has no usable vector.
    gone, _ = cache.score(conn, "owner", 1, DIM, [("a", "h1")], QUERY)
    assert gone == []


def test_deleted_rows_leave_the_cache_when_the_stored_count_changes(
    conn: sqlite3.Connection,
) -> None:
    for name in "abc":
        put(conn, name, f"h_{name}", unit(1, 0, 0, 0))
    cache = VectorCache()
    cache.score(conn, "owner", 1, DIM, [(n, f"h_{n}") for n in "abc"], QUERY)
    assert cache.cached("owner", 1) == 3

    conn.execute("DELETE FROM chunk_vectors WHERE chunk_id='b'")
    ids, _ = cache.score(conn, "owner", 1, DIM, [("a", "h_a"), ("c", "h_c")], QUERY)

    assert ids == ["a", "c"]
    assert cache.cached("owner", 1) == 2


def test_a_generation_is_a_separate_entry_and_old_entries_are_dropped(
    conn: sqlite3.Connection,
) -> None:
    cache = VectorCache()
    for generation in range(1, 7):
        put(conn, "a", "h", unit(1, 0, 0, 0), generation)
        cache.score(conn, "owner", generation, DIM, [("a", "h")], QUERY)

    assert cache.cached("owner", 1) == 0
    assert cache.cached("owner", 6) == 1


def test_more_vectors_than_the_limit_reset_the_entry_and_load_what_is_wanted(
    conn: sqlite3.Connection,
) -> None:
    for n in range(6):
        put(conn, f"c{n}", f"h{n}", unit(1, n, 0, 0))
    cache = VectorCache(max_vectors=4)
    cache.score(conn, "owner", 1, DIM, [(f"c{n}", f"h{n}") for n in range(4)], QUERY)

    ids, _ = cache.score(conn, "owner", 1, DIM, [(f"c{n}", f"h{n}") for n in range(2, 6)], QUERY)

    assert ids == ["c2", "c3", "c4", "c5"]
    assert cache.cached("owner", 1) == 4


def test_a_subset_and_the_whole_cache_give_the_same_scores(conn: sqlite3.Connection) -> None:
    rng = np.random.default_rng(3)
    for n in range(40):
        v = rng.standard_normal(DIM).astype(np.float32)
        put(conn, f"c{n:02d}", f"h{n}", (v / np.linalg.norm(v)).astype("<f4").tobytes())
    cache = VectorCache()
    everything = [(f"c{n:02d}", f"h{n}") for n in range(40)]
    _, whole = cache.score(conn, "owner", 1, DIM, everything, QUERY)

    ids, subset = cache.score(conn, "owner", 1, DIM, everything[:3], QUERY)

    assert ids == ["c00", "c01", "c02"]
    assert subset.tolist() == whole[:3].tolist()


def test_equal_scores_order_by_chunk_id_and_the_floor_leaves_the_rest_out() -> None:
    scores = np.asarray([0.5, 0.9, 0.5, 0.1], dtype=np.float64)

    assert order_by_score(["d", "b", "a", "z"], scores, 0.2) == ["b", "a", "d"]
    assert order_by_score(["d", "b", "a", "z"], scores, -1.0) == ["b", "a", "d", "z"]


def test_an_erased_vector_does_not_stay_resident_when_another_is_added(
    conn: sqlite3.Connection,
) -> None:
    for name in "abc":
        put(conn, name, f"h_{name}", unit(1, 0, 0, 0))
    cache = VectorCache()
    cache.score(conn, "owner", 1, DIM, [(n, f"h_{n}") for n in "abc"], QUERY)

    # Erase b and add d: the number of stored vectors is the same as before.
    conn.execute("DELETE FROM chunk_vectors WHERE chunk_id='b'")
    conn.execute("DELETE FROM retrieval_chunks WHERE chunk_id='b'")
    put(conn, "d", "h_d", unit(1, 0, 0, 0))
    ids, _ = cache.score(conn, "owner", 1, DIM, [("a", "h_a"), ("c", "h_c"), ("d", "h_d")], QUERY)

    assert ids == ["a", "c", "d"]
    assert cache.cached("owner", 1) == 3  # b's vector left memory; it was 3 then 4 if kept


def test_the_cache_never_allocates_more_than_its_byte_limit(conn: sqlite3.Connection) -> None:
    for n in range(12):
        put(conn, f"c{n:02d}", f"h{n}", unit(1, n, 0, 0))
    cache = VectorCache(max_bytes=4 * DIM * 5)
    assert cache.capacity(DIM) == 5

    ids, _ = cache.score(conn, "owner", 1, DIM, [(f"c{n:02d}", f"h{n}") for n in range(12)], QUERY)

    assert ids == [
        f"c{n:02d}" for n in range(5)
    ]  # the head of the list: the newest are wanted first
    assert cache.allocated_bytes("owner") <= 4 * DIM * 5
    assert cache.cached("owner", 1) == 5


def test_the_matrix_grows_in_steps_but_never_past_the_vector_limit(
    conn: sqlite3.Connection,
) -> None:
    for n in range(1500):
        put(conn, f"c{n:04d}", f"h{n}", unit(1, n % 7, 1, 0))
    cache = VectorCache(max_vectors=1200)

    ids, _ = cache.score(
        conn, "owner", 1, DIM, [(f"c{n:04d}", f"h{n}") for n in range(1500)], QUERY
    )

    assert len(ids) == 1200
    assert cache.allocated_bytes("owner") <= 1200 * 4 * DIM


def test_one_generation_is_kept_per_owner_and_a_new_one_replaces_it(
    conn: sqlite3.Connection,
) -> None:
    put(conn, "a", "h", unit(1, 0, 0, 0), generation=1)
    put(conn, "a", "h", unit(1, 0, 0, 0), generation=2)
    cache = VectorCache()
    cache.score(conn, "owner", 1, DIM, [("a", "h")], QUERY)
    cache.score(conn, "owner", 2, DIM, [("a", "h")], QUERY)

    assert cache.cached("owner", 1) == 0
    assert cache.cached("owner", 2) == 1
