-- Migration 014: erase staged copies by event identity, not by text (D3.1 review).
--
-- Migration 013 deleted every staged row of the owner that shared the erased event's content
-- hash. Two different messages with the same text ("ok") share a hash, so erasing one silently
-- dropped the other from a waiting batch, and the cursor then advanced past it. Text shared by
-- another message is kept, as source_bodies already does; only staged copies of the erased
-- revision itself (same connection, provider object and revision) are removed.

DROP TRIGGER erase_staged_copies;

CREATE TRIGGER erase_staged_copies AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM sync_staged_events
    WHERE owner_id = NEW.owner_id AND content_hash = NEW.content_hash
      AND json_extract(event_json, '$.connection_id') = NEW.connection_id
      AND json_extract(event_json, '$.provider_id') = NEW.provider_id
      AND json_extract(event_json, '$.revision') = NEW.revision;
END;
