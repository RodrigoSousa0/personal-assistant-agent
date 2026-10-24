-- D4.5: local read-only preparations, deterministic Markdown and feedback receipts.
CREATE TABLE feedback_receipts (
    owner_id TEXT NOT NULL REFERENCES owners(owner_id),
    feedback_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('fact','preference','style','timing')),
    payload_hash TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    fact_revision INTEGER NOT NULL CHECK (fact_revision >= 1),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY(owner_id, feedback_key),
    FOREIGN KEY(owner_id, fact_id) REFERENCES fact_changes(owner_id, fact_id)
);

CREATE TABLE preparations (
    proposal_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    obligation_id TEXT NOT NULL,
    obligation_revision INTEGER NOT NULL CHECK (obligation_revision >= 1),
    owner_epoch INTEGER NOT NULL CHECK (owner_epoch >= 0),
    payload_hash TEXT NOT NULL,
    payload_json TEXT,
    state TEXT NOT NULL CHECK (state IN ('ready','invalidated')),
    created_at TEXT NOT NULL,
    CHECK ((state='ready') = (payload_json IS NOT NULL)),
    CHECK (length(CAST(payload_json AS BLOB)) <= 32768),
    UNIQUE(owner_id, request_key),
    FOREIGN KEY(owner_id, obligation_id) REFERENCES obligations(owner_id, obligation_id)
);
CREATE INDEX preparations_owner_state ON preparations(owner_id,state);

CREATE TABLE memory_pages (
    owner_id TEXT NOT NULL REFERENCES owners(owner_id),
    page_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    owner_epoch INTEGER NOT NULL CHECK (owner_epoch >= 0),
    request_json TEXT NOT NULL,
    page_json TEXT,
    content_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ready','stale','erased')),
    updated_at TEXT NOT NULL,
    CHECK ((state='ready') = (page_json IS NOT NULL)),
    CHECK (length(CAST(page_json AS BLOB)) <= 131072),
    PRIMARY KEY(owner_id,page_id)
);
CREATE TABLE memory_page_sources (
    owner_id TEXT NOT NULL,
    page_id TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    PRIMARY KEY(owner_id,page_id,source_event_id),
    FOREIGN KEY(owner_id,page_id) REFERENCES memory_pages(owner_id,page_id) ON DELETE CASCADE,
    FOREIGN KEY(owner_id,source_event_id) REFERENCES source_events(owner_id,event_id)
);
CREATE INDEX memory_page_sources_event ON memory_page_sources(owner_id,source_event_id);

CREATE TRIGGER context_d4_derivatives AFTER UPDATE OF epoch ON context_versions BEGIN
    UPDATE preparations SET state='invalidated',payload_json=NULL
    WHERE owner_id=NEW.owner_id AND owner_epoch<>NEW.epoch AND state='ready';
    UPDATE memory_pages SET state='stale',page_json=NULL
    WHERE owner_id=NEW.owner_id AND owner_epoch<>NEW.epoch AND state='ready';
END;

-- A forgotten/erased source cannot re-enable an old managed page after reconnect.
-- Mixed-support pages stay stale and are rebuilt exclusively from retained canonical facts.
CREATE TRIGGER erase_memory_pages AFTER UPDATE OF retention ON source_events
WHEN NEW.retention='erased' BEGIN
    UPDATE memory_pages SET state='erased',page_json=NULL
    WHERE owner_id=NEW.owner_id AND page_id IN (
        SELECT page_id FROM memory_page_sources
        WHERE owner_id=NEW.owner_id AND source_event_id=NEW.event_id
    ) AND NOT EXISTS (
        SELECT 1 FROM memory_page_sources p JOIN source_events e
        ON e.owner_id=p.owner_id AND e.event_id=p.source_event_id
        JOIN retrieval_eligible r ON r.owner_id=e.owner_id AND r.event_seq=e.seq
        WHERE p.owner_id=memory_pages.owner_id AND p.page_id=memory_pages.page_id
            AND e.owner_id=p.owner_id AND e.event_id=p.source_event_id
    );
END;

CREATE TRIGGER forget_connection_pages AFTER UPDATE OF state ON connections
WHEN NEW.state='forgotten' BEGIN
    UPDATE memory_pages SET state='erased',page_json=NULL
    WHERE owner_id=NEW.owner_id AND page_id IN (
        SELECT p.page_id FROM memory_page_sources p JOIN source_events e
        ON e.owner_id=p.owner_id AND e.event_id=p.source_event_id
        WHERE e.owner_id=NEW.owner_id AND e.connection_id=NEW.connection_id
    ) AND NOT EXISTS (
        SELECT 1 FROM memory_page_sources p JOIN source_events e
        ON e.owner_id=p.owner_id AND e.event_id=p.source_event_id
        JOIN retrieval_eligible r ON r.owner_id=e.owner_id AND r.event_seq=e.seq
        WHERE p.owner_id=memory_pages.owner_id AND p.page_id=memory_pages.page_id
            AND e.owner_id=p.owner_id AND e.event_id=p.source_event_id
    );
END;
