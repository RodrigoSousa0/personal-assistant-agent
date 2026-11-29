-- Migration 041: two erasure rules that lived only inside trigger bodies are now views, so the
-- forget preview of H5a can count exactly what the triggers will change (H5a part A, decision D1).
--
-- * `unsent_owner_notices`: the owner notices an erasure may still stop. A `notify_owner` action
--   that is not redacted and not yet handed to the channel (`proposed`, `awaiting_approval`,
--   `ready`, `known_not_sent`), with its template. Thirteen triggers spelled this set inline: the
--   four answer triggers of 025, 028's site removal, 030's note removal, 033's MCP server removal
--   (all `owner_answer`, each still gated by its own unchanged `cited_json` EXISTS), 032's
--   briefing notices (`briefing`, `briefing_item`) and 039's five command-reply triggers
--   (`owner_reply`).
-- * `memory_page_eligible_sources`: the sources of a memory page that retrieval may still use
--   (`retrieval_eligible`). 007's two page triggers erase a page only when none is left. The view
--   selects no body column.
--
-- Each of those 15 triggers is dropped and created again with that one clause reading its view.
-- `action_id` is unique in `actions`, so `owner_id = X AND action_id IN (SELECT action_id FROM
-- unsent_owner_notices WHERE owner_id = X AND template ...)` picks the rows the inline WHERE
-- picked. The SET clauses, the CASE that keeps settled states, every reply-blanking statement and
-- every other statement are the text a database at 040 holds.
--
-- Firing order (H5a decision F1). SQLite fires the triggers of one event newest first, so
-- recreating a trigger moves it ahead of every trigger it leaves alone. The 15 are created again
-- in their original creation order, and 040's four (`erase_obligation_and_run_text`,
-- `record_obligation_redaction`, `erase_action_payloads`, `erase_obligation_step_labels`) are
-- dropped and created last, byte for byte as 040 wrote them, so they stay the newest. That keeps
-- today's outcome where order matters: `erase_action_payloads` redacts a `known_not_sent` notice
-- whose evidence cites the erased event (or whose obligation is reached) and keeps its state, and
-- the notice triggers then skip it because it is redacted. Every recreated pair keeps its relative
-- order. The pairs that flip are a recreated trigger against an older one left alone: they write
-- different tables, or reach the same end in either order (a page trigger sets `erased` from any
-- state, and each reply trigger cancels the unsent answers before it blanks a reply). The
-- integration test of this migration runs the same erasures on twin databases at 040 and 041 and
-- compares every table.
--
-- No owner-task rule is spelled here: 040's four read `chat_erasable_obligations` as before. All of
-- it runs in the one migration transaction.

CREATE VIEW unsent_owner_notices AS
SELECT owner_id, action_id,
    json_extract(payload_json, '$.arguments.template') AS template
FROM actions
WHERE redacted = 0 AND capability = 'notify_owner'
    AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent');

CREATE VIEW memory_page_eligible_sources AS
SELECT p.owner_id, p.page_id, e.event_id
FROM memory_page_sources p
JOIN source_events e ON e.owner_id = p.owner_id AND e.event_id = p.source_event_id
JOIN retrieval_eligible r ON r.owner_id = e.owner_id AND r.event_seq = e.seq;

DROP TRIGGER erase_memory_pages;
DROP TRIGGER forget_connection_pages;
DROP TRIGGER erase_cited_replies_on_event_erasure;
DROP TRIGGER erase_cited_replies_on_retraction;
DROP TRIGGER erase_cited_replies_on_obligation_redaction;
DROP TRIGGER erase_cited_replies_on_fact_erasure;
DROP TRIGGER erase_web_site_replies;
DROP TRIGGER erase_cited_replies_on_note_removal;
DROP TRIGGER erase_unsent_briefing_notices;
DROP TRIGGER erase_mcp_server_replies;
DROP TRIGGER erase_unsent_owner_replies_on_event_erasure;
DROP TRIGGER erase_unsent_owner_replies_on_retraction;
DROP TRIGGER erase_unsent_owner_replies_on_obligation_redaction;
DROP TRIGGER erase_unsent_owner_replies_on_fact_erasure;
DROP TRIGGER erase_unsent_owner_replies_on_note_removal;
DROP TRIGGER erase_obligation_and_run_text;
DROP TRIGGER record_obligation_redaction;
DROP TRIGGER erase_action_payloads;
DROP TRIGGER erase_obligation_step_labels;

CREATE TRIGGER erase_memory_pages AFTER UPDATE OF retention ON source_events
WHEN NEW.retention='erased' BEGIN
    UPDATE memory_pages SET state='erased',page_json=NULL
    WHERE owner_id=NEW.owner_id AND page_id IN (
        SELECT page_id FROM memory_page_sources
        WHERE owner_id=NEW.owner_id AND source_event_id=NEW.event_id
    ) AND NOT EXISTS (
        SELECT 1 FROM memory_page_eligible_sources s
        WHERE s.owner_id = memory_pages.owner_id AND s.page_id = memory_pages.page_id
    );
END;

CREATE TRIGGER forget_connection_pages AFTER UPDATE OF state ON connections
WHEN NEW.state='forgotten' BEGIN
    UPDATE memory_pages SET state='erased',page_json=NULL
    WHERE owner_id=NEW.owner_id AND page_id IN (
        SELECT p.page_id FROM memory_page_sources p JOIN source_events e
        ON e.owner_id=p.owner_id AND e.event_id=p.source_event_id
        WHERE e.owner_id=NEW.owner_id AND e.connection_id=NEW.connection_id
    ) AND NOT EXISTS (
        SELECT 1 FROM memory_page_eligible_sources s
        WHERE s.owner_id = memory_pages.owner_id AND s.page_id = memory_pages.page_id
    );
END;

CREATE TRIGGER erase_cited_replies_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased' BEGIN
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

CREATE TRIGGER erase_cited_replies_on_retraction AFTER INSERT ON source_retractions BEGIN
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

CREATE TRIGGER erase_cited_replies_on_obligation_redaction AFTER INSERT ON obligation_redactions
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
                    AND j.value = 'obligation:' || NEW.obligation_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'obligation:' || NEW.obligation_id);
END;

CREATE TRIGGER erase_cited_replies_on_fact_erasure AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1 AND OLD.erased = 0 BEGIN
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
                    AND j.value = 'fact:' || NEW.fact_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'fact:' || NEW.fact_id);
END;

CREATE TRIGGER erase_web_site_replies AFTER DELETE ON web_sites BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = OLD.owner_id AND template = 'owner_answer'
      )
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND substr(j.value, 1, length(OLD.host) + 11) = 'reference:' || OLD.host || '/');
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE substr(j.value, 1, length(OLD.host) + 11) = 'reference:' || OLD.host || '/');
END;

CREATE TRIGGER erase_cited_replies_on_note_removal AFTER DELETE ON owner_notes BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = OLD.owner_id AND template = 'owner_answer'
      )
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND j.value = 'note:' || OLD.note_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'note:' || OLD.note_id);
END;

CREATE TRIGGER erase_unsent_briefing_notices AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template IN ('briefing', 'briefing_item')
      );
END;

CREATE TRIGGER erase_mcp_server_replies AFTER DELETE ON mcp_servers BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = OLD.owner_id AND template = 'owner_answer'
      )
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND substr(j.value, 1, length(OLD.name) + 10) = 'mcp_call:' || OLD.name || ':');
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE substr(j.value, 1, length(OLD.name) + 10) = 'mcp_call:' || OLD.name || ':');
END;

CREATE TRIGGER erase_unsent_owner_replies_on_event_erasure
AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template = 'owner_reply'
      );
END;

CREATE TRIGGER erase_unsent_owner_replies_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template = 'owner_reply'
      );
END;

CREATE TRIGGER erase_unsent_owner_replies_on_obligation_redaction
AFTER INSERT ON obligation_redactions
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template = 'owner_reply'
      );
END;

CREATE TRIGGER erase_unsent_owner_replies_on_fact_erasure AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1 AND OLD.erased = 0
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = NEW.owner_id AND template = 'owner_reply'
      );
END;

CREATE TRIGGER erase_unsent_owner_replies_on_note_removal AFTER DELETE ON owner_notes
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND action_id IN (
        SELECT action_id FROM unsent_owner_notices
        WHERE owner_id = OLD.owner_id AND template = 'owner_reply'
      );
END;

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
