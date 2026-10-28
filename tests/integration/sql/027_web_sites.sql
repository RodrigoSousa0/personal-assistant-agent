-- Migration 027 (DRAFT from slice D5.7 part 1; the integration owner numbers and lands it).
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
