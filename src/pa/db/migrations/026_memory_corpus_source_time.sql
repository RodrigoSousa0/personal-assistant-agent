-- Migration 026: typed memory as a retrieval corpus, the message's own time, and the chat
-- neighbour index (D4.14b, owner decision of 28 October 2026).
--
-- 1. `memory` joins the corpora of the chunk index. A memory chunk is the index entry of one
--    typed record (a temporal fact, an obligation, or one line of the owner profile), named by the
--    record's identity in `source_ref` (`fact:<id>` or `obligation:<id>`). It holds only words that
--    help find the record; what the model is shown is always rendered from the live row after the
--    owner, validity, retraction and erasure checks (pa.memory.memory_index). The chunk text is a
--    derived copy, so the triggers below remove it the moment the record is erased, superseded,
--    retracted, or its text is redacted, and a sync removes anything else that went stale.
-- 2. `source_at` is the instant of the message's own anchor (when it was sent), not when it was
--    ingested: after a backfill every old message shares one `observed_at`, so "last Tuesday" could
--    not be answered from that. NULL when the anchor has no instant (date-only anchors use the
--    local midnight of their day, unknown anchors stay NULL).
-- 3. An index on source events by (owner, connection, resource, seq) answers the neighbour lookup
--    of a chat hit without scanning the owner's events.
--
-- SQLite cannot change a CHECK in place, so retrieval_chunks is rebuilt. Vectors reference it with
-- ON DELETE CASCADE, so they are set aside first and restored after, and the FTS copy is rebuilt.
-- `legacy_alter_table` keeps the rename from re-parsing triggers that name the table.

CREATE TABLE chunk_vectors_keep AS SELECT * FROM chunk_vectors;
DROP TABLE chunk_vectors;
DROP TABLE retrieval_chunks_fts;

CREATE TABLE retrieval_chunks_v2 (
    seq                   INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id              TEXT NOT NULL UNIQUE CHECK (chunk_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    corpus                TEXT NOT NULL
        CHECK (corpus IN ('personal', 'observation', 'reference', 'workflow', 'memory')),
    source_kind           TEXT NOT NULL CHECK (source_kind <> ''),
    source_ref            TEXT NOT NULL CHECK (source_ref <> ''),
    event_id              TEXT,
    connection_id         TEXT,
    connection_generation INTEGER CHECK (connection_generation >= 0),
    ordinal               INTEGER NOT NULL CHECK (ordinal >= 0),
    span_start            INTEGER NOT NULL CHECK (span_start >= 0),
    span_end              INTEGER NOT NULL,
    header                TEXT NOT NULL
        CHECK (length(header) BETWEEN 1 AND 1024 AND instr(header, char(10)) = 0),
    text                  TEXT NOT NULL
        CHECK (length(text) BETWEEN 1 AND 16384 AND instr(text, char(0)) = 0),
    content_hash          TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    lexical_length        INTEGER NOT NULL CHECK (lexical_length >= 1),
    scan_flags            TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(scan_flags) AND json_type(scan_flags) = 'array'),
    chunker_version       INTEGER NOT NULL CHECK (chunker_version >= 1),
    created_at            TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at            TEXT CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    source_at             TEXT CHECK (source_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK (span_end - span_start = length(text)),
    CHECK ((corpus = 'personal') = (
        event_id IS NOT NULL AND connection_id IS NOT NULL AND connection_generation IS NOT NULL
    )),
    CHECK (corpus = 'personal' OR (
        event_id IS NULL AND connection_id IS NULL AND connection_generation IS NULL
    )),
    UNIQUE (owner_id, corpus, source_ref, ordinal, chunker_version),
    FOREIGN KEY (owner_id, event_id)
        REFERENCES source_events (owner_id, event_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, connection_id)
        REFERENCES connections (owner_id, connection_id) ON DELETE CASCADE
);

INSERT INTO retrieval_chunks_v2 (seq, chunk_id, owner_id, corpus, source_kind, source_ref,
    event_id, connection_id, connection_generation, ordinal, span_start, span_end, header, text,
    content_hash, lexical_length, scan_flags, chunker_version, created_at, expires_at)
SELECT seq, chunk_id, owner_id, corpus, source_kind, source_ref,
    event_id, connection_id, connection_generation, ordinal, span_start, span_end, header, text,
    content_hash, lexical_length, scan_flags, chunker_version, created_at, expires_at
FROM retrieval_chunks ORDER BY seq;

-- Keep the position counter where it was, so a deleted chunk's position is never reused.
DELETE FROM sqlite_sequence WHERE name = 'retrieval_chunks_v2';
INSERT INTO sqlite_sequence (name, seq)
    SELECT 'retrieval_chunks_v2', seq FROM sqlite_sequence WHERE name = 'retrieval_chunks';

DROP TABLE retrieval_chunks;
PRAGMA legacy_alter_table = ON;
ALTER TABLE retrieval_chunks_v2 RENAME TO retrieval_chunks;
PRAGMA legacy_alter_table = OFF;

CREATE INDEX retrieval_chunks_scope ON retrieval_chunks (owner_id, corpus, created_at);
CREATE INDEX retrieval_chunks_source_at ON retrieval_chunks (owner_id, corpus, source_at)
    WHERE source_at IS NOT NULL;
-- The backfill's work list: personal chunks with no message time yet, walked by position. Rows
-- leave the index as they are filled, so a pass costs what is left, not every NULL row.
CREATE INDEX retrieval_chunks_source_at_null ON retrieval_chunks (owner_id, seq)
    WHERE corpus = 'personal' AND source_at IS NULL;
CREATE INDEX retrieval_chunks_event ON retrieval_chunks (owner_id, event_id);
CREATE INDEX retrieval_chunks_connection ON retrieval_chunks (owner_id, connection_id);
CREATE INDEX retrieval_chunks_expiry ON retrieval_chunks (owner_id, expires_at)
    WHERE expires_at IS NOT NULL;

CREATE VIRTUAL TABLE retrieval_chunks_fts USING fts5(
    header, text, content='retrieval_chunks', content_rowid='seq',
    tokenize='unicode61 remove_diacritics 2'
);
INSERT INTO retrieval_chunks_fts(retrieval_chunks_fts) VALUES ('rebuild');
INSERT INTO retrieval_chunks_fts(retrieval_chunks_fts, rank) VALUES ('secure-delete', 1);

CREATE TRIGGER retrieval_chunks_fts_insert AFTER INSERT ON retrieval_chunks BEGIN
    INSERT INTO retrieval_chunks_fts(rowid, header, text) VALUES (NEW.seq, NEW.header, NEW.text);
END;
CREATE TRIGGER retrieval_chunks_fts_delete AFTER DELETE ON retrieval_chunks BEGIN
    INSERT INTO retrieval_chunks_fts(retrieval_chunks_fts, rowid, header, text)
        VALUES ('delete', OLD.seq, OLD.header, OLD.text);
END;
CREATE TRIGGER retrieval_chunks_fts_update AFTER UPDATE OF header, text ON retrieval_chunks BEGIN
    INSERT INTO retrieval_chunks_fts(retrieval_chunks_fts, rowid, header, text)
        VALUES ('delete', OLD.seq, OLD.header, OLD.text);
    INSERT INTO retrieval_chunks_fts(rowid, header, text) VALUES (NEW.seq, NEW.header, NEW.text);
END;

-- The vectors, as migration 022 made them, and then the ones set aside.
CREATE TABLE chunk_vectors (
    generation_id INTEGER NOT NULL REFERENCES vector_generations (generation_id)
        ON DELETE CASCADE,
    chunk_id      TEXT NOT NULL REFERENCES retrieval_chunks (chunk_id) ON DELETE CASCADE,
    owner_id      TEXT NOT NULL REFERENCES owners (owner_id),
    content_hash  TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    vector        BLOB NOT NULL CHECK (typeof(vector) = 'blob' AND length(vector) >= 4
        AND length(vector) % 4 = 0 AND length(vector) <= 32768),
    PRIMARY KEY (generation_id, chunk_id)
) WITHOUT ROWID;
CREATE INDEX chunk_vectors_chunk ON chunk_vectors (chunk_id);
CREATE INDEX chunk_vectors_owner ON chunk_vectors (owner_id, generation_id);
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
-- Only vectors the owner trigger would accept: the same owner and chunk text, the generation's
-- chunker version and the generation's length. A stale row (the code ignores such a row on read)
-- is dropped here instead of aborting the whole migration.
INSERT INTO chunk_vectors (generation_id, chunk_id, owner_id, content_hash, vector)
    SELECT k.generation_id, k.chunk_id, k.owner_id, k.content_hash, k.vector
    FROM chunk_vectors_keep k
    JOIN retrieval_chunks c
        ON c.chunk_id = k.chunk_id AND c.owner_id = k.owner_id AND c.content_hash = k.content_hash
    JOIN vector_generations g
        ON g.generation_id = k.generation_id AND g.owner_id = k.owner_id
        AND g.chunker_version = c.chunker_version
    WHERE length(k.vector) = 4 * g.dimension;
DROP TABLE chunk_vectors_keep;

-- Neighbours of a chat hit: the adjacent messages of one chat by arrival position.
CREATE INDEX source_events_neighbours
    ON source_events (owner_id, connection_id, resource_id, seq);

-- Memory chunks die with the record they index. Each trigger names the record, never the text.
-- An erased fact: its payload is nulled by the source-erasure triggers (migration 004).
CREATE TRIGGER erase_memory_chunks_fact_erased AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1 AND OLD.erased = 0
BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'memory' AND source_ref = 'fact:' || NEW.fact_id;
END;

-- A superseded or retracted fact is no longer current.
CREATE TRIGGER erase_memory_chunks_fact_superseded AFTER INSERT ON fact_supersessions
BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'memory'
      AND source_ref = 'fact:' || NEW.target_fact_id;
END;

-- A retracted source takes the facts it supports out of the index.
CREATE TRIGGER erase_memory_chunks_source_retracted AFTER INSERT ON source_retractions
BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'memory' AND source_ref IN (
        SELECT 'fact:' || fact_id FROM fact_supports
        WHERE owner_id = NEW.owner_id AND source_event_id = NEW.event_id
    );
END;

-- The words of an obligation are its title; when that changes (the erasure redaction of
-- migration 010 is one such change) the entry is dropped and the next sync indexes the new one.
CREATE TRIGGER erase_memory_chunks_obligation_title AFTER UPDATE OF title ON obligations
WHEN NEW.title <> OLD.title
BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'memory'
      AND source_ref = 'obligation:' || NEW.obligation_id;
END;
