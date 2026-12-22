"""Event storage: append-only reports, fetch log, releases and reactions.

Every read takes ``as_of`` so a caller can only see what was known then.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from btcbot.contracts.events import EventReaction, EventRelease, EventReport, SourceFetch
from btcbot.core.time import from_epoch_ms, to_epoch_ms

#: Fields that do not make a report "edited" when they differ. A publication time
#: that moves while the text stays the same is a republication, not news.
_VOLATILE = {"revision", "retrieved_at", "published_at"}


def content_hash(report: EventReport) -> str:
    return hashlib.sha256(report.model_dump_json(exclude=_VOLATILE).encode()).hexdigest()


class EventRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add_reports(self, reports: Sequence[EventReport]) -> int:
        """Store new and edited reports. Unchanged ones are a no-op. Returns rows added."""
        added = 0
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for r in reports:
                last = self._conn.execute(
                    "SELECT revision, content_hash, retrieved_at_ms FROM event_reports"
                    " WHERE source_id=? AND item_id=? ORDER BY revision DESC LIMIT 1",
                    (r.source_id, r.item_id),
                ).fetchone()
                digest = content_hash(r)
                if last is not None and last["content_hash"] == digest:
                    continue
                now = to_epoch_ms(r.retrieved_at)
                if last is not None and now < last["retrieved_at_ms"]:
                    raise ValueError(f"{r.key}: a revision cannot be older than the stored one")
                rev = r.model_copy(update={"revision": 1 if last is None else last["revision"] + 1})
                self._conn.execute(
                    "INSERT INTO event_reports (source_id, item_id, revision, retrieved_at_ms,"
                    " content_hash, payload) VALUES (?,?,?,?,?,?)",
                    (r.source_id, r.item_id, rev.revision, now, digest, rev.model_dump_json()),
                )
                added += 1
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return added

    def reports(self, as_of: datetime) -> list[EventReport]:
        rows = self._conn.execute(
            "SELECT payload FROM event_reports WHERE retrieved_at_ms <= ?"
            " ORDER BY retrieved_at_ms, source_id, item_id, revision",
            (to_epoch_ms(as_of),),
        )
        found = [EventReport.model_validate_json(p) for (p,) in rows]
        return [r for r in found if r.retrieved_at <= as_of]  # sub-millisecond safe

    def log_fetch(self, f: SourceFetch) -> None:
        self._conn.execute(
            "INSERT INTO event_fetches (source_id, at_ms, ok, items, rejected, coverage_until_ms,"
            " retry_at_ms, detail, coverage_from_ms) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                f.source_id,
                to_epoch_ms(f.at),
                int(f.ok),
                f.items,
                f.rejected,
                to_epoch_ms(f.coverage_until) if f.coverage_until else None,
                to_epoch_ms(f.retry_at) if f.retry_at else None,
                f.detail,
                to_epoch_ms(f.coverage_from) if f.coverage_from else None,
            ),
        )

    def fetches(self, as_of: datetime, source_id: str, limit: int = 50) -> list[SourceFetch]:
        """Oldest first. The last success is always included, however long ago it was."""
        t = to_epoch_ms(as_of)
        rows = self._conn.execute(
            "SELECT * FROM event_fetches WHERE id IN ("
            " SELECT id FROM (SELECT id FROM event_fetches WHERE source_id=? AND at_ms<=?"
            "  ORDER BY at_ms DESC, id DESC LIMIT ?)"
            " UNION SELECT id FROM (SELECT id FROM event_fetches WHERE source_id=? AND at_ms<=?"
            "  AND ok=1 ORDER BY at_ms DESC, id DESC LIMIT 1)) ORDER BY at_ms, id",
            (source_id, t, limit, source_id, t),
        )

        def when(ms: int | None) -> datetime | None:
            return None if ms is None else from_epoch_ms(ms)

        return [
            SourceFetch(
                source_id=r["source_id"],
                at=from_epoch_ms(r["at_ms"]),
                ok=bool(r["ok"]),
                items=r["items"],
                rejected=r["rejected"],
                coverage_from=when(r["coverage_from_ms"]),
                coverage_until=when(r["coverage_until_ms"]),
                retry_at=when(r["retry_at_ms"]),
                detail=r["detail"],
            )
            for r in rows
        ]

    def add_release(self, r: EventRelease) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO event_releases (event_id, released_at_ms, reason)"
            " VALUES (?,?,?)",
            (r.event_id, to_epoch_ms(r.released_at), r.reason),
        )

    def releases(self, as_of: datetime) -> list[EventRelease]:
        rows = self._conn.execute(
            "SELECT * FROM event_releases WHERE released_at_ms <= ? ORDER BY released_at_ms",
            (to_epoch_ms(as_of),),
        )
        return [
            EventRelease(
                event_id=r["event_id"],
                released_at=from_epoch_ms(r["released_at_ms"]),
                reason=r["reason"],
            )
            for r in rows
        ]

    def add_reaction(self, r: EventReaction) -> bool:
        """A measured reaction is final: a second measurement never replaces it."""
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO event_reactions (event_id, symbol, known_at_ms, payload)"
            " VALUES (?,?,?,?)",
            (r.event_id, r.symbol, to_epoch_ms(r.known_at), r.model_dump_json()),
        )
        return cur.rowcount == 1

    def reactions(self, as_of: datetime) -> list[EventReaction]:
        rows = self._conn.execute(
            "SELECT payload FROM event_reactions WHERE known_at_ms <= ?"
            " ORDER BY known_at_ms, event_id, symbol",
            (to_epoch_ms(as_of),),
        )
        return [EventReaction.model_validate_json(p) for (p,) in rows]
