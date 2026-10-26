-- Migration 015: instance identity and restore/recovery fencing (D2.4 gap, D11.1; plan 24.7
-- "Recovery is not ordinary restart", architecture H-10, plan 24.8).
--
-- A database that was restored, cloned, imported or copied by hand must not cause an external
-- effect until the owner has reviewed it. The instance identity (this table plus the
-- `instance.id` file in the data directory) detects a copy; `recovery_state` records that the
-- instance is in recovery; `recovery_holds` is the execution gate, one row per obligation or
-- connection until the owner releases it. Holds are separate records, not action states: an
-- action keeps the state it had in the snapshot (plan 24.7).
--
-- The instance row is written by `open_store`, never by this migration, because only the
-- opener can tell a new database from an existing one. `recovery_state` starts in `normal`.
-- Entering recovery does not cancel jobs: triage and context are read-only and keep running.
-- It only clears leases (they belonged to the snapshot's process) and fences effects. Entering
-- with nothing to hold goes straight back to `normal`; the reason and generation stay recorded.

CREATE TABLE instance_identity (
    singleton   INTEGER PRIMARY KEY CHECK (singleton = 1),
    instance_id TEXT NOT NULL CHECK (instance_id <> ''),
    created_at  TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z')
);

CREATE TABLE recovery_state (
    singleton           INTEGER PRIMARY KEY CHECK (singleton = 1),
    recovery_generation INTEGER NOT NULL CHECK (recovery_generation >= 0),
    state               TEXT NOT NULL CHECK (state IN ('normal', 'recovery')),
    reason              TEXT CHECK (reason IN ('restore', 'clone', 'import', 'unverified_copy')),
    entered_at          TEXT CHECK (entered_at GLOB '????-??-??T??:??:??.??????Z'),
    -- Jobs whose lease was cleared when recovery was entered (cumulative).
    leases_cleared      INTEGER NOT NULL DEFAULT 0 CHECK (leases_cleared >= 0),
    -- `normal` keeps the last reason and time, so the fence stays visible after the review.
    CHECK (state <> 'recovery' OR reason IS NOT NULL),
    CHECK (state <> 'recovery' OR entered_at IS NOT NULL),
    CHECK ((reason IS NULL) = (entered_at IS NULL)),
    CHECK (state = 'normal' OR recovery_generation >= 1)
);

INSERT INTO recovery_state (singleton, recovery_generation, state) VALUES (1, 0, 'normal');

-- One hold per (scope, generation). `scope_id` is an obligation or connection ID; it is not a
-- foreign key because one column cannot reference two tables. A re-entry creates the holds of
-- the new generation; an older unreleased hold stays until the owner releases that scope.
CREATE TABLE recovery_holds (
    owner_id             TEXT NOT NULL REFERENCES owners (owner_id),
    scope                TEXT NOT NULL CHECK (scope IN ('obligation', 'connection')),
    scope_id             TEXT NOT NULL CHECK (scope_id <> ''),
    recovery_generation  INTEGER NOT NULL CHECK (recovery_generation >= 1),
    created_at           TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    released_at          TEXT CHECK (released_at GLOB '????-??-??T??:??:??.??????Z'),
    released_by_channel  TEXT CHECK (released_by_channel IN ('cli')),
    PRIMARY KEY (owner_id, scope, scope_id, recovery_generation),
    CHECK ((released_at IS NULL) = (released_by_channel IS NULL))
);

CREATE INDEX recovery_holds_open ON recovery_holds (owner_id, scope, scope_id)
    WHERE released_at IS NULL;

-- What recovery did to each action that could have caused an effect. `prior_state` is the state
-- in the snapshot (unchanged on the action). `approval_expired` marks a restored approval as
-- dead for good: an approval is one-use, so it can never be renewed on the same action, and it
-- stays dead after the holds are released. An action that was still awaiting approval is moved
-- to `expired` and its row is released at once; the others stay held until their obligation and
-- connection holds are gone. A `known_not_sent` action is held too: a retry would reuse the
-- snapshot's approval, so that approval is dead as well. `open_attempt` records an unfinished dispatch attempt, which keeps
-- its history untouched and is never retried.
CREATE TABLE recovery_action_holds (
    owner_id             TEXT NOT NULL,
    action_id            TEXT NOT NULL,
    recovery_generation  INTEGER NOT NULL CHECK (recovery_generation >= 1),
    prior_state          TEXT NOT NULL
        CHECK (prior_state IN ('awaiting_approval', 'ready', 'dispatching', 'known_not_sent')),
    approval_expired     INTEGER NOT NULL CHECK (approval_expired IN (0, 1)),
    open_attempt         INTEGER NOT NULL CHECK (open_attempt IN (0, 1)),
    obligation_id        TEXT,
    connection_id        TEXT,
    created_at           TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    released_at          TEXT CHECK (released_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, action_id, recovery_generation),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

CREATE INDEX recovery_action_holds_expired ON recovery_action_holds (owner_id, action_id)
    WHERE approval_expired = 1;

-- A reminder that was due while the instance was in recovery: skipped and recorded, never
-- silently dropped. The job itself stays pending, so it is evaluated normally after release.
-- Reminder jobs are not cancelled at entry for the same reason.
CREATE TABLE recovery_skipped_notices (
    owner_id             TEXT NOT NULL,
    job_id               TEXT NOT NULL,
    recovery_generation  INTEGER NOT NULL CHECK (recovery_generation >= 1),
    skipped_at           TEXT NOT NULL CHECK (skipped_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, job_id, recovery_generation),
    FOREIGN KEY (owner_id, job_id) REFERENCES jobs (owner_id, job_id)
);
