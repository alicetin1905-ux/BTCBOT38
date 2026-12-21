-- Phase 6: events. Reports are append-only; stories and risk are derived, never stored.

CREATE TABLE event_reports (
    source_id        TEXT    NOT NULL,
    item_id          TEXT    NOT NULL,
    revision         INTEGER NOT NULL,
    retrieved_at_ms  INTEGER NOT NULL,
    content_hash     TEXT    NOT NULL,
    payload          TEXT    NOT NULL,  -- EventReport contract JSON
    PRIMARY KEY (source_id, item_id, revision)
) WITHOUT ROWID;
CREATE INDEX idx_event_reports_retrieved ON event_reports (retrieved_at_ms);

CREATE TABLE event_fetches (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id          TEXT    NOT NULL,
    at_ms              INTEGER NOT NULL,
    ok                 INTEGER NOT NULL,
    items              INTEGER NOT NULL,
    rejected           INTEGER NOT NULL,
    coverage_until_ms  INTEGER,
    retry_at_ms        INTEGER,
    detail             TEXT    NOT NULL
);
CREATE INDEX idx_event_fetches_source ON event_fetches (source_id, at_ms);

CREATE TABLE event_releases (
    event_id        TEXT    NOT NULL,
    released_at_ms  INTEGER NOT NULL,
    reason          TEXT    NOT NULL,
    PRIMARY KEY (event_id, released_at_ms)
) WITHOUT ROWID;

CREATE TABLE event_reactions (
    event_id     TEXT    NOT NULL,
    symbol       TEXT    NOT NULL,
    known_at_ms  INTEGER NOT NULL,
    payload      TEXT    NOT NULL,  -- EventReaction contract JSON
    PRIMARY KEY (event_id, symbol)
) WITHOUT ROWID;
