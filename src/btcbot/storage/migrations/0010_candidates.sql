-- Phase 13: what became of every trade candidate that the trading loop received.
CREATE TABLE candidate_outcomes (
    seq           INTEGER PRIMARY KEY,
    symbol        TEXT    NOT NULL,
    as_of_ms      INTEGER NOT NULL,            -- of the snapshot
    finished_ms   INTEGER NOT NULL,
    stage         TEXT    NOT NULL,
    payload       TEXT    NOT NULL
);
CREATE INDEX candidate_outcomes_symbol ON candidate_outcomes (symbol, stage);
CREATE INDEX candidate_outcomes_time ON candidate_outcomes (finished_ms);

CREATE TRIGGER candidate_outcomes_fixed BEFORE UPDATE ON candidate_outcomes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER candidate_outcomes_kept BEFORE DELETE ON candidate_outcomes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
