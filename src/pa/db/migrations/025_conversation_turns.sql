-- Migration 025: the owner's conversation with John AI in the control chat (D4.11).
--
-- One row per turn. An 'owner' turn is a message the owner typed in the control chat; it points
-- at the owner-command source event that holds the same text as evidence (the path /correct
-- uses), so a fact the owner states can cite it and erasing that event erases the turn. An
-- 'assistant' turn is John's reply, linked to the owner turn it answers. A reply is model output,
-- never evidence: `cited_json` lists the evidence it was built from, `plan_json` the code-built
-- context plan a follow-up may inherit. Neither is ever source support for a fact.
--
-- Only owner turns are indexed for search (`conversation_turns_fts`): a past reply is shown next
-- to the owner message it answered, but never retrieved on its own, so John's words do not
-- come back as if the owner had said them. The index is a disposable copy; erasing a source
-- event removes the owner turn, its reply (ON DELETE CASCADE) and the index entries together.
-- Sessions (`session_id`) only group turns for the "recent turns" block; /new starts a new one and
-- every earlier turn stays retrievable. The newest row of `conversation_sessions` is the current
-- session, so a /new survives a restart before the next message arrives. A session row carries no
-- text (a random id and a time), so erasing the conversation leaves it.

CREATE TABLE conversation_sessions (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id   TEXT NOT NULL REFERENCES owners (owner_id),
    session_id TEXT NOT NULL CHECK (session_id <> ''),
    started_at TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, session_id)
);

CREATE TABLE conversation_turns (
    seq                 INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id            TEXT NOT NULL REFERENCES owners (owner_id),
    session_id          TEXT NOT NULL CHECK (session_id <> ''),
    role                TEXT NOT NULL CHECK (role IN ('owner', 'assistant')),
    text                TEXT NOT NULL
        CHECK (length(text) BETWEEN 1 AND 4096 AND instr(text, char(0)) = 0),
    event_id            TEXT,
    provider_message_id TEXT CHECK (provider_message_id IS NULL OR provider_message_id <> ''),
    reply_to_seq        INTEGER REFERENCES conversation_turns (seq) ON DELETE CASCADE,
    cited_json          TEXT CHECK (cited_json IS NULL OR json_valid(cited_json)),
    plan_json           TEXT CHECK (plan_json IS NULL OR json_valid(plan_json)),
    created_at          TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK ((role = 'owner') = (event_id IS NOT NULL)),
    CHECK ((role = 'assistant') = (reply_to_seq IS NOT NULL)),
    CHECK (role = 'assistant' OR (cited_json IS NULL AND plan_json IS NULL)),
    UNIQUE (owner_id, event_id),
    UNIQUE (reply_to_seq),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id),
    FOREIGN KEY (owner_id, session_id) REFERENCES conversation_sessions (owner_id, session_id)
);
CREATE INDEX conversation_turns_owner_session ON conversation_turns (owner_id, session_id, seq);
CREATE INDEX conversation_turns_owner_seq ON conversation_turns (owner_id, seq);

CREATE VIRTUAL TABLE conversation_turns_fts USING fts5(
    text, content='conversation_turns', content_rowid='seq', tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER conversation_turns_fts_insert AFTER INSERT ON conversation_turns
WHEN NEW.role = 'owner' BEGIN
    INSERT INTO conversation_turns_fts (rowid, text) VALUES (NEW.seq, NEW.text);
END;
CREATE TRIGGER conversation_turns_fts_delete AFTER DELETE ON conversation_turns
WHEN OLD.role = 'owner' BEGIN
    INSERT INTO conversation_turns_fts (conversation_turns_fts, rowid, text)
        VALUES ('delete', OLD.seq, OLD.text);
END;

-- Erase by event identity, not by text: the turn names the event it was stored with. The reply
-- goes with it through the foreign key.
CREATE TRIGGER erase_conversation_turns AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased' BEGIN
    DELETE FROM conversation_turns WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id;
END;

-- John's reply is model output built from evidence. When a source it cited is erased or
-- retracted (any connector: a WhatsApp or Gmail message, a calendar event) or an obligation or
-- fact it cited is redacted or erased, the reply's text goes too: the sentence may quote the
-- source. The row stays with a placeholder so the question still counts as answered (deleting it
-- would make the question look unanswered and be asked again), and the plan loses its outcome so
-- the reply is never shown to the model again. Keyed by identity on the reference list, never by
-- text. Replies are not in the search index, so there is no index entry to remove.
--
-- The answer was also sent as a notify_owner action. A confirmed or unknown send already dropped
-- its text when it settled (the outbox); an answer that is still unsent (proposed, ready or
-- known_not_sent, which the gateway may retry) is cancelled and redacted here, so nothing is
-- sent later from erased data and no copy stays in the action log.
CREATE TRIGGER erase_cited_replies_on_event_erasure AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased' BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = NEW.owner_id AND t.role = 'assistant'
                    AND j.value = 'event:' || NEW.event_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'event:' || NEW.event_id);
END;
CREATE TRIGGER erase_cited_replies_on_retraction AFTER INSERT ON source_retractions BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = NEW.owner_id AND t.role = 'assistant'
                    AND j.value = 'event:' || NEW.event_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'event:' || NEW.event_id);
END;
CREATE TRIGGER erase_cited_replies_on_obligation_redaction AFTER INSERT ON obligation_redactions
BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = NEW.owner_id AND t.role = 'assistant'
                    AND j.value = 'obligation:' || NEW.obligation_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'obligation:' || NEW.obligation_id);
END;
CREATE TRIGGER erase_cited_replies_on_fact_erasure AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1 AND OLD.erased = 0 BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = NEW.owner_id AND t.role = 'assistant'
                    AND j.value = 'fact:' || NEW.fact_id);
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = NEW.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE j.value = 'fact:' || NEW.fact_id);
END;

-- A deleted turn must not stay readable in the index pages either.
INSERT INTO conversation_turns_fts (conversation_turns_fts, rank) VALUES ('secure-delete', 1);
