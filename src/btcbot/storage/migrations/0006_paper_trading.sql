-- Phase 9: the simulated account, its trades and the audit trail. PAPER ONLY.

-- One account per database. "version" rises with every change: a second process that
-- still works with older state is refused.
CREATE TABLE paper_account (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    kind           TEXT NOT NULL CHECK (kind IN ('PAPER', 'STUDY')),
    created_at_ms  INTEGER NOT NULL,
    version        INTEGER NOT NULL,
    last_equity    TEXT NOT NULL,
    last_at_ms     INTEGER NOT NULL
);

CREATE TABLE trade_proposals (
    proposal_id   TEXT PRIMARY KEY,
    strategy_id   TEXT NOT NULL,
    setup_id      TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    payload       TEXT NOT NULL
);

CREATE TABLE risk_approvals (
    proposal_id   TEXT PRIMARY KEY REFERENCES trade_proposals (proposal_id),
    approved      INTEGER NOT NULL,
    decided_at_ms INTEGER NOT NULL,
    payload       TEXT NOT NULL             -- approval, conditions and portfolio at that moment
);

-- Current state of each trade. "entered" is set once an entry order exists.
CREATE TABLE trade_states (
    entity_id   TEXT PRIMARY KEY,
    state       TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    setup_id    TEXT NOT NULL,
    entered     INTEGER NOT NULL DEFAULT 0,
    changed_ms  INTEGER NOT NULL
);
CREATE UNIQUE INDEX one_entry_per_setup ON trade_states (strategy_id, setup_id) WHERE entered = 1;
CREATE UNIQUE INDEX one_trade_per_symbol ON trade_states (symbol)
    WHERE state IN ('ENTRY_PENDING', 'OPEN', 'PARTIAL_TP1', 'PARTIAL_TP2');

CREATE TABLE state_transitions (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id  TEXT NOT NULL REFERENCES trade_states (entity_id),
    from_state TEXT NOT NULL,
    to_state   TEXT NOT NULL,
    at_ms      INTEGER NOT NULL,
    actor      TEXT NOT NULL,
    reason     TEXT NOT NULL
);

CREATE TABLE paper_orders (
    order_id    TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES trade_proposals (proposal_id),
    status      TEXT NOT NULL,
    payload     TEXT NOT NULL
);

CREATE TABLE paper_positions (
    position_id TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    state       TEXT NOT NULL,
    payload     TEXT NOT NULL
);

CREATE TABLE paper_fills (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    fill_id     TEXT NOT NULL UNIQUE,
    position_id TEXT NOT NULL,
    at_ms       INTEGER NOT NULL,
    payload     TEXT NOT NULL
);

CREATE TABLE account_ledger (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id    TEXT NOT NULL UNIQUE,
    at_ms       INTEGER NOT NULL,
    trading_day TEXT NOT NULL,
    kind        TEXT NOT NULL,
    amount      TEXT NOT NULL,
    position_id TEXT
);

CREATE TABLE daily_risk_state (
    trading_day         TEXT PRIMARY KEY,
    start_of_day_equity TEXT NOT NULL,
    trades              INTEGER NOT NULL,
    locked_at_ms        INTEGER,
    lock_reason         TEXT
);

-- Last price per symbol, to value open positions after a restart.
CREATE TABLE paper_marks (
    symbol  TEXT PRIMARY KEY,
    price   TEXT NOT NULL,
    at_ms   INTEGER NOT NULL
);

CREATE TRIGGER trade_proposals_fixed BEFORE UPDATE ON trade_proposals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trade_proposals_kept BEFORE DELETE ON trade_proposals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER risk_approvals_fixed BEFORE UPDATE ON risk_approvals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER risk_approvals_kept BEFORE DELETE ON risk_approvals
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER state_transitions_fixed BEFORE UPDATE ON state_transitions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER state_transitions_kept BEFORE DELETE ON state_transitions
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER paper_fills_fixed BEFORE UPDATE ON paper_fills
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER paper_fills_kept BEFORE DELETE ON paper_fills
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER account_ledger_fixed BEFORE UPDATE ON account_ledger
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER account_ledger_kept BEFORE DELETE ON account_ledger
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER trade_states_kept BEFORE DELETE ON trade_states
BEGIN SELECT RAISE(ABORT, 'append-only') ; END;
CREATE TRIGGER daily_risk_state_kept BEFORE DELETE ON daily_risk_state
BEGIN SELECT RAISE(ABORT, 'a trading day cannot be reset') ; END;
CREATE TRIGGER daily_risk_state_strict BEFORE UPDATE ON daily_risk_state
WHEN NEW.trading_day <> OLD.trading_day
  OR NEW.start_of_day_equity <> OLD.start_of_day_equity
  OR NEW.trades < OLD.trades
  OR (OLD.locked_at_ms IS NOT NULL AND NEW.locked_at_ms IS NOT OLD.locked_at_ms)
BEGIN SELECT RAISE(ABORT, 'a trading day cannot be reset') ; END;
CREATE TRIGGER paper_account_kind BEFORE UPDATE OF kind, created_at_ms ON paper_account
BEGIN SELECT RAISE(ABORT, 'the kind of an account is fixed') ; END;
