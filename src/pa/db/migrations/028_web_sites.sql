-- Migration 028: the registered web sites and their pages (D5.7, AD-26).
--
-- The owner's registered web sites and what has been fetched from them (AD-26, `reference`
-- corpus). Nothing here is page text: a host, the path prefixes the owner approved, a refresh
-- interval, and per page a source reference (host + path), a content hash and two timestamps. The
-- page text lives only in `retrieval_chunks`, where the same erasure rules already apply.
--
-- Erasure is by identity, in SQL, so no code path can forget it:
--   * deleting a site deletes its chunks (the `retrieval_chunks` delete trigger removes the FTS
--     rows and the foreign key from `chunk_vectors` removes the vectors) and, by cascade, its
--     page rows;
--   * deleting a page row deletes that page's chunks.
-- A page's chunks are matched on `source_ref` = host + path, and a site's on the exact prefix
-- `host || '/'`, never on a LIKE pattern (a host contains `_`-free labels, but exact comparison
-- leaves no wildcard to reason about).

CREATE TABLE web_sites (
    owner_id            TEXT NOT NULL REFERENCES owners (owner_id),
    host                TEXT NOT NULL
        CHECK (length(host) BETWEEN 3 AND 253 AND host = lower(host)
               AND instr(host, '/') = 0 AND instr(host, ' ') = 0),
    scheme              TEXT NOT NULL CHECK (scheme IN ('https', 'http')),
    start_path          TEXT NOT NULL CHECK (substr(start_path, 1, 1) = '/' AND length(start_path) <= 512),
    prefixes_json       TEXT NOT NULL
        CHECK (json_valid(prefixes_json) AND json_type(prefixes_json) = 'array'
               AND json_array_length(prefixes_json) BETWEEN 1 AND 8
               AND length(prefixes_json) <= 2048),
    refresh_hours       INTEGER NOT NULL CHECK (refresh_hours BETWEEN 1 AND 720),
    added_at            TEXT NOT NULL CHECK (added_at GLOB '????-??-??T??:??:??.??????Z'),
    last_refresh_at     TEXT CHECK (last_refresh_at GLOB '????-??-??T??:??:??.??????Z'),
    last_refresh_status TEXT CHECK (last_refresh_status IN ('ok', 'partial', 'failed')),
    PRIMARY KEY (owner_id, host),
    CHECK ((last_refresh_at IS NULL) = (last_refresh_status IS NULL))
);

CREATE TABLE web_site_pages (
    owner_id     TEXT NOT NULL,
    host         TEXT NOT NULL,
    ref          TEXT NOT NULL CHECK (length(ref) BETWEEN 1 AND 256 AND instr(ref, ' ') = 0),
    content_hash TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    -- When the text last changed (the header's "fetched" date) and when it was last seen.
    changed_at   TEXT NOT NULL CHECK (changed_at GLOB '????-??-??T??:??:??.??????Z'),
    checked_at   TEXT NOT NULL CHECK (checked_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, host, ref),
    CHECK (substr(ref, 1, length(host) + 1) = host || '/'),
    FOREIGN KEY (owner_id, host) REFERENCES web_sites (owner_id, host) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE INDEX web_site_pages_age ON web_site_pages (owner_id, changed_at);

CREATE TRIGGER erase_web_site_chunks AFTER DELETE ON web_sites BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = OLD.owner_id AND corpus = 'reference'
      AND substr(source_ref, 1, length(OLD.host) + 1) = OLD.host || '/';
END;

CREATE TRIGGER erase_web_page_chunks AFTER DELETE ON web_site_pages BEGIN
    DELETE FROM retrieval_chunks
    WHERE owner_id = OLD.owner_id AND corpus = 'reference' AND source_ref = OLD.ref;
END;

-- John's reply to a question may quote a page of the site (`reference:<host>/<path>` in its cited
-- list). When the site goes (the owner removes it, or a forget unregisters every site) those
-- sentences go too, by the same rule as a reply that cited an erased message (migration 025): the
-- row stays with a placeholder so the question still counts as answered, the plan loses its
-- outcome so the reply is never shown to the model again, and an answer that is still unsent is
-- cancelled and redacted so nothing is sent later from erased text. Keyed by the exact prefix
-- `reference:<host>/`, never by a pattern.
CREATE TRIGGER erase_web_site_replies AFTER DELETE ON web_sites BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND substr(j.value, 1, length(OLD.host) + 11) = 'reference:' || OLD.host || '/');
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE substr(j.value, 1, length(OLD.host) + 11) = 'reference:' || OLD.host || '/');
END;

-- A proposal reply carries a one-use confirmation code (template `sites_proposal`). The code is
-- worth nothing after ten minutes, but no copy of it should outlive the send: the stored action
-- loses its text on every outcome that is not "still waiting to be sent". That includes
-- `known_not_sent`, which the outbox otherwise keeps for a retry (a retry of a code that old is
-- useless: the owner asks again). Done in SQL so that no path (a confirmed send, an unknown one,
-- a refusal, an expiry or a cancellation) can forget it.
CREATE TRIGGER redact_sites_proposals AFTER UPDATE OF state ON actions
WHEN NEW.redacted = 0 AND NEW.capability = 'notify_owner'
  AND NEW.state IN ('confirmed', 'known_not_sent', 'unknown', 'denied', 'expired', 'cancelled')
  AND json_extract(NEW.payload_json, '$.arguments.template') = 'sites_proposal'
BEGIN
    UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND action_id = NEW.action_id;
END;
