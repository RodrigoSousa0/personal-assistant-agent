-- Migration 031: the accessibility region each replay step acted on (D5.6c; AD-25 item 6).
--
-- Honing and drift healing read what a step's target looked like on recent runs. `workflow_runs`
-- cannot hold it: a run row is content-free by design (no page text, never updated). So the
-- region lives here, in a table of its own that erasure can empty without touching the audit
-- trail of what ran. A region is the target's accessibility subtree: roles and accessible names,
-- capped at 20,000 bytes (the code also refuses more than 300 lines), and it can carry page
-- text, which is why every erase path (a forgotten connection, an erased message, a workflow
-- erase) deletes it. Rows are inserted once and never updated; the code keeps the newest runs.
--
-- `step_index` is the position in the flattened plan of the run, as in `step_outcomes_json`.

CREATE TABLE workflow_step_snapshots (
    owner_id          TEXT NOT NULL,
    run_id            TEXT NOT NULL,
    step_index        INTEGER NOT NULL CHECK (step_index >= 0),
    workflow_id       TEXT NOT NULL,
    version           INTEGER NOT NULL,
    fingerprint_state TEXT NOT NULL
        CHECK (fingerprint_state IN ('match', 'drift', 'unrecorded', 'unavailable')),
    region            TEXT NOT NULL CHECK (length(CAST(region AS BLOB)) <= 20000),
    captured_at       TEXT NOT NULL CHECK (captured_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, run_id, step_index),
    FOREIGN KEY (owner_id, run_id) REFERENCES workflow_runs (owner_id, run_id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id, workflow_id, version)
        REFERENCES workflows (owner_id, workflow_id, version)
);

CREATE INDEX workflow_step_snapshots_by_workflow
    ON workflow_step_snapshots (owner_id, workflow_id, version, step_index, captured_at);

CREATE TRIGGER workflow_step_snapshots_are_immutable
BEFORE UPDATE ON workflow_step_snapshots
BEGIN
    SELECT RAISE(ABORT, 'a stored snapshot is a record and never changes');
END;

-- Where a candidate made by honing came from (D5.6c): tightened only ('honed'), or with at least
-- one step re-labelled after drift ('healed', with the steps). The owner sees this beside the
-- payload hash; it is a note about provenance, not something approval depends on. One row per
-- candidate, written when the candidate is stored, never updated.

CREATE TABLE workflow_candidate_origins (
    owner_id       TEXT NOT NULL,
    workflow_id    TEXT NOT NULL,
    version        INTEGER NOT NULL,
    origin         TEXT NOT NULL CHECK (origin IN ('honed', 'healed')),
    healed_steps   TEXT NOT NULL CHECK (length(healed_steps) <= 64),
    created_at     TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, workflow_id, version),
    FOREIGN KEY (owner_id, workflow_id, version)
        REFERENCES workflows (owner_id, workflow_id, version),
    CHECK ((origin = 'healed') = (healed_steps <> ''))
);

CREATE TRIGGER workflow_candidate_origins_are_immutable
BEFORE UPDATE ON workflow_candidate_origins
BEGIN
    SELECT RAISE(ABORT, 'a recorded origin never changes');
END;

-- Every honing or healing attempt on an approved version, kept so that "one attempt per day per
-- version" survives a restart even when the attempt produced no candidate (a failed heal costs
-- model calls and must not be repeated on every wake). Content-free: ids and a time only.
-- Inserted once, never updated.

CREATE TABLE workflow_honing_attempts (
    owner_id     TEXT NOT NULL,
    workflow_id  TEXT NOT NULL,
    version      INTEGER NOT NULL,
    attempted_at TEXT NOT NULL CHECK (attempted_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, workflow_id, version, attempted_at),
    FOREIGN KEY (owner_id, workflow_id, version)
        REFERENCES workflows (owner_id, workflow_id, version)
);

CREATE TRIGGER workflow_honing_attempts_are_immutable
BEFORE UPDATE ON workflow_honing_attempts
BEGIN
    SELECT RAISE(ABORT, 'a recorded attempt never changes');
END;
