-- Migration 033: MCP servers the owner added, their tools and the record of their calls
-- (D11.7e, AD-29 section 5.2). Numbered 033 because 029 to 032 were taken first.
--
-- Only the owner adds a server, and only from the shell, so this table is the one record of what
-- may be started: a config file is never read as a source of servers. The row pins the launch
-- (program path and SHA-256, the first script file named in the arguments and its SHA-256, the
-- arguments, the owner's plain environment names and values, and the NAMES of the secrets, whose
-- values live in the keyring only). Each tool is pinned by the hash of its descriptor. Nothing
-- here is a third party's text except `server_name` and `server_version` (what the program says
-- it is, sanitised and clipped by the code that writes them) and the pinned descriptor JSON, which
-- is capped at 8 KB and read only by code.
--
-- A call record never holds an argument or an output, only their SHA-256, sizes and the outcome.
--
-- Erasure is by identity, in SQL, so no code path can forget it: deleting a server deletes its
-- tools and calls (foreign keys) and, by trigger, every stored reply that cites one of its calls
-- as `mcp_call:<server>:<call>` (the AD-28 citation pattern, same rule as migrations 025 and
-- 028). A server name has no ':' so the prefix is exact.

CREATE TABLE mcp_servers (
    owner_id         TEXT NOT NULL REFERENCES owners (owner_id),
    name             TEXT NOT NULL
        CHECK (length(name) BETWEEN 2 AND 24 AND name GLOB '[a-z]*'
               AND name NOT GLOB '*[^a-z0-9-]*'),
    transport        TEXT NOT NULL CHECK (transport = 'stdio'),
    program          TEXT NOT NULL CHECK (length(program) BETWEEN 1 AND 1024),
    args_json        TEXT NOT NULL
        CHECK (json_valid(args_json) AND json_type(args_json) = 'array'
               AND length(args_json) <= 8192),
    program_sha256   TEXT NOT NULL CHECK (program_sha256 GLOB 'sha256:*'),
    script_path      TEXT CHECK (script_path IS NULL OR length(script_path) <= 1024),
    script_sha256    TEXT CHECK (script_sha256 IS NULL OR script_sha256 GLOB 'sha256:*'),
    env_json         TEXT NOT NULL
        CHECK (json_valid(env_json) AND json_type(env_json) = 'object'
               AND length(env_json) <= 4096),
    secret_env_json  TEXT NOT NULL
        CHECK (json_valid(secret_env_json) AND json_type(secret_env_json) = 'array'
               AND length(secret_env_json) <= 1024),
    protocol_version TEXT CHECK (protocol_version IS NULL OR length(protocol_version) <= 40),
    server_name      TEXT CHECK (server_name IS NULL OR length(server_name) <= 40),
    server_version   TEXT CHECK (server_version IS NULL OR length(server_version) <= 40),
    -- `changed`: the program or its script is a different file now; nothing starts until review.
    state            TEXT NOT NULL DEFAULT 'ready' CHECK (state IN ('ready', 'changed')),
    -- `john mcp off` stops using every tool of the server without forgetting which were on.
    enabled          INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    added_at         TEXT NOT NULL CHECK (added_at GLOB '????-??-??T??:??:??.??????Z'),
    off_since        TEXT CHECK (off_since GLOB '????-??-??T??:??:??.??????Z'),
    last_start_at    TEXT CHECK (last_start_at GLOB '????-??-??T??:??:??.??????Z'),
    last_start_ms    INTEGER CHECK (last_start_ms IS NULL OR last_start_ms >= 0),
    PRIMARY KEY (owner_id, name),
    CHECK ((script_path IS NULL) = (script_sha256 IS NULL)),
    CHECK ((enabled = 1) = (off_since IS NULL))
);

CREATE TABLE mcp_tools (
    owner_id         TEXT NOT NULL,
    server           TEXT NOT NULL,
    name             TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    descriptor_hash  TEXT NOT NULL CHECK (descriptor_hash GLOB 'sha256:*'),
    -- off (the default), on, changed (off until reviewed), refused (the read gate said no),
    -- gone (the server no longer lists it).
    state            TEXT NOT NULL DEFAULT 'off'
        CHECK (state IN ('off', 'on', 'changed', 'refused', 'gone')),
    looks_like       TEXT NOT NULL CHECK (looks_like IN ('reads', 'changes')),
    -- Why the read gate refused, and the word of the gate's own list that did it (never a
    -- third party's text): `set` for a name that says set, `url` for a property called url.
    refusal          TEXT CHECK (refusal IN ('bad_name', 'changes_by_name', 'changes_by_hint',
                                             'takes_address', 'complex_input', 'too_large',
                                             'duplicate_name')),
    refusal_token    TEXT CHECK (refusal_token IS NULL OR length(refusal_token) <= 24),
    hint_missing     INTEGER NOT NULL DEFAULT 0 CHECK (hint_missing IN (0, 1)),
    -- The owner's "use it for" words; they, not the program's description, are what the model
    -- will see (AD-29 5.2.4).
    label            TEXT CHECK (label IS NULL OR length(label) BETWEEN 1 AND 120),
    -- The descriptor as pinned (canonical JSON), for the card, the review diff and phase 1b.
    descriptor_json  TEXT NOT NULL CHECK (json_valid(descriptor_json) AND length(descriptor_json) <= 8192),
    enabled_at       TEXT CHECK (enabled_at GLOB '????-??-??T??:??:??.??????Z'),
    -- What the server lists now when that differs from the pinned descriptor (state `changed`):
    -- kept beside the old one so `john mcp review` can show both, and pinned only on the owner's
    -- yes.
    pending_hash     TEXT CHECK (pending_hash IS NULL OR pending_hash GLOB 'sha256:*'),
    pending_json     TEXT CHECK (pending_json IS NULL
                                 OR (json_valid(pending_json) AND length(pending_json) <= 8192)),
    PRIMARY KEY (owner_id, server, name),
    FOREIGN KEY (owner_id, server) REFERENCES mcp_servers (owner_id, name) ON DELETE CASCADE,
    CHECK ((state = 'refused') = (refusal IS NOT NULL)),
    CHECK (state <> 'on' OR (label IS NOT NULL AND enabled_at IS NOT NULL)),
    CHECK ((pending_hash IS NULL) = (pending_json IS NULL)),
    CHECK (state <> 'changed' OR pending_hash IS NOT NULL)
) WITHOUT ROWID;

CREATE TABLE mcp_calls (
    owner_id      TEXT NOT NULL,
    call_id       TEXT NOT NULL CHECK (call_id GLOB 'mcpcall_*' AND length(call_id) <= 64),
    server        TEXT NOT NULL,
    tool          TEXT NOT NULL CHECK (length(tool) BETWEEN 1 AND 64),
    at            TEXT NOT NULL CHECK (at GLOB '????-??-??T??:??:??.??????Z'),
    outcome       TEXT NOT NULL CHECK (outcome IN ('answered', 'error', 'timeout', 'refused', 'too_large')),
    duration_ms   INTEGER NOT NULL CHECK (duration_ms >= 0),
    bytes         INTEGER NOT NULL CHECK (bytes >= 0),
    output_sha256 TEXT CHECK (output_sha256 IS NULL OR output_sha256 GLOB 'sha256:*'),
    args_sha256   TEXT NOT NULL CHECK (args_sha256 GLOB 'sha256:*'),
    PRIMARY KEY (owner_id, call_id),
    FOREIGN KEY (owner_id, server) REFERENCES mcp_servers (owner_id, name) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE INDEX mcp_calls_by_time ON mcp_calls (owner_id, at);

-- A stored reply that quoted a program's answer cites `mcp_call:<server>:<call>`. When the server
-- is forgotten those sentences go with it, by the same rule as a reply that cited an erased
-- message (migration 025) or a removed site (028): the row stays with a placeholder so the
-- question still counts as answered, the plan loses its outcome so the reply is never shown to the
-- model again, and an unsent answer is cancelled and redacted so nothing is sent from erased text.
-- Keyed by the exact prefix `mcp_call:<server>:`, never by a pattern.
CREATE TRIGGER erase_mcp_server_replies AFTER DELETE ON mcp_servers BEGIN
    UPDATE actions
    SET state = CASE WHEN state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
            THEN 'cancelled' ELSE state END,
        payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND redacted = 0 AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'
      AND EXISTS (SELECT 1 FROM conversation_turns t, json_each(t.cited_json) j
                  WHERE t.owner_id = OLD.owner_id AND t.role = 'assistant'
                    AND substr(j.value, 1, length(OLD.name) + 10) = 'mcp_call:' || OLD.name || ':');
    UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',
        plan_json = '{"outcome":"erased"}'
    WHERE owner_id = OLD.owner_id AND role = 'assistant' AND cited_json IS NOT NULL
      AND EXISTS (SELECT 1 FROM json_each(conversation_turns.cited_json) j
                  WHERE substr(j.value, 1, length(OLD.name) + 10) = 'mcp_call:' || OLD.name || ':');
END;
