-- Migration 018: poison quarantine and per-connection sync state (D3.9; AD-27 items 1 and 3).
--
-- One revision that cannot be published (a stored revision with other content, an item the
-- adapter cannot use) used to roll the whole batch back, forever. It now becomes a row here and
-- the batch publishes without it. The rows hold identifiers, a reason, an error category and a
-- content hash only: no body, subject, sender or exception text, because messages can echo
-- content. Nothing in this migration changes an existing table or column.

CREATE TABLE sync_quarantine (
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id         TEXT NOT NULL,
    connection_generation INTEGER NOT NULL CHECK (connection_generation >= 0),
    batch_id              TEXT NOT NULL CHECK (batch_id <> ''),
    query_fingerprint     TEXT NOT NULL CHECK (query_fingerprint GLOB 'sha256:*'),
    provider_id           TEXT NOT NULL CHECK (provider_id <> ''),
    revision              TEXT NOT NULL CHECK (revision <> ''),
    reason                TEXT NOT NULL
        CHECK (reason IN ('conflicting_content', 'invalid_item', 'over_size')),
    error_category        TEXT NOT NULL CHECK (error_category <> ''),
    content_hash          TEXT CHECK (content_hash IS NULL OR content_hash GLOB 'sha256:*'),
    first_seen_at         TEXT NOT NULL CHECK (first_seen_at GLOB '????-??-??T??:??:??.??????Z'),
    last_seen_at          TEXT NOT NULL CHECK (last_seen_at GLOB '????-??-??T??:??:??.??????Z'),
    times_seen            INTEGER NOT NULL CHECK (times_seen >= 1),
    released_at           TEXT
        CHECK (released_at IS NULL OR released_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, provider_id, revision),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE INDEX sync_quarantine_open
    ON sync_quarantine (owner_id, connection_id, released_at);
CREATE INDEX sync_quarantine_batch ON sync_quarantine (owner_id, batch_id);

-- Sync health per (connection, query). Consecutive failures, the failure category and the next
-- due time are what the supervisor schedules from; the quarantine count and the oldest open gap
-- are a copy refreshed whenever the runner records an outcome (`/status` reads the quarantine
-- table itself, so it is never stale).
CREATE TABLE source_sync_state (
    owner_id               TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id          TEXT NOT NULL,
    query_fingerprint      TEXT NOT NULL CHECK (query_fingerprint GLOB 'sha256:*'),
    last_attempt_at        TEXT
        CHECK (last_attempt_at IS NULL OR last_attempt_at GLOB '????-??-??T??:??:??.??????Z'),
    last_success_at        TEXT
        CHECK (last_success_at IS NULL OR last_success_at GLOB '????-??-??T??:??:??.??????Z'),
    last_failure_category  TEXT CHECK (last_failure_category IS NULL OR last_failure_category <> ''),
    consecutive_failures   INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    next_due_at            TEXT
        CHECK (next_due_at IS NULL OR next_due_at GLOB '????-??-??T??:??:??.??????Z'),
    quarantined_count      INTEGER NOT NULL DEFAULT 0 CHECK (quarantined_count >= 0),
    oldest_quarantine_at   TEXT CHECK (oldest_quarantine_at IS NULL
        OR oldest_quarantine_at GLOB '????-??-??T??:??:??.??????Z'),
    last_published_version INTEGER CHECK (last_published_version IS NULL
        OR last_published_version >= 1),
    PRIMARY KEY (owner_id, connection_id, query_fingerprint),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

-- Forgetting a connection removes its gaps and its health record with its provider position
-- (migration 013), so re-consent starts clean.
CREATE TRIGGER forget_connection_quarantine AFTER UPDATE OF state ON connections
WHEN NEW.state = 'forgotten' AND OLD.state <> 'forgotten'
BEGIN
    DELETE FROM sync_quarantine
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
    DELETE FROM source_sync_state
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
END;

-- Erasing an event removes the quarantine row of the same revision (a rejected copy of the
-- slot the owner just erased) and any row of the same provider object with the same content
-- hash. The hash alone is not enough (migration 014): two different messages can share a text.
CREATE TRIGGER erase_quarantine_rows AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM sync_quarantine
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
      AND ((provider_id = NEW.provider_id AND revision = NEW.revision)
        OR (provider_id = NEW.provider_id AND content_hash = NEW.content_hash));
END;
