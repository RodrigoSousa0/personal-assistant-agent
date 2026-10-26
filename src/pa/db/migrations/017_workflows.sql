-- Migration 017: learned workflows and their replay runs (D5.6a; AD-25, AD-26, H-3, H-4).
--
-- A workflow version is data: a validated, canonical-JSON definition plus the SHA-256 of that
-- definition. The definition, its hash and its identity are immutable once stored; only `state`
-- moves (candidate -> approved -> retired, or candidate -> retired), and the approval and
-- retirement times are set once. At most one version per (owner, workflow) is approved, so a
-- replay never has to choose. The code recomputes the hash on every load and refuses a mismatch.
--
-- A run records which version ran and what each step did (ladder rung, fingerprint match or
-- drift, timing). It holds no page text. `model_calls` is zero in D5.6a; the column exists so
-- the repair slice can count calls without a new migration. Run rows are never updated.
--
-- Nothing in these tables is personal data: hosts, path templates, locators and counts. Owner
-- scoping is still enforced, because an approval belongs to one owner.

CREATE TABLE workflows (
    owner_id        TEXT NOT NULL REFERENCES owners (owner_id),
    workflow_id     TEXT NOT NULL CHECK (workflow_id GLOB '[a-z]*' AND length(workflow_id) <= 64),
    version         INTEGER NOT NULL CHECK (version >= 1),
    role            TEXT NOT NULL CHECK (role IN ('workflow', 'fragment')),
    task_family     TEXT NOT NULL CHECK (task_family <> ''),
    site_key        TEXT NOT NULL CHECK (site_key <> ''),
    state           TEXT NOT NULL CHECK (state IN ('candidate', 'approved', 'retired')),
    definition_json TEXT NOT NULL CHECK (length(CAST(definition_json AS BLOB)) <= 65536),
    payload_hash    TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*' AND length(payload_hash) = 71),
    parent_version  INTEGER CHECK (parent_version IS NULL OR parent_version < version),
    created_at      TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    approved_at     TEXT CHECK (approved_at GLOB '????-??-??T??:??:??.??????Z'),
    retired_at      TEXT CHECK (retired_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, workflow_id, version),
    FOREIGN KEY (owner_id, workflow_id, parent_version)
        REFERENCES workflows (owner_id, workflow_id, version),
    CHECK (state <> 'candidate' OR (approved_at IS NULL AND retired_at IS NULL)),
    CHECK (state <> 'approved' OR (approved_at IS NOT NULL AND retired_at IS NULL)),
    CHECK (state <> 'retired' OR retired_at IS NOT NULL)
);

CREATE INDEX workflows_family ON workflows (owner_id, task_family, site_key, state);

-- One approved version per workflow.
CREATE UNIQUE INDEX workflows_one_approved ON workflows (owner_id, workflow_id)
    WHERE state = 'approved';

-- A version always enters as a candidate; approval is a later, owner-channel transition that the
-- store performs against the stored hash. A row inserted already approved would skip that step.
CREATE TRIGGER workflows_enter_as_candidate
BEFORE INSERT ON workflows
WHEN NEW.state <> 'candidate'
BEGIN
    SELECT RAISE(ABORT, 'a workflow version is stored as a candidate first');
END;

-- Approved and retired versions are the audit trail of what ran; only an unused candidate can go.
CREATE TRIGGER workflows_keep_history
BEFORE DELETE ON workflows
WHEN OLD.state <> 'candidate'
BEGIN
    SELECT RAISE(ABORT, 'an approved or retired workflow version is never deleted');
END;

CREATE TRIGGER workflows_identity_immutable
BEFORE UPDATE OF owner_id, workflow_id, version, role, task_family, site_key, definition_json,
    payload_hash, parent_version, created_at ON workflows
BEGIN
    SELECT RAISE(ABORT, 'a workflow version is immutable');
END;

CREATE TRIGGER workflows_state_moves_forward
BEFORE UPDATE OF state ON workflows
WHEN NOT (
    OLD.state = NEW.state
    OR (OLD.state = 'candidate' AND NEW.state IN ('approved', 'retired'))
    OR (OLD.state = 'approved' AND NEW.state = 'retired')
)
BEGIN
    SELECT RAISE(ABORT, 'a workflow state only moves forward');
END;

CREATE TRIGGER workflows_times_set_once
BEFORE UPDATE OF approved_at, retired_at ON workflows
WHEN (OLD.approved_at IS NOT NULL AND NEW.approved_at IS NOT OLD.approved_at)
    OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS NOT OLD.retired_at)
BEGIN
    SELECT RAISE(ABORT, 'approval and retirement times are set once');
END;

CREATE TABLE workflow_runs (
    owner_id           TEXT NOT NULL,
    run_id             TEXT NOT NULL CHECK (run_id <> ''),
    workflow_id        TEXT NOT NULL,
    version            INTEGER NOT NULL,
    started_at         TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.??????Z'),
    finished_at        TEXT NOT NULL CHECK (finished_at GLOB '????-??-??T??:??:??.??????Z'),
    stop               TEXT NOT NULL
        CHECK (stop IN ('completed', 'stopped_before_effect', 'failed')),
    failure_category   TEXT CHECK (failure_category IN (
        'invalid_input', 'ambiguous', 'stale_revision', 'permission_denied', 'approval_expired',
        'source_unavailable', 'rate_limited', 'budget_exhausted', 'known_not_sent',
        'unknown_after_dispatch', 'verifier_failed')),
    steps_executed     INTEGER NOT NULL CHECK (steps_executed >= 0),
    records_extracted  INTEGER NOT NULL CHECK (records_extracted >= 0),
    records_dropped    INTEGER NOT NULL CHECK (records_dropped >= 0),
    drift_steps        INTEGER NOT NULL CHECK (drift_steps >= 0),
    model_calls        INTEGER NOT NULL CHECK (model_calls >= 0),
    elapsed_ms         INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    step_outcomes_json TEXT NOT NULL CHECK (length(CAST(step_outcomes_json AS BLOB)) <= 32768),
    PRIMARY KEY (owner_id, run_id),
    FOREIGN KEY (owner_id, workflow_id, version)
        REFERENCES workflows (owner_id, workflow_id, version),
    CHECK ((stop = 'failed') = (failure_category IS NOT NULL)),
    CHECK (stop <> 'failed' OR records_extracted = 0)
);

CREATE INDEX workflow_runs_by_workflow ON workflow_runs (owner_id, workflow_id, version);

CREATE TRIGGER workflow_runs_are_immutable
BEFORE UPDATE ON workflow_runs
BEGIN
    SELECT RAISE(ABORT, 'a workflow run is a record and never changes');
END;
