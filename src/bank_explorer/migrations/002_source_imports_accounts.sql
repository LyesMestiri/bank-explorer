-- Origin of each operation, and the import (PDF statement) that brought it.
ALTER TABLE transactions ADD COLUMN source TEXT NOT NULL DEFAULT 'api'
    CHECK (source IN ('api', 'pdf'));
ALTER TABLE transactions ADD COLUMN import_id INTEGER REFERENCES imports(id);

-- One row per imported file (step 3). The file itself is never stored,
-- only its hash, so that an import is idempotent.
CREATE TABLE imports (
    id           INTEGER PRIMARY KEY,
    file_hash    TEXT    NOT NULL UNIQUE,
    account      TEXT    NOT NULL,
    period_start TEXT,
    period_end   TEXT,
    n_operations INTEGER NOT NULL,
    imported_at  TEXT    NOT NULL
);

-- Account metadata for the viewer, filled by the sync. No IBAN (masked
-- tail only), no API identifier, no session: those stay in state.json.
CREATE TABLE accounts (
    alias         TEXT PRIMARY KEY,
    bank          TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    currency      TEXT NOT NULL DEFAULT '',
    iban_masked   TEXT NOT NULL DEFAULT '-',
    consent_until TEXT,
    last_sync     TEXT
);
CREATE INDEX idx_transactions_account_date ON transactions(account, booking_date);
