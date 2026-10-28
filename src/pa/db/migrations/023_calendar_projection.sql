-- Migration 023: the calendar projection, busy and free time without event text (D3.15; D3.4
-- follow-up; AD-27 item 5).
--
-- One row per (owner, connection, provider event, occurrence) holding only what an availability
-- check needs: UTC bounds, the all-day date range, status, transparency, the source zone and the
-- source event the row was projected from. There is deliberately no title or description column:
-- the projection is the one calendar surface a model-facing tool may read (plan 24.4).
--
-- `event_id` names the head revision the row reflects, so a row follows `source_heads`. Three
-- deterministic removals keep it honest without any application code on the delete path:
--   * a retraction of that revision (a provider delete) removes the row;
--   * erasing that revision (owner erase, forgetting the connection) removes the row;
--   * a connection that changed generation or state is excluded when the table is read (the
--     query joins `connections`), and a forgotten connection's events are erased, which fires
--     the trigger above.
-- A cancelled event keeps its row (the cancellation is the head) without times; queries ignore it.
-- `series_id` names the recurring series an occurrence was expanded from by the provider
-- (`singleEvents=true`); the projection keeps such occurrences only within a code-owned horizon
-- of the event that delivered them, and reports the horizon per series (see
-- pa.memory.calendar_projection).
-- A connection that is active again at a newer generation is rebuilt from `source_heads`, which
-- restamps its rows at the new generation (`rebuild_stale_in`, called by job materialization).

CREATE TABLE calendar_slots (
    owner_id              TEXT NOT NULL,
    connection_id         TEXT NOT NULL,
    provider_id           TEXT NOT NULL CHECK (provider_id <> ''),
    occurrence_key        TEXT NOT NULL,
    event_id              TEXT NOT NULL,
    connection_generation INTEGER NOT NULL CHECK (connection_generation >= 1),
    status                TEXT NOT NULL CHECK (status IN ('confirmed', 'tentative', 'cancelled')),
    transparency          TEXT NOT NULL CHECK (transparency IN ('busy', 'free')),
    all_day               INTEGER NOT NULL CHECK (all_day IN (0, 1)),
    start_utc             TEXT CHECK (start_utc GLOB '????-??-??T??:??:??.??????Z'),
    end_utc               TEXT CHECK (end_utc GLOB '????-??-??T??:??:??.??????Z'),
    start_date            TEXT CHECK (start_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    end_date              TEXT CHECK (end_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    source_zone           TEXT CHECK (source_zone IS NULL OR source_zone <> ''),
    has_recurrence        INTEGER NOT NULL CHECK (has_recurrence IN (0, 1)),
    series_id             TEXT CHECK (series_id IS NULL OR series_id <> ''),
    projected_at          TEXT NOT NULL CHECK (projected_at GLOB '????-??-??T??:??:??.??????Z'),
    PRIMARY KEY (owner_id, connection_id, provider_id, occurrence_key),
    CHECK (status = 'cancelled' OR (start_utc IS NOT NULL AND end_utc IS NOT NULL
                                    AND end_utc > start_utc)),
    CHECK (all_day = 0 OR (start_date IS NOT NULL AND end_date IS NOT NULL
                           AND end_date > start_date)),
    FOREIGN KEY (owner_id, event_id) REFERENCES source_events (owner_id, event_id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id, connection_id) REFERENCES connections (owner_id, connection_id)
);
CREATE INDEX calendar_slots_window ON calendar_slots (owner_id, start_utc, end_utc);
CREATE INDEX calendar_slots_event ON calendar_slots (owner_id, event_id);

-- A retracted revision is never used again (AD-27 owner decision 2), and the slot is derived
-- from it. The retraction names every earlier revision of the object, including the head.
CREATE TRIGGER retract_calendar_slots AFTER INSERT ON source_retractions BEGIN
    DELETE FROM calendar_slots WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id;
END;

-- Erase by event identity, not by text: only the revision the row was projected from matters,
-- and forgetting a connection erases every one of its events, so every row of it goes.
CREATE TRIGGER erase_calendar_slots AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    DELETE FROM calendar_slots WHERE owner_id = NEW.owner_id AND event_id = NEW.event_id;
END;

-- Another account behind the same connection (re-authorized as someone else) makes every slot of
-- the old account foreign. They go at once, as retrieval stops serving such events (migration 005
-- watches the same columns); the read side also requires the event's principal to match.
CREATE TRIGGER principal_calendar_slots AFTER UPDATE OF provider_principal ON connections
WHEN NEW.provider_principal <> OLD.provider_principal
BEGIN
    DELETE FROM calendar_slots
    WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id;
END;
