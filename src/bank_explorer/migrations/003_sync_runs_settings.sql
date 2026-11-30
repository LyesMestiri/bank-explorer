-- Run log of the sync (counts and errors only) and non-secret app settings.
CREATE TABLE IF NOT EXISTS sync_runs (
    id             INTEGER PRIMARY KEY,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    trigger        TEXT NOT NULL CHECK (trigger IN ('schedule', 'manual', 'cli')),
    accounts       INTEGER NOT NULL DEFAULT 0,
    new_operations INTEGER NOT NULL DEFAULT 0,
    errors         INTEGER NOT NULL DEFAULT 0,
    detail         TEXT NOT NULL DEFAULT ''  -- one line per account: alias, count or error code
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
