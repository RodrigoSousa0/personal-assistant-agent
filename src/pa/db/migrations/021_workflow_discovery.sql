-- Migration 021: discovery traces and per-request ladder records (D5.6b; AD-25, AD-26, H-3, H-4).
--
-- A discovery trace is the content-free record of one owner-started exploration of one fixture
-- site: the step candidates (operation, host, path template over typed fields, locator kinds and
-- hashes, structural fingerprints), the hosts and request methods the browser saw, and what the
-- labeller cost. It never holds page text: locator values live in the candidate workflow row, and
-- the trace holds only the hash of each ladder. A trace is a record and never changes.
--
-- A ladder record is the cost line of one request: which rungs were tried, which one ended it,
-- how many model calls and tokens it used, how long it took. It holds a hash and the length of
-- the owner's request phrase, never the phrase.
--
-- A candidate named here is a row of `workflows` in state `candidate` (or later); nothing in
-- these tables can approve or run one.

CREATE TABLE workflow_discovery_traces (
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    trace_id              TEXT NOT NULL CHECK (trace_id <> ''),
    site_key              TEXT NOT NULL CHECK (site_key <> ''),
    task_family           TEXT NOT NULL CHECK (task_family <> ''),
    host                  TEXT NOT NULL CHECK (host <> ''),
    route_kind            TEXT CHECK (route_kind IN ('route_template', 'click_path')),
    outcome               TEXT NOT NULL CHECK (outcome IN ('candidate', 'failed')),
    failure_category      TEXT CHECK (failure_category IN (
        'invalid_input', 'ambiguous', 'stale_revision', 'permission_denied', 'approval_expired',
        'source_unavailable', 'rate_limited', 'budget_exhausted', 'known_not_sent',
        'unknown_after_dispatch', 'verifier_failed')),
    trace_hash            TEXT CHECK (trace_hash IS NULL
        OR (trace_hash GLOB 'sha256:*' AND length(trace_hash) = 71)),
    steps_json            TEXT NOT NULL CHECK (length(CAST(steps_json AS BLOB)) <= 32768),
    hosts_json            TEXT NOT NULL CHECK (length(CAST(hosts_json AS BLOB)) <= 4096),
    request_count         INTEGER NOT NULL CHECK (request_count >= 0),
    non_get_requests      INTEGER NOT NULL CHECK (non_get_requests >= 0),
    locators_flagged      INTEGER NOT NULL DEFAULT 0 CHECK (locators_flagged >= 0),
    labeller_calls        INTEGER NOT NULL CHECK (labeller_calls BETWEEN 0 AND 3),
    input_tokens          INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens         INTEGER NOT NULL CHECK (output_tokens >= 0),
    elapsed_ms            INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    candidate_workflow_id TEXT,
    candidate_version     INTEGER,
    candidate_hash        TEXT CHECK (candidate_hash IS NULL
        OR (candidate_hash GLOB 'sha256:*' AND length(candidate_hash) = 71)),
    started_at            TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.??????Z'),
    finished_at           TEXT NOT NULL CHECK (finished_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, trace_id),
    FOREIGN KEY (owner_id, candidate_workflow_id, candidate_version)
        REFERENCES workflows (owner_id, workflow_id, version),
    CHECK ((outcome = 'failed') = (failure_category IS NOT NULL)),
    CHECK ((outcome = 'candidate') = (candidate_workflow_id IS NOT NULL
        AND candidate_version IS NOT NULL AND candidate_hash IS NOT NULL
        AND trace_hash IS NOT NULL))
);

CREATE INDEX workflow_discovery_by_site ON workflow_discovery_traces (owner_id, site_key);

CREATE TRIGGER workflow_discovery_traces_are_immutable
BEFORE UPDATE ON workflow_discovery_traces
BEGIN
    SELECT RAISE(ABORT, 'a discovery trace is a record and never changes');
END;

CREATE TABLE workflow_ladder_requests (
    owner_id              TEXT NOT NULL REFERENCES owners (owner_id),
    request_id            TEXT NOT NULL CHECK (request_id <> ''),
    task_family           TEXT NOT NULL CHECK (task_family <> ''),
    site_key              TEXT NOT NULL CHECK (site_key <> ''),
    phrase_hash           TEXT NOT NULL CHECK (phrase_hash GLOB 'sha256:*' AND length(phrase_hash) = 71),
    phrase_length         INTEGER NOT NULL CHECK (phrase_length >= 0),
    search_hash           TEXT NOT NULL CHECK (search_hash GLOB 'sha256:*' AND length(search_hash) = 71),
    rungs_tried           TEXT NOT NULL CHECK (rungs_tried <> ''),
    final_rung            TEXT NOT NULL CHECK (final_rung IN (
        'replay', 'reparameterise', 'registered_source', 'owner_demonstration', 'discovery')),
    outcome               TEXT NOT NULL CHECK (outcome IN (
        'served', 'candidate_created', 'waiting_for_owner', 'failed')),
    failure_category      TEXT CHECK (failure_category IN (
        'invalid_input', 'ambiguous', 'stale_revision', 'permission_denied', 'approval_expired',
        'source_unavailable', 'rate_limited', 'budget_exhausted', 'known_not_sent',
        'unknown_after_dispatch', 'verifier_failed')),
    workflow_id           TEXT,
    workflow_version      INTEGER,
    candidate_workflow_id TEXT,
    candidate_version     INTEGER,
    candidate_hash        TEXT CHECK (candidate_hash IS NULL
        OR (candidate_hash GLOB 'sha256:*' AND length(candidate_hash) = 71)),
    -- Rung 2 only: the approved workflow the candidate was re-parameterised from.
    derived_from_id       TEXT,
    derived_from_version  INTEGER,
    model_calls           INTEGER NOT NULL CHECK (model_calls >= 0),
    input_tokens          INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens         INTEGER NOT NULL CHECK (output_tokens >= 0),
    elapsed_ms            INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    records_returned      INTEGER NOT NULL CHECK (records_returned >= 0),
    started_at            TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.??????Z'),
    finished_at           TEXT NOT NULL CHECK (finished_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, request_id),
    FOREIGN KEY (owner_id, workflow_id, workflow_version)
        REFERENCES workflows (owner_id, workflow_id, version),
    FOREIGN KEY (owner_id, candidate_workflow_id, candidate_version)
        REFERENCES workflows (owner_id, workflow_id, version),
    FOREIGN KEY (owner_id, derived_from_id, derived_from_version)
        REFERENCES workflows (owner_id, workflow_id, version),
    CHECK ((derived_from_id IS NULL) = (derived_from_version IS NULL)),
    CHECK (derived_from_id IS NULL OR final_rung = 'reparameterise'),
    CHECK ((outcome = 'failed') = (failure_category IS NOT NULL)),
    CHECK ((workflow_id IS NULL) = (workflow_version IS NULL)),
    CHECK ((candidate_workflow_id IS NULL) = (candidate_version IS NULL)),
    CHECK ((candidate_workflow_id IS NULL) = (candidate_hash IS NULL)),
    CHECK (outcome <> 'candidate_created' OR candidate_workflow_id IS NOT NULL),
    -- A request served from a stored workflow used no model; only discovery may spend calls.
    CHECK (final_rung = 'discovery' OR model_calls = 0)
);

CREATE INDEX workflow_ladder_by_site ON workflow_ladder_requests (owner_id, site_key, started_at);

CREATE TRIGGER workflow_ladder_requests_are_immutable
BEFORE UPDATE ON workflow_ladder_requests
BEGIN
    SELECT RAISE(ABORT, 'a ladder record never changes');
END;
