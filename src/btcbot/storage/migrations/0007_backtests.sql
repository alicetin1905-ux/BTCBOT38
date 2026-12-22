-- Studies on history and their evidence. Nothing here is ever changed or removed.
CREATE TABLE backtest_runs (
    run_id         TEXT PRIMARY KEY,
    created_at_ms  INTEGER NOT NULL,
    payload        TEXT NOT NULL
);

-- account: the strategy that traded alone on it, or 'portfolio'.
CREATE TABLE backtest_trades (
    run_id   TEXT NOT NULL REFERENCES backtest_runs (run_id),
    account  TEXT NOT NULL,
    seq      INTEGER NOT NULL,
    payload  TEXT NOT NULL,
    PRIMARY KEY (run_id, account, seq)
);

CREATE TABLE backtest_equity (
    run_id   TEXT NOT NULL REFERENCES backtest_runs (run_id),
    account  TEXT NOT NULL,
    day      TEXT NOT NULL,
    payload  TEXT NOT NULL,
    PRIMARY KEY (run_id, account, day)
);

-- One use of the final test period per strategy version and parameter set.
CREATE TABLE holdout_uses (
    strategy_id      TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    parameter_hash   TEXT NOT NULL,
    run_id           TEXT NOT NULL REFERENCES backtest_runs (run_id),
    started_at_ms    INTEGER NOT NULL,
    start_ms         INTEGER NOT NULL,
    end_ms           INTEGER NOT NULL,
    PRIMARY KEY (strategy_id, strategy_version, parameter_hash)
);

CREATE TABLE holdout_results (
    strategy_id      TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    parameter_hash   TEXT NOT NULL,
    payload          TEXT NOT NULL,
    PRIMARY KEY (strategy_id, strategy_version, parameter_hash),
    FOREIGN KEY (strategy_id, strategy_version, parameter_hash)
        REFERENCES holdout_uses (strategy_id, strategy_version, parameter_hash)
);

CREATE TRIGGER backtest_runs_fixed BEFORE UPDATE ON backtest_runs
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER backtest_runs_kept BEFORE DELETE ON backtest_runs
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER backtest_trades_fixed BEFORE UPDATE ON backtest_trades
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER backtest_trades_kept BEFORE DELETE ON backtest_trades
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER backtest_equity_fixed BEFORE UPDATE ON backtest_equity
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER backtest_equity_kept BEFORE DELETE ON backtest_equity
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER holdout_uses_fixed BEFORE UPDATE ON holdout_uses
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER holdout_uses_kept BEFORE DELETE ON holdout_uses
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER holdout_results_fixed BEFORE UPDATE ON holdout_results
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER holdout_results_kept BEFORE DELETE ON holdout_results
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
