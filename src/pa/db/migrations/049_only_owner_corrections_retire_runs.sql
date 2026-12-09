-- Migration 049 (AUDIT6): only an owner's correction that changes a value retires the runs built on
-- the old one.
--
-- 048 retired every finished run that pinned a fact whenever its slot got a new revision. Some
-- slots are one per owner (a task kind's date, the travel destination) and a source re-asserts
-- them with each new dated message, often with the same value; an unrelated message then emptied
-- the flagship's flight screen for good, because an unchanged task revision is not prepared again.
-- The D5 acceptance asks for an explicit correction: the owner's authority and a different value
-- than the revision before. A source's revision, or the same value again, keeps the runs.

DROP TRIGGER retire_specialist_runs_of_corrected_facts;
CREATE TRIGGER retire_specialist_runs_of_corrected_facts
AFTER INSERT ON fact_changes
WHEN NEW.revision > 1
    AND json_extract(NEW.payload_json, '$.authority') = 'owner'
    AND json_extract(NEW.payload_json, '$.value') IS NOT (
        SELECT json_extract(f.payload_json, '$.value') FROM fact_changes f
        WHERE f.owner_id=NEW.owner_id AND f.subject_id=NEW.subject_id
        AND f.predicate=NEW.predicate AND f.revision=NEW.revision - 1
    )
BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed'
    AND EXISTS (
        SELECT 1 FROM json_tree(specialist_runs.output_json) j
        WHERE j.key = 'fact_id' AND j.value IN (
            SELECT f.fact_id FROM fact_changes f
            WHERE f.owner_id=NEW.owner_id AND f.subject_id=NEW.subject_id
            AND f.predicate=NEW.predicate AND f.revision < NEW.revision
        )
    );
END;
