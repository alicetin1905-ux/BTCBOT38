-- Real liquidations as Bybit pushed them. No history exists, so they are kept from now on.
CREATE TABLE liquidations (
    symbol        TEXT    NOT NULL,
    at_ms         INTEGER NOT NULL,
    side          TEXT    NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    size          TEXT    NOT NULL,
    price         TEXT    NOT NULL
);
CREATE INDEX liquidations_by_time ON liquidations (symbol, at_ms);

-- When the stream was heard. Silence outside these times is not "no liquidations".
CREATE TABLE liquidations_heard (
    symbol        TEXT    NOT NULL,
    start_ms      INTEGER NOT NULL,
    end_ms        INTEGER NOT NULL,
    PRIMARY KEY (symbol, start_ms)
) WITHOUT ROWID;

CREATE TRIGGER liquidations_fixed BEFORE UPDATE ON liquidations
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER liquidations_kept BEFORE DELETE ON liquidations
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
