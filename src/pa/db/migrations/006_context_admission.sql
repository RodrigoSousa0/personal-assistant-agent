-- D4.4b: metadata-only request provenance and a transient local draft buffer.
-- Never store raw prompts. Every source/fact/ledger epoch update clears pending output atomically.
CREATE TABLE context_buffers (
    request_id TEXT PRIMARY KEY CHECK (request_id <> ''),
    owner_id TEXT NOT NULL REFERENCES owners(owner_id),
    owner_epoch INTEGER NOT NULL CHECK (owner_epoch >= 0),
    nonce TEXT NOT NULL,
    prompt_hash TEXT NOT NULL CHECK (prompt_hash GLOB 'sha256:*'),
    state TEXT NOT NULL CHECK (state IN ('prepared','admitted','ready','consumed','invalidated')),
    trace_json TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    output_json TEXT CHECK (length(CAST(output_json AS BLOB)) <= 16384),
    created_at TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK ((state = 'ready') = (output_json IS NOT NULL)),
    UNIQUE(owner_id, request_id)
);
CREATE INDEX context_buffers_owner_state ON context_buffers(owner_id, state);

CREATE TRIGGER context_buffer_invalidate AFTER UPDATE OF epoch ON context_versions BEGIN
    UPDATE context_buffers SET state='invalidated', output_json=NULL
    WHERE owner_id=NEW.owner_id AND owner_epoch<>NEW.epoch
        AND state IN ('prepared','admitted','ready');
END;

CREATE TRIGGER context_obligations_insert AFTER INSERT ON obligations BEGIN
    UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=NEW.owner_id;
END;

CREATE TRIGGER context_obligations_update AFTER UPDATE ON obligations BEGIN
    UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=NEW.owner_id;
END;

CREATE TRIGGER context_obligations_delete AFTER DELETE ON obligations BEGIN
    UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=OLD.owner_id;
END;
