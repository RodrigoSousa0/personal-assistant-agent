-- Migration 044 (audit 2, finding 5): forgetting a connection deletes a text that only dropped
-- events still share. Retention marks an event whose text it dropped with body_ref = 'dropped'
-- (043); such an event does not own the text, and the erasure preview and retention already skip
-- it. The trigger kept the body for it, so the preview promised a deletion that never happened.

DROP TRIGGER forget_connection_sources;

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
          AND kept.body_ref IS NOT 'dropped'
    );
END;
