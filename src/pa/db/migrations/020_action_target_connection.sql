-- Migration 020: the connection an action acts on, and renewable approvals (D6.6; H-10, AD-27
-- item 8, plan 24.7 and 24.8).
--
-- An action records the connection it will touch and that connection's generation at proposal
-- time. Dispatch refuses (known_not_sent) when the connection is no longer active, has moved to
-- another generation or is held by recovery. Pausing, revoking or forgetting the connection, or
-- re-consenting to it (any generation move), cancels the actions that have not been dispatched
-- yet. A known_not_sent action provably sent nothing, so it counts as not yet sent: left alone it
-- would sit at the old generation, reserve its effect and block the reminder or move for good.
-- Dispatching, unknown and confirmed actions keep their state, so in-flight uncertainty stays
-- visible (plan 24.8). Existing rows have no target (NULL) and behave as before.
--
-- A trigger does the cancelling, as migration 013 does for staged sync rows: every writer of
-- `connections` gets it, whichever code path changes the state.
--
-- `pa reissue` replaces the one-use nonce of an action that is still awaiting approval. Only the
-- nonce's hash is ever stored; the audit row keeps the hash that was replaced, never a clear
-- nonce.

ALTER TABLE actions ADD COLUMN target_connection_id TEXT REFERENCES connections (connection_id);
ALTER TABLE actions ADD COLUMN target_connection_generation INTEGER
    CHECK (target_connection_generation >= 0);
-- Why a cancellation was not the owner's or a policy's: the connection went away.
ALTER TABLE actions ADD COLUMN cancel_reason TEXT
    CHECK (cancel_reason IN ('connection_unavailable'));

-- ALTER TABLE cannot add a table CHECK or a composite foreign key, so the pairing and the owner
-- match are enforced by triggers.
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

CREATE TRIGGER cancel_actions_on_connection_change
AFTER UPDATE OF state, generation ON connections
WHEN NEW.state <> OLD.state OR NEW.generation <> OLD.generation
BEGIN
    -- Only intents that provably reached no provider (known_not_sent included: a repeat of
    -- it is the same stale consent). A generation that moved can never match the stored one
    -- again, so it cancels too (re-consent starts from fresh proposals).
    UPDATE actions
    SET state = 'cancelled', cancel_reason = 'connection_unavailable',
        updated_at = NEW.updated_at
    WHERE owner_id = NEW.owner_id AND target_connection_id = NEW.connection_id
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND (NEW.state <> 'active' OR target_connection_generation <> NEW.generation);
END;

CREATE TABLE approval_reissues (
    reissue_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id            TEXT NOT NULL,
    action_id           TEXT NOT NULL,
    channel             TEXT NOT NULL CHECK (channel IN ('cli')),
    -- SHA-256 of the nonce this reissue killed; the clear nonce is never stored.
    replaced_nonce_hash TEXT NOT NULL CHECK (replaced_nonce_hash GLOB 'sha256:*'),
    new_expires_at      TEXT NOT NULL CHECK (new_expires_at GLOB '????-??-??T??:??:??.??????Z'),
    reissued_at         TEXT NOT NULL CHECK (reissued_at GLOB '????-??-??T??:??:??.??????Z'),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

CREATE INDEX approval_reissues_action ON approval_reissues (owner_id, action_id);
