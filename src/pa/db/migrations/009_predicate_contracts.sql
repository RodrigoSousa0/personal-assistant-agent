-- D4.2c: confirmed kinds and non-content contract identity. Retained payloads/hashes stay intact.
ALTER TABLE entities ADD COLUMN kind TEXT NOT NULL DEFAULT 'generic'
    CHECK (kind IN ('generic','person','project','context'));

ALTER TABLE fact_changes ADD COLUMN contract_version TEXT NOT NULL DEFAULT 'legacy-v1'
    CHECK (length(contract_version) BETWEEN 1 AND 64);

-- Existing scalar payloads must not silently acquire set semantics. Refresh derived context.
-- Existing epoch triggers invalidate preparations, pages and specialist outputs atomically.
UPDATE context_versions SET epoch=epoch+1;
