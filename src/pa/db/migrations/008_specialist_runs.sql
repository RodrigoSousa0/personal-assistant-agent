-- Pending claims survive a crash: another call cannot reset the shared episode budget.
CREATE TABLE specialist_runs (
    owner_id TEXT NOT NULL REFERENCES owners(owner_id),
    request_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    owner_epoch INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','completed','invalidated')),
    output_json TEXT,
    PRIMARY KEY(owner_id,request_key),
    CHECK ((state='completed') = (output_json IS NOT NULL)),
    CHECK (length(CAST(output_json AS BLOB))<=32768),
    FOREIGN KEY(owner_id,episode_id) REFERENCES episodes(owner_id,episode_id)
);
CREATE UNIQUE INDEX specialist_episode_claim ON specialist_runs(owner_id,episode_id)
WHERE state='pending';
CREATE TRIGGER context_specialist_derivatives AFTER UPDATE OF epoch ON context_versions BEGIN
    UPDATE specialist_runs SET state='invalidated',output_json=NULL
    WHERE owner_id=NEW.owner_id AND owner_epoch<>NEW.epoch;
END;
