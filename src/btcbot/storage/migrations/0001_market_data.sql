-- Phase 2: market data. Decimals are TEXT (exact round-trip); times are UTC epoch ms.

CREATE TABLE candles (
    symbol        TEXT    NOT NULL,
    timeframe     TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    open_time_ms  INTEGER NOT NULL,
    open          TEXT    NOT NULL,
    high          TEXT    NOT NULL,
    low           TEXT    NOT NULL,
    close         TEXT    NOT NULL,
    volume        TEXT    NOT NULL,
    turnover      TEXT    NOT NULL,
    source_ts_ms  INTEGER NOT NULL,
    ingest_ts_ms  INTEGER NOT NULL,
    PRIMARY KEY (symbol, timeframe, source, open_time_ms)
) WITHOUT ROWID;

CREATE TABLE instruments (
    symbol           TEXT    NOT NULL,
    retrieved_at_ms  INTEGER NOT NULL,
    payload          TEXT    NOT NULL,  -- Instrument contract JSON
    PRIMARY KEY (symbol, retrieved_at_ms)
) WITHOUT ROWID;

CREATE TABLE funding_rates (
    symbol           TEXT    NOT NULL,
    funding_time_ms  INTEGER NOT NULL,
    funding_rate     TEXT    NOT NULL,
    source           TEXT    NOT NULL,
    source_ts_ms     INTEGER NOT NULL,
    ingest_ts_ms     INTEGER NOT NULL,
    PRIMARY KEY (symbol, funding_time_ms)
) WITHOUT ROWID;

CREATE TABLE open_interest (
    symbol         TEXT    NOT NULL,
    interval       TEXT    NOT NULL,
    ts_ms          INTEGER NOT NULL,
    open_interest  TEXT    NOT NULL,
    source         TEXT    NOT NULL,
    ingest_ts_ms   INTEGER NOT NULL,
    PRIMARY KEY (symbol, interval, ts_ms)
) WITHOUT ROWID;

CREATE TABLE long_short_ratio (
    symbol        TEXT    NOT NULL,
    period        TEXT    NOT NULL,
    ts_ms         INTEGER NOT NULL,
    buy_ratio     TEXT    NOT NULL,
    sell_ratio    TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    ingest_ts_ms  INTEGER NOT NULL,
    PRIMARY KEY (symbol, period, ts_ms)
) WITHOUT ROWID;

CREATE TABLE data_quality_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    kind             TEXT    NOT NULL,
    severity         TEXT    NOT NULL,
    detected_at_ms   INTEGER NOT NULL,
    symbol           TEXT,
    timeframe        TEXT,
    stream           TEXT,
    window_start_ms  INTEGER,
    window_end_ms    INTEGER,
    details          TEXT    NOT NULL
);
CREATE INDEX idx_dq_detected ON data_quality_events (detected_at_ms);
