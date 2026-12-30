-- The practice account of the AI trial: it always chooses a trade. Its results are in
-- trial_results, with side PRACTICE. Nothing here is an order.
CREATE TABLE practice_decisions (
    decision_id   TEXT    PRIMARY KEY,
    trial_id      TEXT    NOT NULL REFERENCES trials (trial_id),
    as_of_ms      INTEGER NOT NULL,
    enters_ms     INTEGER NOT NULL,
    outcome       TEXT    NOT NULL,
    payload       TEXT    NOT NULL,
    UNIQUE (trial_id, as_of_ms)
);

CREATE TABLE practice_entries (
    decision_id   TEXT    NOT NULL REFERENCES practice_decisions (decision_id),
    symbol        TEXT    NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (decision_id, symbol)
);

CREATE TRIGGER practice_decisions_fixed BEFORE UPDATE ON practice_decisions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER practice_decisions_kept BEFORE DELETE ON practice_decisions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER practice_entries_fixed BEFORE UPDATE ON practice_entries
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER practice_entries_kept BEFORE DELETE ON practice_entries
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
