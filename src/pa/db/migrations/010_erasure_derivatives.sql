-- Migration 010: erasure reaches obligation text and cached model output, and forgetting a
-- connection erases its sources (whole-project audit, 25 October 2026; plan 7 item 5, 24.7).
--
-- Migrations 004 and 007 purge facts, aliases, pages and preparations when a source is erased.
-- Two derivatives were missed: an obligation keeps the model's title and the quoted due label,
-- and a completed run keeps its validated output (quotes and title) for replay. Both are now
-- cleared inside the same erasure transaction. The obligation itself stays: it is the owner's
-- responsibility and its history; only text derived from erased content goes. A cached run
-- without output is re-triaged from the remaining (non-erased) messages if it is ever needed.
--
-- Forget used to change only the connection state, leaving every event retained and its text
-- readable. It now erases the connection's events and their unshared bodies, so every
-- per-event erasure trigger (004, 007 and this file) fires as well.
--
-- The evidence index also deletes securely from now on; connections set PRAGMA secure_delete
-- (see pa.db.connection), so erased text does not stay readable in freed database pages.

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
        (connection_id = NEW.connection_id AND resource_id = NEW.resource_id)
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

CREATE TRIGGER forget_connection_sources AFTER UPDATE OF state ON connections
WHEN NEW.state = 'forgotten' AND OLD.state <> 'forgotten'
BEGIN
    UPDATE source_events SET retention = 'erased'
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id
      AND retention <> 'erased';
    DELETE FROM source_bodies
    WHERE owner_id = NEW.owner_id AND NOT EXISTS (
        SELECT 1 FROM source_events AS kept
        WHERE kept.owner_id = source_bodies.owner_id
          AND kept.content_hash = source_bodies.content_hash
          AND kept.retention = 'retained'
    );
END;

INSERT INTO evidence_fts(evidence_fts, rank) VALUES ('secure-delete', 1);
-- Merge index segments now, so entries deleted before this migration do not linger in old
-- segments. Freed pages written before secure_delete was on need one VACUUM after upgrading an
-- existing database (VACUUM cannot run inside the migration transaction).
INSERT INTO evidence_fts(evidence_fts) VALUES ('optimize');
