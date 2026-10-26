-- Migration 013: provider synchronization (D3.1; AD-3, H-15; contract v1.6).
--
-- A batch stages provider pages, then publishes its events and the advanced cursor in one
-- transaction. The cursor version is the compare-and-set base: a batch publishes only when the
-- connection is active, its generation is unchanged and the cursor still has the batch's base
-- version. Staged rows hold source text, so they go when a batch ends, when the connection's
-- generation moves (pause, revoke, forget, re-consent) and when the connection is forgotten.

CREATE TABLE source_cursors (
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id         TEXT NOT NULL,
    query_fingerprint     TEXT NOT NULL CHECK (query_fingerprint GLOB 'sha256:*'),
    connection_generation INTEGER NOT NULL CHECK (connection_generation >= 0),
    version               INTEGER NOT NULL CHECK (version >= 1),
    token                 TEXT CHECK (token IS NULL OR token <> ''),
    coverage              TEXT NOT NULL CHECK (coverage IN ('complete', 'rebuild_required')),
    published_at          TEXT NOT NULL CHECK (published_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, query_fingerprint),
    CHECK (coverage <> 'complete' OR token IS NOT NULL),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE TABLE sync_batches (
    batch_id              TEXT PRIMARY KEY CHECK (batch_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id         TEXT NOT NULL,
    connection_generation INTEGER NOT NULL CHECK (connection_generation >= 0),
    query_fingerprint     TEXT NOT NULL CHECK (query_fingerprint GLOB 'sha256:*'),
    mode                  TEXT NOT NULL CHECK (mode IN ('incremental', 'rebuild')),
    base_version          INTEGER NOT NULL CHECK (base_version >= 0),
    state                 TEXT NOT NULL
        CHECK (state IN ('staging', 'complete', 'published', 'abandoned')),
    staged_items          INTEGER NOT NULL DEFAULT 0
        CHECK (staged_items BETWEEN 0 AND 10000),
    staged_bytes          INTEGER NOT NULL DEFAULT 0
        CHECK (staged_bytes BETWEEN 0 AND 104857600),
    next_page             TEXT CHECK (next_page IS NULL OR next_page <> ''),
    final_token           TEXT CHECK (final_token IS NULL OR final_token <> ''),
    published_version     INTEGER CHECK (published_version >= 1),
    created_at            TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at            TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, batch_id),
    CHECK (state NOT IN ('complete', 'published')
        OR (final_token IS NOT NULL AND next_page IS NULL)),
    CHECK ((state = 'published') = (published_version IS NOT NULL)),
    CHECK (published_version IS NULL OR published_version = base_version + 1),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE INDEX sync_batches_open
    ON sync_batches (owner_id, connection_id, query_fingerprint, state);

-- Staged revisions in page order. The body is kept beside the event until publication, which
-- copies it into source_bodies through the ordinary event path (dedupe, hash check). The
-- content hash is a column so erasing that text elsewhere also removes a staged copy.
CREATE TABLE sync_staged_events (
    owner_id     TEXT NOT NULL,
    batch_id     TEXT NOT NULL,
    ordinal      INTEGER NOT NULL CHECK (ordinal >= 0),
    content_hash TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    event_json   TEXT NOT NULL,
    body         TEXT NOT NULL CHECK (length(CAST(body AS BLOB)) <= 1048576),
    PRIMARY KEY (batch_id, ordinal),
    FOREIGN KEY (owner_id, batch_id) REFERENCES sync_batches (owner_id, batch_id)
        ON DELETE CASCADE
);

CREATE INDEX sync_staged_events_hash ON sync_staged_events (owner_id, content_hash);

-- A generation change makes every open batch of the connection unpublishable; end them now and
-- drop all of the connection's staged text, whatever the batch state, rather than leaving it
-- for a recovery pass.
CREATE TRIGGER sync_generation_moved AFTER UPDATE OF generation ON connections
WHEN NEW.generation <> OLD.generation
BEGIN
    DELETE FROM sync_staged_events
    WHERE owner_id = NEW.owner_id AND batch_id IN (
        SELECT batch_id FROM sync_batches
        WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
    );
    UPDATE sync_batches SET state = 'abandoned', next_page = NULL, updated_at = NEW.updated_at
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
      AND state IN ('staging', 'complete');
END;

-- Forgetting removes the provider position too, so re-consent starts from a rebuild and cannot
-- resume an old token.
CREATE TRIGGER forget_connection_sync AFTER UPDATE OF state ON connections
WHEN NEW.state = 'forgotten' AND OLD.state <> 'forgotten'
BEGIN
    DELETE FROM sync_staged_events
    WHERE owner_id = NEW.owner_id AND batch_id IN (
        SELECT batch_id FROM sync_batches
        WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
    );
    UPDATE sync_batches SET state = 'abandoned', next_page = NULL, updated_at = NEW.updated_at
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
      AND state IN ('staging', 'complete');
    DELETE FROM source_cursors
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
END;

-- Erasing an event's text also removes any staged copy of the same text for that owner, so a
-- batch published later cannot bring it back through source_bodies.
CREATE TRIGGER erase_staged_copies AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM sync_staged_events
    WHERE owner_id = NEW.owner_id AND content_hash = NEW.content_hash;
END;
