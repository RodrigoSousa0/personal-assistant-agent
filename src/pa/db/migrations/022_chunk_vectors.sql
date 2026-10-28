-- Migration 022: dense vectors for the chunk index, pinned to an index generation (D4.9, AD-26).
--
-- A generation is one (owner, embedding model, model digest, dimension, prefix scheme, chunker
-- version). Vectors belong to exactly one generation, and a search reads exactly one: vectors from
-- two models, two digests or two prefix schemes are not comparable, so they are never ranked
-- together. Changing any of the six starts a new generation; the old one is deleted once the new
-- one is complete (the code does that, not SQL).
--
-- A vector is a derived copy of its chunk. It carries the hash of the exact chunk text it was
-- computed from and it is deleted with the chunk (ON DELETE CASCADE), so every path that already
-- removes chunk text (erasure, retraction, a forgotten connection, expiry, re-chunking after a
-- text change) removes the vector in the same statement. secure_delete is on for every connection,
-- so a deleted blob is overwritten like the text it came from.
--
-- Vectors are float32, little-endian, L2-normalised by the code before they are stored, so cosine
-- similarity is a dot product. The insert trigger below checks the length against the generation's
-- dimension; the code verifies it again on every read and treats a mismatch as a missing vector
-- (a degraded result), never as an error.

CREATE TABLE vector_generations (
    generation_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id        TEXT NOT NULL REFERENCES owners (owner_id),
    model           TEXT NOT NULL CHECK (model <> '' AND length(model) <= 128),
    model_digest    TEXT NOT NULL CHECK (model_digest <> '' AND length(model_digest) <= 128),
    dimension       INTEGER NOT NULL CHECK (dimension BETWEEN 1 AND 8192),
    prefix_scheme   TEXT NOT NULL CHECK (prefix_scheme <> '' AND length(prefix_scheme) <= 128),
    chunker_version INTEGER NOT NULL CHECK (chunker_version >= 1),
    state           TEXT NOT NULL CHECK (state IN ('building', 'complete')),
    created_at      TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    completed_at    TEXT CHECK (completed_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK ((state = 'complete') = (completed_at IS NOT NULL)),
    UNIQUE (owner_id, model, model_digest, dimension, prefix_scheme, chunker_version)
);

CREATE TABLE chunk_vectors (
    generation_id INTEGER NOT NULL REFERENCES vector_generations (generation_id)
        ON DELETE CASCADE,
    chunk_id      TEXT NOT NULL REFERENCES retrieval_chunks (chunk_id) ON DELETE CASCADE,
    owner_id      TEXT NOT NULL REFERENCES owners (owner_id),
    -- Hash of the chunk text this vector was computed from; a mismatch with the chunk means the
    -- vector is stale and the code ignores it.
    content_hash  TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    vector        BLOB NOT NULL CHECK (typeof(vector) = 'blob' AND length(vector) >= 4
        AND length(vector) % 4 = 0 AND length(vector) <= 32768),
    PRIMARY KEY (generation_id, chunk_id)
) WITHOUT ROWID;

CREATE INDEX chunk_vectors_chunk ON chunk_vectors (chunk_id);
CREATE INDEX chunk_vectors_owner ON chunk_vectors (owner_id, generation_id);

-- A vector is only ever stored for a chunk and a generation of the same owner, computed from the
-- chunk's current text under the chunker version the generation names. SQL has no composite
-- foreign key to express this (chunk_id is globally unique, not unique per owner), so a trigger
-- refuses the row instead of letting a wrong-owner vector exist.
CREATE TRIGGER chunk_vectors_same_owner BEFORE INSERT ON chunk_vectors
WHEN NOT EXISTS (
    SELECT 1
    FROM retrieval_chunks c JOIN vector_generations g ON g.generation_id = NEW.generation_id
    WHERE c.chunk_id = NEW.chunk_id
      AND c.owner_id = NEW.owner_id AND g.owner_id = NEW.owner_id
      AND c.content_hash = NEW.content_hash
      AND c.chunker_version = g.chunker_version
      AND length(NEW.vector) = 4 * g.dimension
)
BEGIN
    SELECT RAISE(ABORT, 'vector does not match its chunk and generation');
END;
