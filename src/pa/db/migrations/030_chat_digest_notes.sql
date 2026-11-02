-- Migration 030: owner notes learn the chat digest (D3.21, AD-31 clarification of 2 November).
--
-- The digest step reads a processed chat window and keeps the information in it (people, plans,
-- preferences, facts about the owner) as short typed lines, so the raw chat text can be dropped.
-- Those lines are owner notes of kind `info` written by code with source `chat_digest`; like every
-- note derived from a message they list their source events and go when one of them is erased
-- (migration 029). Only the two CHECKs change: SQLite cannot alter a CHECK in place, so
-- `owner_notes` and `owner_note_history` are rebuilt with their rows, and the index and trigger
-- that died with the old tables are created again unchanged. Nothing references either table.
--
-- Two triggers on `source_events` (migration 029) name both tables, and SQLite refuses to drop a
-- table a trigger names, so they are dropped first and created again, unchanged, at the end.

DROP TRIGGER erase_owner_notes_on_event_erasure;
DROP TRIGGER erase_owner_notes_on_retraction;

CREATE TABLE owner_notes_v2 (
    owner_id     TEXT NOT NULL REFERENCES owners (owner_id),
    note_id      TEXT NOT NULL CHECK (note_id <> ''),
    kind         TEXT NOT NULL CHECK (kind IN ('note', 'profile', 'info')),
    key          TEXT CHECK (key IS NULL OR (length(key) BETWEEN 1 AND 64 AND key = lower(key)
                                             AND instr(key, ' ') = 0)),
    text         TEXT NOT NULL
        CHECK (length(text) BETWEEN 1 AND 300 AND instr(text, char(10)) = 0
               AND instr(text, char(13)) = 0 AND instr(text, char(0)) = 0),
    source       TEXT NOT NULL
        CHECK (source IN ('owner_stated', 'model_from_message', 'chat_digest')),
    turn_id      TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    created_at   TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    updated_at   TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    last_used_at TEXT NOT NULL CHECK (last_used_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, note_id),
    -- Digest lines are untrusted third-party content and nothing else may claim that kind.
    CHECK (kind <> 'info' OR source = 'chat_digest')
);
INSERT INTO owner_notes_v2 (rowid, owner_id, note_id, kind, key, text, source, turn_id,
    created_at, updated_at, last_used_at)
SELECT rowid, owner_id, note_id, kind, key, text, source, turn_id, created_at, updated_at,
    last_used_at
FROM owner_notes ORDER BY rowid;
DROP TABLE owner_notes;
ALTER TABLE owner_notes_v2 RENAME TO owner_notes;
CREATE UNIQUE INDEX owner_notes_key ON owner_notes (owner_id, kind, key) WHERE key IS NOT NULL;
CREATE INDEX owner_notes_use ON owner_notes (owner_id, kind, last_used_at);

CREATE TRIGGER erase_cited_replies_on_note_removal AFTER DELETE ON owner_notes BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND j.value = 'note:' || OLD.note_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'note:' || OLD.note_id);
END;

CREATE TABLE owner_note_history_v2 (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    TEXT NOT NULL REFERENCES owners (owner_id),
    note_id     TEXT NOT NULL,
    op          TEXT NOT NULL CHECK (op IN ('save', 'update', 'forget', 'evict', 'erase')),
    kind        TEXT NOT NULL CHECK (kind IN ('note', 'profile', 'info')),
    before_text TEXT,
    after_text  TEXT,
    at          TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    turn_id     TEXT NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128)
);
INSERT INTO owner_note_history_v2 (seq, owner_id, note_id, op, kind, before_text, after_text,
    at, turn_id)
SELECT seq, owner_id, note_id, op, kind, before_text, after_text, at, turn_id
FROM owner_note_history ORDER BY seq;
DROP TABLE owner_note_history;
ALTER TABLE owner_note_history_v2 RENAME TO owner_note_history;
CREATE INDEX owner_note_history_note ON owner_note_history (owner_id, note_id, seq);

CREATE TRIGGER erase_owner_notes_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE owner_note_history SET before_text = NULL, after_text = NULL
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text, at,
        turn_id)
    SELECT n.owner_id, n.note_id, 'erase', n.kind, NULL, NULL,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        n.turn_id
    FROM owner_notes AS n
    WHERE n.owner_id = NEW.owner_id AND n.note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_notes
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_note_derivations
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT d.note_id FROM owner_note_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;
CREATE TRIGGER erase_owner_notes_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE owner_note_history SET before_text = NULL, after_text = NULL
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text, at,
        turn_id)
    SELECT n.owner_id, n.note_id, 'erase', n.kind, NULL, NULL,
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z',
        n.turn_id
    FROM owner_notes AS n
    WHERE n.owner_id = NEW.owner_id AND n.note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_notes
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT note_id FROM owner_note_derivations
        WHERE owner_id = NEW.owner_id AND source_ref = 'event:' || NEW.event_id);
    DELETE FROM owner_note_derivations
    WHERE owner_id = NEW.owner_id AND note_id IN (
        SELECT d.note_id FROM owner_note_derivations AS d
        WHERE d.owner_id = NEW.owner_id AND d.source_ref = 'event:' || NEW.event_id);
END;
