-- Migration 046: the sites John reads in a browser (AD-42, BROWSER-1).
--
-- One row per site the owner added: a short name, the host the owner typed, the family of its
-- approved workflow and the connection its records are published under (provider
-- `browser_site`). Watching is that connection's state (active: replayed on a schedule; paused:
-- not), so a paused or removed site stops through the same generation fence as every source.
-- Nothing here is page text: the deadlines are source events of that connection, under the
-- same retention and erasure rules as mail. `state` is the outcome of the last read, and
-- `signed_out_notified` keeps "sign in again" to one message per sign-out.
-- The site's browser profile (its session cookies) lives in the data folder, not here; removing
-- the site deletes that folder and forgets the connection.

CREATE TABLE browser_sites (
    owner_id            TEXT NOT NULL REFERENCES owners (owner_id),
    site_id             TEXT NOT NULL CHECK (site_id GLOB 'site_[0-9a-f]*' AND length(site_id) = 21),
    name                TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    host                TEXT NOT NULL
        CHECK (length(host) BETWEEN 3 AND 100 AND host = lower(host)
               AND instr(host, '/') = 0 AND instr(host, ' ') = 0 AND instr(host, ':') = 0),
    family              TEXT NOT NULL CHECK (family IN ('course_deadlines')),
    workflow_id         TEXT NOT NULL CHECK (length(workflow_id) BETWEEN 1 AND 64),
    connection_id       TEXT NOT NULL,
    sign_in_paths_json  TEXT NOT NULL
        CHECK (json_valid(sign_in_paths_json) AND json_type(sign_in_paths_json) = 'array'
               AND json_array_length(sign_in_paths_json) <= 8
               AND length(sign_in_paths_json) <= 1024),
    state               TEXT NOT NULL DEFAULT 'never_read'
        CHECK (state IN ('ok', 'signed_out', 'layout_changed', 'never_read')),
    last_read_at        TEXT CHECK (last_read_at GLOB '????-??-??T??:??:??.??????Z'),
    items               INTEGER NOT NULL DEFAULT 0 CHECK (items BETWEEN 0 AND 1000),
    signed_out_notified INTEGER NOT NULL DEFAULT 0 CHECK (signed_out_notified IN (0, 1)),
    created_at          TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, site_id),
    UNIQUE (owner_id, name),
    UNIQUE (owner_id, connection_id),
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
) WITHOUT ROWID;
