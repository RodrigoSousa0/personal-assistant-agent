-- Migration 039: an erasure cancels and redacts every unsent command reply of the owner (DR1b,
-- security review F1b).
--
-- A command reply (`notify_owner` with template `owner_reply`: `/tasks`, `/why`, a page of a
-- list, a tap's answer) can carry task titles and quotes from sources. DR1b resends replies the
-- channel held (`ready` or `known_not_sent`), so a reply built before an erasure could otherwise
-- be sent after it. The erasure triggers of migrations 025, 028, 030 and 033 reach only John's
-- answers (`owner_answer`), through the citations of their conversation turn; a command reply
-- records no citations, so there is no identity to key on.
--
-- So the rule is owner-wide and deliberately broad: any erasure of the owner (a source event
-- erased, a source retracted, an obligation redacted, a fact erased, a note removed) cancels and
-- redacts every command reply of that owner that has not been dispatched. That includes the
-- erasures nobody typed: a third party's delete, a mail-filter retraction and a digest note
-- eviction drop a held reply too. A reply is cheap to ask for again; a sentence from erased data
-- sent later is not. Same form as 032's `erase_unsent_briefing_notices`.
--
-- Untouched: a reply being sent or settled (`dispatching`, `unknown`, `confirmed`, `expired`,
-- `denied`, `cancelled`), every other template, every other capability and an already redacted
-- row. This migration is about sending; it does not drop the stored text of a settled reply.
-- The UPDATE satisfies the `actions` CHECKs (payload and preview NULL exactly when redacted, and
-- a redacted row never `proposed`, `awaiting_approval` or `ready`), touches none of the columns
-- the `actions_*_fixed` triggers guard, only frees the effect reservation (`cancelled` is outside
-- the partial unique index) and does not wake `redact_sites_proposals` (that one needs
-- `redacted = 0` and its own template).

CREATE TRIGGER erase_unsent_owner_replies_on_event_erasure
AFTER UPDATE OF retention ON source_events
WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';
END;

CREATE TRIGGER erase_unsent_owner_replies_on_retraction AFTER INSERT ON source_retractions
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';
END;

CREATE TRIGGER erase_unsent_owner_replies_on_obligation_redaction
AFTER INSERT ON obligation_redactions
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';
END;

CREATE TRIGGER erase_unsent_owner_replies_on_fact_erasure AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1 AND OLD.erased = 0
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = NEW.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';
END;

CREATE TRIGGER erase_unsent_owner_replies_on_note_removal AFTER DELETE ON owner_notes
BEGIN
    UPDATE actions
    SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1
    WHERE owner_id = OLD.owner_id AND redacted = 0
      AND capability = 'notify_owner'
      AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')
      AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';
END;
