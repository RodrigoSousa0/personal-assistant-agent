-- Migration 040: whether an obligation is a task the owner created is stored once, written once,
-- and read once by every chat erasure (DR1a-2).
--
-- Migration 037 inlined the rule "non-empty evidence, and every reference's `provider_id` GLOBs
-- `owner_command:task:*`" into three erasure triggers, and 038 copied it into a fourth. Each copy
-- re-scanned `evidence_json` on every erasure. The rule is now a column:
--
--   * `obligations.origin` is `owner` for a task the owner created and `source` for everything
--     else (extracted from a message, mixed evidence, no evidence, a reference without a provider
--     ID). It answers a different question from `obligation_steps.origin` (038: who added a step).
--   * The backfill below sets it once, with exactly 037's predicate; this is the last place that
--     predicate is written in SQL. Each updated row fires `context_obligations_update` (006), so
--     the context epoch of an owner with owner tasks moves once per such task.
--   * After that, `ObligationRepository` is the only writer: `insert` sets `origin` from
--     `is_owner_authored` (`pa.core.models`), and `update` refuses an evidence change that would
--     change it. The trigger `obligation_origin_is_fixed` refuses any change of the column itself.
--     A raw INSERT without the column gets `source`.
--   * The view `chat_erasable_obligations` holds the `source` rows: the obligations a chat
--     erasure may redact because model text can come from any message of their chat.
--
-- The four erasure triggers are recreated with their chat-wide clause reading the view. Every
-- other statement of their bodies is the one 037 and 038 created: the "cites the erased event"
-- clause (so erasing the owner-task event itself still redacts its task), the second statement of
-- 010 (cached run output of the chat's windows), and the action CASE of 011. So they select
-- exactly the rows they selected under 037 and 038. All of it runs in the migration transaction.

ALTER TABLE obligations ADD COLUMN origin TEXT NOT NULL DEFAULT 'source'
    CHECK (origin IN ('source', 'owner'));

UPDATE obligations SET origin = 'owner'
WHERE json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS (
    SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
    WHERE NOT (coalesce(json_extract(evidence.value, '$.provider_id'), '')
        GLOB 'owner_command:task:*')
);

CREATE TRIGGER obligation_origin_is_fixed BEFORE UPDATE OF origin ON obligations
WHEN NEW.origin IS NOT OLD.origin
BEGIN
    SELECT RAISE(ABORT, 'obligation origin is fixed');
END;

CREATE VIEW chat_erasable_obligations AS
SELECT owner_id, obligation_id, revision, connection_id, resource_id
FROM obligations
WHERE origin = 'source';

DROP TRIGGER erase_obligation_and_run_text;
DROP TRIGGER record_obligation_redaction;
DROP TRIGGER erase_action_payloads;
DROP TRIGGER erase_obligation_step_labels;

CREATE TRIGGER erase_obligation_and_run_text AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    -- Conservative: model text (title, label, next action) can come from any message of the chat,
    -- including a lead-in the obligation does not cite, so every obligation from that chat is
    -- redacted, plus any obligation elsewhere that cites the event.
    UPDATE obligations
    SET title = 'Source erased',
        due_json = json_set(due_json, '$.label', json('null')),
        next_action = NULL
    WHERE owner_id = NEW.owner_id AND (
        obligation_id IN (
            -- Not an obligation the owner created (040): the view holds `origin = 'source'`.
            SELECT obligation_id FROM chat_erasable_obligations
            WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
                AND resource_id = NEW.resource_id
        )
        OR EXISTS (
            SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
            WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
        )
    );
    -- Conservative: any window of the same chat may have used this message as its trigger or
    -- its lead-in, so every cached output from that chat is dropped.
    UPDATE runs SET output_json = NULL
    WHERE owner_id = NEW.owner_id AND output_json IS NOT NULL AND window_id IN (
        SELECT window_id FROM conversation_windows
        WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
          AND resource_id = NEW.resource_id
    );
END;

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
        obligation_id IN (
            -- Not an obligation the owner created (040): the view holds `origin = 'source'`.
            SELECT obligation_id FROM chat_erasable_obligations
            WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
                AND resource_id = NEW.resource_id
        )
        OR EXISTS (
            SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
            WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
        )
    );
END;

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
                obligation_id IN (
                    -- Not an obligation the owner created (040): the view holds
                    -- `origin = 'source'`.
                    SELECT obligation_id FROM chat_erasable_obligations
                    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
                        AND resource_id = NEW.resource_id
                )
                OR EXISTS (
                    SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                    WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
                )
            )
        )
    );
END;

CREATE TRIGGER erase_obligation_step_labels AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    -- Same selection as 040's erase_obligation_and_run_text.
    UPDATE obligation_steps
    SET label = 'Source erased'
    WHERE owner_id = NEW.owner_id AND kind = 'custom' AND label <> 'Source erased'
      AND obligation_id IN (
        SELECT obligation_id FROM obligations
        WHERE owner_id = NEW.owner_id AND (
            obligation_id IN (
                -- Not an obligation the owner created (040): the view holds `origin = 'source'`.
                SELECT obligation_id FROM chat_erasable_obligations
                WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
                    AND resource_id = NEW.resource_id
            )
            OR EXISTS (
                SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
            )
        )
    );
END;
