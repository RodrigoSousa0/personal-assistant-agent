"""The dense lane: embedders, vector storage and index generations (AD-26).

Vectors are float32, L2-normalised before they are stored, so cosine similarity is a dot product
and ranking is exact (numpy over the candidates that already passed the scope filters; there is no
approximate index). They live in `chunk_vectors` (migration 022), one row per (generation, chunk),
and are deleted with the chunk by a foreign-key cascade.

Index generation. One generation is one (owner, embedder model, model digest, dimension, prefix
scheme, chunker version). Vectors from two models, two digests or two prefix schemes are not
comparable, so a search reads exactly one generation and a changed attribute starts a new one. The
new generation is built lazily by `DenseIndex.embed_pending`; when it is complete, the owner's
other generations are deleted. Until then a search with the new embedder sees only the new
generation's vectors and the result is marked degraded.

Embedding. `embed_pending` reads the chunks that lack a vector, embeds them in batches of 50 with
no database transaction open (the embedder is a network call), and writes each batch in one short
transaction that re-checks the chunk is still there with the same text. An embedder failure never
raises out of `embed_pending`: it stops and reports how many chunks are still pending, and the
search side treats a missing vector as a degraded result, never an error.

The Ollama embedder talks to a loopback server only, resolves the model digest from `/api/tags` on
every identity check (a re-pulled model starts a new generation), sends `truncate=false` so an
over-long input is an error and not a silent cut, and never retries.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import re
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx
import numpy as np
from numpy.typing import NDArray

from pa.core.clock import Clock, SystemClock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.chunks import CHUNKER_VERSION

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"
EMBED_BATCH_SIZE = 50
MAX_EMBED_PER_CALL = 500
MAX_DIMENSION = 8192
OLLAMA_KEEP_ALIVE = "5m"
_KEEP_ALIVE_S = 5 * 60.0
OLLAMA_TIMEOUT_S = 30.0
OLLAMA_QUERY_TIMEOUT_S = 5.0
# The first call after Ollama unloaded the embedding model loads it again: 13.7 s in the
# embeddings probe on the laptop, against the 5 s a warm query is given. A call made when the
# model may have been unloaded (nothing succeeded for the whole `keep_alive`) waits this long
# instead, so the first search after idle is not degraded to lexical. 30 s is twice the measured
# load and equals the index-time timeout.
OLLAMA_COLD_QUERY_TIMEOUT_S = 30.0
BREAKER_SECONDS = 60.0
# Rejected embedder calls one `embed_pending` run may spend in all (across its batches)
# isolating bad chunks by halving; the run stops when they are used up.
MAX_FAULT_CALLS = 64
_PAGE = 200
# Below this cosine a chunk is not a dense candidate at all: the lane returns the nearest
# chunks of the scope whatever they are, so without a floor an off-topic or hub chunk is
# always fused in. UNCALIBRATED for nomic-embed-text: see the calibration note in
# tests/local/test_dense_local.py before relying on it. `PA_DENSE_MIN_COSINE` overrides it.
DEFAULT_DENSE_MIN_COSINE = 0.2
# The vector cache holds one generation per owner, at most this many vectors and at most this many
# bytes of them (whichever is smaller): 256 MB is about 87,000 vectors of 768 floats. A scope with
# more eligible chunks is scored over its newest ones and reported as capped
# (`dense_scan_capped`).
MAX_CACHED_VECTORS = 100_000
DEFAULT_CACHE_BYTES = 256 * 1024 * 1024
_CACHE_OWNERS = 4
_FIRST_ROWS = 1024
_LOAD_BATCH = 500
# Cosines are compared after rounding to this many decimals, so a last-bit difference between
# two matrix layouts (float32 products over a subset or over the whole cache) cannot reorder
# chunks whose scores are equal for every practical purpose; ties go to the lower chunk ID.
_SCORE_DECIMALS = 6
# An embedding server's own rejection of one input (bad request, too large, unprocessable).
_INPUT_REJECTED = frozenset({400, 413, 422})

Matrix = NDArray[np.float32]

# Task prefixes change the vectors, so the scheme is part of the generation. The label names the
# prefix pair; raise its version when the text of a prefix changes.
_PREFIXES: dict[str, tuple[str, str, str]] = {
    "nomic-embed-text": ("nomic-search-v1", "search_query: ", "search_document: "),
}
_NO_PREFIX_SCHEME = "none"
_EMBEDDER_FAILURES = (PaError, httpx.HTTPError, OSError, ValueError)


@dataclass(frozen=True, slots=True)
class EmbedderIdentity:
    """What makes vectors comparable. `digest` is the model's content digest, not its tag."""

    model: str
    digest: str
    dimension: int
    prefix_scheme: str


class Embedder(Protocol):
    """A text embedder. Implementations return raw vectors; `DenseIndex` validates and
    normalises them. Failures are `PaError` (`source_unavailable`, `verifier_failed`)."""

    def identity(self) -> EmbedderIdentity: ...

    def embed_documents(self, texts: Sequence[str]) -> Matrix: ...

    def embed_query(self, text: str) -> Matrix: ...


# --- embedders ---------------------------------------------------------------------------------


def _fold(word: str) -> str:
    stripped = "".join(
        char for char in unicodedata.normalize("NFD", word) if unicodedata.category(char)[0] != "M"
    )
    return stripped.casefold()


_WORD = re.compile(r"[^\W_]+", re.UNICODE)


class FakeEmbedder:
    """A deterministic bag-of-words embedder for offline tests and the offline evaluation.

    Each word (or the concept it maps to in `concepts`) is hashed to a dimension and a sign, so the
    same text always gives the same vector and texts that share words or concepts are close. The
    `concepts` table is how a test says "voo and flight mean the same": it stands in for what a real
    model knows and makes no quality claim. `available=False` makes every call raise
    `source_unavailable`, as a stopped Ollama would. `document_batches` and `query_texts` record
    what was embedded, for assertions."""

    def __init__(
        self,
        *,
        dimension: int = 128,
        concepts: Mapping[str, str] | None = None,
        model: str = "fake-embed",
        digest: str | None = None,
        prefix_scheme: str = _NO_PREFIX_SCHEME,
    ) -> None:
        if not 1 <= dimension <= MAX_DIMENSION:
            raise ValueError("dimension is outside the supported range")
        self._concepts = {_fold(word): concept for word, concept in (concepts or {}).items()}
        # The digest follows the concept table, so changing what the "model" knows is a new model.
        table = hashlib.sha256(repr(sorted(self._concepts.items())).encode()).hexdigest()
        self._identity = EmbedderIdentity(
            model=model,
            digest=digest or f"fake-{table[:16]}",
            dimension=dimension,
            prefix_scheme=prefix_scheme,
        )
        self.available = True
        # Test hooks: a document containing one of these is rejected as data (a whole batch that
        # holds it fails, like a server's 400) or comes back as a non-finite vector.
        self.reject_containing: set[str] = set()
        self.corrupt_containing: set[str] = set()
        self.rejected_calls = 0
        self.document_batches: list[list[str]] = []
        self.query_texts: list[str] = []

    def identity(self) -> EmbedderIdentity:
        self._require_available()
        return self._identity

    def embed_documents(self, texts: Sequence[str]) -> Matrix:
        self._require_available()
        self.document_batches.append(list(texts))
        if any(marker in text for text in texts for marker in self.reject_containing):
            self.rejected_calls += 1
            raise PaError(ErrorCategory.INVALID_INPUT, "embedding input was rejected")
        matrix = np.vstack([self._vector(text) for text in texts]).astype(np.float32)
        for row, text in enumerate(texts):
            if any(marker in text for marker in self.corrupt_containing):
                matrix[row, :] = np.nan
        return matrix

    def embed_query(self, text: str) -> Matrix:
        self._require_available()
        self.query_texts.append(text)
        return self._vector(text)

    def _require_available(self) -> None:
        if not self.available:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding service is unavailable")

    def _vector(self, text: str) -> Matrix:
        vector = np.zeros(self._identity.dimension, dtype=np.float32)
        for match in _WORD.finditer(text):
            word = _fold(match.group())
            feature = "c:" + self._concepts[word] if word in self._concepts else "w:" + word
            digest = hashlib.sha256(feature.encode()).digest()
            slot = int.from_bytes(digest[:4], "little") % self._identity.dimension
            vector[slot] += 1.0 if digest[4] & 1 else -1.0
        if not vector.any():
            vector[0] = 1.0  # text with no words still needs a direction
        return vector


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_request(request: httpx.Request) -> None:
    """Runs before every request: loopback host, one of two fixed endpoints, nothing else."""
    if (
        not _is_loopback(request.url.host)
        or (request.method, request.url.path) not in {("GET", "/api/tags"), ("POST", "/api/embed")}
        or request.url.query
        or request.url.userinfo
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "embedding request leaves the allowed surface")


class OllamaEmbedder:
    """`nomic-embed-text` (or another embedding model) through a loopback Ollama.

    No retries, no redirects, no proxy from the environment, no other host than loopback and no
    other endpoint than `/api/tags` and `/api/embed`. Errors carry a category and never the text."""

    def __init__(
        self,
        base_url: str,
        model: str = DEFAULT_EMBEDDING_MODEL,
        *,
        timeout_s: float = OLLAMA_TIMEOUT_S,
        query_timeout_s: float = OLLAMA_QUERY_TIMEOUT_S,
        cold_timeout_s: float = OLLAMA_COLD_QUERY_TIMEOUT_S,
        transport: httpx.BaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in {"http", "https"} or not _is_loopback(parts.hostname or ""):
            raise PaError(ErrorCategory.INVALID_INPUT, "the embedding server must be on loopback")
        if not model.strip() or timeout_s <= 0 or query_timeout_s <= 0 or cold_timeout_s <= 0:
            raise PaError(ErrorCategory.INVALID_INPUT, "embedding model or timeout is invalid")
        self._model = model
        self._query_timeout = query_timeout_s
        self._cold_timeout = max(cold_timeout_s, query_timeout_s)
        self._monotonic = monotonic
        self._last_embedded: float | None = None  # when an embedding call last succeeded
        scheme_label, query_prefix, document_prefix = _PREFIXES.get(
            model.split(":")[0], (_NO_PREFIX_SCHEME, "", "")
        )
        self._scheme = scheme_label
        self._query_prefix = query_prefix
        self._document_prefix = document_prefix
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            event_hooks={"request": [_check_request]},
        )
        self._dimensions: dict[str, int] = {}

    def close(self) -> None:
        self._client.close()

    def identity(self) -> EmbedderIdentity:
        digest = self._digest()
        if digest not in self._dimensions:
            # One probe per digest: the dimension is a fact about the installed model.
            probe = self._embed([self._document_prefix + "dimension probe"], self._search_timeout())
            self._dimensions[digest] = int(probe.shape[1])
        return EmbedderIdentity(self._model, digest, self._dimensions[digest], self._scheme)

    def embed_documents(self, texts: Sequence[str]) -> Matrix:
        return self._embed([self._document_prefix + text for text in texts])

    def embed_query(self, text: str) -> Matrix:
        return self._embed([self._query_prefix + text], self._search_timeout())[0]

    def _search_timeout(self) -> float:
        """What a call a search waits on may take: the cold timeout when the model may have been
        unloaded since the last success (never succeeded in this process, or idle for the whole
        `keep_alive`), else the query timeout."""
        last = self._last_embedded
        if last is None or self._monotonic() - last >= _KEEP_ALIVE_S:
            return self._cold_timeout
        return self._query_timeout

    def _digest(self) -> str:
        try:
            response = self._client.get("/api/tags", timeout=self._query_timeout)
            response.raise_for_status()
            models = response.json().get("models", [])
        except (httpx.HTTPError, ValueError, AttributeError):
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "embedding server is unavailable"
            ) from None
        for entry in models:
            if isinstance(entry, dict) and entry.get("name") in {
                self._model,
                f"{self._model}:latest",
            }:
                digest = entry.get("digest")
                if isinstance(digest, str) and digest:
                    return digest
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding model is not installed")

    def _embed(self, inputs: list[str], timeout: float | None = None) -> Matrix:
        try:
            response = self._client.post(
                "/api/embed",
                # truncate=false: an input over the model's context is an error, not a silent cut.
                json={
                    "model": self._model,
                    "input": inputs,
                    "truncate": False,
                    "keep_alive": OLLAMA_KEEP_ALIVE,
                },
                # The client's own (index-time) timeout unless a search is waiting.
                timeout=self._client.timeout if timeout is None else timeout,
            )
            response.raise_for_status()
            embeddings = response.json()["embeddings"]
            matrix = np.asarray(embeddings, dtype=np.float32)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in _INPUT_REJECTED:
                raise PaError(ErrorCategory.INVALID_INPUT, "embedding input was rejected") from None
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding request failed") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding request failed") from None
        if matrix.ndim != 2 or matrix.shape[0] != len(inputs) or matrix.shape[1] < 1:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "embedding response has the wrong shape")
        self._last_embedded = self._monotonic()
        return matrix


# --- generations and storage -----------------------------------------------------------------


def generation_id_for(
    conn: sqlite3.Connection,
    owner_id: str,
    identity: EmbedderIdentity,
    chunker_version: int = CHUNKER_VERSION,
) -> int | None:
    """The generation that exactly matches this identity, or None. Never a near match."""
    row = conn.execute(
        "SELECT generation_id FROM vector_generations WHERE owner_id=? AND model=? "
        "AND model_digest=? AND dimension=? AND prefix_scheme=? AND chunker_version=?",
        (
            owner_id,
            identity.model,
            identity.digest,
            identity.dimension,
            identity.prefix_scheme,
            chunker_version,
        ),
    ).fetchone()
    return None if row is None else row[0]


@dataclass(frozen=True, slots=True)
class QueryVector:
    identity: EmbedderIdentity
    vector: Matrix


@dataclass(frozen=True, slots=True)
class EmbedReport:
    """`pending` counts chunks still without a vector in the generation after the call;
    `available` is False when the embedder was unreachable (the pending chunks stay pending).
    `skipped` counts chunks the embedder rejected as data (they are in `pending`, are not retried
    in this process while their text is unchanged, and do not hold the generation open)."""

    embedded: int
    pending: int
    generation_id: int | None
    complete: bool
    available: bool
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class _PendingChunk:
    chunk_id: str
    content_hash: str
    document: str


def unit_rows(matrix: Matrix, dimension: int, count: int) -> Matrix:
    """Validate an embedder's output and L2-normalise it. A wrong shape, a non-finite number or a
    zero vector (which has no direction) is `verifier_failed`."""
    array = np.asarray(matrix, dtype=np.float64)
    if array.ndim == 1:
        array = array[np.newaxis, :]
    if array.shape != (count, dimension) or not np.isfinite(array).all():
        raise PaError(ErrorCategory.VERIFIER_FAILED, "embedding does not match the generation")
    norms = np.linalg.norm(array, axis=1)
    if (norms <= 0).any() or not np.isfinite(norms).all():
        raise PaError(ErrorCategory.VERIFIER_FAILED, "embedding has no direction")
    return (array / norms[:, np.newaxis]).astype(np.float32)


def order_by_score(
    chunk_ids: Sequence[str], scores: NDArray[np.float64], min_cosine: float
) -> list[str]:
    """Chunk IDs by cosine score, best first, leaving out any below `min_cosine`. Ties go to the
    lower chunk ID so the order is reproducible. `scores` are already rounded."""
    keep = np.flatnonzero(scores >= min_cosine).tolist()
    ranked = sorted((-float(scores[i]), chunk_ids[i]) for i in keep)
    return [chunk_id for _, chunk_id in ranked]


@dataclass(slots=True)
class _CacheEntry:
    """The cached unit vectors of one (owner, generation). `hashes` names the chunk text each
    cached vector was computed from; `rejected` remembers a stored vector that failed validation
    (wrong length, not finite, not unit length) so it is not fetched again on every query.
    `token` describes the stored vectors of the generation when the entry was last synchronised."""

    generation: int
    matrix: Matrix
    ids: list[str]
    row: dict[str, int]
    hashes: dict[str, str]
    rejected: dict[str, str]
    token: tuple[int, int, int] | None = None


class VectorCache:
    """A derived, in-process copy of the stored vectors, for exact scoring at scale (D4.14b).

    It decides nothing about scope. A query passes the chunks its SQL scope admitted (the chunk
    ID and the hash of the text the vector must have been computed from); the cache scores only
    those, so a chunk that is erased, retracted, out of the time range or on another connection is
    simply not in the list and cannot be served whatever the cache still holds. A cached vector is
    used only while its hash equals the chunk's; a new or changed chunk is loaded from the
    database on first use.

    Memory. One generation per owner (a new generation replaces the old one), at most
    `capacity(dimension)` vectors, never more than `max_bytes` of them, and the matrix never grows
    past that. An erased chunk's vector does not stay resident: every query compares a token of the
    generation's stored vectors (their count and the sum and maximum of their chunks' positions),
    and when it changed the cache drops the vectors whose rows are gone. Erase one chunk and add
    another and the count alone would not move; the positions do.

    Nothing here is trusted state: dropping the cache (`clear`) only costs a reload."""

    def __init__(
        self, max_vectors: int = MAX_CACHED_VECTORS, max_bytes: int = DEFAULT_CACHE_BYTES
    ) -> None:
        if max_vectors < 1 or max_bytes < 1:
            raise ValueError("the vector cache needs a positive size")
        self._max_vectors = max_vectors
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: dict[str, _CacheEntry] = {}

    def capacity(self, dimension: int) -> int:
        """How many vectors of this dimension the cache will hold."""
        return max(1, min(self._max_vectors, self._max_bytes // (4 * dimension)))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def cached(self, owner_id: str, generation: int) -> int:
        """How many vectors are held for this generation (for tests and health lines)."""
        with self._lock:
            entry = self._entries.get(owner_id)
            return 0 if entry is None or entry.generation != generation else len(entry.ids)

    def allocated_bytes(self, owner_id: str) -> int:
        """Bytes of the owner's matrix as allocated (for tests and health lines)."""
        with self._lock:
            entry = self._entries.get(owner_id)
            return 0 if entry is None else int(entry.matrix.nbytes)

    def score(
        self,
        conn: sqlite3.Connection,
        owner_id: str,
        generation: int,
        dimension: int,
        wanted: Sequence[tuple[str, str]],
        query: Matrix,
    ) -> tuple[list[str], NDArray[np.float64]]:
        """(chunk IDs that have a valid vector for the wanted text hash, their rounded cosines),
        in the order of `wanted`, which must not be longer than `capacity(dimension)` (the
        newest are wanted first, so a longer list is cut to its head). Reads vectors through
        `conn` (the caller's snapshot)."""
        cap = self.capacity(dimension)
        wanted = wanted[:cap]
        with self._lock:
            entry = self._entry(owner_id, generation, dimension)
            self._sync(conn, owner_id, generation, entry)
            missing = [
                cid
                for cid, digest in wanted
                if entry.hashes.get(cid) != digest and entry.rejected.get(cid) != digest
            ]
            if missing:
                if len(entry.ids) + len(missing) > cap:
                    entry = self._reset(owner_id, generation, dimension)
                    entry.token = self._token(conn, owner_id, generation)
                    missing = [cid for cid, _ in wanted]
                self._load(conn, owner_id, generation, dimension, cap, entry, missing, dict(wanted))
            usable = [cid for cid, digest in wanted if entry.hashes.get(cid) == digest]
            if not usable:
                return [], np.zeros(0, dtype=np.float64)
            positions = [entry.row[cid] for cid in usable]
            rows = np.asarray(positions, dtype=np.int64)
            vector = np.asarray(query, dtype=np.float32)
            if rows.size * 4 >= len(entry.ids):
                scores = (entry.matrix[: len(entry.ids)] @ vector)[rows]
            else:
                scores = entry.matrix[rows] @ vector
            return usable, np.round(scores.astype(np.float64), _SCORE_DECIMALS)

    def _entry(self, owner_id: str, generation: int, dimension: int) -> _CacheEntry:
        entry = self._entries.get(owner_id)
        if entry is None or entry.generation != generation or entry.matrix.shape[1] != dimension:
            entry = self._reset(owner_id, generation, dimension)
        return entry

    def _reset(self, owner_id: str, generation: int, dimension: int) -> _CacheEntry:
        # One generation per owner: the old one (an older model, a rebuilt index) goes with it.
        rows = min(_FIRST_ROWS, self.capacity(dimension))
        entry = _CacheEntry(
            generation, np.zeros((rows, dimension), dtype=np.float32), [], {}, {}, {}
        )
        self._entries.pop(owner_id, None)
        self._entries[owner_id] = entry
        while len(self._entries) > _CACHE_OWNERS:
            self._entries.pop(next(iter(self._entries)))
        return entry

    @staticmethod
    def _token(conn: sqlite3.Connection, owner_id: str, generation: int) -> tuple[int, int, int]:
        row = conn.execute(
            "SELECT count(*), coalesce(max(c.seq), 0), coalesce(sum(c.seq), 0) "
            "FROM chunk_vectors v JOIN retrieval_chunks c ON c.chunk_id=v.chunk_id "
            "WHERE v.owner_id=? AND v.generation_id=?",
            (owner_id, generation),
        ).fetchone()
        return int(row[0]), int(row[1]), int(row[2])

    def _sync(
        self, conn: sqlite3.Connection, owner_id: str, generation: int, entry: _CacheEntry
    ) -> None:
        """Drop cached vectors whose rows are gone when the stored vectors changed."""
        token = self._token(conn, owner_id, generation)
        previous, entry.token = entry.token, token
        if previous is None or previous == token or not (entry.ids or entry.rejected):
            return
        alive = {
            row[0]
            for row in conn.execute(
                "SELECT chunk_id FROM chunk_vectors WHERE owner_id=? AND generation_id=?",
                (owner_id, generation),
            )
        }
        for cid in [cid for cid in entry.rejected if cid not in alive]:
            del entry.rejected[cid]
        keep = [i for i, cid in enumerate(entry.ids) if cid in alive]
        if len(keep) == len(entry.ids):
            return
        ids = [entry.ids[i] for i in keep]
        compact = np.zeros(entry.matrix.shape, dtype=np.float32)
        compact[: len(keep)] = entry.matrix[keep]
        entry.matrix = compact
        entry.ids = ids
        entry.row = {cid: i for i, cid in enumerate(ids)}
        entry.hashes = {cid: entry.hashes[cid] for cid in ids}

    @staticmethod
    def _load(
        conn: sqlite3.Connection,
        owner_id: str,
        generation: int,
        dimension: int,
        cap: int,
        entry: _CacheEntry,
        chunk_ids: Sequence[str],
        wanted: Mapping[str, str],
    ) -> None:
        for offset in range(0, len(chunk_ids), _LOAD_BATCH):
            batch = chunk_ids[offset : offset + _LOAD_BATCH]
            rows = conn.execute(
                "SELECT chunk_id, content_hash, vector FROM chunk_vectors "  # noqa: S608 - placeholders only
                "WHERE owner_id=? AND generation_id=? "
                f"AND chunk_id IN ({','.join('?' for _ in batch)})",
                (owner_id, generation, *batch),
            ).fetchall()
            sized = []
            for r in rows:
                if len(r["vector"]) == 4 * dimension:
                    sized.append(r)
                else:
                    entry.rejected[r["chunk_id"]] = r["content_hash"]
            if not sized:
                continue
            block = np.frombuffer(b"".join(r["vector"] for r in sized), dtype="<f4").reshape(
                len(sized), dimension
            )
            norms = np.linalg.norm(block.astype(np.float64), axis=1)
            valid = np.isfinite(block).all(axis=1) & (np.abs(norms - 1.0) <= 1e-3)
            for position, r in enumerate(sized):
                cid, digest = r["chunk_id"], r["content_hash"]
                if not valid[position]:
                    entry.rejected[cid] = digest
                    continue
                if digest != wanted.get(cid):
                    continue  # a vector of other text than the chunk now holds: not usable
                slot = entry.row.get(cid)
                if slot is None:
                    slot = len(entry.ids)
                    if slot >= cap:
                        return  # the caller keeps `wanted` within the capacity; never grow past it
                    if slot == entry.matrix.shape[0]:
                        grown = np.zeros((min(slot * 2, cap), dimension), dtype=np.float32)
                        grown[:slot] = entry.matrix
                        entry.matrix = grown
                    entry.ids.append(cid)
                    entry.row[cid] = slot
                entry.matrix[slot] = block[position]
                entry.hashes[cid] = digest


class DenseIndex:
    """Vector storage and the lazy generation builder over one embedder."""

    def __init__(
        self,
        store: Store,
        embedder: Embedder,
        *,
        clock: Clock | None = None,
        chunker_version: int = CHUNKER_VERSION,
        breaker_seconds: float = BREAKER_SECONDS,
        min_cosine: float | None = None,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
    ) -> None:
        floor = DEFAULT_DENSE_MIN_COSINE if min_cosine is None else min_cosine
        if not math.isfinite(floor) or not -1.0 <= floor <= 1.0:
            raise PaError(ErrorCategory.INVALID_INPUT, "min_cosine must be between -1 and 1")

        self.store = store
        self._embedder = embedder
        self.clock = clock or SystemClock()
        self.chunker_version = chunker_version
        self._breaker_seconds = breaker_seconds
        self.min_cosine = floor
        self._open_until: float | None = None
        # Chunks the embedder rejected as data, by (chunk, text hash), for this process.
        self._skipped: dict[str, str] = {}
        self._skip_identity: EmbedderIdentity | None = None
        self.vectors = VectorCache(max_bytes=cache_bytes)

    @property
    def embedder(self) -> Embedder:
        return self._embedder

    # --- circuit breaker ----------------------------------------------------------------

    @property
    def circuit_open(self) -> bool:
        """True for `breaker_seconds` after an embedder failure: the embedder is not called at
        all in that time, by a search or by indexing, so a stopped Ollama costs one timeout, not
        one per query. The first call after the window tries it again."""
        return self._open_until is not None and self.clock.monotonic() < self._open_until

    def _trip(self) -> None:
        self._open_until = self.clock.monotonic() + self._breaker_seconds

    def _recovered(self) -> None:
        self._open_until = None

    # --- query side ---------------------------------------------------------------------

    def embed_query(self, text: str) -> QueryVector:
        """Embed a query, outside any transaction. Raises `PaError` on any embedder failure
        (including a malformed vector, and an open circuit) so the caller can degrade."""
        if self.circuit_open:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding is paused after a failure")
        try:
            identity = self._embedder.identity()
            vector = unit_rows(self._embedder.embed_query(text), identity.dimension, 1)[0]
        except _EMBEDDER_FAILURES as exc:
            if not _is_data_fault(exc):
                self._trip()
            raise _unavailable(exc) from None
        self._recovered()
        return QueryVector(identity, vector)

    # --- index side ---------------------------------------------------------------------

    def embed_pending(self, ctx: TrustedContext, *, limit: int = MAX_EMBED_PER_CALL) -> EmbedReport:
        """Embed up to `limit` of the owner's chunks that lack a vector in the generation of the
        current embedder, in batches of 50, then mark the generation complete (and delete the
        owner's other generations) when no embeddable chunk is left.

        A batch the embedder rejects as data is halved until the bad chunk is alone; that chunk
        is skipped (kept out of this process's later passes while its text is unchanged) and the
        rest get vectors. Only an unreachable embedder opens the circuit breaker."""
        if self.circuit_open:
            return EmbedReport(0, self._pending_count(ctx, None), None, False, False)
        try:
            identity = self._embedder.identity()
        except _EMBEDDER_FAILURES as exc:
            if not _is_data_fault(exc):
                self._trip()
            return EmbedReport(0, self._pending_count(ctx, None), None, False, False)
        if self._skip_identity != identity:
            self._skipped.clear()
            self._skip_identity = identity
        embedded = 0
        available = True
        faults_left = MAX_FAULT_CALLS
        generation: int | None = self._generation(ctx, identity)
        # Bounded: each pass either writes a chunk, skips one, or finds the chunk gone or changed.
        # The scan for chunks without a vector continues after the last chunk taken: restarting at
        # the first chunk for every batch read each already-embedded chunk once per batch, so a
        # backfill of N chunks cost N squared row visits (D4.13). A chunk a pass could not write
        # (gone or changed meanwhile) is simply found again by the next call.
        cursor = 0
        for _ in range(limit // EMBED_BATCH_SIZE + 3):
            if embedded >= limit or faults_left <= 0:
                break
            batch, cursor = self._pending(
                ctx,
                generation,
                min(EMBED_BATCH_SIZE, limit - embedded),
                skip_known_bad=True,
                after=cursor,
            )
            if not batch:
                break
            good, vectors, bad, status, spent = self._embed_isolating(batch, identity, faults_left)
            faults_left -= spent
            for item in bad:
                self._skip(item)
            if good:
                self._recovered()
                generation, written = self._write(ctx, identity, good, vectors)
                embedded += written
            if status == "unavailable":
                self._trip()
                available = False
                break
            if status == "budget":
                break
        pending, untried = self._pending_counts(ctx, generation)
        skipped = pending - untried
        complete = available and pending == skipped
        if complete and generation is not None:
            self._complete(ctx, generation)
        return EmbedReport(embedded, pending, generation, complete, available, skipped)

    def _skip(self, item: _PendingChunk) -> None:
        # Never evicted: a forgotten bad chunk would be retried first in every later run and
        # could starve the good ones behind it. The list is as long as the bad chunks.
        self._skipped[item.chunk_id] = item.content_hash

    def _embed_isolating(
        self, batch: Sequence[_PendingChunk], identity: EmbedderIdentity, budget: int
    ) -> tuple[list[_PendingChunk], Matrix, list[_PendingChunk], str, int]:
        """Embed `batch`; on a data fault halve the failing part until the bad chunk is alone.
        Returns (embedded chunks, their unit vectors, rejected chunks, status, rejected calls
        spent): status is "ok", "unavailable" (the embedder could not be reached: stop, trip the
        breaker) or "budget" (the run's `budget` of rejected calls is used up: stop, the rest stay
        pending, nothing is skipped unproven)."""
        good: list[_PendingChunk] = []
        parts: list[Matrix] = []
        bad: list[_PendingChunk] = []
        faults = 0
        stack: list[list[_PendingChunk]] = [list(batch)]
        status = "ok"
        while stack:
            if faults >= budget:
                status = "budget"
                break
            part = stack.pop()
            try:
                vectors = unit_rows(
                    self._embedder.embed_documents([item.document for item in part]),
                    identity.dimension,
                    len(part),
                )
            except _EMBEDDER_FAILURES as exc:
                if not _is_data_fault(exc):
                    status = "unavailable"
                    break
                faults += 1
                if len(part) == 1:
                    bad.append(part[0])
                else:
                    middle = len(part) // 2
                    stack.append(part[middle:])
                    stack.append(part[:middle])
                continue
            good.extend(part)
            parts.append(vectors)
        matrix = np.vstack(parts) if parts else np.zeros((0, identity.dimension), np.float32)
        return good, matrix, bad, status, faults

    def _generation(self, ctx: TrustedContext, identity: EmbedderIdentity) -> int | None:
        with self.store.db.reader() as conn:
            return generation_id_for(conn, ctx.owner_id, identity, self.chunker_version)

    def _pending_where(
        self, ctx: TrustedContext, generation: int | None, *, by_position: bool = False
    ) -> tuple[str, list[object]]:
        """Chunks worth embedding: the owner's, at this chunker version, that a search could
        return (a personal one needs a retained, live, unretracted source) and that lack a current
        vector in the generation. Only an economy: search applies its own full scope.

        `by_position` is for a scan in `seq` order with a cursor. The unary plus keeps the planner
        off the owner index: it then walks the primary key from the cursor and stops at the LIMIT,
        where the owner index made it read and sort every chunk of the owner for each batch."""
        owner = "+c.owner_id=?" if by_position else "c.owner_id=?"
        clauses = (
            "FROM retrieval_chunks c "  # noqa: S608 - `owner` is one of two code-owned fragments
            "LEFT JOIN source_events e ON e.owner_id=c.owner_id AND e.event_id=c.event_id "
            "LEFT JOIN connections k ON k.owner_id=c.owner_id AND k.connection_id=c.connection_id "
            f"WHERE {owner} AND c.chunker_version=? AND (c.corpus<>'personal' OR ("
            "e.retention='retained' AND k.state='active' "
            "AND k.generation=c.connection_generation "
            "AND NOT EXISTS (SELECT 1 FROM source_retractions r "
            "WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)))"
        )
        params: list[object] = [ctx.owner_id, self.chunker_version]
        if generation is not None:
            clauses += (
                " AND NOT EXISTS (SELECT 1 FROM chunk_vectors v WHERE v.generation_id=? "
                "AND v.chunk_id=c.chunk_id AND v.content_hash=c.content_hash)"
            )
            params.append(generation)
        return clauses, params

    def _pending(
        self,
        ctx: TrustedContext,
        generation: int | None,
        limit: int,
        *,
        skip_known_bad: bool = False,
        after: int = 0,
    ) -> tuple[list[_PendingChunk], int]:
        """Up to `limit` chunks without a current vector, after position `after`, and the position
        of the last one examined (the caller's next `after`)."""
        where, params = self._pending_where(ctx, generation, by_position=True)
        found: list[_PendingChunk] = []
        # In pages by position, so a long run of known-bad chunks is walked past, not retried
        # and not given a slot; the first untried chunks behind it are reached.
        with self.store.db.reader() as conn:
            while len(found) < limit:
                rows = conn.execute(
                    "SELECT c.seq, c.chunk_id, c.content_hash, c.header, c.text "
                    f"{where} AND c.seq > ? ORDER BY c.seq LIMIT ?",
                    [*params, after, max(_PAGE, limit) if self._skipped else limit - len(found)],
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    after = row["seq"]
                    if skip_known_bad and self._skipped.get(row["chunk_id"]) == row["content_hash"]:
                        continue
                    # The header is the deterministic context line; embedding it with the text is
                    # the contextual-retrieval step, done by code and not by a model.
                    found.append(
                        _PendingChunk(
                            row["chunk_id"],
                            row["content_hash"],
                            f"{row['header']}\n{row['text']}",
                        )
                    )
                    if len(found) == limit:
                        break
        return found, after

    def _pending_counts(self, ctx: TrustedContext, generation: int | None) -> tuple[int, int]:
        """(chunks still without a vector, of those the ones not known to be bad), in one pass."""
        where, params = self._pending_where(ctx, generation)
        with self.store.db.reader() as conn:
            if not self._skipped:
                count = conn.execute(f"SELECT count(*) {where}", params).fetchone()[0]
                return count, count
            rows = conn.execute(f"SELECT c.chunk_id, c.content_hash {where}", params)
            pending = untried = 0
            for row in rows:
                pending += 1
                untried += self._skipped.get(row["chunk_id"]) != row["content_hash"]
            return pending, untried

    def _pending_count(self, ctx: TrustedContext, generation: int | None) -> int:
        return self._pending_counts(ctx, generation)[0]

    def _write(
        self,
        ctx: TrustedContext,
        identity: EmbedderIdentity,
        batch: Sequence[_PendingChunk],
        vectors: Matrix,
    ) -> tuple[int, int]:
        """One short transaction: find or create the generation, then store a vector only for a
        chunk that is still there with the text it was embedded from. Returns (generation,
        vectors written)."""
        written = 0
        now = to_text(self.clock.now())
        with self.store.writer.transaction() as conn:
            existing = generation_id_for(conn, ctx.owner_id, identity, self.chunker_version)
            if existing is None:
                created = conn.execute(
                    "INSERT INTO vector_generations (owner_id, model, model_digest, dimension, "
                    "prefix_scheme, chunker_version, state, created_at) "
                    "VALUES (?,?,?,?,?,?,'building',?)",
                    (
                        ctx.owner_id,
                        identity.model,
                        identity.digest,
                        identity.dimension,
                        identity.prefix_scheme,
                        self.chunker_version,
                        now,
                    ),
                ).lastrowid
                if created is None:
                    raise PaError(ErrorCategory.VERIFIER_FAILED, "generation was not created")
                existing = created
            generation = existing
            for item, vector in zip(batch, vectors, strict=True):
                written += conn.execute(
                    "INSERT OR REPLACE INTO chunk_vectors "
                    "(generation_id, chunk_id, owner_id, content_hash, vector) "
                    "SELECT ?, c.chunk_id, c.owner_id, c.content_hash, ? FROM retrieval_chunks c "
                    "WHERE c.chunk_id=? AND c.owner_id=? AND c.content_hash=? "
                    "AND c.chunker_version=?",
                    (
                        generation,
                        vector.astype("<f4").tobytes(),
                        item.chunk_id,
                        ctx.owner_id,
                        item.content_hash,
                        self.chunker_version,
                    ),
                ).rowcount
        return generation, written

    def _complete(self, ctx: TrustedContext, generation: int) -> None:
        """Mark the generation complete and delete the owner's others (their vectors cascade)."""
        with self.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE vector_generations SET state='complete', completed_at=? "
                "WHERE generation_id=? AND owner_id=? AND state='building'",
                (to_text(self.clock.now()), generation, ctx.owner_id),
            )
            conn.execute(
                "DELETE FROM vector_generations WHERE owner_id=? AND generation_id<>?",
                (ctx.owner_id, generation),
            )


def _is_data_fault(exc: BaseException) -> bool:
    """A fault of the data, not of the embedder's availability: a malformed, non-finite or zero
    vector, the wrong shape, or the server rejecting that input. It does not open the circuit
    breaker (the embedder is fine) and it is isolated to the chunk that caused it."""
    if isinstance(exc, PaError):
        return exc.category in {ErrorCategory.VERIFIER_FAILED, ErrorCategory.INVALID_INPUT}
    return isinstance(exc, ValueError)


def _unavailable(exc: BaseException) -> PaError:
    if isinstance(exc, PaError) and exc.category in {
        ErrorCategory.SOURCE_UNAVAILABLE,
        ErrorCategory.VERIFIER_FAILED,
    }:
        return exc
    return PaError(ErrorCategory.SOURCE_UNAVAILABLE, "embedding is unavailable")


__all__ = [
    "DEFAULT_CACHE_BYTES",
    "DEFAULT_EMBEDDING_MODEL",
    "EMBED_BATCH_SIZE",
    "MAX_CACHED_VECTORS",
    "DenseIndex",
    "EmbedReport",
    "Embedder",
    "EmbedderIdentity",
    "FakeEmbedder",
    "OllamaEmbedder",
    "QueryVector",
    "VectorCache",
    "generation_id_for",
    "order_by_score",
    "unit_rows",
]
