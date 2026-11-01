-- Migration 029: policy revision 3 storage, owner notes and chat skills (S0b, AD-30 sections 5, 8).
--
-- 1. `actions` learns how an action is approved (AD-30 5.2). Six columns are written once, in the
--    transaction that stores the proposal, and never change:
--      origin               which code path built the proposal (a model never picks it),
--      turn_id              the owner chat turn, for the per-turn limit of owner-chat writes,
--      tainted              third-party text entered the turn,
--      has_other_attendees  the event to change has guests,
--      approval_mode        automatic | exact | direct | confirm_token, derived from the four
--                           above and the capability by `pa.actions.policy.approval_mode_for`,
--      task_ref             the task (obligation) a notice is about, so a tap on its button or a
--                           reply to it can find the task; unlike the obligation pin it does not
--                           cancel the notice when the task is revised.
--    The payload hash does not cover them: they are metadata about how the owner consented, not
--    what was consented to. Three layers keep them honest: this table's CHECKs make `direct` and
--    `confirm_token` impossible for any other origin, for a tainted turn, for an event with
--    guests (direct only) and for a non-calendar capability; the trigger below refuses every
--    later change; and the dispatch claim recomputes the mode from the stored facts and refuses a
--    disagreement. Existing rows keep today's behaviour: owner notices are `automatic` from the
--    `notification` path, every calendar move or create is `exact` from the `worker` path (the
--    row does not say which of worker, triage or specialist proposed it).
--    `calendar_delete_event` joins the capability CHECKs of `actions` and `action_receipts`.
--    SQLite cannot change a CHECK in place, so both tables are rebuilt exactly as in migration
--    027: the rows of the seven tables that point at `actions` are set aside, those tables are
--    emptied, `actions` and `action_receipts` are rebuilt and the rows put back with their
--    `rowid`. The triggers on `actions` (migration 020's two and migration 028's
--    `redact_sites_proposals`) die with the old table and are created again unchanged.
--
-- 2. `confirmation_tokens`: the one-use, code-issued token behind a Yes button (`confirm_token`).
--    Only its SHA-256 is stored; the token is the Telegram `callback_data` and never carries the
--    payload hash. Bound to one action, its payload hash, the owner and the channel it was issued
--    for; it lives ten minutes and is consumed once.
--
-- 3. `owner_notes`, `owner_note_history`, `owner_note_derivations`: what the chat agent may write
--    to its own memory. A note is one statement. Every change is a history row. A note lists the
--    sources it was derived from (`event:<id>`); when one of them is erased or retracted the note
--    is deleted and the text of every history row of that note goes, including the rows of a note
--    that was already forgotten or evicted (the derivation rows outlive the note for exactly that
--    reason: nothing cascades).
--
-- 4. `chat_skills`, `chat_skill_history`, `chat_skill_derivations`: the `chat` skill scope, text
--    only, no capability, with the same erasure rule. They live apart from `skill_versions`,
--    `skill_pointers` and `skill_catalog_heads` on purpose, so nothing a model writes can reach
--    intake selection, an episode pin or the procedure catalog.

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

CREATE TABLE actions_v3 (
    owner_id               TEXT NOT NULL REFERENCES owners (owner_id),
    action_id              TEXT NOT NULL CHECK (action_id <> ''),
    capability             TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event', 'calendar_create_event',
                              'calendar_delete_event')),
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
    -- SHA-256 of the one-use approval nonce. The nonce itself is only in the owner preview. A
    -- `confirm_token` action stores the hash of a nonce nobody was ever shown, so the exact
    -- approval line can never match it.
    nonce_hash             TEXT CHECK (nonce_hash GLOB 'sha256:*'),
    attempts               INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    redacted               INTEGER NOT NULL DEFAULT 0 CHECK (redacted IN (0, 1)),
    created_at             TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at             TEXT NOT NULL CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at             TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    target_connection_id   TEXT REFERENCES connections (connection_id),
    target_connection_generation INTEGER CHECK (target_connection_generation >= 0),
    cancel_reason          TEXT CHECK (cancel_reason IN ('connection_unavailable')),
    origin                 TEXT NOT NULL DEFAULT 'worker'
        CHECK (origin IN ('owner_chat', 'worker', 'triage', 'specialist', 'schedule_repair',
                          'notification')),
    turn_id                TEXT CHECK (turn_id IS NULL OR length(turn_id) BETWEEN 1 AND 128),
    tainted                INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1)),
    has_other_attendees    INTEGER NOT NULL DEFAULT 0 CHECK (has_other_attendees IN (0, 1)),
    approval_mode          TEXT NOT NULL DEFAULT 'exact'
        CHECK (approval_mode IN ('automatic', 'exact', 'direct', 'confirm_token')),
    task_ref               TEXT CHECK (task_ref IS NULL OR length(task_ref) BETWEEN 1 AND 128),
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
    -- The two owner-chat modes exist for the owner's own chat turn and for calendar writes only.
    CHECK (approval_mode <> 'direct' OR (
        origin = 'owner_chat' AND tainted = 0 AND has_other_attendees = 0 AND turn_id IS NOT NULL
        AND capability IN ('calendar_create_event', 'calendar_move_event',
                           'calendar_delete_event'))),
    CHECK (approval_mode <> 'confirm_token' OR (
        origin = 'owner_chat' AND turn_id IS NOT NULL
        AND capability IN ('calendar_create_event', 'calendar_move_event',
                           'calendar_delete_event'))),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
);

INSERT INTO actions_v3 (rowid, owner_id, action_id, capability, capability_version,
    payload_schema_version, policy_revision, logical_effect_key, effect_occurrence, payload_hash,
    payload_json, preview, evidence_json, obligation_id, obligation_revision, state, nonce_hash,
    attempts, redacted, created_at, expires_at, updated_at, target_connection_id,
    target_connection_generation, cancel_reason, origin, turn_id, tainted, has_other_attendees,
    approval_mode, task_ref)
SELECT rowid, owner_id, action_id, capability, capability_version,
    payload_schema_version, policy_revision, logical_effect_key, effect_occurrence, payload_hash,
    payload_json, preview, evidence_json, obligation_id, obligation_revision, state, nonce_hash,
    attempts, redacted, created_at, expires_at, updated_at, target_connection_id,
    target_connection_generation, cancel_reason,
    CASE capability WHEN 'notify_owner' THEN 'notification' ELSE 'worker' END,
    NULL, 0, 0,
    CASE capability WHEN 'notify_owner' THEN 'automatic' ELSE 'exact' END,
    obligation_id
FROM actions ORDER BY rowid;

DROP TABLE actions;
PRAGMA legacy_alter_table = ON;
ALTER TABLE actions_v3 RENAME TO actions;
PRAGMA legacy_alter_table = OFF;

CREATE UNIQUE INDEX actions_effect_reservation
    ON actions (owner_id, logical_effect_key, effect_occurrence)
    WHERE state IN ('ready', 'dispatching', 'known_not_sent', 'unknown', 'confirmed');
CREATE INDEX actions_owner_state ON actions (owner_id, state);
CREATE INDEX actions_owner_obligation ON actions (owner_id, obligation_id);
-- The per-turn and per-day limits of owner-chat calendar writes count by these.
CREATE INDEX actions_owner_origin ON actions (owner_id, origin, created_at);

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

CREATE TRIGGER actions_target_connection_fixed
BEFORE UPDATE OF target_connection_id, target_connection_generation ON actions
WHEN NEW.target_connection_id IS NOT OLD.target_connection_id
    OR NEW.target_connection_generation IS NOT OLD.target_connection_generation
BEGIN
    SELECT RAISE(ABORT, 'an action target cannot be changed');
END;

-- How an action is approved is decided once, when it is proposed. Consent never moves from one
-- mode to another: a different mode is a different proposal.
CREATE TRIGGER actions_approval_basis_fixed
BEFORE UPDATE OF origin, turn_id, tainted, has_other_attendees, approval_mode, capability,
    task_ref ON actions
WHEN NEW.origin IS NOT OLD.origin
    OR NEW.turn_id IS NOT OLD.turn_id
    OR NEW.tainted IS NOT OLD.tainted
    OR NEW.has_other_attendees IS NOT OLD.has_other_attendees
    OR NEW.approval_mode IS NOT OLD.approval_mode
    OR NEW.capability IS NOT OLD.capability
    OR NEW.task_ref IS NOT OLD.task_ref
BEGIN
    SELECT RAISE(ABORT, 'how an action is approved cannot be changed');
END;

-- Migration 028's trigger on `actions` (the rebuild dropped it with the old table), unchanged.
CREATE TRIGGER redact_sites_proposals AFTER UPDATE OF state ON actions
WHEN NEW.redacted = 0 AND NEW.capability = 'notify_owner'
  AND NEW.state IN ('confirmed', 'known_not_sent', 'unknown', 'denied', 'expired', 'cancelled')
  AND json_extract(NEW.payload_json, '$.arguments.template') = 'sites_proposal'
BEGIN
    UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id = NEW.action_id;
END;

CREATE TABLE action_receipts (
    receipt_id         TEXT PRIMARY KEY CHECK (receipt_id <> ''),
    owner_id           TEXT NOT NULL,
    action_id          TEXT NOT NULL,
    payload_hash       TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    capability         TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event', 'calendar_create_event',
                              'calendar_delete_event')),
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

-- `reissue_id` is an AUTOINCREMENT row ID: the explicit IDs go back as they were and the counter,
-- which emptying the table did not touch, keeps counting from where it was.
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

-- --- 2. confirmation tokens ---------------------------------------------------------------------

CREATE TABLE confirmation_tokens (
    token_hash   TEXT PRIMARY KEY CHECK (token_hash GLOB 'sha256:*'),
    owner_id     TEXT NOT NULL,
    action_id    TEXT NOT NULL,
    payload_hash TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    -- Where the Yes/No was shown. Only the same channel can answer it.
    channel      TEXT NOT NULL CHECK (channel IN ('cli', 'owner_chat')),
    issued_at    TEXT NOT NULL CHECK (issued_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at   TEXT NOT NULL CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    consumed_at  TEXT CHECK (consumed_at GLOB '????-??-??T??:??:??.??????Z'),
    outcome      TEXT CHECK (outcome IN ('approved', 'declined', 'expired', 'superseded')),
    CHECK (expires_at > issued_at),
    CHECK ((consumed_at IS NULL) = (outcome IS NULL)),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);
CREATE INDEX confirmation_tokens_action ON confirmation_tokens (owner_id, action_id);

-- --- 3. owner notes -----------------------------------------------------------------------------

CREATE TABLE owner_notes (
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    note_id      TEXT NOT NULL CHECK (note_id <> ''),
    kind         TEXT NOT NULL CHECK (kind IN ('note', 'profile')),
    -- An optional canonical key ("seat_preference"): at most one entry per owner, kind and key.
    key          TEXT CHECK (key IS NULL OR (length(key) BETWEEN 1 AND 64 AND key = lower(key)
                                             AND instr(key, ' ') = 0)),
    -- One statement: a single line, bounded (the service enforces the same limits).
    text         TEXT NOT NULL
        CHECK (length(text) BETWEEN 1 AND 300 AND instr(text, char(10)) = 0
               AND instr(text, char(13)) = 0 AND instr(text, char(0)) = 0),
    source       TEXT NOT NULL CHECK (source IN ('owner_stated', 'model_from_message')),
    turn_id      TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    created_at   TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at   TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    -- When the entry was last put to use (written, or placed in a prompt): eviction order.
    last_used_at TEXT NOT NULL CHECK (last_used_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, note_id)
);
CREATE UNIQUE INDEX owner_notes_key ON owner_notes (owner_id, kind, key) WHERE key IS NOT NULL;
CREATE INDEX owner_notes_use ON owner_notes (owner_id, kind, last_used_at);

-- No foreign key to `owner_notes`: a forgotten, evicted or erased note leaves its history row.
-- Text is NULL once erasure scrubbed it.
CREATE TABLE owner_note_history (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    note_id     TEXT NOT NULL,
    op          TEXT NOT NULL CHECK (op IN ('save', 'update', 'forget', 'evict', 'erase')),
    kind        TEXT NOT NULL CHECK (kind IN ('note', 'profile')),
    before_text TEXT,
    after_text  TEXT,
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    turn_id     TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128)
);
CREATE INDEX owner_note_history_note ON owner_note_history (owner_id, note_id, seq);

-- `source_ref` is `event:<event_id>`, the spelling conversation turns already use for what a
-- reply cited. There is deliberately NO foreign key to `owner_notes` and nothing cascades: a note
-- that is forgotten or evicted leaves its derivation rows behind, because its history rows still
-- hold its text and erasure finds that history only through these rows. The service deletes a
-- note's derivations when the last history row of a note that no longer exists is pruned.
CREATE TABLE owner_note_derivations (
    owner_id   TEXT NOT NULL,
    note_id    TEXT NOT NULL,
    source_ref TEXT NOT NULL CHECK (length(source_ref) BETWEEN 7 AND 300),
    PRIMARY KEY (owner_id, note_id, source_ref)
);
CREATE INDEX owner_note_derivations_ref ON owner_note_derivations (owner_id, source_ref);

-- Erase by identity (the event the note names), never by text. For every note ever derived from
-- the source, live or already forgotten or evicted: the text is blanked in every history row, a
-- live note is deleted (with an audit row without text), and then the derivation rows of those
-- notes go. The history rows stay without text so the owner can still see that something was
-- removed and why.
CREATE TRIGGER erase_owner_notes_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE owner_note_history SET before_text = NULL, after_text = NULL
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text, at,
        turn_id)
    SELECT n.owner_id, n.note_id, 'erase', n.kind, NULL, NULL,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        n.turn_id
    FROM owner_notes AS n
    WHERE n.owner_id = NEW.owner_id AND n.note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_notes
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_note_derivations
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT d.note_id FROM owner_note_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;

CREATE TRIGGER erase_owner_notes_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE owner_note_history SET before_text = NULL, after_text = NULL
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text, at,
        turn_id)
    SELECT n.owner_id, n.note_id, 'erase', n.kind, NULL, NULL,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        n.turn_id
    FROM owner_notes AS n
    WHERE n.owner_id = NEW.owner_id AND n.note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_notes
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_note_derivations
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT d.note_id FROM owner_note_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;

-- A reply that cited a note (`note:<id>` in its cited list) goes with the note, by the same rule
-- as a reply that cited an erased message (migration 025): the row stays with a placeholder so
-- the question still counts as answered, the plan loses its outcome so the reply is never shown
-- to the model again, and an answer still unsent is cancelled and redacted. Fires for every way a
-- note goes: the owner's "forget that", an eviction and an erasure of its source.
CREATE TRIGGER erase_cited_replies_on_note_removal AFTER DELETE ON owner_notes BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND j.value = 'note:' || OLD.note_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'note:' || OLD.note_id);
END;

-- --- 4. chat skills -----------------------------------------------------------------------------

-- The `chat` scope: one SKILL.md per name, text only. There is no capability column because
-- there is nothing to grant; the service refuses a file that declares one. `skill_id` is a random
-- identity of one skill's life (a removed name that is written again is a new skill), which is
-- what the derivations and the history follow. `written_in_tainted_turn` records that
-- third-party text entered the turn that wrote the current text, so a turn that loads the skill
-- can treat it as tainted.
CREATE TABLE chat_skills (
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 48 AND name = lower(name)
                                      AND instr(name, ' ') = 0),
    skill_id     TEXT NOT NULL CHECK (skill_id <> ''),
    description  TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND 200
                                      AND instr(description, char(10)) = 0),
    body         TEXT NOT NULL CHECK (length(CAST(body AS BLOB)) BETWEEN 1 AND 4096),
    version      INTEGER NOT NULL CHECK (version >= 1),
    content_hash TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    turn_id      TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    written_in_tainted_turn INTEGER NOT NULL CHECK (written_in_tainted_turn IN (0, 1)),
    created_at   TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at   TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, name),
    UNIQUE (owner_id, skill_id)
);

CREATE TABLE chat_skill_history (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    skill_id     TEXT NOT NULL,
    name         TEXT NOT NULL,
    op           TEXT NOT NULL CHECK (op IN ('create', 'update', 'remove', 'erase')),
    version      INTEGER NOT NULL CHECK (version >= 1),
    before_hash  TEXT CHECK (before_hash GLOB 'sha256:*'),
    after_hash   TEXT CHECK (after_hash GLOB 'sha256:*'),
    before_description TEXT,
    before_body  TEXT,
    after_description TEXT,
    after_body   TEXT,
    at           TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    turn_id      TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128)
);
CREATE INDEX chat_skill_history_name ON chat_skill_history (owner_id, name, seq);
CREATE INDEX chat_skill_history_skill ON chat_skill_history (owner_id, skill_id, seq);

-- Same rule as for notes: no foreign key, nothing cascades; a removed skill keeps its derivation
-- rows while its history still holds text.
CREATE TABLE chat_skill_derivations (
    owner_id   TEXT NOT NULL,
    skill_id   TEXT NOT NULL,
    source_ref TEXT NOT NULL CHECK (length(source_ref) BETWEEN 7 AND 300),
    PRIMARY KEY (owner_id, skill_id, source_ref)
);
CREATE INDEX chat_skill_derivations_ref ON chat_skill_derivations (owner_id, source_ref);

CREATE TRIGGER erase_chat_skills_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE chat_skill_history
    SET before_description = NULL, before_body = NULL, after_description = NULL, after_body = NULL
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO chat_skill_history (owner_id, skill_id, name, op, version, at, turn_id)
    SELECT k.owner_id, k.skill_id, k.name, 'erase', k.version,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        k.turn_id
    FROM chat_skills AS k
    WHERE k.owner_id = NEW.owner_id AND k.skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM chat_skills
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM chat_skill_derivations
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT d.skill_id FROM chat_skill_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;

CREATE TRIGGER erase_chat_skills_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE chat_skill_history
    SET before_description = NULL, before_body = NULL, after_description = NULL, after_body = NULL
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO chat_skill_history (owner_id, skill_id, name, op, version, at, turn_id)
    SELECT k.owner_id, k.skill_id, k.name, 'erase', k.version,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        k.turn_id
    FROM chat_skills AS k
    WHERE k.owner_id = NEW.owner_id AND k.skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM chat_skills
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT skill_id FROM chat_skill_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM chat_skill_derivations
    WHERE owner_id = NEW.owner_id AND skill_id IN (
        SELECT d.skill_id FROM chat_skill_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;
