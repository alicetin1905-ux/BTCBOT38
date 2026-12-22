"""Make and store reports. A finished period gets exactly one final report."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.operations import PeriodKind, PeriodReport
from btcbot.core.time import from_epoch_ms
from btcbot.reporting.build import build
from btcbot.reporting.periods import Period, current, previous
from btcbot.storage.db import connect
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository

#: How far back missing reports are made.
BACK = {PeriodKind.DAILY: 14, PeriodKind.WEEKLY: 6, PeriodKind.MONTHLY: 3}
#: The last data of a period need a moment to arrive.
SETTLE = timedelta(minutes=2)
#: A final report is made once. While candles are missing it waits this long for repair: the
#: public archive has a day only after it ended.
WAIT = timedelta(hours=12)


def first_evidence(conn: sqlite3.Connection) -> datetime | None:
    """When this system started to record anything about itself."""
    rows = [
        conn.execute(f"SELECT MIN({column}) FROM {table}").fetchone()[0]  # noqa: S608 - fixed names
        for table, column in (
            ("market_samples", "at_ms"),
            ("coin_scans", "as_of_ms"),
            ("account_ledger", "at_ms"),
        )
    ]
    known = [x for x in rows if x is not None]
    return from_epoch_ms(min(known)) if known else None


def _candles_complete(conn: sqlite3.Connection, cfg: AppConfig, p: Period) -> bool:
    repo, wanted = MarketRepository(conn), (p.end - p.start) // Timeframe.M5.duration
    return all(
        repo.bar_count(s, Timeframe.M5, p.start, p.end) >= wanted for s in cfg.universe.symbols
    )


def due(conn: sqlite3.Connection, cfg: AppConfig, now: datetime) -> list[Period]:
    """Finished periods without a final report, oldest first."""
    zone, began, out = cfg.reporting.timezone, first_evidence(conn), []
    if began is None:
        return []
    live = LiveRepository(conn)
    for kind, back in BACK.items():
        p = current(kind, now, zone)
        for _ in range(back):
            p = previous(p, zone)
            if p.end <= began:
                break
            if p.end + SETTLE > now or live.final_report(kind, p.start) is not None:
                continue
            if p.end + WAIT <= now or _candles_complete(conn, cfg, p):
                out.append(p)
    return sorted(out, key=lambda p: (p.end, p.start))


def make(conn: sqlite3.Connection, cfg: AppConfig, period: Period, now: datetime) -> PeriodReport:
    """Build and store. A final report that exists is returned as it is."""
    live = LiveRepository(conn)
    if now >= period.end:
        stored = live.final_report(period.kind, period.start)
        if stored is not None:
            return stored
    report = build(conn, cfg, period, now)
    live.add_report(report)
    return report


def make_due(db: str, cfg: AppConfig, now: datetime) -> list[str]:
    """For a separate process: every missing final report."""
    with closing(connect(db)) as conn:
        return [make(conn, cfg, p, now).label for p in due(conn, cfg, now)]
