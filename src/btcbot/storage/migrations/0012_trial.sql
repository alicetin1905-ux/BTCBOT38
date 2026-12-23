-- The AI trial. An experiment on accounts of its own: nothing here is an order.
CREATE TABLE trials (
    trial_id      TEXT    PRIMARY KEY,
    started_ms    INTEGER NOT NULL UNIQUE,
    payload       TEXT    NOT NULL
);

-- The strategies the AI wrote, with their test on stored candles.
CREATE TABLE trial_playbooks (
    playbook_id   TEXT    PRIMARY KEY,
    trial_id      TEXT    NOT NULL REFERENCES trials (trial_id),
    number        INTEGER NOT NULL,
    made_ms       INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    UNIQUE (trial_id, number)
);

-- Every question to the AI with its answer, also when there was none.
CREATE TABLE trial_decisions (
    decision_id   TEXT    PRIMARY KEY,
    trial_id      TEXT    NOT NULL REFERENCES trials (trial_id),
    as_of_ms      INTEGER NOT NULL,
    enters_ms     INTEGER NOT NULL,
    outcome       TEXT    NOT NULL,
    payload       TEXT    NOT NULL,
    UNIQUE (trial_id, as_of_ms)
);

-- What the checks said about each trade the AI wanted.
CREATE TABLE trial_entries (
    decision_id   TEXT    NOT NULL REFERENCES trial_decisions (decision_id),
    symbol        TEXT    NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (decision_id, symbol)
);

-- Calculated from the rows above and the candles; the newest calculation replaces the last.
CREATE TABLE trial_results (
    trial_id      TEXT    NOT NULL REFERENCES trials (trial_id),
    side          TEXT    NOT NULL,
    until_ms      INTEGER NOT NULL,
    payload       TEXT    NOT NULL,
    PRIMARY KEY (trial_id, side)
);

CREATE TRIGGER trials_fixed BEFORE UPDATE ON trials
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trials_kept BEFORE DELETE ON trials
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_playbooks_fixed BEFORE UPDATE ON trial_playbooks
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_playbooks_kept BEFORE DELETE ON trial_playbooks
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_decisions_fixed BEFORE UPDATE ON trial_decisions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_decisions_kept BEFORE DELETE ON trial_decisions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_entries_fixed BEFORE UPDATE ON trial_entries
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trial_entries_kept BEFORE DELETE ON trial_entries
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
