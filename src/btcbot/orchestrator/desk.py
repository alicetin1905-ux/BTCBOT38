"""Follow the public streams, keep the last state, and judge every coin after each 5M close.

One process and one writer. It shows and stores what the system sees; it makes no proposal
and opens no position (the complete trading loop is Phase 13).

The parts are independent: a scan, a news source or a repair that fails is recorded and the
rest goes on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from multiprocessing import get_context

import httpx2

from btcbot.btc_influence.engine import BTC
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.common import Timeframe
from btcbot.contracts.operations import CoinScan, Heartbeat, MarketSample
from btcbot.core.time import from_epoch_ms, to_epoch_ms, utc_now
from btcbot.data.ingest import (
    backfill_archive,
    discover_instruments,
    missing_ranges,
    recover_gaps_rest,
    rest_failure_event,
)
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.data.rest_client import BybitRestClient, RestError
from btcbot.events.registry import enabled_sources
from btcbot.events.service import EventService, SourceHttp
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.reporting.make import make_due
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.live_repo import MICRO, TICKER, VIEW, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.tournament.scan import View, scan_coin
from btcbot.watchdog.checks import examine

log = logging.getLogger("btcbot.desk")
M5 = Timeframe.M5
_MINUTE = timedelta(minutes=1)
WARM_UP = timedelta(seconds=30)  # streams need a moment before silence means something
Scanner = Callable[
    [str, datetime, MicrostructureAssessment | None, LiveStress | None],
    Awaitable[tuple[CoinScan, View | None]],
]


def floor(t: datetime, step: timedelta) -> datetime:
    ms = int(step.total_seconds() * 1000)
    return from_epoch_ms(to_epoch_ms(t) // ms * ms)


def largest_notional(cfg: AppConfig) -> Decimal:
    """The largest position the configured limits allow: costs are measured for that size."""
    r = cfg.risk
    return cfg.account.starting_balance * r.max_margin_per_trade_pct / 100 * r.max_leverage


class MarketDesk:
    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        symbols: Sequence[str],
        live: LiveMarketData,
        engine: MicrostructureEngine,
        scan: Scanner,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.cfg, self.symbols = cfg, tuple(symbols)
        self._live, self._engine, self._scan, self._clock = live, engine, scan, clock
        self._market, self._views = MarketRepository(conn), LiveRepository(conn)
        self._notional = largest_notional(cfg)
        self.started = clock()
        self._viewed: datetime | None = None
        self._minute = floor(self.started, _MINUTE)
        # The first scan follows the next close.
        self._scanned = floor(self.started, M5.duration)
        self._scanning: asyncio.Task[None] | None = None
        self._stale: set[str] = set()
        self.scans = 0
        self.skipped = 0

    # -------------------------------------------------------------- one tick
    def tick(self) -> None:
        now = self._clock()
        if self._live.ws.stats.subscribe_failures:
            # Which topic failed is in the quality events; treat none as available.
            self._engine.liquidation_symbols = frozenset()
        self._show(now)
        self._start_scan(now)

    def _assess(self, now: datetime) -> dict[str, MicrostructureAssessment]:
        return {s: self._engine.assess(s, now, self._notional) for s in self.symbols}

    def _show(self, now: datetime) -> None:
        due = self._viewed is None or now - self._viewed >= timedelta(
            seconds=self.cfg.desk.view_seconds
        )
        minute = floor(now, _MINUTE)
        if not due and minute <= self._minute:
            return
        micro = self._assess(now)
        fresh, stale = self._live.entries_allowed(now)
        self._note_stale(set(stale), now)
        with self._views.together():
            for s in self.symbols:
                ticker = self._live.latest_ticker.get(s)
                if ticker is not None:
                    self._views.put(TICKER, s, ticker.ingest_ts, ticker.model_dump_json())
                self._views.put(MICRO, s, now, micro[s].model_dump_json())
            ws = self._live.ws.stats
            self._views.beat(
                Heartbeat(
                    component="market",
                    at=now,
                    started_at=self.started,
                    details={
                        "streams_fresh": fresh,
                        "stale_streams": ", ".join(stale[:10]) or None,
                        "stale_count": len(stale),
                        "connects": ws.connects,
                        "disconnects": ws.disconnects,
                        "messages": ws.messages,
                        "parse_errors": self._live.stats.parse_errors,
                        "book_desyncs": self._live.stats.book_desyncs,
                        "scans": self.scans,
                        "scans_skipped": self.skipped,
                        "coins": len(self.symbols),
                    },
                )
            )
            if minute > self._minute:
                self._views.add_samples([self._sample(s, minute, now, micro[s]) for s in micro])
                self._minute = minute
        self._viewed = now

    def _note_stale(self, stale: set[str], now: datetime) -> None:
        """One quality event when a stream falls silent, not one for every look at it."""
        if now - self.started > WARM_UP:
            new = sorted(stale - self._stale)
            self._market.record_quality_events(self._live.freshness.stale_events(new, now))
            self._stale = stale

    def _sample(
        self, symbol: str, minute: datetime, now: datetime, m: MicrostructureAssessment
    ) -> MarketSample:
        t = self._live.latest_ticker.get(symbol)
        limit = timedelta(seconds=float(self.cfg.data.ticker_stale_after_seconds))
        if t is not None and now - t.ingest_ts > limit:
            t = None  # an old price is not a measurement of this minute
        return MarketSample(
            symbol=symbol,
            at=minute,
            last_price=t.last_price if t else None,
            funding_rate=t.funding_rate if t else None,
            open_interest=t.open_interest if t else None,
            turnover_24h=t.turnover_24h if t else None,
            state=m.state,
            quality_score=m.quality_score,
            spread_bps=m.spread_bps,
            est_slippage_bps=m.est_slippage_bps,
            imbalance=m.imbalance,
            reject_recommended=m.reject_recommended,
        )

    # -------------------------------------------------------------- the scan
    def _start_scan(self, now: datetime) -> None:
        close = floor(now, M5.duration)
        if close <= self._scanned:
            return
        newest = [self._market.last_open_time(s, M5) for s in self.symbols]
        have = all(x is not None and x >= close - M5.duration for x in newest)
        if not have and now - close < timedelta(seconds=self.cfg.desk.bar_wait_seconds):
            return
        self._scanned = close
        if self._scanning is not None and not self._scanning.done():
            self.skipped += 1
            log.warning("scan skipped: the previous one still runs", extra={"close": close})
            return
        self._scanning = asyncio.create_task(self._scan_all(now))

    async def _scan_all(self, t: datetime) -> None:
        """All inputs are taken now, so every coin is judged at the same moment."""
        micro, stress = self._assess(t), self._engine.stress(BTC, t)

        async def one(symbol: str) -> None:
            try:
                scan, view = await self._scan(symbol, t, micro[symbol], stress)
            except Exception:  # the pool itself broke; the coin itself never raises
                log.exception("scan failed", extra={"symbol": symbol})
                return
            with self._views.together():
                self._views.add_scan(scan)
                if view is not None:
                    self._views.put(VIEW, symbol, t, json.dumps(view))
            if scan.error:
                log.error("scan failed", extra={"symbol": symbol, "error": scan.error})

        await asyncio.gather(*(one(s) for s in self.symbols))
        self.scans += 1

    async def finish(self) -> None:
        if self._scanning is not None:
            await self._scanning


class Upkeep:
    """Slow work next to the streams: news, missing candles, contract specifications."""

    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        symbols: Sequence[str],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.cfg, self.symbols, self._clock = cfg, tuple(symbols), clock
        self._conn = conn
        self._market = MarketRepository(conn)
        self._events, self._views = EventRepository(conn), LiveRepository(conn)
        self.started = clock()

    def _beat(self, component: str, **details: int | str | bool | None) -> None:
        self._views.beat(
            Heartbeat(
                component=component, at=self._clock(), started_at=self.started, details=details
            )
        )

    async def health(self) -> None:
        """Keep every change of a check, so that a report can say when something was wrong."""
        h = examine(self._conn, self.cfg, self._clock())
        with self._views.together():
            changed = self._views.note_health(h)
        if changed:
            log.info(
                "health changed",
                extra={
                    "state": h.state.value,
                    "blocking": ", ".join(c.name for c in h.blocking) or "nothing",
                },
            )

    async def poll_events(self) -> None:
        http = SourceHttp()
        try:
            service = EventService(
                enabled_sources(self.cfg.events), self._events, http, self.cfg.universe.symbols
            )
            read = await service.poll()
        finally:
            await http.aclose()
        self._beat("events", read=len(read), failed=sum(not f.ok for f in read))

    async def instruments(self) -> bool:
        async with self._rest() as rest:
            try:
                found = await discover_instruments(rest, self._market, self._clock)
            except RestError as exc:
                self._market.record_quality_events(
                    [rest_failure_event(exc, "contract specifications", self._clock)]
                )
                self._beat("rest", reachable=False, error=str(exc)[:200])
                return False
        self._beat("rest", reachable=True, instruments=found.total)
        return True

    def _rest(self) -> BybitRestClient:
        d = self.cfg.data
        return BybitRestClient(
            d.rest_base_url,
            rate_per_second=float(d.rest_max_requests_per_second),
            timeout_seconds=float(d.rest_timeout_seconds),
            max_retries=int(d.rest_max_retries),
        )

    def holes(self, symbol: str, days: int) -> list[tuple[datetime, datetime]]:
        end = floor(self._clock(), M5.duration)
        return missing_ranges(self._market, symbol, M5, end - timedelta(days=days), end)

    async def repair(self, rest_works: bool) -> None:
        """Fill holes from REST, else whole past days from the public archive. A coin without
        any candle is left alone: its history is loaded by hand (OPERATIONS.md)."""
        tfs = list(Timeframe)[:-1]  # up to 4H
        filled = left = 0
        for s in self.symbols:
            if self._market.last_open_time(s, M5) is None:
                continue
            if rest_works and self.holes(s, self.cfg.backtest.context_days):
                async with self._rest() as rest:
                    now = self._clock()
                    first = now - timedelta(days=self.cfg.backtest.context_days)
                    for tf in tfs:
                        got = await recover_gaps_rest(rest, self._market, s, tf, first, now)
                        filled += got.inserted
            days = self._days(s)
            if days:
                async with httpx2.AsyncClient(timeout=120) as http:
                    done = await backfill_archive(
                        http, self.cfg.data.archive_base_url, self._market, s, days, tfs, jobs=2
                    )
                filled += sum(r.ingest.inserted for r in done)
            left += len(self.holes(s, self.cfg.desk.repair_days))
        self._beat("repair", bars_added=filled, holes_left=left)

    def _days(self, symbol: str) -> list[date]:
        """Past UTC days with a hole. The archive has a day from the next one on."""
        today = floor(self._clock(), timedelta(days=1))
        out: set[date] = set()
        for a, b in self.holes(symbol, self.cfg.desk.repair_days):
            d = floor(a, timedelta(days=1))
            while d <= b:
                if d < today:
                    out.add(d.date())
                d += timedelta(days=1)
        return sorted(out)


async def every(
    seconds: float, stop: asyncio.Event, name: str, work: Callable[[], Awaitable[object]]
) -> None:
    """Repeat until stopped. A failure is logged and tried again next time."""
    while not stop.is_set():
        try:
            await work()
        except Exception:
            log.exception("%s failed", name)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), seconds)


async def run(
    cfg: AppConfig, conn: sqlite3.Connection, db: str, symbols: Sequence[str], stop: asyncio.Event
) -> Mapping[str, object]:
    tfs = cfg.timeframes
    frames = [tfs.entry, tfs.momentum, tfs.setup, tfs.trend, tfs.regime]
    topics = build_topics(symbols, frames, cfg.microstructure.orderbook_depth, liquidations=True)
    engine = MicrostructureEngine(cfg.microstructure, cfg.data, symbols)
    live = LiveMarketData(cfg.data, MarketRepository(conn), topics, observer=engine)
    upkeep, loop = Upkeep(cfg, conn, symbols), asyncio.get_running_loop()
    rest_works = False

    # Fresh processes: a copy of this one would share its database connection.
    with ProcessPoolExecutor(cfg.desk.scan_jobs, mp_context=get_context("spawn")) as pool:

        async def scan(
            s: str, t: datetime, m: MicrostructureAssessment | None, b: LiveStress | None
        ) -> tuple[CoinScan, View | None]:
            return await loop.run_in_executor(pool, scan_coin, db, cfg, s, t, m, b)

        desk = MarketDesk(cfg, conn, symbols, live, engine, scan)

        async def look() -> None:
            desk.tick()

        async def specifications() -> None:
            nonlocal rest_works
            rest_works = await upkeep.instruments()

        async def repair() -> None:
            await upkeep.repair(rest_works)

        async def reports() -> None:
            made = await loop.run_in_executor(pool, make_due, db, cfg, utc_now())
            if made:
                log.info("reports made", extra={"periods": ", ".join(made)})

        d = cfg.desk
        parts = [
            asyncio.create_task(live.run(stop)),
            asyncio.create_task(every(1, stop, "market view", look)),
            asyncio.create_task(every(60, stop, "health", upkeep.health)),
            asyncio.create_task(every(60, stop, "news and calendars", upkeep.poll_events)),
            asyncio.create_task(
                every(d.instruments_hours * 3600, stop, "specifications", specifications)
            ),
            asyncio.create_task(every(600, stop, "reports", reports)),
            asyncio.create_task(every(d.repair_minutes * 60, stop, "repair", repair)),
        ]
        await stop.wait()
        await asyncio.wait(parts, timeout=15)
        for p in parts:
            p.cancel()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(desk.finish(), 60)
    return {
        "scans": desk.scans,
        "scans_skipped": desk.skipped,
        "messages": live.ws.stats.messages,
        "disconnects": live.ws.stats.disconnects,
        "bars_stored": live.stats.confirmed_bars_stored,
        "parse_errors": live.stats.parse_errors,
    }
