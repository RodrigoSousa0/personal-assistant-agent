-- Migration 018 is reserved for slice D3.9 (poison quarantine). This placeholder only keeps the
-- gap-free numbering check in `load_migrations` satisfied on the D3.12 branch, where 019 exists
-- first. The integration owner deletes this file when D3.9's real 018 is merged; it changes no
-- schema.
SELECT 1;
