-- Migration 043 (audit finding 5): the text a retention pass dropped, or that belongs to an excluded
-- chat, must not come back when a new message with the same words arrives.
--
-- A body is stored once per content hash. Its insert trigger (005) copies the text back into the
-- search tables for every retained event with that hash, and the chunk catch-up indexes every
-- retained event that has a body and no chunks, so an old dropped message became searchable again
-- as soon as the same words were stored for a new one.
--
-- `source_events.body_ref` (read nowhere else; raw inserts leave it NULL, which still owns its text) now says whether the event still owns its
-- text: retention sets it to 'dropped' when it drops the text or keeps a chat's chunks away. The
-- whole-message projection skips such an event, and so do the chunk queries (in code). The body
-- insert trigger selects from this view, so it skips them too.

DROP VIEW retrieval_eligible;
CREATE VIEW retrieval_eligible AS
SELECT e.seq AS event_seq, e.owner_id, e.content_hash, b.body
FROM source_events e
JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id
JOIN source_bodies b ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash
WHERE e.retention = 'retained' AND c.state = 'active'
    AND e.body_ref IS NOT 'dropped'
    AND c.generation = e.connection_generation
    AND c.provider_principal = e.provider_principal
    AND length(b.body) BETWEEN 1 AND 16384
    AND length(CAST(b.body AS BLOB)) <= 65536 AND instr(b.body, char(0)) = 0
    AND NOT EXISTS (SELECT 1 FROM source_retractions r
                    WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id);

-- Texts dropped before this migration: a retained message with no body row dropped its text.
UPDATE source_events SET body_ref = 'dropped'
WHERE retention = 'retained' AND event_kind <> 'delete' AND body_ref IS NOT 'dropped'
    AND NOT EXISTS (SELECT 1 FROM source_bodies b
                    WHERE b.owner_id = source_events.owner_id
                      AND b.content_hash = source_events.content_hash);
