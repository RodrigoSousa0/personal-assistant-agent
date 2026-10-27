-- Migration 019: event flags as columns, current-revision heads, retraction and event routing
-- (D3.12; AD-27 items 4-6 and owner decision 2; H-6).
--
-- 1. `from_me`, `forwarded` and `quoted_message_id` become columns written by the adapter from
--    transport fields, so a message body can no longer carry them. `legacy_header` marks the
--    WhatsApp events stored before this migration, whose body still starts with the adapter's
--    in-body header line: their flags are backfilled below and only they may be read through
--    `split_message_header`. Bodies are never rewritten (their hashes are event identity).
-- 2. `source_heads`: one row per (owner, connection, provider object) naming the current
--    revision. Written in the same transaction as the event; a delete is a head.
-- 3. `source_retractions`: revisions of a deleted object. The text stays (owner decision 2);
--    retrieval, windows and context exclude these events. `retraction_effects` records what a
--    delete did to dependents, with the reason.
-- 4. `event_routes`: how intake order was routed by event kind, with a reason when an event
--    needed no job. Deletes are retracted at intake (see `pa.ingest.retraction`), so this table
--    is the routing record rather than a new job kind (jobs.kind keeps its CHECK).
--
-- Rows that name an event cascade with it, as the retrieval tables already do. Nothing deletes
-- `source_events` rows in production (erasure keeps a tombstone); the cascade only keeps test
-- and repair tools that remove an event from tripping over the new tables.

ALTER TABLE source_events ADD COLUMN from_me INTEGER NOT NULL DEFAULT 0 CHECK (from_me IN (0, 1));
ALTER TABLE source_events ADD COLUMN forwarded INTEGER NOT NULL DEFAULT 0
    CHECK (forwarded IN (0, 1));
ALTER TABLE source_events ADD COLUMN quoted_message_id TEXT
    CHECK (quoted_message_id IS NULL OR quoted_message_id <> '');
ALTER TABLE source_events ADD COLUMN legacy_header INTEGER NOT NULL DEFAULT 0
    CHECK (legacy_header IN (0, 1));

-- Backfill from the legacy header `[wa from_me=yes|no forwarded=yes|no quoted=<id>]`. Only a
-- WhatsApp message or edit whose body starts with a complete header line qualifies; anything
-- else keeps the defaults (flags unknown, treated as not set).
UPDATE source_events SET
    from_me = (
        SELECT CASE WHEN b.body GLOB '[[]wa from_me=yes forwarded=*' THEN 1 ELSE 0 END
        FROM source_bodies b
        WHERE b.owner_id = source_events.owner_id AND b.content_hash = source_events.content_hash
    ),
    forwarded = (
        SELECT CASE WHEN substr(b.body, instr(b.body, ' forwarded=') + 11, 3) = 'yes'
                    THEN 1 ELSE 0 END
        FROM source_bodies b
        WHERE b.owner_id = source_events.owner_id AND b.content_hash = source_events.content_hash
    ),
    quoted_message_id = (
        SELECT nullif(substr(b.body, instr(b.body, ' quoted=') + 8,
                             instr(b.body, ']') - (instr(b.body, ' quoted=') + 8)), '')
        FROM source_bodies b
        WHERE b.owner_id = source_events.owner_id AND b.content_hash = source_events.content_hash
    ),
    legacy_header = 1
WHERE event_kind IN ('message', 'edit')
  AND EXISTS (
      SELECT 1 FROM connections c
      WHERE c.owner_id = source_events.owner_id AND c.connection_id = source_events.connection_id
        AND c.provider = 'whatsapp')
  AND EXISTS (
      SELECT 1 FROM source_bodies b
      WHERE b.owner_id = source_events.owner_id AND b.content_hash = source_events.content_hash
        AND (b.body GLOB '[[]wa from_me=yes forwarded=[yn]*quoted=*]*'
             OR b.body GLOB '[[]wa from_me=no forwarded=[yn]*quoted=*]*'));

-- The current revision of each provider object. `head_seq` is the intake sequence of the event
-- that set it; the ordering rule is `SourceHead.yields_to` in pa.core.models.
CREATE TABLE source_heads (
    owner_id           TEXT NOT NULL,
    connection_id      TEXT NOT NULL,
    provider_id        TEXT NOT NULL CHECK (provider_id <> ''),
    event_id           TEXT NOT NULL,
    event_kind         TEXT NOT NULL
        CHECK (event_kind IN ('message', 'edit', 'delete', 'email', 'calendar_change')),
    revision_authority TEXT NOT NULL
        CHECK (revision_authority IN ('provider_ordered', 'timestamp_ordered', 'unordered')),
    source_revision_at TEXT CHECK (source_revision_at GLOB '????-??-??T??:??:??.??????Z'),
    head_seq           INTEGER NOT NULL CHECK (head_seq >= 1),
    observed_at        TEXT NOT NULL CHECK (observed_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, provider_id),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);

-- Revisions of a deleted object. The row hides the event; the text and history stay stored.
CREATE TABLE source_retractions (
    owner_id              TEXT NOT NULL,
    event_id              TEXT NOT NULL,
    retracted_by_event_id TEXT NOT NULL,
    retracted_at          TEXT NOT NULL CHECK (retracted_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, event_id),
    CHECK (event_id <> retracted_by_event_id),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id, retracted_by_event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE
);
CREATE INDEX source_retractions_by ON source_retractions (owner_id, retracted_by_event_id);

-- Derived copies of a retracted event go with the retraction; they are rebuildable and must not
-- outlive the decision never to retrieve the event. The body itself stays.
CREATE TRIGGER retract_event_derivatives AFTER INSERT ON source_retractions BEGIN
    DELETE FROM retrieval_documents
    WHERE owner_id = NEW.owner_id
      AND event_seq = (SELECT seq FROM source_events
                       WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id);
    DELETE FROM retrieval_chunks WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id;
END;

-- What a delete did to work that depended on the retracted text.
CREATE TABLE retraction_effects (
    owner_id              TEXT NOT NULL,
    retracted_by_event_id TEXT NOT NULL,
    effect                TEXT NOT NULL
        CHECK (effect IN ('obligation_flagged', 'action_cancelled', 'job_cancelled')),
    target_id             TEXT NOT NULL CHECK (target_id <> ''),
    reason                TEXT NOT NULL CHECK (reason = 'source_retracted'),
    recorded_at           TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, retracted_by_event_id, effect, target_id),
    FOREIGN KEY (owner_id, retracted_by_event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE
);

-- A chat delete whose sender is not the author of the revisions it names. It is stored for
-- the record, never becomes a head and retracts nothing (only an author can delete).
CREATE TABLE refused_deletes (
    owner_id    TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    reason      TEXT NOT NULL CHECK (reason = 'delete_not_by_author'),
    recorded_at TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, event_id),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE
);

-- How job materialization routed each event of the intake order, so an event that needed no job
-- is still accounted for (the watermark passes it) and the reason is kept.
CREATE TABLE event_routes (
    owner_id  TEXT NOT NULL,
    event_id  TEXT NOT NULL,
    route     TEXT NOT NULL CHECK (route IN ('triage', 'retraction', 'calendar', 'skipped')),
    reason    TEXT CHECK (reason IS NULL OR reason <> ''),
    routed_at TEXT NOT NULL CHECK (routed_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, event_id),
    CHECK ((route = 'triage') = (reason IS NULL)),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE
);

-- Heads for events stored before this migration: a delete is the head when the object has one
-- (the newest delete), otherwise the newest revision by intake order. Owner-command events are
-- not provider objects and have no head.
INSERT INTO source_heads (owner_id, connection_id, provider_id, event_id, event_kind,
    revision_authority, source_revision_at, head_seq, observed_at)
SELECT e.owner_id, e.connection_id, e.provider_id, e.event_id, e.event_kind,
    e.revision_authority, e.source_revision_at, e.seq, e.observed_at
FROM source_events e
WHERE e.provider_id NOT GLOB 'owner_command:*'
  AND e.seq = COALESCE(
      (SELECT max(d.seq) FROM source_events d
       WHERE d.owner_id = e.owner_id AND d.connection_id = e.connection_id
         AND d.provider_id = e.provider_id AND d.event_kind = 'delete'),
      (SELECT max(m.seq) FROM source_events m
       WHERE m.owner_id = e.owner_id AND m.connection_id = e.connection_id
         AND m.provider_id = e.provider_id));

-- Revisions of objects whose head is a delete are retracted. The trigger above removes their
-- derived copies. Dependent obligations and actions are handled by the retraction service
-- (`reapply_retractions`), which needs the domain code and not SQL.
INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id, retracted_at)
SELECT e.owner_id, e.event_id, h.event_id, h.observed_at
FROM source_events e
JOIN source_heads h ON h.owner_id = e.owner_id AND h.connection_id = e.connection_id
    AND h.provider_id = e.provider_id
WHERE h.event_kind = 'delete' AND e.event_kind <> 'delete';

-- The whole-message projection (migration 005) never admits a retracted event.
DROP VIEW retrieval_eligible;
CREATE VIEW retrieval_eligible AS
SELECT e.seq AS event_seq, e.owner_id, e.content_hash, b.body
FROM source_events e
JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id
JOIN source_bodies b ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash
WHERE e.retention = 'retained' AND c.state = 'active'
    AND c.generation = e.connection_generation
    AND c.provider_principal = e.provider_principal
    AND length(b.body) BETWEEN 1 AND 16384
    AND length(CAST(b.body AS BLOB)) <= 65536 AND instr(b.body, char(0)) = 0
    AND NOT EXISTS (SELECT 1 FROM source_retractions r
                    WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id);
