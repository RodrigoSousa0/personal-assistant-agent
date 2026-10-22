-- Migration 001: owners, connections, staged source events and bodies, jobs, and the per-owner
-- job materialization watermark (D2.3). Every state column carries a CHECK with exactly the
-- core enum values (a test compares them), and every reference is a foreign key. Composite
-- foreign keys carry owner_id so a row can never point at another owner's parent.
--
-- Timestamps are TEXT in one canonical form, UTC with microseconds, so text order equals time
-- order. The GLOB checks reject any other spelling at the database boundary.

CREATE TABLE schema_version (
    version    INTEGER PRIMARY KEY CHECK (version >= 1),
    applied_at TEXT NOT NULL CHECK (applied_at GLOB '????-??-??T??:??:??.??????Z')
);

CREATE TABLE owners (
    owner_id   TEXT PRIMARY KEY CHECK (owner_id <> ''),
    created_at TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z')
);

CREATE TABLE connections (
    connection_id      TEXT PRIMARY KEY CHECK (connection_id <> ''),
    owner_id           TEXT NOT NULL REFERENCES owners (owner_id),
    provider           TEXT NOT NULL CHECK (provider <> ''),
    provider_principal TEXT NOT NULL CHECK (provider_principal <> ''),
    state              TEXT NOT NULL
        CHECK (state IN ('active', 'paused', 'revoked', 'forgotten')),
    generation         INTEGER NOT NULL CHECK (generation >= 0),
    created_at         TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at         TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, connection_id)
);

-- Source text, once per (owner, content hash). Never shared across owners.
CREATE TABLE source_bodies (
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    content_hash TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    body         TEXT NOT NULL,
    PRIMARY KEY (owner_id, content_hash)
);

-- `seq` is the durable intake order that job materialization follows. AUTOINCREMENT so a
-- number is never reused, which keeps the watermark meaningful after deletes (erasure, D2.4).
CREATE TABLE source_events (
    seq                   INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id              TEXT NOT NULL UNIQUE CHECK (event_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id         TEXT NOT NULL,
    connection_generation INTEGER NOT NULL CHECK (connection_generation >= 0),
    provider_id           TEXT NOT NULL CHECK (provider_id <> ''),
    revision              TEXT NOT NULL CHECK (revision <> ''),
    revision_authority    TEXT NOT NULL
        CHECK (revision_authority IN ('provider_ordered', 'timestamp_ordered', 'unordered')),
    event_kind            TEXT NOT NULL
        CHECK (event_kind IN ('message', 'edit', 'delete', 'email', 'calendar_change')),
    provider_principal    TEXT NOT NULL CHECK (provider_principal <> ''),
    resource_id           TEXT NOT NULL CHECK (resource_id <> ''),
    author_handle         TEXT,
    occurrence_key        TEXT,
    source_created_at     TEXT CHECK (source_created_at GLOB '????-??-??T??:??:??.??????Z'),
    source_revision_at    TEXT CHECK (source_revision_at GLOB '????-??-??T??:??:??.??????Z'),
    anchor_json           TEXT NOT NULL,
    observed_at           TEXT NOT NULL CHECK (observed_at GLOB '????-??-??T??:??:??.??????Z'),
    content_hash          TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    body_ref              TEXT,
    retention             TEXT NOT NULL CHECK (retention IN ('retained', 'erased')),
    origin_action_id      TEXT,
    UNIQUE (owner_id, connection_id, provider_id, revision),
    UNIQUE (owner_id, event_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE INDEX source_events_owner_seq ON source_events (owner_id, seq);

CREATE TABLE jobs (
    job_id                TEXT PRIMARY KEY CHECK (job_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    kind                  TEXT NOT NULL CHECK (kind IN ('triage_source_event')),
    dedupe_key            TEXT NOT NULL CHECK (dedupe_key <> ''),
    source_event_id       TEXT,
    connection_id         TEXT,
    connection_generation INTEGER CHECK (connection_generation >= 0),
    run_at                TEXT NOT NULL CHECK (run_at GLOB '????-??-??T??:??:??.??????Z'),
    state                 TEXT NOT NULL
        CHECK (state IN ('pending', 'leased', 'succeeded', 'failed', 'cancelled')),
    lease_owner           TEXT,
    lease_until           TEXT CHECK (lease_until GLOB '????-??-??T??:??:??.??????Z'),
    attempt               INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    episode_id            TEXT,
    created_at            TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, dedupe_key),
    CHECK ((state = 'leased') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE INDEX jobs_owner_state_run_at ON jobs (owner_id, state, run_at);
CREATE INDEX jobs_owner_connection ON jobs (owner_id, connection_id, state);

-- Highest source_events.seq an owner's jobs were materialized up to. Moves in the same
-- transaction as the jobs it covers (H-15).
CREATE TABLE job_watermarks (
    owner_id       TEXT PRIMARY KEY REFERENCES owners (owner_id),
    last_event_seq INTEGER NOT NULL CHECK (last_event_seq >= 0),
    updated_at     TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z')
);
