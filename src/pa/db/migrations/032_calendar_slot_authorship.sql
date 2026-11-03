-- Migration 032: who wrote an event's title (review B, H1).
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
