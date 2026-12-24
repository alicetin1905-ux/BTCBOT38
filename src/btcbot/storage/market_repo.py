"""Market data repository.

Rules:
* Only **confirmed** candles are persisted. A bar that is still forming lives in
  memory only, so history can never contain a bar whose values later changed.
* Re-ingesting an identical bar is a no-op that is counted as a duplicate.
* A bar whose key exists with *different* values is a revision conflict. The
  stored original is kept and the conflict is returned for the caller to record.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    DataSource,
    FundingRate,
    Instrument,
    LongShortRatio,
    OpenInterest,
)
from btcbot.core.time import from_epoch_ms, to_epoch_ms

#: Default preference when several sources hold the same bar.
SOURCE_PREFERENCE: tuple[DataSource, ...] = (
    "bybit.rest",
    "bybit.ws",
    "bybit.archive",
    "bybit.monthly",
)

_VALUE_FIELDS = ("open", "high", "low", "close", "volume", "turnover")


@dataclass
class UpsertResult:
    inserted: int = 0
    duplicates: int = 0
    conflicts: list[tuple[Candle, Candle]] = field(default_factory=list)  # (stored, rejected)


class MarketRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # ------------------------------------------------------------- candles
    def upsert_candles(self, candles: Sequence[Candle]) -> UpsertResult:
        result = UpsertResult()
        if not candles:
            return result
        if any(not c.confirmed for c in candles):
            raise ValueError("only confirmed candles may be persisted")
        groups: dict[tuple[str, str, DataSource], list[Candle]] = {}
        for c in candles:
            groups.setdefault((c.symbol, c.timeframe.value, c.source), []).append(c)

        self._conn.execute("BEGIN")
        try:
            for (symbol, tf, source), group in groups.items():
                times = [to_epoch_ms(c.open_time) for c in group]
                existing = {
                    to_epoch_ms(c.open_time): c
                    for c in self._select_candles(
                        symbol,
                        tf,
                        (source,),
                        min(times),
                        max(times),
                    )
                }
                fresh: dict[int, Candle] = {}
                for c, t in zip(group, times, strict=True):
                    prior = existing.get(t) or fresh.get(t)
                    if prior is None:
                        fresh[t] = c
                    elif _same_values(prior, c):
                        result.duplicates += 1
                    else:
                        result.conflicts.append((prior, c))
                self._conn.executemany(
                    "INSERT INTO candles (symbol, timeframe, source, open_time_ms, open, high,"
                    " low, close, volume, turnover, source_ts_ms, ingest_ts_ms)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [_candle_row(c) for c in fresh.values()],
                )
                result.inserted += len(fresh)
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return result

    def get_candles(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
        sources: Sequence[DataSource] = SOURCE_PREFERENCE,
    ) -> list[Candle]:
        """Candles with open_time in [start, end), one per open_time, by source preference."""
        lo = to_epoch_ms(start) if start else 0
        hi = (to_epoch_ms(end) - 1) if end else 2**62
        best: dict[int, Candle] = {}
        rank = {s: i for i, s in enumerate(sources)}
        for c in self._select_candles(symbol, timeframe.value, sources, lo, hi):
            t = to_epoch_ms(c.open_time)
            if t not in best or rank[c.source] < rank[best[t].source]:
                best[t] = c
        return [best[t] for t in sorted(best)]

    def prices(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> dict[datetime, tuple[Decimal, Decimal, Decimal, Decimal, Decimal]]:
        """(open, high, low, close, volume) per open time in [start, end): the same bars as
        ``get_candles``, for simulations that read millions of them."""
        rank = {s: i for i, s in enumerate(SOURCE_PREFERENCE)}
        rows = self._conn.execute(
            "SELECT open_time_ms, source, open, high, low, close, volume FROM candles"
            " WHERE symbol=? AND timeframe=? AND open_time_ms>=? AND open_time_ms<?",
            (symbol, timeframe.value, to_epoch_ms(start), to_epoch_ms(end)),
        )
        best: dict[int, sqlite3.Row] = {}
        for r in rows:
            if r[0] not in best or rank[r[1]] < rank[best[r[0]][1]]:
                best[r[0]] = r
        return {
            from_epoch_ms(t): (
                Decimal(r[2]),
                Decimal(r[3]),
                Decimal(r[4]),
                Decimal(r[5]),
                Decimal(r[6]),
            )
            for t, r in sorted(best.items())
        }

    def open_times(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[datetime]:
        """Which bars exist in [start, end), from any source."""
        rows = self._conn.execute(
            "SELECT DISTINCT open_time_ms FROM candles WHERE symbol=? AND timeframe=?"
            " AND open_time_ms>=? AND open_time_ms<? ORDER BY open_time_ms",
            (symbol, timeframe.value, to_epoch_ms(start), to_epoch_ms(end)),
        )
        return [from_epoch_ms(r[0]) for r in rows]

    def bar_count(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> int:
        """How many bars exist in [start, end), whatever the source. Counted by the database."""
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT open_time_ms) FROM candles WHERE symbol=? AND timeframe=?"
            " AND open_time_ms>=? AND open_time_ms<?",
            (symbol, timeframe.value, to_epoch_ms(start), to_epoch_ms(end)),
        ).fetchone()
        return int(row[0])

    def last_open_time(
        self, symbol: str, timeframe: Timeframe, sources: Sequence[DataSource] = SOURCE_PREFERENCE
    ) -> datetime | None:
        marks = ",".join("?" * len(sources))
        row = self._conn.execute(
            f"SELECT MAX(open_time_ms) FROM candles WHERE symbol=? AND timeframe=?"  # noqa: S608
            f" AND source IN ({marks})",
            (symbol, timeframe.value, *sources),
        ).fetchone()
        return from_epoch_ms(row[0]) if row and row[0] is not None else None

    def _select_candles(
        self, symbol: str, tf: str, sources: Sequence[DataSource], lo: int, hi: int
    ) -> Iterable[Candle]:
        marks = ",".join("?" * len(sources))  # placeholders only; values are bound
        sql = (
            "SELECT * FROM candles WHERE symbol=? AND timeframe=?"  # noqa: S608
            " AND open_time_ms BETWEEN ? AND ? AND source IN (" + marks + ") ORDER BY open_time_ms"
        )
        rows = self._conn.execute(sql, (symbol, tf, lo, hi, *sources))
        for r in rows:
            yield Candle(
                symbol=r["symbol"],
                source=r["source"],
                source_ts=from_epoch_ms(r["source_ts_ms"]),
                ingest_ts=from_epoch_ms(r["ingest_ts_ms"]),
                timeframe=Timeframe(r["timeframe"]),
                open_time=from_epoch_ms(r["open_time_ms"]),
                open=Decimal(r["open"]),
                high=Decimal(r["high"]),
                low=Decimal(r["low"]),
                close=Decimal(r["close"]),
                volume=Decimal(r["volume"]),
                turnover=Decimal(r["turnover"]) if r["turnover"] else None,
                confirmed=True,
            )

    # --------------------------------------------------------- instruments
    def save_instruments(self, instruments: Sequence[Instrument]) -> int:
        return self._insert_ignore(
            "INSERT OR IGNORE INTO instruments (symbol, retrieved_at_ms, payload) VALUES (?,?,?)",
            [(i.symbol, to_epoch_ms(i.retrieved_at), i.model_dump_json()) for i in instruments],
        )

    def latest_instruments(self) -> dict[str, Instrument]:
        rows = self._conn.execute(
            "SELECT i.payload FROM instruments i JOIN (SELECT symbol, MAX(retrieved_at_ms) m"
            " FROM instruments GROUP BY symbol) l ON i.symbol=l.symbol AND i.retrieved_at_ms=l.m"
        )
        out = {}
        for (payload,) in rows:
            inst = Instrument.model_validate_json(payload)
            out[inst.symbol] = inst
        return out

    # ------------------------------------------- funding / OI / long-short
    def save_funding(self, items: Sequence[FundingRate]) -> int:
        return self._insert_ignore(
            "INSERT OR IGNORE INTO funding_rates (symbol, funding_time_ms, funding_rate, source,"
            " source_ts_ms, ingest_ts_ms) VALUES (?,?,?,?,?,?)",
            [
                (
                    f.symbol,
                    to_epoch_ms(f.funding_time),
                    str(f.funding_rate),
                    f.source,
                    to_epoch_ms(f.source_ts),
                    to_epoch_ms(f.ingest_ts),
                )
                for f in items
            ],
        )

    def funding_rates(self, symbol: str) -> dict[datetime, Decimal]:
        rows = self._conn.execute(
            "SELECT funding_time_ms, funding_rate FROM funding_rates WHERE symbol=?"
            " ORDER BY funding_time_ms",
            (symbol,),
        )
        return {from_epoch_ms(t): Decimal(r) for t, r in rows}

    def save_open_interest(self, items: Sequence[OpenInterest]) -> int:
        return self._insert_ignore(
            "INSERT OR IGNORE INTO open_interest (symbol, interval, ts_ms, open_interest, source,"
            " ingest_ts_ms) VALUES (?,?,?,?,?,?)",
            [
                (
                    o.symbol,
                    o.interval,
                    to_epoch_ms(o.source_ts),
                    str(o.open_interest),
                    o.source,
                    to_epoch_ms(o.ingest_ts),
                )
                for o in items
            ],
        )

    def open_interest(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> dict[datetime, float]:
        """In [start, end), oldest first. In coins, of both sides together."""
        rows = self._conn.execute(
            "SELECT ts_ms, open_interest FROM open_interest WHERE symbol=? AND interval=?"
            " AND ts_ms>=? AND ts_ms<? ORDER BY ts_ms",
            (symbol, interval, to_epoch_ms(start), to_epoch_ms(end)),
        )
        return {from_epoch_ms(t): float(x) for t, x in rows}

    def save_long_short(self, items: Sequence[LongShortRatio]) -> int:
        return self._insert_ignore(
            "INSERT OR IGNORE INTO long_short_ratio (symbol, period, ts_ms, buy_ratio, sell_ratio,"
            " source, ingest_ts_ms) VALUES (?,?,?,?,?,?,?)",
            [
                (
                    x.symbol,
                    x.period,
                    to_epoch_ms(x.source_ts),
                    str(x.buy_ratio),
                    str(x.sell_ratio),
                    x.source,
                    to_epoch_ms(x.ingest_ts),
                )
                for x in items
            ],
        )

    def count(self, table: str) -> int:
        if table not in {
            "candles",
            "instruments",
            "funding_rates",
            "open_interest",
            "long_short_ratio",
            "data_quality_events",
        }:
            raise ValueError(f"unknown table {table}")
        return int(self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608

    # ---------------------------------------------------- quality events
    def record_quality_events(self, events: Sequence[DataQualityEvent]) -> None:
        if not events:
            return
        self._insert_ignore(
            "INSERT INTO data_quality_events (kind, severity, detected_at_ms, symbol, timeframe,"
            " stream, window_start_ms, window_end_ms, details) VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    e.kind.value,
                    e.severity.value,
                    to_epoch_ms(e.detected_at),
                    e.symbol,
                    e.timeframe.value if e.timeframe else None,
                    e.stream,
                    to_epoch_ms(e.window_start) if e.window_start else None,
                    to_epoch_ms(e.window_end) if e.window_end else None,
                    e.details,
                )
                for e in events
            ],
        )

    def quality_events(self, limit: int = 100) -> list[DataQualityEvent]:
        rows = self._conn.execute(
            "SELECT * FROM data_quality_events ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [
            DataQualityEvent(
                kind=r["kind"],
                severity=r["severity"],
                detected_at=from_epoch_ms(r["detected_at_ms"]),
                symbol=r["symbol"],
                timeframe=Timeframe(r["timeframe"]) if r["timeframe"] else None,
                stream=r["stream"],
                window_start=from_epoch_ms(r["window_start_ms"])
                if r["window_start_ms"] is not None
                else None,
                window_end=from_epoch_ms(r["window_end_ms"])
                if r["window_end_ms"] is not None
                else None,
                details=r["details"],
            )
            for r in rows
        ]

    def _insert_ignore(self, sql: str, rows: list[tuple[object, ...]]) -> int:
        self._conn.execute("BEGIN")
        try:
            before = self._conn.total_changes
            self._conn.executemany(sql, rows)
            inserted = self._conn.total_changes - before
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return inserted


def _same_values(a: Candle, b: Candle) -> bool:
    return all(getattr(a, f) == getattr(b, f) for f in _VALUE_FIELDS)


def _candle_row(c: Candle) -> tuple[object, ...]:
    return (
        c.symbol,
        c.timeframe.value,
        c.source,
        to_epoch_ms(c.open_time),
        str(c.open),
        str(c.high),
        str(c.low),
        str(c.close),
        str(c.volume),
        "" if c.turnover is None else str(c.turnover),  # empty = unknown
        to_epoch_ms(c.source_ts),
        to_epoch_ms(c.ingest_ts),
    )
