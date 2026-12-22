-- Phase 11: decisions with what was known then, what followed, reviews and experiments.
-- Nothing here is ever changed or removed.
CREATE TABLE decision_records (
    record_id   TEXT PRIMARY KEY,             -- hash of the content
    source      TEXT NOT NULL,
    subject     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    strategy_id TEXT,
    as_of_ms    INTEGER NOT NULL,
    payload     TEXT NOT NULL,
    UNIQUE (source, subject)                  -- one decision, one record
);
CREATE INDEX decision_records_time ON decision_records (as_of_ms);

-- basis: 'ACCOUNT', or the name of the alternative.
CREATE TABLE decision_outcomes (
    record_id   TEXT NOT NULL REFERENCES decision_records (record_id),
    basis       TEXT NOT NULL,
    known_at_ms INTEGER NOT NULL,
    payload     TEXT NOT NULL,
    PRIMARY KEY (record_id, basis)
);
CREATE INDEX decision_outcomes_known ON decision_outcomes (basis, known_at_ms);

CREATE TABLE supervisor_reviews (
    review_id       TEXT PRIMARY KEY,
    proposal_id     TEXT NOT NULL UNIQUE,
    verdict         TEXT NOT NULL,
    completed_at_ms INTEGER NOT NULL,
    payload         TEXT NOT NULL
);

CREATE TABLE change_proposals (
    proposal_id   TEXT PRIMARY KEY,
    strategy_id   TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    payload       TEXT NOT NULL
);

-- Written before the run: a run that was stopped is still an attempt.
CREATE TABLE experiments (
    experiment_id TEXT PRIMARY KEY,
    proposal_id   TEXT NOT NULL REFERENCES change_proposals (proposal_id),
    strategy_id   TEXT NOT NULL,
    attempt       INTEGER NOT NULL,
    started_at_ms INTEGER NOT NULL,
    payload       TEXT NOT NULL,
    UNIQUE (strategy_id, attempt)
);

CREATE TABLE experiment_results (
    experiment_id TEXT PRIMARY KEY REFERENCES experiments (experiment_id),
    payload       TEXT NOT NULL
);

CREATE TRIGGER decision_records_fixed BEFORE UPDATE ON decision_records
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER decision_records_kept BEFORE DELETE ON decision_records
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER decision_outcomes_fixed BEFORE UPDATE ON decision_outcomes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER decision_outcomes_kept BEFORE DELETE ON decision_outcomes
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER supervisor_reviews_fixed BEFORE UPDATE ON supervisor_reviews
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER supervisor_reviews_kept BEFORE DELETE ON supervisor_reviews
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER change_proposals_fixed BEFORE UPDATE ON change_proposals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER change_proposals_kept BEFORE DELETE ON change_proposals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER experiments_fixed BEFORE UPDATE ON experiments
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER experiments_kept BEFORE DELETE ON experiments
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER experiment_results_fixed BEFORE UPDATE ON experiment_results
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER experiment_results_kept BEFORE DELETE ON experiment_results
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
