-- Schema of the first CLI release. IF NOT EXISTS: databases created before
-- migrations existed already have these tables and are adopted as-is.
CREATE TABLE IF NOT EXISTS transactions (
    account      TEXT    NOT NULL,
    tx_key       TEXT    NOT NULL,
    booking_date TEXT    NOT NULL,
    value_date   TEXT,
    amount_cents INTEGER NOT NULL,   -- signed: negative = debit
    currency     TEXT    NOT NULL,
    label        TEXT,
    counterparty TEXT,
    first_seen   TEXT    NOT NULL,
    PRIMARY KEY (account, tx_key)
);
CREATE TABLE IF NOT EXISTS balances (
    account        TEXT    NOT NULL,
    balance_type   TEXT    NOT NULL,
    reference_date TEXT    NOT NULL,
    amount_cents   INTEGER NOT NULL,
    currency       TEXT    NOT NULL,
    fetched_at     TEXT    NOT NULL,
    PRIMARY KEY (account, balance_type, reference_date)
);
