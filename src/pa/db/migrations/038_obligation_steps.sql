-- Migration 038: the steps of an obligation (AD-37, tasks v2).
--
-- A step is one typed stage on the way to an obligation's closure ("check the calendar", "book",
-- "confirm"). Steps come from a code template per obligation kind, from the planner role (typed
-- kinds only, never text) or from the owner (a custom step in the owner's own words). A step never
-- creates a job, a schedule, an effect or an approval, and its state never closes the obligation.
--
-- Invariants held here, not only in code:
--   * only a custom step has a label, and only the owner writes a custom step, so no model or
--     template text is ever stored in a step;
--   * one step per typed kind per obligation (the partial unique index), so a planner answer
--     that repeats a kind, or a template applied twice, adds nothing;
--   * at most 20 steps per obligation (ordinal 1 to 20, unique per obligation);
--   * a step's own `revision` is its compare-and-set counter; changing a step does not touch
--     the obligation's revision.
--
-- Erasure follows the obligation's own path: the obligation row stays and its derived text is
-- redacted. Here that text is a custom step's label, redacted to the words migration 010 leaves in
-- the title, for exactly the obligations whose title is redacted: the selection of 037's
-- `erase_obligation_and_run_text` (the erased event's chat, except an obligation the owner created,
-- plus any obligation citing the erased event), in the same erasure transaction. Typed steps hold
-- no text and are kept. Like the title, the redaction moves no revision; `obligation_redactions`
-- (011, 037) already records it. A later migration that changes that selection changes this
-- trigger with it.
--
-- `ON DELETE CASCADE`: if an obligation is ever deleted, its steps go with it. Nothing deletes an
-- obligation today. A later migration that rebuilds `obligations` must set the steps aside first,
-- as 026 did for the chunk vectors, or the cascade empties this table.

CREATE TABLE obligation_steps (
    step_id             TEXT PRIMARY KEY CHECK (step_id <> ''),
    owner_id            TEXT NOT NULL REFERENCES owners (owner_id),
    obligation_id       TEXT NOT NULL,
    ordinal             INTEGER NOT NULL CHECK (ordinal BETWEEN 1 AND 20),
    kind                TEXT NOT NULL CHECK (kind IN ('check_calendar', 'research', 'decide',
        'book', 'pay', 'submit', 'reply', 'confirm', 'custom')),
    label               TEXT CHECK (label IS NULL OR length(label) BETWEEN 1 AND 120),
    due_offset_days     INTEGER CHECK (due_offset_days IS NULL
        OR due_offset_days BETWEEN -60 AND 0),
    state               TEXT NOT NULL CHECK (state IN ('todo', 'done', 'skipped')),
    origin              TEXT NOT NULL CHECK (origin IN ('template', 'planner', 'owner')),
    obligation_revision INTEGER NOT NULL CHECK (obligation_revision >= 1),
    revision            INTEGER NOT NULL CHECK (revision >= 1),
    created_at          TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at          TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK ((kind = 'custom') = (label IS NOT NULL)),
    CHECK (kind <> 'custom' OR origin = 'owner'),
    CHECK (updated_at >= created_at),
    UNIQUE (owner_id, step_id),
    UNIQUE (owner_id, obligation_id, ordinal),
    FOREIGN KEY (owner_id, obligation_id) REFERENCES obligations (owner_id, obligation_id)
        ON DELETE CASCADE
);

CREATE UNIQUE INDEX obligation_steps_one_per_kind
    ON obligation_steps (owner_id, obligation_id, kind) WHERE kind <> 'custom';

CREATE TRIGGER erase_obligation_step_labels AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    -- Same selection as 037's erase_obligation_and_run_text.
    UPDATE obligation_steps
    SET label = 'Source erased'
    WHERE owner_id = NEW.owner_id AND kind = 'custom' AND label <> 'Source erased'
      AND obligation_id IN (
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
    );
END;
