-- Migration 034: the owner can turn a chat skill off without deleting it (D11.7g, AD-30 5.1).
--
-- `disabled_at` is NULL while the skill is on, and a timestamp while the owner has it off. A
-- disabled skill stays in the table (its text, history and derivations are untouched) but leaves
-- the chat pack's skill index and cannot be read by the `skill` tool. Turning it off and on again
-- is not a change to the skill's text, so it writes no history row and the history CHECK stays as
-- it is. Every existing row reads as on, and the erasure triggers of migration 029 still delete
-- the row whole, whatever this column holds.

ALTER TABLE chat_skills ADD COLUMN disabled_at TEXT
    CHECK (disabled_at IS NULL OR disabled_at GLOB '????-??-??T??:??:??.??????Z');
