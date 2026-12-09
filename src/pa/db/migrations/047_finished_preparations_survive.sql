-- Migration 047 (AUDIT6): a finished preparation outlives an unrelated new message.
--
-- 008 set every specialist run aside whenever the owner's context epoch moved, and the epoch moves
-- on every new source event and every task update. So the flight options of a task the owner had
-- just been told about (`stored_offers` reads the completed run) vanished from the task page and
-- from the chat's `offers` tool at the next sync, while the notice already said they were there.
--
-- A completed run is bound to its task revision by its request key: a change to the task itself
-- gives a new revision and a new preparation. So the epoch now sets aside only a claim still in
-- flight (its publication then fails `stale_revision`, as before). A completed run holds model
-- text drawn from the owner's messages, so every erasure event (the closed list of
-- `tests/policy/test_erasure_reach_registry.py`) still wipes it, for that owner. Pausing a source
-- is not an erasure and keeps it; a source revoked, forgotten or on a new generation or account
-- wipes it.

DROP TRIGGER context_specialist_derivatives;
CREATE TRIGGER context_specialist_derivatives AFTER UPDATE OF epoch ON context_versions BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND owner_epoch<>NEW.epoch AND state='pending';
END;

CREATE TRIGGER erase_specialist_runs_on_event_update AFTER UPDATE ON source_events BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_event_delete AFTER DELETE ON source_events BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=OLD.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_connection_change
AFTER UPDATE OF state, generation, provider_principal ON connections
WHEN NEW.state IN ('revoked', 'forgotten')
    OR NEW.generation IS NOT OLD.generation
    OR NEW.provider_principal IS NOT OLD.provider_principal
BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_retraction AFTER INSERT ON source_retractions BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_obligation_redaction AFTER INSERT ON obligation_redactions
BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_fact_erasure AFTER UPDATE OF erased ON fact_changes
WHEN NEW.erased = 1
BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_note_removal AFTER DELETE ON owner_notes BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=OLD.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_web_site_removal AFTER DELETE ON web_sites BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=OLD.owner_id AND state='completed';
END;

CREATE TRIGGER erase_specialist_runs_on_mcp_server_removal AFTER DELETE ON mcp_servers BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=OLD.owner_id AND state='completed';
END;
