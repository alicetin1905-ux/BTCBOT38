"""Ingestion: validate → persist → record data-quality events.

Every path into storage goes through ``CandleIngestor`` so duplicate,
revision, ordering and gap handling is identical for WS, REST and archive.
"""

from __future__ import annotations

import asyncio
from calendar import monthrange
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from multiprocessing import get_context

import httpx2

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    Instrument,
    QualityIssueKind,
    QualitySeverity,
)
from btcbot.core.time import utc_now
from btcbot.data.archive import (
    ArchiveError,
    ArchiveMissingError,
    TradeAggregator,
    fetch_day,
    fetch_trades,
    fetch_trades_alone,
    finish_day,
)
from btcbot.data.monthly import fetch_month
from btcbot.data.quality import check_candle_series, find_gaps
from btcbot.data.resample import resample
from btcbot.data.rest_client import BybitRestClient, RestAccessBlockedError, RestError
from btcbot.storage.market_repo import MarketRepository

_METADATA_FIELDS = (
    "status",
    "tick_size",
    "qty_step",
    "min_order_qty",
    "max_order_qty",
    "min_notional",
    "max_leverage",
    "funding_interval_minutes",
)


RECENT = timedelta(days=2)


@dataclass
class IngestReport:
    inserted: int = 0
    duplicates: int = 0
    conflicts: int = 0
    unconfirmed_skipped: int = 0
    events: list[DataQualityEvent] = field(default_factory=list)

    def merge(self, other: IngestReport) -> None:
        self.inserted += other.inserted
        self.duplicates += other.duplicates
        self.conflicts += other.conflicts
        self.unconfirmed_skipped += other.unconfirmed_skipped
        self.events.extend(other.events)


class CandleIngestor:
    def __init__(self, repo: MarketRepository, clock: Callable[[], datetime] = utc_now) -> None:
        self._repo = repo
        self._clock = clock

    def ingest(self, candles: Sequence[Candle]) -> IngestReport:
        report = IngestReport()
        now = self._clock()
        confirmed = [c for c in candles if c.confirmed]
        report.unconfirmed_skipped = len(candles) - len(confirmed)
        groups: dict[tuple[str, Timeframe, str], list[Candle]] = {}
        for c in confirmed:
            groups.setdefault((c.symbol, c.timeframe, c.source), []).append(c)

        for (symbol, tf, source), group in groups.items():
            # Within-batch checks on arrival order, then sort for storage.
            report.events.extend(
                e for e in check_candle_series(group, now) if e.kind is not QualityIssueKind.GAP
            )
            group = sorted(group, key=lambda c: c.open_time)
            last = self._repo.last_open_time(symbol, tf, sources=(source,))  # type: ignore[arg-type]
            known = [last] if last is not None and last < group[0].open_time else []
            for gap_start, gap_end in find_gaps(known + [c.open_time for c in group], tf):
                n = (gap_end - gap_start) // tf.duration + 1
                report.events.append(
                    DataQualityEvent(
                        kind=QualityIssueKind.GAP,
                        severity=QualitySeverity.WARNING,
                        detected_at=now,
                        symbol=symbol,
                        timeframe=tf,
                        stream=source,
                        window_start=gap_start,
                        window_end=gap_end,
                        details=f"{n} missing bar(s) from {source}",
                    )
                )
            result = self._repo.upsert_candles(group)
            report.inserted += result.inserted
            report.duplicates += result.duplicates
            report.conflicts += len(result.conflicts)
            for stored, rejected in result.conflicts:
                report.events.append(
                    DataQualityEvent(
                        kind=QualityIssueKind.REVISION_CONFLICT,
                        severity=QualitySeverity.WARNING,
                        detected_at=now,
                        symbol=symbol,
                        timeframe=tf,
                        stream=source,
                        window_start=stored.open_time,
                        window_end=stored.open_time,
                        details=(
                            f"kept stored O/H/L/C/V {stored.open}/{stored.high}/{stored.low}/"
                            f"{stored.close}/{stored.volume}; rejected {rejected.open}/"
                            f"{rejected.high}/{rejected.low}/{rejected.close}/{rejected.volume}"
                        ),
                    )
                )
        self._repo.record_quality_events(report.events)
        return report


# -------------------------------------------------------------- backfills
@dataclass
class ArchiveDayReport:
    day: date
    status: str  # "ok" | "missing" | "error"
    trades: int = 0
    compressed_bytes: int = 0
    ingest: IngestReport = field(default_factory=IngestReport)
    error: str | None = None
    # Where the price before midnight came from (needed for the first bar's open):
    # "previous_day_in_run" | "stored_bar" | "previous_archive_day" | None (unknown).
    carry_in_source: str | None = None
    undetermined_bars: int = 0


async def _carry_in(
    http: httpx2.AsyncClient,
    base_url: str,
    repo: MarketRepository,
    symbol: str,
    day: date,
    now: datetime,
) -> tuple[Decimal | None, str | None]:
    """Last trade price before ``day``: a stored bar ending at midnight, else
    the previous archive day (one extra download), else unknown."""
    day_start = datetime.combine(day, time(0), tzinfo=UTC)
    stored = repo.get_candles(symbol, Timeframe.M5, day_start - Timeframe.M5.duration, day_start)
    if stored:
        return stored[-1].close, "stored_bar"
    try:
        previous = await fetch_day(http, base_url, symbol, day - timedelta(days=1), now)
    except (ArchiveError, httpx2.HTTPError):
        return None, None
    if previous.last_price is None:
        return None, None
    return previous.last_price, "previous_archive_day"


async def backfill_archive(
    http: httpx2.AsyncClient,
    base_url: str,
    repo: MarketRepository,
    symbol: str,
    days: Sequence[date],
    timeframes: Sequence[Timeframe],
    clock: Callable[[], datetime] = utc_now,
    on_day: Callable[[ArchiveDayReport], None] | None = None,
    jobs: int = 1,
) -> list[ArchiveDayReport]:
    """Build 5M bars from archived trades and resample to the requested timeframes.

    Days are stored in ascending order so each day's last price opens the
    next day's first bar (Bybit's kline convention, see ``data.archive``).
    ``jobs`` days are downloaded and read at the same time; the result is the same.
    """
    if jobs <= 1:
        return await _store_days(http, base_url, repo, symbol, days, timeframes, clock, on_day)
    # Fresh processes: a copy would share this one's connections.
    with ProcessPoolExecutor(max_workers=jobs, mp_context=get_context("spawn")) as pool:
        return await _store_days(
            http, base_url, repo, symbol, days, timeframes, clock, on_day, (pool, 2 * jobs)
        )


async def _store_days(
    http: httpx2.AsyncClient,
    base_url: str,
    repo: MarketRepository,
    symbol: str,
    days: Sequence[date],
    timeframes: Sequence[Timeframe],
    clock: Callable[[], datetime],
    on_day: Callable[[ArchiveDayReport], None] | None,
    ahead: tuple[ProcessPoolExecutor, int] | None = None,
) -> list[ArchiveDayReport]:
    todo = sorted(days)
    running: dict[date, Future[tuple[TradeAggregator, int]]] = {}
    ingestor = CandleIngestor(repo, clock)
    reports = []
    carried: tuple[date, Decimal] | None = None  # (day it is valid for, price)
    for n, day in enumerate(todo):
        if ahead is not None:
            for later in todo[n : n + ahead[1]]:
                if later not in running:
                    running[later] = ahead[0].submit(
                        fetch_trades_alone, base_url, symbol, later, clock()
                    )
        rep = ArchiveDayReport(day, "ok")
        day_start = datetime.combine(day, time(0), tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        if carried is not None and carried[0] == day:
            carry_in: Decimal | None = carried[1]
            rep.carry_in_source = "previous_day_in_run"
        else:
            carry_in, rep.carry_in_source = await _carry_in(
                http, base_url, repo, symbol, day, clock()
            )
        carried = None
        try:
            fetched = (
                await asyncio.wrap_future(running.pop(day))
                if ahead is not None
                else await fetch_trades(http, base_url, symbol, day, clock())
            )
            archived = finish_day(fetched, clock(), carry_in)
        except ArchiveMissingError as exc:
            rep.status, rep.error = "missing", str(exc)
            repo.record_quality_events([_window_event(symbol, day_start, day_end, str(exc))])
        except (ArchiveError, httpx2.HTTPError) as exc:
            rep.status, rep.error = "error", f"{type(exc).__name__}: {exc}"
            repo.record_quality_events(
                [_window_event(symbol, day_start, day_end, rep.error, QualityIssueKind.API_ERROR)]
            )
        else:
            rep.trades, rep.compressed_bytes = archived.trades, archived.compressed_bytes
            rep.undetermined_bars = archived.undetermined_bars
            if archived.last_price is not None:
                carried = (day + timedelta(days=1), archived.last_price)
            if archived.undetermined_bars:
                skipped_until = day_start + archived.undetermined_bars * Timeframe.M5.duration
                repo.record_quality_events(
                    [
                        _window_event(
                            symbol,
                            day_start,
                            min(skipped_until, day_end),
                            f"{archived.undetermined_bars} bar(s) skipped: no price before "
                            "the first trade is known, so their open is undetermined",
                        )
                    ]
                )
            rep.ingest.merge(ingestor.ingest(archived.candles))
            for tf in timeframes:
                if tf is Timeframe.M5:
                    continue
                higher = resample(archived.candles, tf, day_end, clock())
                rep.ingest.merge(ingestor.ingest(higher))
        reports.append(rep)
        if on_day:
            on_day(rep)
    return reports


def _window_event(
    symbol: str,
    start: datetime,
    end: datetime,
    details: str,
    kind: QualityIssueKind = QualityIssueKind.GAP,
) -> DataQualityEvent:
    return DataQualityEvent(
        kind=kind,
        severity=QualitySeverity.WARNING,
        detected_at=utc_now(),
        symbol=symbol,
        stream="bybit.archive",
        window_start=start,
        window_end=end,
        details=details,
    )


async def backfill_rest(
    rest: BybitRestClient,
    repo: MarketRepository,
    symbol: str,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    clock: Callable[[], datetime] = utc_now,
) -> IngestReport:
    bad: list[tuple[datetime, str]] = []
    candles = await rest.klines(symbol, timeframe, start, end, bad)
    if bad:  # a hole stays a hole; an old one says nothing about the data of now
        now = clock()
        repo.record_quality_events(
            [
                DataQualityEvent(
                    kind=QualityIssueKind.INVALID_RECORD,
                    severity=QualitySeverity.WARNING if now - t < RECENT else QualitySeverity.INFO,
                    detected_at=now,
                    symbol=symbol,
                    timeframe=timeframe,
                    stream="rest:/v5/market/kline",
                    window_start=t,
                    window_end=t + timeframe.duration,
                    details=f"candle left out: {why}",
                )
                for t, why in bad
            ]
        )
    return CandleIngestor(repo, clock).ingest(candles)


@dataclass
class MonthReport:
    month: date
    status: str  # "ok" | "incomplete" | "missing" | "error"
    bars: int = 0
    ingest: IngestReport = field(default_factory=IngestReport)
    error: str | None = None


async def backfill_monthly(
    http: httpx2.AsyncClient,
    base_url: str,
    repo: MarketRepository,
    symbol: str,
    months: Sequence[date],
    timeframes: Sequence[Timeframe],
    clock: Callable[[], datetime] = utc_now,
    on_month: Callable[[MonthReport], None] | None = None,
) -> list[MonthReport]:
    """5M bars from the monthly kline export, with higher timeframes from complete windows."""
    ingestor, reports = CandleIngestor(repo, clock), []
    bars: list[Candle] = []
    for month in sorted(months):
        rep = MonthReport(month, "ok")
        try:
            found = await fetch_month(http, base_url, symbol, month, clock())
        except ArchiveMissingError as exc:
            rep.status, rep.error = "missing", str(exc)
        except (ArchiveError, httpx2.HTTPError) as exc:
            rep.status, rep.error = "error", f"{type(exc).__name__}: {exc}"
        else:
            rep.bars = len(found)
            days = monthrange(month.year, month.month)[1]
            if len(found) < days * (timedelta(days=1) // Timeframe.M5.duration):
                rep.status = "incomplete"
            rep.ingest.merge(ingestor.ingest(found))
            bars += found
        reports.append(rep)
        if on_month:
            on_month(rep)
    # Files are cut at 21:00 UTC, so windows are formed over all of them together.
    whole = {c.open_time: c for c in bars}
    ordered = [whole[t] for t in sorted(whole)]
    for tf in timeframes:
        if tf is not Timeframe.M5 and ordered:
            covered = ordered[-1].close_time
            ingestor.ingest(resample(ordered, tf, covered, clock()))
    return reports


async def backfill_funding(
    rest: BybitRestClient, repo: MarketRepository, symbol: str, start: datetime, end: datetime
) -> tuple[int, int]:
    """(rates received, rates that were new). Only from REST: funding is never estimated."""
    found = await rest.funding_history(symbol, start, end)
    return len(found), repo.save_funding(found)


def missing_ranges(
    repo: MarketRepository,
    symbol: str,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, datetime]]:
    """Bars absent from storage (any source) within [start, end)."""
    return find_gaps(repo.open_times(symbol, timeframe, start, end), timeframe, start, end)


async def recover_gaps_rest(
    rest: BybitRestClient,
    repo: MarketRepository,
    symbol: str,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    clock: Callable[[], datetime] = utc_now,
) -> IngestReport:
    total = IngestReport()
    for gap_start, gap_end in missing_ranges(repo, symbol, timeframe, start, end):
        total.merge(
            await backfill_rest(
                rest, repo, symbol, timeframe, gap_start, gap_end + timeframe.duration, clock
            )
        )
    return total


def rest_failure_event(
    exc: RestError,
    context: str,
    clock: Callable[[], datetime] = utc_now,
    symbol: str | None = None,
) -> DataQualityEvent:
    """Map a REST failure to a quality event so it is visible in the event log.

    Access blocks (geo-block, IP ban) are CRITICAL: REST-dependent data
    (instrument metadata, funding/OI history, gap recovery) is unavailable
    until an operator changes the host. Other failures are WARNING.
    """
    blocked = isinstance(exc, RestAccessBlockedError)
    return DataQualityEvent(
        kind=QualityIssueKind.ACCESS_BLOCKED if blocked else QualityIssueKind.API_ERROR,
        severity=QualitySeverity.CRITICAL if blocked else QualitySeverity.WARNING,
        detected_at=clock(),
        symbol=symbol,
        stream="bybit.rest",
        details=f"{context}: {exc}"[:500],
    )


# ----------------------------------------------------- instrument discovery
@dataclass
class DiscoveryReport:
    total: int
    trading: list[str]
    new_symbols: list[str]
    changed: list[DataQualityEvent]
    unreadable: list[str] = field(default_factory=list)  # contracts without a specification


async def discover_instruments(
    rest: BybitRestClient, repo: MarketRepository, clock: Callable[[], datetime] = utc_now
) -> DiscoveryReport:
    unreadable: list[str] = []
    fresh = await rest.instruments(unreadable)
    previous = repo.latest_instruments()
    events = detect_metadata_changes(previous, fresh, clock())
    repo.save_instruments(fresh)
    repo.record_quality_events(events)
    if unreadable:
        repo.record_quality_events(
            [
                DataQualityEvent(
                    kind=QualityIssueKind.INVALID_RECORD,
                    severity=QualitySeverity.INFO,  # such a contract is simply never traded
                    detected_at=clock(),
                    stream="bybit.rest",
                    details=f"{len(unreadable)} contracts left out: {'; '.join(unreadable)}"[:500],
                )
            ]
        )
    return DiscoveryReport(
        total=len(fresh),
        trading=sorted(i.symbol for i in fresh if i.is_trading),
        new_symbols=sorted({i.symbol for i in fresh} - set(previous)),
        changed=events,
        unreadable=unreadable,
    )


def detect_metadata_changes(
    previous: dict[str, Instrument], fresh: Sequence[Instrument], now: datetime
) -> list[DataQualityEvent]:
    events = []
    for inst in fresh:
        old = previous.get(inst.symbol)
        if old is None:
            continue
        diffs = [
            f"{f}: {getattr(old, f)} -> {getattr(inst, f)}"
            for f in _METADATA_FIELDS
            if getattr(old, f) != getattr(inst, f)
        ]
        if diffs:
            severity = (
                QualitySeverity.CRITICAL
                if old.is_trading and not inst.is_trading
                else QualitySeverity.WARNING
            )
            events.append(
                DataQualityEvent(
                    kind=QualityIssueKind.METADATA_CHANGED,
                    severity=severity,
                    detected_at=now,
                    symbol=inst.symbol,
                    details="; ".join(diffs),
                )
            )
    return events
