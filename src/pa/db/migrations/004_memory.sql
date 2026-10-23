-- D4.2: owner-scoped identities and append-only bitemporal fact mutations.
-- Payloads are retained content; minimal receipts/edges survive erasure to prevent resurrection.

CREATE TABLE entities (
    owner_id TEXT NOT NULL REFERENCES owners (owner_id),
    entity_id TEXT NOT NULL CHECK (entity_id <> ''),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    created_at TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, entity_id)
);

CREATE TABLE identity_aliases (
    owner_id TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    handle TEXT NOT NULL CHECK (length(handle) BETWEEN 1 AND 200),
    entity_id TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    confirmed_at TEXT NOT NULL CHECK (confirmed_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, handle),
    FOREIGN KEY (owner_id, entity_id) REFERENCES entities (owner_id, entity_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE TABLE alias_sources (
    owner_id TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    handle TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    PRIMARY KEY (owner_id, connection_id, handle, source_event_id),
    FOREIGN KEY (owner_id, connection_id, handle)
        REFERENCES identity_aliases (owner_id, connection_id, handle) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id)
);

CREATE TABLE fact_slots (
    owner_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    predicate TEXT NOT NULL CHECK (length(predicate) BETWEEN 1 AND 100),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    updated_at TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, subject_id, predicate),
    FOREIGN KEY (owner_id, subject_id) REFERENCES entities (owner_id, entity_id)
);

CREATE TABLE fact_changes (
    fact_id TEXT PRIMARY KEY CHECK (fact_id <> ''),
    owner_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    predicate TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    mutation_key TEXT NOT NULL CHECK (length(mutation_key) BETWEEN 1 AND 200),
    payload_hash TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    operation TEXT NOT NULL CHECK (operation IN ('assert', 'retract')),
    observed_at TEXT NOT NULL CHECK (observed_at GLOB '????-??-??T??:??:??.??????Z'),
    recorded_at TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    payload_json TEXT,
    erased INTEGER NOT NULL DEFAULT 0 CHECK (erased IN (0, 1)),
    CHECK (recorded_at >= observed_at),
    CHECK ((erased = 1) = (payload_json IS NULL)),
    UNIQUE (owner_id, fact_id),
    UNIQUE (owner_id, mutation_key),
    UNIQUE (owner_id, subject_id, predicate, revision),
    FOREIGN KEY (owner_id, subject_id, predicate)
        REFERENCES fact_slots (owner_id, subject_id, predicate)
);

CREATE TABLE fact_supports (
    owner_id TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    PRIMARY KEY (owner_id, fact_id, source_event_id),
    FOREIGN KEY (owner_id, fact_id) REFERENCES fact_changes (owner_id, fact_id),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id)
);

CREATE INDEX fact_supports_source ON fact_supports (owner_id, source_event_id);
CREATE INDEX alias_sources_source ON alias_sources (owner_id, source_event_id);

CREATE TABLE fact_supersessions (
    owner_id TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    target_fact_id TEXT NOT NULL,
    PRIMARY KEY (owner_id, fact_id, target_fact_id),
    CHECK (fact_id <> target_fact_id),
    FOREIGN KEY (owner_id, fact_id) REFERENCES fact_changes (owner_id, fact_id),
    FOREIGN KEY (owner_id, target_fact_id) REFERENCES fact_changes (owner_id, fact_id)
);

-- This fires inside the existing source-erasure transaction, including direct retained-state
-- updates. Removing a support never uncovers the superseded value as new current truth.
CREATE TRIGGER erase_memory_payloads AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased'
BEGIN
    UPDATE fact_changes SET payload_json = NULL, erased = 1
    WHERE owner_id = NEW.owner_id AND fact_id IN (
        SELECT fact_id FROM fact_supports
        WHERE owner_id = NEW.owner_id AND source_event_id = NEW.event_id
    );
    DELETE FROM identity_aliases
    WHERE owner_id = NEW.owner_id AND (connection_id, handle) IN (
        SELECT connection_id, handle FROM alias_sources
        WHERE owner_id = NEW.owner_id AND source_event_id = NEW.event_id
    );
END;

-- Connection forget is a separate entry point from individual body erasure. Purge the new
-- derivatives here too: current-state read guards alone would expose them after reactivation.
CREATE TRIGGER forget_connection_memory AFTER UPDATE OF state ON connections
WHEN NEW.state = 'forgotten'
BEGIN
    UPDATE fact_changes SET payload_json = NULL, erased = 1
    WHERE owner_id = NEW.owner_id AND fact_id IN (
        SELECT s.fact_id FROM fact_supports s
        JOIN source_events e ON e.owner_id = s.owner_id AND e.event_id = s.source_event_id
        WHERE e.owner_id = NEW.owner_id AND e.connection_id = NEW.connection_id
    );
    DELETE FROM identity_aliases
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
END;
