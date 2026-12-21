-- Phase 6b: a calendar states from when it is complete, not only until when.

ALTER TABLE event_fetches ADD COLUMN coverage_from_ms INTEGER;
