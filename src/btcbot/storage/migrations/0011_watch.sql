-- Rejected strategies followed on live prices. Hypothetical: nothing here is an order.
CREATE TABLE watches (
    watch_id      TEXT    PRIMARY KEY,
    strategy_id   TEXT    NOT NULL,
    started_ms    INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    UNIQUE (strategy_id, started_ms)
);

-- Every period that was judged, one after the other without a hole.
CREATE TABLE watch_periods (
    watch_id      TEXT    NOT NULL REFERENCES watches (watch_id),
    start_ms      INTEGER NOT NULL,
    end_ms        INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (watch_id, start_ms),
    CHECK (end_ms > start_ms)
);

CREATE TABLE watch_signals (
    watch_id      TEXT    NOT NULL REFERENCES watches (watch_id),
    as_of_ms      INTEGER NOT NULL,
    symbol        TEXT    NOT NULL,
    signal        TEXT    NOT NULL,
    btc           TEXT,                        -- the BTC assessment it was based on
    PRIMARY KEY (watch_id, as_of_ms, symbol)
);

-- Calculated from the signals and the candles; the newest calculation replaces the last.
CREATE TABLE watch_results (
    watch_id      TEXT    PRIMARY KEY REFERENCES watches (watch_id),
    until_ms      INTEGER NOT NULL,
    payload       TEXT    NOT NULL
);

CREATE TRIGGER watches_fixed BEFORE UPDATE ON watches
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER watches_kept BEFORE DELETE ON watches
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER watch_periods_fixed BEFORE UPDATE ON watch_periods
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER watch_periods_kept BEFORE DELETE ON watch_periods
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER watch_signals_fixed BEFORE UPDATE ON watch_signals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER watch_signals_kept BEFORE DELETE ON watch_signals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
