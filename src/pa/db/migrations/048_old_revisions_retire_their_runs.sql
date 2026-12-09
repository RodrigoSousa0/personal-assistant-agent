-- Migration 048 (AUDIT6): a change to a task retires the finished runs of its older revisions.
--
-- 047 stopped the owner's context epoch from wiping finished preparation runs, so an unrelated
-- message no longer loses a task's flight options. A change to the task itself (a correction, a
-- cancel, a close) used to retire its output through that same epoch; without it the old
-- revision's model text outlived a cancelled task. A run's request key names its task revision
-- (`prep-<id>-r<rev>-a<n>`, `pa.agents.handoff.request_key`) and only the current revision's run
-- is read, so a new revision sets aside the runs of the revision it replaces, of that task alone:
-- found by that key (the `-a` after the revision keeps revision 1 from matching revision 10) or by
-- the preparation published from the run, which records its task, revision and key (the run's key
-- after `specialist:`, `pa.agents.runtime`).

CREATE TRIGGER retire_specialist_runs_of_old_revisions
AFTER UPDATE OF revision ON obligations
WHEN NEW.revision IS NOT OLD.revision
BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=OLD.owner_id AND state='completed'
    AND (
        substr(request_key, 1, length('prep-' || OLD.obligation_id || '-r' || OLD.revision || '-a'))
            = 'prep-' || OLD.obligation_id || '-r' || OLD.revision || '-a'
        OR request_key IN (
            SELECT substr(p.request_key, length('specialist:') + 1) FROM preparations p
            WHERE p.owner_id=OLD.owner_id AND p.obligation_id=OLD.obligation_id
            AND p.obligation_revision=OLD.revision AND p.request_key GLOB 'specialist:*'
        )
    );
END;

-- A correction of a fact John held (a new revision of its slot) retires the finished runs that
-- pinned the fact it replaces: a run records each fact it was prepared from by id
-- (`PreparationRequest.fact_pins`). A brand-new fact (revision 1) replaces nothing and keeps them.
CREATE TRIGGER retire_specialist_runs_of_corrected_facts
AFTER INSERT ON fact_changes
WHEN NEW.revision > 1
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
