-- Migration 011: the effects gateway (D6, implemented for Andrei's review), the durable owner
-- command replay store and assistant-sent echo IDs (D3.2/D3.5 follow-ups), plus two erasure
-- follow-ups from the 25 October review (plan sections 6, 7, 9, 24.2, 24.7, 24.8; AD-9-AD-11,
-- H-5, H-11, H-15, H-16).
--
-- One intent per logical effect occurrence: a partial unique index reserves the effect from
-- `ready` onwards, so two separately approved equivalent proposals can never both dispatch.
-- Consent is one-use: one decision row per action. A dispatch attempt is claimed (row inserted,
-- action moved to `dispatching`) before any provider I/O; an attempt without an outcome after a
-- crash is reconciled as unknown, never retried blindly.
--
-- Timestamps written by triggers use the wall clock in the stored spelling
-- (YYYY-MM-DDTHH:MM:SS.ffffffZ); they record when erasure happened, which is a real-time event.

CREATE TABLE actions (
    owner_id               TEXT NOT NULL REFERENCES owners (owner_id),
    action_id              TEXT NOT NULL CHECK (action_id <> ''),
    capability             TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event')),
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
    -- SHA-256 of the one-use approval nonce; the nonce itself is only in the owner preview.
    nonce_hash             TEXT CHECK (nonce_hash GLOB 'sha256:*'),
    attempts               INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    redacted               INTEGER NOT NULL DEFAULT 0 CHECK (redacted IN (0, 1)),
    created_at             TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    expires_at             TEXT NOT NULL CHECK (expires_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at             TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, action_id),
    UNIQUE (action_id),
    CHECK (expires_at > created_at),
    CHECK ((obligation_id IS NULL) = (obligation_revision IS NULL)),
    -- Erasure redacts payload and preview together; redacted content can never dispatch.
    CHECK ((payload_json IS NULL) = (redacted = 1)),
    CHECK ((preview IS NULL) = (redacted = 1)),
    CHECK (redacted = 0 OR state NOT IN ('proposed', 'awaiting_approval', 'ready')),
    CHECK (length(CAST(payload_json AS BLOB)) <= 32768),
    CHECK (state <> 'awaiting_approval' OR nonce_hash IS NOT NULL),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
);

CREATE UNIQUE INDEX actions_effect_reservation
    ON actions (owner_id, logical_effect_key, effect_occurrence)
    WHERE state IN ('ready', 'dispatching', 'known_not_sent', 'unknown', 'confirmed');
CREATE INDEX actions_owner_state ON actions (owner_id, state);
CREATE INDEX actions_owner_obligation ON actions (owner_id, obligation_id);

-- One decision per action: approval and denial are both one-use.
CREATE TABLE approval_decisions (
    owner_id            TEXT NOT NULL,
    action_id           TEXT NOT NULL,
    decision            TEXT NOT NULL CHECK (decision IN ('approve', 'deny')),
    channel             TEXT NOT NULL CHECK (channel IN ('cli', 'fixture', 'owner_chat', 'worker')),
    provider_message_id TEXT NOT NULL CHECK (provider_message_id <> ''),
    payload_hash        TEXT CHECK (payload_hash GLOB 'sha256:*'),
    received_at         TEXT NOT NULL CHECK (received_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, action_id),
    CHECK (decision <> 'approve' OR payload_hash IS NOT NULL),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

CREATE TABLE dispatch_attempts (
    owner_id           TEXT NOT NULL,
    action_id          TEXT NOT NULL,
    attempt            INTEGER NOT NULL CHECK (attempt >= 1),
    claim_token        TEXT NOT NULL UNIQUE CHECK (claim_token <> ''),
    claimed_at         TEXT NOT NULL CHECK (claimed_at GLOB '????-??-??T??:??:??.??????Z'),
    outcome            TEXT CHECK (outcome IN ('confirmed', 'known_not_sent', 'unknown')),
    provider_reference TEXT,
    failure_category   TEXT CHECK (failure_category IN ('known_not_sent',
        'unknown_after_dispatch')),
    finished_at        TEXT CHECK (finished_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, action_id, attempt),
    CHECK ((outcome IS NULL) = (finished_at IS NULL)),
    CHECK (outcome <> 'confirmed' OR (provider_reference IS NOT NULL
        AND failure_category IS NULL)),
    CHECK (outcome <> 'known_not_sent' OR failure_category = 'known_not_sent'),
    CHECK (outcome <> 'unknown' OR failure_category = 'unknown_after_dispatch'),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

-- At most one attempt in flight per action.
CREATE UNIQUE INDEX dispatch_attempts_in_flight ON dispatch_attempts (owner_id, action_id)
    WHERE outcome IS NULL;

CREATE TABLE action_receipts (
    receipt_id         TEXT PRIMARY KEY CHECK (receipt_id <> ''),
    owner_id           TEXT NOT NULL,
    action_id          TEXT NOT NULL,
    payload_hash       TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    capability         TEXT NOT NULL
        CHECK (capability IN ('notify_owner', 'calendar_move_event')),
    phase              TEXT NOT NULL
        CHECK (phase IN ('accepted', 'delivered', 'read', 'domain_completed')),
    origin             TEXT NOT NULL CHECK (origin IN ('action_caused', 'exogenous')),
    provider_reference TEXT NOT NULL CHECK (provider_reference <> ''),
    verifier           TEXT NOT NULL CHECK (verifier <> ''),
    observed_at        TEXT NOT NULL CHECK (observed_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, action_id, phase),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

-- Semantic refusal (H-11): a denied logical intent with the same exact payload is not proposed
-- again by a retry, a new action ID, a job tick or an irrelevant message. A materially changed
-- payload (different hash) is a new proposal; `until` (NULL = indefinitely) bounds a snooze.
CREATE TABLE rejection_controls (
    owner_id           TEXT NOT NULL REFERENCES owners (owner_id),
    logical_effect_key TEXT NOT NULL CHECK (logical_effect_key GLOB 'sha256:*'),
    payload_hash       TEXT NOT NULL CHECK (payload_hash GLOB 'sha256:*'),
    action_id          TEXT NOT NULL,
    rejected_at        TEXT NOT NULL CHECK (rejected_at GLOB '????-??-??T??:??:??.??????Z'),
    until              TEXT CHECK (until GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, logical_effect_key, payload_hash),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

-- Durable replay store for owner control messages (replaces the in-memory store of the D3
-- fixture slice). The key holds transport IDs only, never message text.
CREATE TABLE owner_command_receipts (
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    message_key TEXT NOT NULL CHECK (message_key <> '' AND length(message_key) <= 512),
    recorded_at TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, message_key)
);

-- Messages the assistant sent, by provider message ID, so their echoes are recognised. The
-- transport's from_me flag is not used: the owner's own typing is from_me as well (plan 24.7).
CREATE TABLE sent_messages (
    owner_id            TEXT NOT NULL,
    connection_id       TEXT NOT NULL,
    chat_id             TEXT NOT NULL CHECK (chat_id <> ''),
    provider_message_id TEXT NOT NULL CHECK (provider_message_id <> ''),
    action_id           TEXT NOT NULL,
    sent_at             TEXT NOT NULL CHECK (sent_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, chat_id, provider_message_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id),
    FOREIGN KEY (owner_id, action_id) REFERENCES actions (owner_id, action_id)
);

-- Erasure follow-up (25 October review): migration 010 redacts obligation text without a
-- history row. Readers that cache obligation content are fenced by the context epoch (005-008),
-- so the revision is deliberately not bumped (a bump would retire pending reminders with no
-- re-derivation path and surprise optimistic writers). This table records the redaction itself.
CREATE TABLE obligation_redactions (
    owner_id            TEXT NOT NULL,
    obligation_id       TEXT NOT NULL,
    obligation_revision INTEGER NOT NULL CHECK (obligation_revision >= 1),
    source_event_id     TEXT NOT NULL,
    recorded_at         TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, obligation_id, source_event_id),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id)
);

-- A post-erasure WAL checkpoint that an open reader kept busy (25 October review). The row is
-- visible until a later checkpoint succeeds; one row per database.
CREATE TABLE maintenance_flags (
    flag        TEXT PRIMARY KEY CHECK (flag IN ('wal_checkpoint_pending')),
    recorded_at TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z')
);

CREATE TRIGGER record_obligation_redaction AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    -- Same selection as 010's erase_obligation_and_run_text.
    INSERT OR IGNORE INTO obligation_redactions (owner_id, obligation_id, obligation_revision,
        source_event_id, recorded_at)
    SELECT owner_id, obligation_id, revision, NEW.event_id,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z'
    FROM obligations
    WHERE owner_id = NEW.owner_id AND (
        (connection_id = NEW.connection_id AND resource_id = NEW.resource_id)
        OR EXISTS (
            SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
            WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
        )
    );
END;

-- An action whose payload cites erased content, or concerns an obligation from the erased chat,
-- loses its payload and preview. Not-yet-dispatched intents are cancelled; dispatching, unknown
-- and finished actions keep their state so in-flight uncertainty stays visible (plan 24.8). A
-- copy already delivered outside the database cannot be retracted.
CREATE TRIGGER erase_action_payloads AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready') THEN 'cancelled'
            ELSE state END,
        payload_json = NULL,
        preview = NULL,
        redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0 AND (
        EXISTS (
            SELECT 1 FROM json_each(actions.evidence_json) AS evidence
            WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
        )
        OR obligation_id IN (
            SELECT obligation_id FROM obligations
            WHERE owner_id = NEW.owner_id AND (
                (connection_id = NEW.connection_id AND resource_id = NEW.resource_id)
                OR EXISTS (
                    SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                    WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
                )
            )
        )
    );
END;
