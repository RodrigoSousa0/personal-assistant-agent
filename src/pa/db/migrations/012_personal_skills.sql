-- Migration 012: owner-scoped personal procedures (D7; plan 3.3-3.6, 24.7; AD-12, AD-20,
-- AD-21, H-3, H-13).
--
-- Versions are immutable once stored (state and erasure aside). Each owner has one catalog head
-- whose revision is the compare-and-swap target for every pointer change; the pointer update and
-- its audit row commit in the same transaction as the head bump. Episodes pin the exact versions
-- they may load, so a later activation changes only later episodes.
--
-- The learning queue lives in its own table rather than in `jobs`: rebuilding `jobs` to add a
-- kind is not safe in a transactional migration now that `runs` references it, and a review is
-- coalesced per (owner, family) with a durable high-watermark, which `jobs` does not model.
--
-- Erasure: a version supported by an erased source loses its body and its manifest's private
-- values (the manifest becomes a tombstone), any pointer to it is cleared and suspended with an
-- audit row, and learning events citing the source are removed. Trigger timestamps use the wall clock (see 011).

CREATE TABLE skill_versions (
    owner_id      TEXT NOT NULL REFERENCES owners (owner_id),
    name          TEXT NOT NULL CHECK (name <> ''),
    version       TEXT NOT NULL CHECK (version <> ''),
    family        TEXT NOT NULL CHECK (family <> ''),
    origin        TEXT NOT NULL CHECK (origin IN ('authored', 'imported', 'learned')),
    state         TEXT NOT NULL
        CHECK (state IN ('candidate', 'validated', 'rejected', 'suspended', 'erased')),
    manifest_json TEXT NOT NULL CHECK (length(CAST(manifest_json AS BLOB)) <= 16384),
    body          TEXT CHECK (length(CAST(body AS BLOB)) <= 32768),
    content_hash  TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    created_at    TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, name, version),
    CHECK ((body IS NULL) = (state = 'erased'))
);
CREATE INDEX skill_versions_owner_family ON skill_versions (owner_id, family, state);

-- Source events a version was derived from (its personalization traces).
CREATE TABLE skill_version_support (
    owner_id        TEXT NOT NULL,
    name            TEXT NOT NULL,
    version         TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    PRIMARY KEY (owner_id, name, version, source_event_id),
    FOREIGN KEY (owner_id, name, version) REFERENCES skill_versions (owner_id, name, version),
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id)
);
CREATE INDEX skill_version_support_event ON skill_version_support (owner_id, source_event_id);

CREATE TABLE skill_validation_reports (
    owner_id         TEXT NOT NULL,
    report_id        TEXT NOT NULL CHECK (report_id <> ''),
    name             TEXT NOT NULL,
    version          TEXT NOT NULL,
    content_hash     TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    suite_id         TEXT NOT NULL CHECK (suite_id <> ''),
    development_only INTEGER NOT NULL CHECK (development_only IN (0, 1)),
    passed           INTEGER NOT NULL CHECK (passed IN (0, 1)),
    report_json      TEXT NOT NULL CHECK (length(CAST(report_json AS BLOB)) <= 65536),
    report_hash      TEXT NOT NULL CHECK (report_hash GLOB 'sha256:*'),
    created_at       TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, report_id),
    FOREIGN KEY (owner_id, name, version) REFERENCES skill_versions (owner_id, name, version)
);

-- One compare-and-swap head per owner; revision 0 means an empty catalog.
CREATE TABLE skill_catalog_heads (
    owner_id   TEXT PRIMARY KEY REFERENCES owners (owner_id),
    revision   INTEGER NOT NULL CHECK (revision >= 0),
    updated_at TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z')
);

-- The active version per (owner, skill name); NULL when disabled, suspended or never active.
CREATE TABLE skill_pointers (
    owner_id         TEXT NOT NULL REFERENCES owners (owner_id),
    name             TEXT NOT NULL,
    family           TEXT NOT NULL CHECK (family <> ''),
    active_version   TEXT,
    suspended        INTEGER NOT NULL DEFAULT 0 CHECK (suspended IN (0, 1)),
    catalog_revision INTEGER NOT NULL CHECK (catalog_revision >= 1),
    PRIMARY KEY (owner_id, name),
    CHECK (suspended = 0 OR active_version IS NULL),
    FOREIGN KEY (owner_id, name, active_version)
        REFERENCES skill_versions (owner_id, name, version)
);

CREATE TABLE skill_activation_audit (
    audit_seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id           TEXT NOT NULL REFERENCES owners (owner_id),
    catalog_revision   INTEGER NOT NULL CHECK (catalog_revision >= 1),
    name               TEXT NOT NULL,
    version            TEXT,
    previous_version   TEXT,
    report_id          TEXT,
    approval_action_id TEXT,
    reason             TEXT NOT NULL CHECK (reason <> '' AND length(reason) <= 200),
    recorded_at        TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    FOREIGN KEY (owner_id, report_id) REFERENCES skill_validation_reports (owner_id, report_id)
);
CREATE INDEX skill_activation_audit_owner ON skill_activation_audit (owner_id, catalog_revision);

-- The exact versions one episode may load (per-episode snapshot pinning, AD-12).
CREATE TABLE episode_skill_pins (
    owner_id         TEXT NOT NULL,
    episode_id       TEXT NOT NULL,
    name             TEXT NOT NULL,
    version          TEXT NOT NULL,
    content_hash     TEXT NOT NULL CHECK (content_hash GLOB 'sha256:*'),
    catalog_revision INTEGER NOT NULL CHECK (catalog_revision >= 0),
    pinned_at        TEXT NOT NULL CHECK (pinned_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, episode_id, name),
    FOREIGN KEY (owner_id, episode_id) REFERENCES episodes (owner_id, episode_id),
    FOREIGN KEY (owner_id, name, version) REFERENCES skill_versions (owner_id, name, version)
);

-- Standing learning policy per owner. No row means learning is off (fail closed, plan 3.6).
CREATE TABLE skill_learning_policy (
    owner_id                 TEXT PRIMARY KEY REFERENCES owners (owner_id),
    mode                     TEXT NOT NULL CHECK (mode IN ('development', 'frozen', 'paused')),
    auto_activate_non_effect INTEGER NOT NULL CHECK (auto_activate_non_effect IN (0, 1)),
    updated_at               TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z')
);

-- `seq` is the durable order a review's high-watermark refers to.
CREATE TABLE learning_events (
    seq               INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id          TEXT NOT NULL REFERENCES owners (owner_id),
    learning_event_id TEXT NOT NULL CHECK (learning_event_id <> ''),
    family            TEXT NOT NULL CHECK (family <> ''),
    kind              TEXT NOT NULL CHECK (kind IN ('verified_success', 'owner_correction')),
    feedback_key      TEXT,
    recorded_at       TEXT NOT NULL CHECK (recorded_at GLOB '????-??-??T??:??:??.??????Z'),
    UNIQUE (owner_id, learning_event_id),
    CHECK ((kind = 'owner_correction') = (feedback_key IS NOT NULL))
);

CREATE TABLE learning_event_sources (
    owner_id          TEXT NOT NULL,
    learning_event_id TEXT NOT NULL,
    source_event_id   TEXT NOT NULL,
    PRIMARY KEY (owner_id, learning_event_id, source_event_id),
    FOREIGN KEY (owner_id, learning_event_id)
        REFERENCES learning_events (owner_id, learning_event_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, source_event_id) REFERENCES source_events (owner_id, event_id)
);
CREATE INDEX learning_event_sources_event ON learning_event_sources (owner_id, source_event_id);

-- Coalesced durable review work: at most one pending or leased review per (owner, family). It
-- covers every learning event with seq <= high_watermark; first_enqueued_at keeps the oldest
-- lesson's age. `input_hash` lets an unchanged input skip inference.
CREATE TABLE skill_reviews (
    review_id         TEXT PRIMARY KEY CHECK (review_id <> ''),
    owner_id          TEXT NOT NULL REFERENCES owners (owner_id),
    family            TEXT NOT NULL CHECK (family <> ''),
    state             TEXT NOT NULL
        CHECK (state IN ('pending', 'leased', 'succeeded', 'failed', 'cancelled')),
    high_watermark    INTEGER NOT NULL CHECK (high_watermark >= 0),
    first_enqueued_at TEXT NOT NULL CHECK (first_enqueued_at GLOB '????-??-??T??:??:??.??????Z'),
    lease_owner       TEXT,
    lease_until       TEXT CHECK (lease_until GLOB '????-??-??T??:??:??.??????Z'),
    attempts          INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    input_hash        TEXT CHECK (input_hash GLOB 'sha256:*'),
    outcome           TEXT CHECK (length(outcome) <= 200),
    updated_at        TEXT NOT NULL CHECK (updated_at GLOB '????-??-??T??:??:??.??????Z'),
    CHECK ((state = 'leased') = (lease_owner IS NOT NULL)),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL))
);
CREATE UNIQUE INDEX skill_reviews_one_open ON skill_reviews (owner_id, family)
    WHERE state IN ('pending', 'leased');
CREATE INDEX skill_reviews_state ON skill_reviews (state, first_enqueued_at);

CREATE TRIGGER erase_skill_derivatives AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    -- Bump the head once per owner when an active pointer is affected.
    UPDATE skill_catalog_heads
    SET revision = revision + 1,
        updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3)
            || '000Z'
    WHERE owner_id = NEW.owner_id AND EXISTS (
        SELECT 1 FROM skill_pointers AS p
        JOIN skill_version_support AS s
          ON s.owner_id = p.owner_id AND s.name = p.name AND s.version = p.active_version
        WHERE p.owner_id = NEW.owner_id AND s.source_event_id = NEW.event_id
    );
    INSERT INTO skill_activation_audit (owner_id, catalog_revision, name, version,
        previous_version, report_id, approval_action_id, reason, recorded_at)
    SELECT p.owner_id, h.revision, p.name, NULL, p.active_version, NULL, NULL,
        'suspended: supporting source erased',
        strftime('%Y-%m-%dT%H:%M:%S', 'now') || substr(strftime('%f', 'now'), 3) || '000Z'
    FROM skill_pointers AS p
    JOIN skill_catalog_heads AS h ON h.owner_id = p.owner_id
    WHERE p.owner_id = NEW.owner_id AND p.active_version IN (
        SELECT s.version FROM skill_version_support AS s
        WHERE s.owner_id = p.owner_id AND s.name = p.name AND s.source_event_id = NEW.event_id
    );
    UPDATE skill_pointers
    SET active_version = NULL,
        suspended = 1,
        catalog_revision = (
            SELECT revision FROM skill_catalog_heads WHERE owner_id = NEW.owner_id
        )
    WHERE owner_id = NEW.owner_id AND active_version IN (
        SELECT s.version FROM skill_version_support AS s
        WHERE s.owner_id = skill_pointers.owner_id AND s.name = skill_pointers.name
          AND s.source_event_id = NEW.event_id
    );
    -- The manifest carries private derivatives too (preference value, goal, rationale, fact and
    -- trace identifiers, feedback keys, stop conditions), so it is replaced by a tombstone that
    -- still parses as a manifest but keeps only identity, capability, provenance and the body
    -- digest. `content_hash` stays for audit; an erased row is never loadable or activatable.
    UPDATE skill_versions
    SET state = 'erased',
        body = NULL,
        manifest_json = json_object(
            'owner_id', owner_id,
            'name', name,
            'version', version,
            'family', family,
            'description', 'erased',
            'preconditions', json('[{"field":"obligation_kind","allowed":["deadline"]}]'),
            'stop_conditions', json('["erased"]'),
            'required_capabilities',
                json(json_extract(manifest_json, '$.required_capabilities')),
            'parameters', json('[]'),
            'body_sha256', json_extract(manifest_json, '$.body_sha256'),
            'personalization',
                CASE WHEN json_type(manifest_json, '$.personalization') = 'object' THEN json(
                    '{"goal":"erased","rationale":"erased","preference_fact_ids":[],'
                    || '"feedback_keys":[],"trace_event_ids":[]}')
                END,
            'provenance', json(json_extract(manifest_json, '$.provenance'))
        )
    WHERE owner_id = NEW.owner_id AND state <> 'erased' AND EXISTS (
        SELECT 1 FROM skill_version_support AS s
        WHERE s.owner_id = skill_versions.owner_id AND s.name = skill_versions.name
          AND s.version = skill_versions.version AND s.source_event_id = NEW.event_id
    );
    DELETE FROM learning_events
    WHERE owner_id = NEW.owner_id AND learning_event_id IN (
        SELECT learning_event_id FROM learning_event_sources
        WHERE owner_id = NEW.owner_id AND source_event_id = NEW.event_id
    );
END;
