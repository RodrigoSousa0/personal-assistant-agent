-- Migration 042: learned action workflows, their traces, history and signals (AD-35, D7.6a).
--
-- An action workflow is a versioned, immutable payload (`definition_json`, with its hash) over the
-- tools the owner's chat agent already has. It is written by code from an executed owner turn (an
-- `action_traces` row) and moves through a closed set of states. Only `state`, the pin and the use
-- counters ever change on a stored version.
--
-- Two rules are enforced here as well as in the store, so a second writer cannot break them:
-- * a `changes` workflow is active only when it was switched on with the owner's spent one-use code
--   (`activated_via = 'owner_code'`), and `auto_reads` is only ever the way a `reads` workflow came
--   on (CHECK constraints below)
-- * the legal state moves are the table of `pa.core.action_workflows.LEGAL_TRANSITIONS`
--   (trigger `action_workflows_state_moves`, compared with that table by a test)
-- One version of a workflow is active at a time (a partial unique index).
--
-- Erasure (H5a, AD-35 section 11.4). A trace and a workflow each name the source messages they were
-- made from in `action_workflow_derivations` (`event:<id>`). Erasing or retracting such a message
-- deletes the trace, and deletes the workflow with all its versions and its `awf:` chunk of the
-- retrieval index (its vectors go with the chunk by foreign key), blanks every history text of that
-- workflow and writes one `erase` history row per deleted version. The triggers are modelled on
-- 029's `erase_chat_skills_on_*`. Runs, history rows and removed-shape hashes hold no text and
-- stay. Signals and reviews of a deleted workflow go with it, since they are only working state.
--
-- Registered in `pa.db.erasure_reach.REACH_OF_TRIGGER` so the forget preview counts them.

CREATE TABLE action_workflows (
    owner_id        TEXT NOT NULL REFERENCES owners (owner_id),
    workflow_id     TEXT NOT NULL CHECK (workflow_id GLOB 'aw_*' AND length(workflow_id) <= 64),
    version         INTEGER NOT NULL CHECK (version >= 1),
    state           TEXT NOT NULL CHECK (state IN (
        'draft', 'rejected', 'checked', 'active', 'off', 'stale', 'archived', 'superseded',
        'removed')),
    shape_hash      TEXT NOT NULL CHECK (shape_hash GLOB 'sha256:*' AND length(shape_hash) = 71),
    effect_class    TEXT NOT NULL CHECK (effect_class IN ('reads', 'changes')),
    name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    use_when        TEXT NOT NULL CHECK (length(use_when) BETWEEN 1 AND 160
        AND instr(use_when, char(10)) = 0),
    definition_json TEXT NOT NULL CHECK (json_valid(definition_json)
        AND length(CAST(definition_json AS BLOB)) <= 65536),
    payload_hash    TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*' AND length(payload_hash) = 71),
    parent_version  INTEGER CHECK (parent_version IS NULL OR parent_version < version),
    source_trace_id TEXT NOT NULL CHECK (source_trace_id <> ''),
    pinned          INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
    created_at      TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    activated_at    TEXT CHECK (activated_at GLOB '????-??-??T??:??:??.??????Z'),
    last_used_at    TEXT CHECK (last_used_at GLOB '????-??-??T??:??:??.??????Z'),
    removed_at      TEXT CHECK (removed_at GLOB '????-??-??T??:??:??.??????Z'),
    use_count       INTEGER NOT NULL DEFAULT 0 CHECK (use_count >= 0),
    activated_via   TEXT CHECK (activated_via IN ('auto_reads', 'owner_command', 'owner_code')),
    PRIMARY KEY (owner_id, workflow_id, version),
    CHECK (state <> 'active' OR activated_via IS NOT NULL),
    CHECK (NOT (state = 'active' AND effect_class = 'changes'
        AND activated_via IS NOT 'owner_code')),
    CHECK (activated_via IS NOT 'auto_reads' OR effect_class = 'reads'),
    CHECK (state <> 'removed' OR removed_at IS NOT NULL)
);

CREATE INDEX action_workflows_state ON action_workflows (owner_id, state);
CREATE INDEX action_workflows_shape ON action_workflows (owner_id, shape_hash);

CREATE UNIQUE INDEX action_workflows_one_active ON action_workflows (owner_id, workflow_id)
    WHERE state = 'active';

CREATE TRIGGER action_workflows_identity_immutable
BEFORE UPDATE OF owner_id, workflow_id, version, shape_hash, effect_class, name, use_when,
    definition_json, payload_hash, parent_version, source_trace_id, created_at
ON action_workflows
BEGIN
    SELECT RAISE(ABORT, 'an action workflow version is immutable');
END;

CREATE TRIGGER action_workflows_state_moves
BEFORE UPDATE OF state ON action_workflows
WHEN NEW.state <> OLD.state AND NOT (
    (OLD.state = 'draft' AND NEW.state IN ('checked', 'rejected'))
    OR (OLD.state = 'checked' AND NEW.state IN ('active', 'removed'))
    OR (OLD.state = 'active' AND NEW.state IN ('off', 'stale', 'superseded', 'removed'))
    OR (OLD.state = 'off' AND NEW.state IN ('active', 'archived', 'removed'))
    OR (OLD.state = 'stale' AND NEW.state IN ('active', 'archived', 'removed'))
    OR (OLD.state = 'archived' AND NEW.state = 'checked')
)
BEGIN
    SELECT RAISE(ABORT, 'that action workflow state move is not legal');
END;

-- The ledger: every draft, check, switch-on, version, archive and removal. The text column is only
-- ever a short code-written line, and an erasure of the source blanks it.
CREATE TABLE action_workflow_history (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    workflow_id TEXT NOT NULL CHECK (workflow_id GLOB 'aw_*'),
    version     INTEGER NOT NULL CHECK (version >= 1),
    op          TEXT NOT NULL CHECK (op IN (
        'create', 'version', 'check', 'reject', 'activate', 'deactivate', 'stale', 'supersede',
        'archive', 'restore', 'remove', 'pin', 'unpin', 'run', 'erase')),
    actor       TEXT NOT NULL CHECK (actor IN (
        'system', 'check', 'curator', 'owner', 'owner_command', 'owner_code')),
    interface   TEXT CHECK (interface IN ('telegram', 'terminal', 'app')),
    reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 1 AND 40),
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    detail_text TEXT CHECK (length(detail_text) <= 500)
);
CREATE INDEX action_workflow_history_workflow
    ON action_workflow_history (owner_id, workflow_id, seq);

CREATE TABLE action_traces (
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    trace_id    TEXT NOT NULL CHECK (trace_id GLOB 'atr_*' AND length(trace_id) <= 64),
    turn_id     TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    status      TEXT NOT NULL CHECK (status IN ('pending', 'drafted', 'skipped', 'rejected')),
    skip_reason TEXT CHECK (skip_reason IN (
        'unlearnable_tool', 'tainted_turn', 'no_clean_prefix', 'not_answered', 'tool_error',
        'unconfirmed_change', 'unknown_receipt', 'owner_corrected', 'duplicate_shape',
        'removed_recently', 'daily_cap', 'unclassified_arg', 'model_failed', 'ran_workflow')),
    shape_hash  TEXT CHECK (shape_hash GLOB 'sha256:*' AND length(shape_hash) = 71),
    interface   TEXT NOT NULL CHECK (interface IN ('telegram', 'terminal', 'app')),
    resource_id TEXT NOT NULL CHECK (length(resource_id) BETWEEN 1 AND 256),
    trace_json  TEXT NOT NULL CHECK (json_valid(trace_json)
        AND length(CAST(trace_json AS BLOB)) <= 65536),
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, trace_id),
    UNIQUE (owner_id, turn_id),
    CHECK (status <> 'skipped' OR skip_reason IS NOT NULL)
);
CREATE INDEX action_traces_pending ON action_traces (owner_id, status, at);

-- No foreign key, as for chat skills: a deleted workflow's rows go in the same trigger.
CREATE TABLE action_workflow_derivations (
    owner_id     TEXT NOT NULL,
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('trace', 'workflow')),
    subject_id   TEXT NOT NULL CHECK (length(subject_id) BETWEEN 1 AND 128),
    source_ref   TEXT NOT NULL CHECK (length(source_ref) BETWEEN 7 AND 300),
    PRIMARY KEY (owner_id, subject_kind, subject_id, source_ref)
);
CREATE INDEX action_workflow_derivations_ref
    ON action_workflow_derivations (owner_id, source_ref);

-- What ran, never what it said: no text column.
CREATE TABLE action_workflow_runs (
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    run_id      TEXT NOT NULL CHECK (length(run_id) BETWEEN 1 AND 128),
    workflow_id TEXT NOT NULL CHECK (workflow_id GLOB 'aw_*'),
    version     INTEGER NOT NULL CHECK (version >= 1),
    turn_id     TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    status      TEXT NOT NULL CHECK (status IN (
        'completed', 'stopped_before_effect', 'held', 'failed', 'ambiguous', 'unknown_receipt',
        'mismatch')),
    category    TEXT CHECK (category IN (
        'invalid_input', 'ambiguous', 'stale_revision', 'permission_denied', 'approval_expired',
        'source_unavailable', 'rate_limited', 'budget_exhausted', 'known_not_sent',
        'unknown_after_dispatch', 'verifier_failed')),
    model_calls INTEGER NOT NULL CHECK (model_calls >= 0),
    mode        TEXT NOT NULL CHECK (mode IN ('live', 'dry_run')),
    PRIMARY KEY (owner_id, run_id)
);
CREATE INDEX action_workflow_runs_workflow
    ON action_workflow_runs (owner_id, workflow_id, version, at);

CREATE TABLE action_workflow_signals (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    workflow_id TEXT NOT NULL CHECK (workflow_id GLOB 'aw_*'),
    version     INTEGER NOT NULL CHECK (version >= 1),
    kind        TEXT NOT NULL CHECK (kind IN (
        'step_failed', 'pick_ambiguous', 'owner_corrected', 'owner_undid', 'unknown_receipt',
        'done_without', 'cost_up')),
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    turn_id     TEXT NOT NULL CHECK (length(turn_id) <= 128),
    UNIQUE (owner_id, workflow_id, version, kind, at, turn_id)
);

CREATE TABLE action_workflow_reviews (
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    workflow_id  TEXT NOT NULL CHECK (workflow_id GLOB 'aw_*'),
    state        TEXT NOT NULL CHECK (state IN ('open', 'closed')),
    opened_at    TEXT NOT NULL CHECK (opened_at GLOB '????-??-??T??:??:??.??????Z'),
    closed_at    TEXT CHECK (closed_at GLOB '????-??-??T??:??:??.??????Z'),
    signal_count INTEGER NOT NULL CHECK (signal_count >= 0),
    PRIMARY KEY (owner_id, workflow_id, opened_at),
    CHECK ((state = 'closed') = (closed_at IS NOT NULL))
);
CREATE UNIQUE INDEX action_workflow_reviews_one_open
    ON action_workflow_reviews (owner_id, workflow_id) WHERE state = 'open';

-- The persisted daily budget of the three model roles: it survives a restart.
CREATE TABLE action_workflow_model_calls (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL REFERENCES owners (owner_id),
    role     TEXT NOT NULL CHECK (role IN ('action_chooser', 'action_namer', 'action_labeller')),
    at       TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    outcome  TEXT NOT NULL CHECK (outcome IN ('ok', 'failed'))
);
CREATE INDEX action_workflow_model_calls_role
    ON action_workflow_model_calls (owner_id, role, at);

-- Hashes only: a shape the owner removed is not drafted again for 30 days.
CREATE TABLE action_workflow_removed_shapes (
    owner_id   TEXT NOT NULL REFERENCES owners (owner_id),
    shape_hash TEXT NOT NULL CHECK (shape_hash GLOB 'sha256:*' AND length(shape_hash) = 71),
    removed_at TEXT NOT NULL CHECK (removed_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, shape_hash)
);

-- A trace is deleted with the message it was recorded in.
CREATE TRIGGER erase_action_traces_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM action_traces
    WHERE owner_id = NEW.owner_id AND trace_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'trace'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_derivations
    WHERE owner_id = NEW.owner_id AND subject_kind = 'trace'
        AND source_ref = 'event:' || NEW.event_id;
END;

CREATE TRIGGER erase_action_traces_on_retraction AFTER INSERT ON source_retractions
BEGIN
    DELETE FROM action_traces
    WHERE owner_id = NEW.owner_id AND trace_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'trace'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_derivations
    WHERE owner_id = NEW.owner_id AND subject_kind = 'trace'
        AND source_ref = 'event:' || NEW.event_id;
END;

CREATE TRIGGER erase_action_workflows_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE action_workflow_history SET detail_text = NULL
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO action_workflow_history
        (owner_id, workflow_id, version, op, actor, reason_code, at)
    SELECT w.owner_id, w.workflow_id, w.version, 'erase', 'system', 'source_erased',
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z'
    FROM action_workflows AS w
    WHERE w.owner_id = NEW.owner_id AND w.workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'workflow' AND source_ref IN (
        SELECT 'awf:' || subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_signals
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_reviews
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflows
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_derivations
    WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow' AND subject_id IN (
        SELECT d.subject_id FROM action_workflow_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.subject_kind = 'workflow'
            AND d.source_ref = 'event:' || NEW.event_id);
END;

CREATE TRIGGER erase_action_workflows_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE action_workflow_history SET detail_text = NULL
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO action_workflow_history
        (owner_id, workflow_id, version, op, actor, reason_code, at)
    SELECT w.owner_id, w.workflow_id, w.version, 'erase', 'system', 'source_retracted',
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z'
    FROM action_workflows AS w
    WHERE w.owner_id = NEW.owner_id AND w.workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM retrieval_chunks
    WHERE owner_id = NEW.owner_id AND corpus = 'workflow' AND source_ref IN (
        SELECT 'awf:' || subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_signals
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_reviews
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflows
    WHERE owner_id = NEW.owner_id AND workflow_id IN (
        SELECT subject_id FROM action_workflow_derivations
        WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow'
            AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM action_workflow_derivations
    WHERE owner_id = NEW.owner_id AND subject_kind = 'workflow' AND subject_id IN (
        SELECT d.subject_id FROM action_workflow_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.subject_kind = 'workflow'
            AND d.source_ref = 'event:' || NEW.event_id);
END;
