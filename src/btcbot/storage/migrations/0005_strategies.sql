-- Phase 8: strategy versions, their evidence and status, tournament runs and journals.
-- Everything is append-only: the triggers refuse a change or removal.

CREATE TABLE strategy_versions (
    strategy_id    TEXT NOT NULL,
    version        TEXT NOT NULL,
    parameter_hash TEXT NOT NULL,
    created_at_ms  INTEGER NOT NULL,
    payload        TEXT NOT NULL,             -- hypothesis and all parameters
    PRIMARY KEY (strategy_id, version)
);

-- Results of the validation stages. Written by the runs of Phase 10 and later.
CREATE TABLE validation_runs (
    run_id         TEXT PRIMARY KEY,
    stage          TEXT NOT NULL,
    strategy_id    TEXT NOT NULL,
    version        TEXT NOT NULL,
    finished_at_ms INTEGER NOT NULL,
    payload        TEXT NOT NULL,
    FOREIGN KEY (strategy_id, version) REFERENCES strategy_versions (strategy_id, version)
);

-- The newest row is the current status.
CREATE TABLE strategy_status (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    version     TEXT NOT NULL,
    status      TEXT NOT NULL,
    at_ms       INTEGER NOT NULL,
    by_whom     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    FOREIGN KEY (strategy_id, version) REFERENCES strategy_versions (strategy_id, version)
);

CREATE TABLE tournament_runs (
    run_id        TEXT PRIMARY KEY,
    created_at_ms INTEGER NOT NULL,
    payload       TEXT NOT NULL
);

-- One journal per strategy per run.
CREATE TABLE tournament_trades (
    run_id      TEXT NOT NULL REFERENCES tournament_runs (run_id),
    strategy_id TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    payload     TEXT NOT NULL,
    PRIMARY KEY (run_id, strategy_id, seq)
);

CREATE TRIGGER strategy_versions_fixed BEFORE UPDATE ON strategy_versions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER strategy_versions_kept BEFORE DELETE ON strategy_versions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER validation_runs_fixed BEFORE UPDATE ON validation_runs
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER validation_runs_kept BEFORE DELETE ON validation_runs
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER strategy_status_fixed BEFORE UPDATE ON strategy_status
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER strategy_status_kept BEFORE DELETE ON strategy_status
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER tournament_runs_fixed BEFORE UPDATE ON tournament_runs
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER tournament_trades_fixed BEFORE UPDATE ON tournament_trades
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
