-- Migration 045 (audit 4, finding 11): a stored reply keeps the text of a message whose text was
-- dropped. Retention's 7-day drop only sets source_events.body_ref = 'dropped' (043); the triggers
-- that blank the replies citing an event fire on retention = 'erased' or a retraction (025, 029,
-- 039), so the reply, which may quote the message, stayed in conversation_turns and was replayed.
-- This trigger does for a dropped text what 041's event-erasure trigger does for an erased event:
-- the reply is blanked and an unsent answer notice is cancelled. Replies of texts dropped before
-- this migration are blanked once below.

CREATE TRIGGER erase_cited_replies_on_text_drop AFTER UPDATE OF body_ref ON source_events
WHEN NEW.body_ref = 'dropped' AND OLD.body_ref IS NOT 'dropped'
BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template = 'owner_answer'
      )
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = NEW.owner_id AND t.role = 'assistant'
                    AND j.value = 'event:' || NEW.event_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'event:' || NEW.event_id);
END;

-- Texts dropped before this migration.
UPDATE actions
SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
        THEN 'cancelled' ELSE state END,
    payload_json = NULL, preview = NULL, redacted = 1
WHERE action_id IN (SELECT action_id FROM unsent_owner_notices WHERE template = 'owner_answer')
  AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j, source_events e
              WHERE t.owner_id = actions.owner_id AND t.role = 'assistant'
                AND e.owner_id = t.owner_id AND e.body_ref = 'dropped'
                AND j.value = 'event:' || e.event_id);
UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
    plan_json = '{"outcome":"erased"}'
WHERE role = 'assistant' AND cited_json IS NOT NULL
  AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j, source_events e
              WHERE e.owner_id = conversation_turns.owner_id AND e.body_ref = 'dropped'
                AND j.value = 'event:' || e.event_id);
