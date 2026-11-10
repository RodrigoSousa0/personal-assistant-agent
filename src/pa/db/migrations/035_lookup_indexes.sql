-- Migration 035: indexes for lookups that searched by owner alone (audit, November 2026).
--
-- Indexes only: no table, column, trigger or row changes. Each one serves a statement that runs
-- on the supervisor's loop or inside the single write transaction and that walked every row of
-- the owner, so its cost grew with the store. Nothing runs ANALYZE, so the planner chooses by the
-- shape of the indexes; tests/integration/test_migration_035.py asks SQLite which index each
-- statement uses. The times below were measured on synthetic data built through the real
-- pipeline.

-- The dense lane asks, for each chunk in scope, whether a vector of the generation with the same
-- content hash exists. `chunk_vectors` is WITHOUT ROWID, so its primary key holds the 3 KB vector
-- and every probe read a wide row. This index answers from the three small columns: one query
-- over 50,000 chunks went from 3.4 to 5.3 s down to 0.2 s.
CREATE INDEX chunk_vectors_generation_chunk_hash
    ON chunk_vectors (generation_id, chunk_id, content_hash);

-- The retention pass asks whether the triage job of an event, or of the window that holds it, is
-- finished. Without this each candidate event scanned every finished job of the owner.
CREATE INDEX jobs_owner_source_event ON jobs (owner_id, source_event_id);

-- The trigger `retrieval_body_delete` (migration 005) removes the retrieval rows of a dropped
-- body by content hash; it searched every retrieval row of the owner for each body. With the
-- index above: one retention pass of 500 bodies held the single writer for 5.7 s at 12,000
-- events, and for 0.15 s with both indexes.
CREATE INDEX retrieval_documents_owner_hash ON retrieval_documents (owner_id, content_hash);

-- The newest run of a job (how a window was read, why a job failed, the one-time requeue).
CREATE INDEX runs_owner_job ON runs (owner_id, job_id);

-- Whether an obligation revision has a terminal preparation run, and how many attempts it used:
-- every look for the next task to prepare asks both.
CREATE INDEX runs_owner_prompt_stage ON runs (owner_id, prompt_version, failure_stage);

-- The calendar heads to project again, in head order. Every job materialization asks: 2.6 ms
-- down to 0.2 ms at 12,000 heads.
CREATE INDEX source_heads_owner_kind ON source_heads (owner_id, event_kind, head_seq);

-- An action by its logical effect key. `actions_effect_reservation` is a partial index (the
-- reserving states only), so a lookup in any state could not use it and read every action of the
-- owner.
CREATE INDEX actions_owner_effect_key
    ON actions (owner_id, logical_effect_key, effect_occurrence);
