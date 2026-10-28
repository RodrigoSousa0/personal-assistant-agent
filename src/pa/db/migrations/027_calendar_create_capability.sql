-- Migration 027: the `calendar_create_event` capability can be stored (D4.15, AD-28).
--
-- Migration 011 pins `capability` to ('notify_owner', 'calendar_move_event') on `actions` and on
-- `action_receipts`. SQLite cannot change a CHECK in place, so both tables are rebuilt with the
-- third capability added, and nothing else changes: every column, CHECK, foreign key, index and
-- trigger is the one migrations 011, 020 and 025 left behind, and every row keeps its values and
-- its position (`rowid` order is how `propose` finds the first occurrence of an intent).
--
-- Seven tables point at `actions` with plain foreign keys, and a foreign key that is checked
-- immediately stops `actions` from being dropped while they hold rows. Their rows are set aside
-- (with their `rowid`), the tables are emptied, `actions` and `action_receipts` are rebuilt, and
-- the rows are put back. Apart from `action_receipts`, which is rebuilt too, no child table is
-- dropped, so their indexes and the `approval_reissues` counter (`sqlite_sequence`) are
-- untouched. None of them carries a trigger, so emptying and refilling them fires nothing.
-- The triggers on `actions` are created after the copy, so they judge new rows only.
-- `legacy_alter_table` keeps the rename from re-parsing triggers on other tables that name
-- `actions` (erase_action_payloads, cancel_actions_on_connection_change and others).

CREATE TABLE keep_approval_decisions AS SELECT rowid AS keep_rowid, * FROM approval_decisions;
CREATE TABLE keep_dispatch_attempts AS SELECT rowid AS keep_rowid, * FROM dispatch_attempts;
CREATE TABLE keep_rejection_controls AS SELECT rowid AS keep_rowid, * FROM rejection_controls;
CREATE TABLE keep_sent_messages AS SELECT rowid AS keep_rowid, * FROM sent_messages;
CREATE TABLE keep_recovery_action_holds AS SELECT rowid AS keep_rowid, * FROM recovery_action_holds;
CREATE TABLE keep_approval_reissues AS SELECT * FROM approval_reissues;
CREATE TABLE keep_action_receipts AS SELECT rowid AS keep_rowid, * FROM action_receipts;

DELETE FROM approval_decisions;
DELETE FROM dispatch_attempts;
DELETE FROM rejection_controls;
DELETE FROM sent_messages;
DELETE FROM recovery_action_holds;
DELETE FROM approval_reissues;
DROP TABLE action_receipts;

CREATE TABLE actions_v2 (
    owner_id               TEXT NOT NULL REFERENCES owners (owner_id),
    action_id              TEXT NOT NULL CHECK (action_id <> ''),
    capability             TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event', 'calendar_create_event')),
    capability_version     INTEGER NOT NULL CHECK (capability_version >= 1),
    payload_schema_version INTEGER NOT NULL CHECK (payload_schema_version >= 1),
    policy_revision        INTEGER NOT NULL CHECK (policy_revision >= 1),
    logical_effect_key     TEXT NOT NULL CHECK (logical_effect_key GLOB 'sha256:*'),
    effect_occurrence      INTEGER NOT NULL CHECK (effect_occurrence >= 1),
    payload_hash           TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    payload_json           TEXT,
    preview                TEXT,
    evidence_json          TEXT NOT NULL,
    obligation_id          TEXT,
    obligation_revision    INTEGER CHECK (obligation_revision >= 1),
    state                  TEXT NOT NULL CHECK (state IN ('proposed', 'awaiting_approval',
        'ready', 'dispatching', 'confirmed', 'known_not_sent', 'unknown', 'denied', 'expired',
        'cancelled')),
    -- SHA-256 of the one-use approval nonce. The nonce itself is only in the owner preview.
    nonce_hash             TEXT CHECK (nonce_hash GLOB 'sha256:*'),
    attempts               INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    redacted               INTEGER NOT NULL DEFAULT 0 CHECK (redacted IN (0, 1)),
    created_at             TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at             TEXT NOT NULL CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at             TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    target_connection_id   TEXT REFERENCES connections (connection_id),
    target_connection_generation INTEGER CHECK (target_connection_generation >= 0),
    cancel_reason          TEXT CHECK (cancel_reason IN ('connection_unavailable')),
    PRIMARY KEY (owner_id, action_id),
    UNIQUE (action_id),
    CHECK (expires_at > created_at),
    CHECK ((obligation_id IS NULL) = (obligation_revision IS NULL)),
    -- Erasure redacts payload and preview together. Redacted content can never dispatch.
    CHECK ((payload_json IS NULL) = (redacted = 1)),
    CHECK ((preview IS NULL) = (redacted = 1)),
    CHECK (redacted = 0 OR state NOT IN ('proposed', 'awaiting_approval', 'ready')),
    CHECK (length(CAST(payload_json AS BLOB)) <= 32768),
    CHECK (state <> 'awaiting_approval' OR nonce_hash IS NOT NULL),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
);

INSERT INTO actions_v2 (rowid, owner_id, action_id, capability, capability_version,
    payload_schema_version, policy_revision, logical_effect_key, effect_occurrence, payload_hash,
    payload_json, preview, evidence_json, obligation_id, obligation_revision, state, nonce_hash,
    attempts, redacted, created_at, expires_at, updated_at, target_connection_id,
    target_connection_generation, cancel_reason)
SELECT rowid, owner_id, action_id, capability, capability_version,
    payload_schema_version, policy_revision, logical_effect_key, effect_occurrence, payload_hash,
    payload_json, preview, evidence_json, obligation_id, obligation_revision, state, nonce_hash,
    attempts, redacted, created_at, expires_at, updated_at, target_connection_id,
    target_connection_generation, cancel_reason
FROM actions ORDER BY rowid;

DROP TABLE actions;
PRAGMA legacy_alter_table = ON;
ALTER TABLE actions_v2 RENAME TO actions;
PRAGMA legacy_alter_table = OFF;

CREATE UNIQUE INDEX actions_effect_reservation
    ON actions (owner_id, logical_effect_key, effect_occurrence)
    WHERE state IN ('ready', 'dispatching', 'known_not_sent', 'unknown', 'confirmed');
CREATE INDEX actions_owner_state ON actions (owner_id, state);
CREATE INDEX actions_owner_obligation ON actions (owner_id, obligation_id);

-- ALTER TABLE could not add a table CHECK or a composite foreign key in migration 020, so the
-- pairing and the owner match are enforced by triggers. They are unchanged.
CREATE TRIGGER actions_target_connection_valid BEFORE INSERT ON actions
WHEN NEW.target_connection_id IS NOT NULL OR NEW.target_connection_generation IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'an action target names a connection and its generation together')
    WHERE NEW.target_connection_id IS NULL OR NEW.target_connection_generation IS NULL;
    SELECT RAISE(ABORT, 'an action target must be a connection of the same owner')
    WHERE NOT EXISTS (
        SELECT 1 FROM connections
        WHERE connection_id = NEW.target_connection_id AND owner_id = NEW.owner_id
    );
END;

-- The target never changes after proposal: a different connection is a different action.
CREATE TRIGGER actions_target_connection_fixed
BEFORE UPDATE OF target_connection_id, target_connection_generation ON actions
WHEN NEW.target_connection_id IS NOT OLD.target_connection_id
    OR NEW.target_connection_generation IS NOT OLD.target_connection_generation
BEGIN
    SELECT RAISE(ABORT, 'an action target cannot be changed');
END;

CREATE TABLE action_receipts (
    receipt_id         TEXT PRIMARY KEY CHECK (receipt_id <> ''),
    owner_id           TEXT NOT NULL,
    action_id          TEXT NOT NULL,
    payload_hash       TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    capability         TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event', 'calendar_create_event')),
    phase              TEXT NOT NULL
        CHECK (phase IN ('accepted', 'delivered', 'read', 'domain_completed')),
    origin             TEXT NOT NULL CHECK (origin IN ('action_caused', 'exogenous')),
    provider_reference TEXT NOT NULL CHECK (provider_reference <> ''),
    verifier           TEXT NOT NULL CHECK (verifier <> ''),
    observed_at        TEXT NOT NULL CHECK (observed_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, action_id, phase),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

INSERT INTO action_receipts (rowid, receipt_id, owner_id, action_id, payload_hash, capability,
    phase, origin, provider_reference, verifier, observed_at)
SELECT keep_rowid, receipt_id, owner_id, action_id, payload_hash, capability,
    phase, origin, provider_reference, verifier, observed_at
FROM keep_action_receipts ORDER BY keep_rowid;

INSERT INTO approval_decisions (rowid, owner_id, action_id, decision, channel,
    provider_message_id, payload_hash, received_at)
SELECT keep_rowid, owner_id, action_id, decision, channel,
    provider_message_id, payload_hash, received_at
FROM keep_approval_decisions ORDER BY keep_rowid;

INSERT INTO dispatch_attempts (rowid, owner_id, action_id, attempt, claim_token, claimed_at,
    outcome, provider_reference, failure_category, finished_at)
SELECT keep_rowid, owner_id, action_id, attempt, claim_token, claimed_at,
    outcome, provider_reference, failure_category, finished_at
FROM keep_dispatch_attempts ORDER BY keep_rowid;

INSERT INTO rejection_controls (rowid, owner_id, logical_effect_key, payload_hash, action_id,
    rejected_at, until)
SELECT keep_rowid, owner_id, logical_effect_key, payload_hash, action_id, rejected_at, until
FROM keep_rejection_controls ORDER BY keep_rowid;

INSERT INTO sent_messages (rowid, owner_id, connection_id, chat_id, provider_message_id,
    action_id, sent_at)
SELECT keep_rowid, owner_id, connection_id, chat_id, provider_message_id, action_id, sent_at
FROM keep_sent_messages ORDER BY keep_rowid;

INSERT INTO recovery_action_holds (rowid, owner_id, action_id, recovery_generation, prior_state,
    approval_expired, open_attempt, obligation_id, connection_id, created_at, released_at)
SELECT keep_rowid, owner_id, action_id, recovery_generation, prior_state,
    approval_expired, open_attempt, obligation_id, connection_id, created_at, released_at
FROM keep_recovery_action_holds ORDER BY keep_rowid;

-- `reissue_id` is the row ID and an AUTOINCREMENT counter: the explicit IDs go back as they were
-- and the counter, which emptying the table did not touch, keeps counting from where it was.
INSERT INTO approval_reissues (reissue_id, owner_id, action_id, channel, replaced_nonce_hash,
    new_expires_at, reissued_at)
SELECT reissue_id, owner_id, action_id, channel, replaced_nonce_hash, new_expires_at, reissued_at
FROM keep_approval_reissues ORDER BY reissue_id;

DROP TABLE keep_approval_decisions;
DROP TABLE keep_dispatch_attempts;
DROP TABLE keep_rejection_controls;
DROP TABLE keep_sent_messages;
DROP TABLE keep_recovery_action_holds;
DROP TABLE keep_approval_reissues;
DROP TABLE keep_action_receipts;
