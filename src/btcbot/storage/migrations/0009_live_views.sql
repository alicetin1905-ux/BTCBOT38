-- Phase 12: what the running system last saw, its history, and the reports.

-- One row per component and coin ('' = not about a coin). Overwritten: only for display and
-- for the watchdog. No decision is ever made or reconstructed from it.
CREATE TABLE latest_views (
    component     TEXT    NOT NULL,
    symbol        TEXT    NOT NULL,
    at_ms         INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (component, symbol)
) WITHOUT ROWID;

-- One measurement per coin per minute.
CREATE TABLE market_samples (
    symbol        TEXT    NOT NULL,
    at_ms         INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (symbol, at_ms)
) WITHOUT ROWID;
CREATE INDEX market_samples_time ON market_samples (at_ms);

-- What every strategy said about a coin at one moment.
CREATE TABLE coin_scans (
    symbol        TEXT    NOT NULL,
    as_of_ms      INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (symbol, as_of_ms)
) WITHOUT ROWID;
CREATE INDEX coin_scans_time ON coin_scans (as_of_ms);

-- Every change of a health check. What does not change is not repeated.
CREATE TABLE health_changes (
    seq           INTEGER PRIMARY KEY,
    at_ms         INTEGER NOT NULL,
    name          TEXT    NOT NULL,
    state         TEXT    NOT NULL,
    detail        TEXT    NOT NULL
);
CREATE INDEX health_changes_time ON health_changes (at_ms);

-- A report of a finished period is made once. Reports of a period that still runs may repeat.
CREATE TABLE period_reports (
    report_id       TEXT PRIMARY KEY,          -- hash of the content
    kind            TEXT NOT NULL,
    period_start_ms INTEGER NOT NULL,
    generated_at_ms INTEGER NOT NULL,
    final           INTEGER NOT NULL CHECK (final IN (0, 1)),
    payload         TEXT NOT NULL
);
CREATE UNIQUE INDEX one_final_report ON period_reports (kind, period_start_ms) WHERE final = 1;

CREATE TRIGGER market_samples_fixed BEFORE UPDATE ON market_samples
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER coin_scans_fixed BEFORE UPDATE ON coin_scans
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER health_changes_fixed BEFORE UPDATE ON health_changes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER health_changes_kept BEFORE DELETE ON health_changes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER period_reports_fixed BEFORE UPDATE ON period_reports
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER period_reports_kept BEFORE DELETE ON period_reports
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
