-- Migration 002: per-chat trigger windows (plan 24.3) and the triage_window job kind.
--
-- jobs is rebuilt because SQLite cannot change a CHECK in place; no table references jobs, so the
-- copy-drop-rename runs safely with foreign keys on. Windows are triage triggers, not obligation
-- identities: an event belongs to at most one window, and each chat has at most one open window.

CREATE TABLE jobs_v2 (
    job_id                TEXT PRIMARY KEY CHECK (job_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    kind                  TEXT NOT NULL CHECK (kind IN ('triage_source_event', 'triage_window')),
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
    -- Stricter than 001: no lease column may be half set in any state.
    CHECK ((state = 'leased') = (lease_owner IS NOT NULL)),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL)),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

INSERT INTO jobs_v2 (job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,
    connection_generation, run_at, state, lease_owner, lease_until, attempt, episode_id,
    created_at)
SELECT job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,
    connection_generation, run_at, state, lease_owner, lease_until, attempt, episode_id,
    created_at
FROM jobs ORDER BY rowid;

DROP TABLE jobs;
ALTER TABLE jobs_v2 RENAME TO jobs;
CREATE INDEX jobs_owner_state_run_at ON jobs (owner_id, state, run_at);
CREATE INDEX jobs_owner_connection ON jobs (owner_id, connection_id, state);

CREATE TABLE conversation_windows (
    window_id     TEXT PRIMARY KEY CHECK (window_id <> ''),
    owner_id      TEXT NOT NULL REFERENCES owners (owner_id),
    connection_id TEXT NOT NULL,
    resource_id   TEXT NOT NULL CHECK (resource_id <> ''),
    state         TEXT NOT NULL CHECK (state IN ('open', 'closed')),
    opened_at     TEXT NOT NULL CHECK (opened_at GLOB '????-??-??T??:??:??.??????Z'),
    last_event_at TEXT NOT NULL CHECK (last_event_at GLOB '????-??-??T??:??:??.??????Z'),
    total_bytes   INTEGER NOT NULL CHECK (total_bytes >= 0),
    closed_at     TEXT CHECK (closed_at GLOB '????-??-??T??:??:??.??????Z'),
    close_reason  TEXT CHECK (close_reason IN ('quiet', 'max_age', 'max_messages', 'max_bytes')),
    CHECK (last_event_at >= opened_at),
    CHECK ((state = 'closed') = (closed_at IS NOT NULL)),
    CHECK ((state = 'closed') = (close_reason IS NOT NULL)),
    CHECK (closed_at IS NULL OR closed_at >= last_event_at),
    UNIQUE (owner_id, window_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE UNIQUE INDEX conversation_windows_one_open
    ON conversation_windows (owner_id, connection_id, resource_id) WHERE state = 'open';

-- Ordered membership. `position` is arrival order within the window, from 0.
CREATE TABLE window_events (
    window_id TEXT NOT NULL,
    owner_id  TEXT NOT NULL,
    position  INTEGER NOT NULL CHECK (position >= 0),
    event_id  TEXT NOT NULL,
    PRIMARY KEY (window_id, position),
    UNIQUE (owner_id, event_id),
    FOREIGN KEY (owner_id, window_id) REFERENCES conversation_windows (owner_id, window_id),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
);
