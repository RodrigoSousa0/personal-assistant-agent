-- 036: scrub the text that owner-memory history kept after an eviction or a skill removal (D4.19e,
-- OD-3). History keeps who, when and the operation, never the text. Data only, no DDL, and
-- idempotent: a second run finds nothing left to blank. It cannot be undone, which is the intent;
-- the owner makes a backup before the first start on this version.

-- An evicted note: the evict row held its text, and so did the rows that wrote it. A note that
-- was evicted and is not in the list is gone for good, so all of its rows lose the text.
UPDATE owner_note_history SET before_text = NULL, after_text = NULL
 WHERE (before_text IS NOT NULL OR after_text IS NOT NULL)
   AND (op = 'evict'
        OR (note_id IN (SELECT note_id FROM owner_note_history WHERE op = 'evict')
            AND note_id NOT IN (SELECT note_id FROM owner_notes)));

-- A chat skill the owner removed and that has not come back under the same skill ID: every row of
-- its history, the text before and after each change.
UPDATE chat_skill_history
   SET before_description = NULL, before_body = NULL, after_description = NULL, after_body = NULL
 WHERE skill_id IN (SELECT skill_id FROM chat_skill_history WHERE op = 'remove')
   AND skill_id NOT IN (SELECT skill_id FROM chat_skills)
   AND (before_description IS NOT NULL OR before_body IS NOT NULL
        OR after_description IS NOT NULL OR after_body IS NOT NULL);
