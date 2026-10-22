-- Migration 003: obligations and their history, one link record per triaged window, persisted
-- episode budgets and runs, and reminder jobs tied to an obligation revision (D4.1, D4.3, AD-6,
-- AD-7, AD-8, AD-17).
--
-- Obligations exist once per (owner, creation_key); only `create_or_link_obligation` writes them.
-- A run stores its validated model output so a retried job reuses it instead of prompting the
-- model again for unchanged input. jobs is rebuilt (as in 002) for the new kind and columns.

CREATE TABLE obligations (
    obligation_id TEXT PRIMARY KEY CHECK (obligation_id <> ''),
    owner_id      TEXT NOT NULL REFERENCES owners (owner_id),
    creation_key  TEXT NOT NULL CHECK (creation_key GLOB 'sha256:*'),
    connection_id TEXT NOT NULL,
    resource_id   TEXT NOT NULL CHECK (resource_id <> ''),
    kind          TEXT NOT NULL CHECK (kind IN ('travel', 'bill', 'deadline', 'meeting', 'other')),
    title         TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    state         TEXT NOT NULL CHECK (state IN ('proposed', 'active', 'waiting_user',
        'waiting_external', 'blocked', 'closed', 'cancelled')),
    tentative     INTEGER NOT NULL CHECK (tentative IN (0, 1)),
    due_json      TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    revision      INTEGER NOT NULL CHECK (revision >= 1),
    next_action   TEXT,
    closure       TEXT NOT NULL CHECK (closure IN ('booking_confirmation', 'payment_match',
        'calendar_readback', 'submission_receipt', 'owner_verified')),
    receipt_id    TEXT,
    created_at    TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at    TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK (state <> 'closed' OR receipt_id IS NOT NULL),
    CHECK (updated_at >= created_at),
    UNIQUE (owner_id, obligation_id),
    UNIQUE (owner_id, creation_key),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

CREATE INDEX obligations_owner_chat_kind
    ON obligations (owner_id, connection_id, resource_id, kind, state);

-- One row per revision: what changed, why, and from which window.
CREATE TABLE obligation_events (
    owner_id      TEXT NOT NULL,
    obligation_id TEXT NOT NULL,
    revision      INTEGER NOT NULL CHECK (revision >= 1),
    from_state    TEXT CHECK (from_state IN ('proposed', 'active', 'waiting_user',
        'waiting_external', 'blocked', 'closed', 'cancelled')),
    to_state      TEXT NOT NULL CHECK (to_state IN ('proposed', 'active', 'waiting_user',
        'waiting_external', 'blocked', 'closed', 'cancelled')),
    reason        TEXT NOT NULL CHECK (reason <> ''),
    window_id     TEXT,
    evidence_json TEXT NOT NULL,
    recorded_at   TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (obligation_id, revision),
    CHECK ((revision = 1) = (from_state IS NULL)),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id),
    FOREIGN KEY (owner_id, window_id) REFERENCES conversation_windows (owner_id, window_id)
);

-- The single link outcome of each triaged window, including "nothing matched": applying the same
-- window again returns this row instead of changing anything.
CREATE TABLE obligation_links (
    owner_id      TEXT NOT NULL,
    window_id     TEXT NOT NULL,
    intent        TEXT NOT NULL CHECK (intent IN ('upsert', 'cancel')),
    outcome       TEXT NOT NULL CHECK (outcome IN ('created', 'linked', 'reopened', 'cancelled',
        'unchanged', 'no_match', 'ambiguous')),
    obligation_id TEXT,
    revision      INTEGER CHECK (revision >= 1),
    recorded_at   TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, window_id),
    CHECK ((outcome IN ('no_match', 'ambiguous')) = (obligation_id IS NULL)),
    CHECK ((obligation_id IS NULL) = (revision IS NULL)),
    FOREIGN KEY (owner_id, window_id) REFERENCES conversation_windows (owner_id, window_id),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
);

-- Cumulative model budget per episode (plan section 9); counters only ever grow.
CREATE TABLE episodes (
    episode_id     TEXT PRIMARY KEY CHECK (episode_id <> ''),
    owner_id       TEXT NOT NULL REFERENCES owners (owner_id),
    max_calls      INTEGER NOT NULL CHECK (max_calls >= 1),
    max_active_ms  INTEGER NOT NULL CHECK (max_active_ms >= 1),
    max_repairs    INTEGER NOT NULL CHECK (max_repairs >= 0),
    calls_used     INTEGER NOT NULL CHECK (calls_used >= 0),
    active_ms_used INTEGER NOT NULL CHECK (active_ms_used >= 0),
    repairs_used   INTEGER NOT NULL CHECK (repairs_used >= 0),
    cancelled      INTEGER NOT NULL CHECK (cancelled IN (0, 1)),
    created_at     TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at     TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, episode_id)
);

CREATE TABLE jobs_v3 (
    job_id                TEXT PRIMARY KEY CHECK (job_id <> ''),
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    kind                  TEXT NOT NULL
        CHECK (kind IN ('triage_source_event', 'triage_window', 'obligation_reminder')),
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
    obligation_id         TEXT,
    obligation_revision   INTEGER CHECK (obligation_revision >= 1),
    created_at            TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, dedupe_key),
    UNIQUE (owner_id, job_id),
    CHECK ((state = 'leased') = (lease_owner IS NOT NULL)),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL)),
    -- A reminder always names the obligation revision it was derived from; other jobs never do.
    CHECK ((kind = 'obligation_reminder') = (obligation_id IS NOT NULL)),
    CHECK ((obligation_id IS NULL) = (obligation_revision IS NULL)),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
);

INSERT INTO jobs_v3 (job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,
    connection_generation, run_at, state, lease_owner, lease_until, attempt, episode_id,
    created_at)
SELECT job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,
    connection_generation, run_at, state, lease_owner, lease_until, attempt, episode_id,
    created_at
FROM jobs ORDER BY rowid;

DROP TABLE jobs;
ALTER TABLE jobs_v3 RENAME TO jobs;
CREATE INDEX jobs_owner_state_run_at ON jobs (owner_id, state, run_at);
CREATE INDEX jobs_owner_connection ON jobs (owner_id, connection_id, state);
CREATE INDEX jobs_owner_obligation ON jobs (owner_id, obligation_id, state);

-- One row per model run (RunOutcome), kept separate from obligation state (AD-17).
CREATE TABLE runs (
    run_id                 TEXT PRIMARY KEY CHECK (run_id <> ''),
    owner_id               TEXT NOT NULL REFERENCES owners (owner_id),
    episode_id             TEXT NOT NULL,
    job_id                 TEXT,
    window_id              TEXT,
    status                 TEXT NOT NULL CHECK (status IN ('completed', 'waiting_user',
        'waiting_external', 'denied', 'unavailable', 'failed', 'budget_exhausted', 'unknown')),
    model_id               TEXT NOT NULL CHECK (model_id <> ''),
    prompt_version         TEXT NOT NULL CHECK (prompt_version <> ''),
    skill_version          TEXT,
    model_calls            INTEGER NOT NULL CHECK (model_calls >= 0),
    started_at             TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.??????Z'),
    ended_at               TEXT NOT NULL CHECK (ended_at GLOB '????-??-??T??:??:??.??????Z'),
    failure_category       TEXT CHECK (failure_category IN ('invalid_input', 'ambiguous',
        'stale_revision', 'permission_denied', 'approval_expired', 'source_unavailable',
        'rate_limited', 'budget_exhausted', 'known_not_sent', 'unknown_after_dispatch',
        'verifier_failed')),
    failure_message        TEXT,
    failure_stage          TEXT,
    estimated_input_tokens INTEGER CHECK (estimated_input_tokens >= 0),
    input_tokens           INTEGER CHECK (input_tokens >= 0),
    output_tokens          INTEGER CHECK (output_tokens >= 0),
    output_json            TEXT,
    CHECK (ended_at >= started_at),
    CHECK (status <> 'completed' OR failure_category IS NULL),
    CHECK (status NOT IN ('failed', 'unavailable', 'budget_exhausted')
        OR failure_category IS NOT NULL),
    CHECK ((failure_category IS NULL) = (failure_message IS NULL)),
    FOREIGN KEY (owner_id, episode_id) REFERENCES episodes (owner_id, episode_id),
    FOREIGN KEY (owner_id, job_id) REFERENCES jobs (owner_id, job_id),
    FOREIGN KEY (owner_id, window_id) REFERENCES conversation_windows (owner_id, window_id)
);

CREATE INDEX runs_owner_window_prompt ON runs (owner_id, window_id, prompt_version, status);
