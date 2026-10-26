-- Migration 016: the corpus-aware chunk index (D4.8, decision AD-26).
--
-- One table for every retrievable chunk, tagged with its corpus (personal, observation,
-- reference, workflow). It sits beside the older whole-message projection (migration 005), which
-- the context builder still reads; nothing here changes that path.
--
-- `created_at` is when the content was observed or fetched (a personal chunk takes its event's
-- observed_at), because queries are "as of" a cutoff. Personal chunks name their source event and
-- the connection generation they were cut under; a later generation hides them (the query checks
-- it), and erasure deletes them by event identity, not by text (lesson from migration 014).
-- Observation, reference and workflow chunks carry no event or connection; a lifetime
-- (`expires_at`) is optional and enforced when reading, then removed by a purge.

CREATE TABLE retrieval_chunks (
    seq                   INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id              TEXT NOT NULL UNIQUE CHECK (chunk_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    corpus                TEXT NOT NULL
        CHECK (corpus IN ('personal', 'observation', 'reference', 'workflow')),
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
    -- Word count of header plus text: the document length BM25 normalises by. Not a model token
    -- count and never used to size a prompt.
    lexical_length        INTEGER NOT NULL CHECK (lexical_length >= 1),
    scan_flags            TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(scan_flags) AND json_type(scan_flags) = 'array'),
    chunker_version       INTEGER NOT NULL CHECK (chunker_version >= 1),
    created_at            TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at            TEXT CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK (span_end - span_start = length(text)),
    -- A personal chunk is bound to a source event on a connection generation; the others to none.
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

CREATE INDEX retrieval_chunks_scope ON retrieval_chunks (owner_id, corpus, created_at);
CREATE INDEX retrieval_chunks_event ON retrieval_chunks (owner_id, event_id);
CREATE INDEX retrieval_chunks_connection ON retrieval_chunks (owner_id, connection_id);
CREATE INDEX retrieval_chunks_expiry ON retrieval_chunks (owner_id, expires_at)
    WHERE expires_at IS NOT NULL;

-- Disposable lexical copy of header and text. Ranking never uses FTS5's own bm25 (its statistics
-- span every owner); this table answers membership and the code ranks owner-scoped.
CREATE VIRTUAL TABLE retrieval_chunks_fts USING fts5(
    header, text, content='retrieval_chunks', content_rowid='seq',
    tokenize='unicode61 remove_diacritics 2'
);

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

-- Erasing an event removes its chunks (and, through the delete trigger, its FTS rows). Keyed on
-- the event, so another message with identical text keeps its own chunks.
CREATE TRIGGER erase_event_chunks AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM retrieval_chunks WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id;
END;

-- Forgetting a connection already erases its events (migration 010), which fires the trigger
-- above; this one states the intent directly so the chunks go even if that path changes.
CREATE TRIGGER forget_connection_chunks AFTER UPDATE OF state ON connections
WHEN NEW.state = 'forgotten' AND OLD.state <> 'forgotten'
BEGIN
    DELETE FROM retrieval_chunks WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
END;

INSERT INTO retrieval_chunks_fts(retrieval_chunks_fts, rank) VALUES ('secure-delete', 1);
