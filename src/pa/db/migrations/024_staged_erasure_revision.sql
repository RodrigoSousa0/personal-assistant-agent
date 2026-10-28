-- Migration 024: erase every staged copy of an erased revision (D3.16, finding 1 of the T1
-- simulation).
--
-- Migration 014 limited the delete to staged rows with the erased event's own content hash
-- AND its identity. A provider can deliver a conflicting rewrite of the same revision (same
-- connection, object and revision, different text, so a different hash). The sync breaker keeps
-- such a batch COMPLETE with its text staged, and the hash condition left that rewrite readable
-- after the owner erased the revision. The identity (connection, provider object, revision) is
-- what 014's comment promised and is enough by itself: another message with the same text has
-- another identity and still stays in its batch.

DROP TRIGGER erase_staged_copies;

CREATE TRIGGER erase_staged_copies AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM sync_staged_events
    WHERE owner_id = NEW.owner_id
      AND json_extract(event_json, '$.connection_id') = NEW.connection_id
      AND json_extract(event_json, '$.provider_id') = NEW.provider_id
      AND json_extract(event_json, '$.revision') = NEW.revision;
END;
