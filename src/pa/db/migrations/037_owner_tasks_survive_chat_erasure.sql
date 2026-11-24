-- Migration 037: a task the owner created survives `/forget chat` (DR1a, deep review F1).
--
-- `create_owner_authored` (D4.12) stores the owner's task with the control chat's connection and
-- chat, the same pair the conversation messages use. The chat-wide clause of the three erasure
-- triggers below (migrations 010 and 011) therefore reached every owner task as soon as one chat
-- message was erased: `/forget chat` renamed it "Source erased", recorded a redaction and
-- cancelled its pending actions, while its own text stayed stored in its owner-task event, which
-- `/forget chat` does not erase.
--
-- The chat-wide clause exists because model text can come from any message of a chat, including
-- a lead-in the obligation does not cite. An owner task holds no model text: its title is the
-- owner's own words, stored once as its owner-command event, and its due is code's. So the clause
-- now skips an owner-authored obligation, defined as `is_owner_authored` in
-- `pa.obligations.service` defines it: its evidence is non-empty and every reference's
-- `provider_id` starts with `owner_command:task:`, a prefix only `create_owner_authored` can
-- write. The prefix is tested with GLOB, in which none of its characters is a wildcard; LIKE
-- would read `_` as any character and ignore case. A reference without a provider ID is not the
-- owner's, so its obligation is not protected.
--
-- Mixed evidence (an owner-task reference next to a chat message) is not owner-authored and is
-- redacted as before. The clause "an obligation that cites the erased event" applies to every
-- obligation, unchanged, so erasing the owner-task event itself (forgetting the connection, or
-- erasing that event) still redacts its task. Apart from the chat-wide clause, the three bodies
-- are the ones migrations 010 and 011 created.

DROP TRIGGER erase_obligation_and_run_text;
DROP TRIGGER record_obligation_redaction;
DROP TRIGGER erase_action_payloads;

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
        (connection_id = NEW.connection_id AND resource_id = NEW.resource_id
            -- Not an obligation the owner created (037): its evidence is only owner-task events.
            AND NOT (json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS (
                SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                WHERE NOT (coalesce(json_extract(evidence.value, '$.provider_id'), '')
                    GLOB 'owner_command:task:*')
            )))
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
        (connection_id = NEW.connection_id AND resource_id = NEW.resource_id
            -- Not an obligation the owner created (037): its evidence is only owner-task events.
            AND NOT (json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS (
                SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                WHERE NOT (coalesce(json_extract(evidence.value, '$.provider_id'), '')
                    GLOB 'owner_command:task:*')
            )))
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
                (connection_id = NEW.connection_id AND resource_id = NEW.resource_id
                    -- Not an obligation the owner created (037): its evidence is only owner-task
                    -- events.
                    AND NOT (json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS (
                        SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                        WHERE NOT (coalesce(json_extract(evidence.value, '$.provider_id'), '')
                            GLOB 'owner_command:task:*')
                    )))
                OR EXISTS (
                    SELECT 1 FROM json_each(obligations.evidence_json) AS evidence
                    WHERE json_extract(evidence.value, '$.source_event_id') = NEW.event_id
                )
            )
        )
    );
END;
