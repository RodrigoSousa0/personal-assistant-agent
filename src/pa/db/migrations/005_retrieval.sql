-- D4.4a: bounded lexical projection and owner-scoped construction invalidation.
-- FTS copies are disposable. Canonical events/connections decide every read.
CREATE UNIQUE INDEX source_events_owner_seq_identity ON source_events(owner_id, seq);
-- Body maintenance targets a hash; an owner-only scan becomes quadratic during batch intake.
CREATE INDEX source_events_owner_content ON source_events(owner_id, content_hash);

CREATE TABLE context_versions (
    owner_id TEXT PRIMARY KEY REFERENCES owners(owner_id),
    epoch INTEGER NOT NULL CHECK (epoch >= 0)
);
INSERT INTO context_versions SELECT owner_id, 0 FROM owners;
CREATE TRIGGER context_owner_insert AFTER INSERT ON owners BEGIN
    INSERT INTO context_versions VALUES (NEW.owner_id, 0);
END;

CREATE TABLE retrieval_documents (
    event_seq INTEGER PRIMARY KEY,
    owner_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    body TEXT NOT NULL CHECK (
        length(body) BETWEEN 1 AND 16384
        AND length(CAST(body AS BLOB)) <= 65536 AND instr(body, char(0)) = 0
    ),
    FOREIGN KEY (owner_id, event_seq)
        REFERENCES source_events(owner_id, seq) ON DELETE CASCADE
);
CREATE INDEX retrieval_documents_owner ON retrieval_documents(owner_id, event_seq);
CREATE VIRTUAL TABLE evidence_fts USING fts5(
    body, content='retrieval_documents', content_rowid='event_seq', tokenize='unicode61'
);

CREATE VIEW retrieval_eligible AS
SELECT e.seq AS event_seq, e.owner_id, e.content_hash, b.body
FROM source_events e
JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id
JOIN source_bodies b ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash
WHERE e.retention = 'retained' AND c.state = 'active'
    AND c.generation = e.connection_generation
    AND c.provider_principal = e.provider_principal
    AND length(b.body) BETWEEN 1 AND 16384
    AND length(CAST(b.body AS BLOB)) <= 65536 AND instr(b.body, char(0)) = 0;

CREATE TRIGGER retrieval_fts_insert AFTER INSERT ON retrieval_documents BEGIN
    INSERT INTO evidence_fts(rowid, body) VALUES (NEW.event_seq, NEW.body);
END;
CREATE TRIGGER retrieval_fts_delete AFTER DELETE ON retrieval_documents BEGIN
    INSERT INTO evidence_fts(evidence_fts, rowid, body)
        VALUES ('delete', OLD.event_seq, OLD.body);
END;
CREATE TRIGGER retrieval_fts_update AFTER UPDATE ON retrieval_documents BEGIN
    INSERT INTO evidence_fts(evidence_fts, rowid, body)
        VALUES ('delete', OLD.event_seq, OLD.body);
    INSERT INTO evidence_fts(rowid, body) VALUES (NEW.event_seq, NEW.body);
END;

CREATE TRIGGER retrieval_event_insert AFTER INSERT ON source_events BEGIN
    INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible WHERE event_seq = NEW.seq;
END;
CREATE TRIGGER retrieval_event_update AFTER UPDATE ON source_events BEGIN
    DELETE FROM retrieval_documents WHERE event_seq = OLD.seq;
    INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible WHERE event_seq = NEW.seq;
END;

CREATE TRIGGER retrieval_body_insert AFTER INSERT ON source_bodies BEGIN
    INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible
    WHERE owner_id = NEW.owner_id AND content_hash = NEW.content_hash
    ON CONFLICT(event_seq) DO UPDATE SET body = excluded.body, content_hash = excluded.content_hash;
END;
CREATE TRIGGER retrieval_body_delete AFTER DELETE ON source_bodies BEGIN
    DELETE FROM retrieval_documents WHERE owner_id = OLD.owner_id AND content_hash = OLD.content_hash;
END;
CREATE TRIGGER retrieval_body_update AFTER UPDATE ON source_bodies BEGIN
    DELETE FROM retrieval_documents WHERE owner_id = OLD.owner_id AND content_hash = OLD.content_hash;
    INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible
    WHERE owner_id = NEW.owner_id AND content_hash = NEW.content_hash
    ON CONFLICT(event_seq) DO UPDATE SET body = excluded.body, content_hash = excluded.content_hash;
END;

-- Re-consent advances generation in ConnectionRepository. No old event is copied on activation.
CREATE TRIGGER retrieval_connection_invalidate
AFTER UPDATE OF state, generation, provider_principal ON connections BEGIN
    DELETE FROM retrieval_documents WHERE owner_id = OLD.owner_id AND event_seq IN (
        SELECT seq FROM source_events
        WHERE owner_id = OLD.owner_id AND connection_id = OLD.connection_id
    );
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_source_events_insert AFTER INSERT ON source_events BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_source_events_delete AFTER DELETE ON source_events BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_source_events_update AFTER UPDATE ON source_events BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_source_bodies_insert AFTER INSERT ON source_bodies BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_source_bodies_delete AFTER DELETE ON source_bodies BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_source_bodies_update AFTER UPDATE ON source_bodies BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_changes_insert AFTER INSERT ON fact_changes BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_changes_delete AFTER DELETE ON fact_changes BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_fact_changes_update AFTER UPDATE ON fact_changes BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_supports_insert AFTER INSERT ON fact_supports BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_supports_delete AFTER DELETE ON fact_supports BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_fact_supports_update AFTER UPDATE ON fact_supports BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_supersessions_insert AFTER INSERT ON fact_supersessions BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_fact_supersessions_delete AFTER DELETE ON fact_supersessions BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_fact_supersessions_update AFTER UPDATE ON fact_supersessions BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_entities_insert AFTER INSERT ON entities BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_entities_delete AFTER DELETE ON entities BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_entities_update AFTER UPDATE ON entities BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_identity_aliases_insert AFTER INSERT ON identity_aliases BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_identity_aliases_delete AFTER DELETE ON identity_aliases BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_identity_aliases_update AFTER UPDATE ON identity_aliases BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_retrieval_documents_insert AFTER INSERT ON retrieval_documents BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

CREATE TRIGGER context_retrieval_documents_delete AFTER DELETE ON retrieval_documents BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = OLD.owner_id;
END;

CREATE TRIGGER context_retrieval_documents_update AFTER UPDATE ON retrieval_documents BEGIN
    UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = NEW.owner_id;
END;

-- Populate after maintenance triggers exist, so upgrades also populate FTS atomically.
INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible;
