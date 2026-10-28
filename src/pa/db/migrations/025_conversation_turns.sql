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

-- A deleted turn must not stay readable in the index pages either.
INSERT INTO conversation_turns_fts (conversation_turns_fts, rank) VALUES ('secure-delete', 1);
