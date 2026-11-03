-- Migration 032: who wrote an event title (review B, H1) and unsent briefing notices (L3).
--
-- The projection keeps no text, but the agenda joins a slot to its stored body and renders the
-- title. A title that a stranger could have chosen (an invite from someone else, or an event with
-- other attendees) must taint the chat turn that renders it, so the calendar adapter writes two
-- header lines (`organizer_self`, `other_attendees`) and the projection copies them here.
--
-- Existing rows predate the header lines, so they default to the cautious reading: not organized
-- by the owner, other attendees present. They are re-read as the calendar syncs a changed
-- revision; until then their titles taint the turn that shows them, which only makes a write ask.

ALTER TABLE calendar_slots ADD COLUMN organizer_is_owner INTEGER NOT NULL DEFAULT 0
    CHECK (organizer_is_owner IN (0, 1));
ALTER TABLE calendar_slots ADD COLUMN has_other_attendees INTEGER NOT NULL DEFAULT 1
    CHECK (has_other_attendees IN (0, 1));

-- Review B, L3: a briefing notice (and its per-item follow-ups) carries titles derived from
-- messages and events but cites no evidence and no obligation, so `erase_action_payloads`
-- (migration 011) never reached it while it waited to be sent. Erasing any source event of the
-- owner now cancels and redacts the briefing notices that have not been dispatched. Coarse on
-- purpose: the window is the time until dispatch, and the briefing is rebuilt from what remains.
CREATE TRIGGER erase_unsent_briefing_notices AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') IN ('briefing', 'briefing_item');
END;
