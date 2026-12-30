"""The parts of the dashboard as the API gives them, and when each of them changed.

Every answer has the same envelope. ``version`` names the state of the data the answer was
made from: a client that has this version already has nothing new to fetch, and a new
answer replaces the old one completely.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.core.time import utc_now
from btcbot.reporting.views import SECTIONS, Source, View, ViewStatus, as_json
from btcbot.storage.db import connect, connect_read_only
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.watchdog.checks import examine

log = logging.getLogger("btcbot.api")


@contextmanager
def reading(db: Path) -> Iterator[sqlite3.Connection]:
    """One consistent look at the database, without any possibility to change it.

    Without a file: an empty database in memory, so every answer is "nothing yet"."""
    with closing(connect_read_only(db) if db.is_file() else connect(":memory:")) as conn:
        conn.execute("BEGIN")
        yield conn


# ----------------------------------------------------- the two extra sections
def system(x: Source) -> View:
    h, live = examine(x.conn, x.cfg, x.now), x.live
    size = x.conn.execute("PRAGMA page_count").fetchone()[0]
    size *= x.conn.execute("PRAGMA page_size").fetchone()[0]
    data = {
        "state": h.state,
        "entries_allowed": h.entries_allowed,
        "blocking": [c.name for c in h.blocking],
        "checks": [c.model_dump(mode="json") for c in h.checks],
        "heartbeats": [b.model_dump(mode="json") for b in live.beats().values()],
        "changes": list(reversed(live.health_changes(x.now - timedelta(days=1), x.now)))[:100],
        "problems": [
            e.model_dump(mode="json") for e in MarketRepository(x.conn).quality_events(50)
        ],
        "database_mb": round(size / 1_000_000, 1),
        "note": "open positions are kept and followed, also when new entries are blocked",
    }
    return View(ViewStatus.OK, data, h.as_of)


def reports(x: Source) -> View:
    rows = LiveRepository(x.conn).reports()
    if not rows:
        return View(ViewStatus.EMPTY, {"reports": []}, None, ("no report was made yet",))
    data = {"reports": rows, "timezone": x.cfg.reporting.timezone}
    return View(ViewStatus.OK, data)


VIEWS: dict[str, Callable[[Source], View]] = SECTIONS | {"system": system, "reports": reports}
#: Sections about one coin.
PER_COIN = frozenset({"structure", "liquidity", "orderflow", "btc"})

# ------------------------------------------------------------------ versions
_MARKS = {
    "live": "SELECT MAX(at_ms) FROM latest_views WHERE component IN ('ticker', 'microstructure')",
    "scan": "SELECT MAX(as_of_ms) || '.' || COUNT(*) FROM coin_scans",
    "candidates": "SELECT COUNT(*) FROM candidate_outcomes",
    "paper": "SELECT version || '.' || last_at_ms FROM paper_account",
    "committee": "SELECT COUNT(*) FROM committee_decisions",
    "reviews": "SELECT COUNT(*) FROM supervisor_reviews",
    "events": "SELECT (SELECT COUNT(*) FROM event_reports) || '.' ||"
    " (SELECT COUNT(*) FROM event_fetches)",
    "memory": "SELECT (SELECT COUNT(*) FROM decision_records) || '.' ||"
    " (SELECT COUNT(*) FROM decision_outcomes) || '.' ||"
    " (SELECT COUNT(*) FROM change_proposals) || '.' ||"
    " (SELECT COUNT(*) FROM experiment_results)",
    "study": "SELECT (SELECT COUNT(*) FROM strategy_status) || '.' ||"
    " (SELECT COUNT(*) FROM validation_runs) || '.' || (SELECT COUNT(*) FROM backtest_runs)",
    "watch": "SELECT (SELECT COUNT(*) FROM watches) || '.' ||"
    " (SELECT COALESCE(SUM(until_ms), 0) FROM watch_results)",
    "trial": "SELECT (SELECT COUNT(*) FROM trials) || '.' ||"
    " (SELECT COUNT(*) FROM trial_playbooks) || '.' ||"
    " (SELECT COUNT(*) FROM trial_decisions) || '.' ||"
    " (SELECT COUNT(*) FROM trial_entries) || '.' ||"
    " (SELECT COUNT(*) FROM practice_decisions) || '.' ||"
    " (SELECT COUNT(*) FROM practice_entries) || '.' ||"
    " (SELECT COALESCE(SUM(until_ms), 0) FROM trial_results)",
    "reports": "SELECT COUNT(*) FROM period_reports",
    "health": "SELECT MAX(seq) FROM health_changes",
}
#: What a section depends on, and after how many seconds it ages without any new data.
DEPENDS: dict[str, tuple[tuple[str, ...], int]] = {
    "market": (("live", "scan"), 10),
    "scanner": (("scan", "committee", "candidates"), 15),
    "committee": (("committee",), 0),
    "strategies": (("study", "paper"), 0),
    "watching": (("watch",), 0),
    "ai-trial": (("trial",), 15),
    "trading": (("paper",), 30),
    "risk": (("paper",), 30),
    "structure": (("scan",), 30),
    "liquidity": (("live", "scan"), 15),
    "orderflow": (("live",), 15),
    "btc": (("scan",), 30),
    "events": (("events",), 60),
    "memory": (("memory",), 0),
    "supervisor": (("reviews",), 0),
    "system": (("health", "scan"), 5),
    "reports": (("reports",), 0),
}


def versions(conn: sqlite3.Connection, now: datetime) -> dict[str, str]:
    marks = {}
    for name, sql in _MARKS.items():
        row = conn.execute(sql).fetchone()
        marks[name] = "-" if row is None or row[0] is None else str(row[0])
    out = {}
    for section, (needs, ages) in DEPENDS.items():
        parts = [marks[n] for n in needs]
        if ages:
            parts.append(str(int(now.timestamp()) // ages))
        out[section] = "/".join(parts)
    return out


class Sections:
    """Answers per section, remembered as long as nothing changed."""

    def __init__(
        self, cfg: AppConfig, db: Path, clock: Callable[[], datetime] = utc_now, keep: int = 64
    ) -> None:
        self.cfg, self.db, self._clock, self._keep = cfg, db, clock, keep
        self._answers: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._work = threading.Lock()  # one at a time: threads make reading slower, not faster

    def versions(self) -> dict[str, str]:
        """Empty when the database cannot be read; the sections themselves say why."""
        try:
            with reading(self.db) as conn:
                return versions(conn, self._clock())
        except sqlite3.Error:
            log.exception("versions failed")
            return {}

    def answer(self, name: str, symbol: str) -> dict[str, Any]:
        """Never raises: an error is an answer, so that the other sections go on."""
        began, now, version = time.perf_counter(), self._clock(), ""
        coin = symbol if name in PER_COIN else ""
        try:
            with self._work, reading(self.db) as conn:
                version = versions(conn, now)[name]
                key = (name, coin, version)
                with self._lock:
                    if key in self._answers:
                        self._answers.move_to_end(key)
                        return self._answers[key]
                v = VIEWS[name](Source(conn, self.cfg, now, symbol))
                out = self._envelope(name, version, now, v.status.value, v.as_of, v.missing, v.data)
        except Exception as e:
            log.exception("section failed", extra={"section": name})
            text = f"{type(e).__name__}: {e}"[:300]
            if isinstance(e, sqlite3.OperationalError) and "no such" in str(e):
                text += " (the database is older than this program: start the market process once)"
            return self._envelope(name, version, now, "ERROR", None, (text,), None)
        with self._lock:
            self._answers[key] = out
            while len(self._answers) > self._keep:
                self._answers.popitem(last=False)
        took = time.perf_counter() - began
        if took > 1:
            log.warning("slow section", extra={"section": name, "seconds": round(took, 2)})
        return out

    @staticmethod
    def _envelope(
        name: str,
        version: str,
        now: datetime,
        status: str,
        as_of: datetime | None,
        missing: tuple[str, ...],
        data: Any,
    ) -> dict[str, Any]:
        body = {
            "section": name,
            "version": version,
            "status": status,
            "generated_at": now,
            "as_of": as_of,
            "missing": list(missing),
            "paper_trading_only": True,
            "data": data,
        }
        found = as_json(body)
        assert isinstance(found, dict)
        return found
