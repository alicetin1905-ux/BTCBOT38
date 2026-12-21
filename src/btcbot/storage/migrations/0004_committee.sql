-- Phase 7: AI committee. Everything needed to reconstruct a decision, and the
-- spending ledger. Money is stored in whole nano-dollars, rounded up.

CREATE TABLE committee_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    as_of_ms    INTEGER NOT NULL,
    payload     TEXT NOT NULL
);

-- Request parts, stored once per distinct text.
CREATE TABLE ai_texts (
    text_id TEXT PRIMARY KEY,
    body    TEXT NOT NULL
);

-- One row per request. It is written before the request is sent (RESERVED, at its
-- worst-case cost) and settled once. A crash leaves the full reservation counted.
CREATE TABLE ai_calls (
    call_id       TEXT PRIMARY KEY,
    decision_id   TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    started_at_ms INTEGER NOT NULL,
    month         TEXT NOT NULL,              -- UTC calendar month YYYY-MM
    status        TEXT NOT NULL,
    charged_nusd  INTEGER NOT NULL CHECK (charged_nusd >= 0),
    payload       TEXT NOT NULL
);
CREATE INDEX ai_calls_month ON ai_calls (month);
CREATE INDEX ai_calls_decision ON ai_calls (decision_id);
CREATE INDEX ai_calls_started ON ai_calls (started_at_ms);

CREATE TABLE committee_decisions (
    decision_id     TEXT PRIMARY KEY,
    snapshot_id     TEXT NOT NULL REFERENCES committee_snapshots (snapshot_id),
    symbol          TEXT NOT NULL,
    completed_at_ms INTEGER NOT NULL,
    outcome         TEXT NOT NULL,
    config          TEXT NOT NULL,            -- committee settings used
    payload         TEXT NOT NULL
);
CREATE INDEX committee_decisions_time ON committee_decisions (completed_at_ms);
