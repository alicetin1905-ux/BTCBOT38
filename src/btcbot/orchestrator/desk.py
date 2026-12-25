"""Follow the public streams, keep the last state, and judge every coin after each 5M close.

One process and one writer. A judgement with a candidate goes to the trading loop
(``trading``), and open positions are followed on every trade (``following``). PAPER ONLY.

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
from typing import Any

import httpx2

from btcbot.backtest import watch
from btcbot.btc_influence.engine import BTC
from btcbot.committee.gather import event_risk
from btcbot.committee.provider import AiProvider
from btcbot.committee.providers import open_provider
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.committee import MarketSnapshot
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.operations import CoinScan, Heartbeat, MarketSample, SystemHealth
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.trading import StrategySignal
from btcbot.core.time import floor, utc_now
from btcbot.data.bybit_parse import ParseError
from btcbot.data.ingest import (
    backfill_archive,
    backfill_funding,
    discover_instruments,
    missing_ranges,
    recover_gaps_rest,
    rest_failure_event,
)
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.data.rest_client import BybitRestClient, RestError
from btcbot.events.registry import enabled_sources
from btcbot.events.service import EventService, SourceHttp
from btcbot.execution.engine import ExecutionError, PaperEngine
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.orchestrator.following import Follower, Tee
from btcbot.orchestrator.liquidations import LiquidationLog
from btcbot.orchestrator.trading import Seen, Trader, alternatives, look_again
from btcbot.orchestrator.trial import TrialRunner
from btcbot.reporting.make import make_due
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.liquidation_repo import LiquidationRepository
from btcbot.storage.live_repo import MICRO, TICKER, VIEW, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.tournament.scan import View, scan_coin
from btcbot.trial import clusters
from btcbot.watchdog.checks import examine

log = logging.getLogger("btcbot.desk")
M5 = Timeframe.M5
_MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
INTEREST_PIECE = timedelta(days=8)  # 193 values: one answer of Bybit holds 200
WARM_UP = timedelta(seconds=30)  # streams need a moment before silence means something
Scanner = Callable[
    [str, datetime, MicrostructureAssessment | None, LiveStress | None],
    Awaitable[tuple[CoinScan, View | None, MarketSnapshot | None]],
]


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
        offer: Callable[[MarketSnapshot], None] | None = None,
    ) -> None:
        self.cfg, self.symbols, self._offer = cfg, tuple(symbols), offer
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
        if self._scanning is not None and not self._scanning.done():
            self._scanned = close
            self.skipped += 1
            log.warning("scan skipped: the previous one still runs", extra={"close": close})
            return
        # Every coin is judged at this moment. Not in the task: a message that arrives before
        # it starts is newer than ``now``, and the engine refuses to look back.
        micro, stress = self._assess(now), self._engine.stress(BTC, now)
        self._scanned = close  # after an error above, the next tick tries again
        self._scanning = asyncio.create_task(self._scan_all(now, micro, stress))

    async def _scan_all(
        self, t: datetime, micro: Mapping[str, MicrostructureAssessment], stress: LiveStress
    ) -> None:
        async def one(symbol: str) -> None:
            try:
                scan, view, snapshot = await self._scan(symbol, t, micro[symbol], stress)
                with self._views.together():
                    self._views.add_scan(scan)
                    if view is not None:
                        self._views.put(VIEW, symbol, t, json.dumps(view))
            except Exception:  # the pool or the database; the coin itself never raises
                log.exception("scan failed", extra={"symbol": symbol})
                return
            if scan.error:
                log.error("scan failed", extra={"symbol": symbol, "error": scan.error})
            if snapshot is not None and self._offer is not None:
                self._offer(snapshot)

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
        self.last_health: SystemHealth | None = None
        self._rest_works, self._rest_tried = False, asyncio.Event()
        self._interest_seen: set[str] = set()  # coins of which old holes were asked

    def beat(self, component: str, **details: int | str | bool | None) -> None:
        self._views.beat(
            Heartbeat(
                component=component, at=self._clock(), started_at=self.started, details=details
            )
        )

    async def health(self) -> None:
        """Keep every change of a check, so that a report can say when something was wrong."""
        h = self.last_health = examine(self._conn, self.cfg, self._clock())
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
        self.beat("events", read=len(read), failed=sum(not f.ok for f in read))

    async def specifications(self) -> None:
        try:
            self._rest_works = await self.instruments()
        finally:
            self._rest_tried.set()

    async def fill_holes(self) -> None:
        """At a start the last bars are missing. Only REST has them, so first hear if it works."""
        await self._rest_tried.wait()
        await self.repair(self._rest_works)

    async def instruments(self) -> bool:
        async with self._rest() as rest:
            try:
                found = await discover_instruments(rest, self._market, self._clock)
            except RestError as exc:
                self._market.record_quality_events(
                    [rest_failure_event(exc, "contract specifications", self._clock)]
                )
                self.beat("rest", reachable=False, error=str(exc)[:200])
                return False
        self.beat("rest", reachable=True, instruments=found.total)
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

    async def missed(self, symbol: str, start: datetime, end: datetime) -> None:
        """Bars and funding of a time in which an open position was not followed."""
        async with self._rest() as rest:
            await recover_gaps_rest(rest, self._market, symbol, M5, start, end, self._clock)
            await backfill_funding(rest, self._market, symbol, start, end)

    async def funding_since(self, start: datetime) -> bool:
        """Funding of all coins, for the watched strategies. False: REST does not work, and the
        results count the payments that are not known."""
        await self._rest_tried.wait()
        if not self._rest_works:
            return False
        now = self._clock()
        async with self._rest() as rest:
            for s in self.symbols:
                since = start  # until the first hole in what is known
                for t in self._market.funding_rates(s):
                    if start < t <= since + timedelta(hours=8):
                        since = t
                await backfill_funding(rest, self._market, s, since, now)
        return True

    async def history(self, start: datetime, tell: Callable[[str], None] = lambda _: None) -> bool:
        """Every candle and funding payment from ``start`` on, or since a coin exists, for the AI
        trial. In pieces, because storing a year at once would stop the live streams for seconds,
        and what is stored already is not asked again. False: REST does not work, and the trial
        uses the candles that are there."""
        await self._rest_tried.wait()
        if not self._rest_works:
            return False
        end, piece = floor(self._clock(), timedelta(hours=4)), timedelta(days=10)
        async with self._rest() as rest:
            for k, s in enumerate(self.symbols, 1):
                tell(f"loading the candles of {s}, coin {k} of {len(self.symbols)}")
                first = await self._first(rest, s, start, end)
                for tf in list(Timeframe)[:-1]:  # up to 4H
                    a = first
                    while a < end:
                        b = min(a + piece, end)
                        await recover_gaps_rest(rest, self._market, s, tf, a, b, self._clock)
                        await asyncio.sleep(0)
                        a = b
                known = {t for t in self._market.funding_rates(s) if t >= first}
                if len(known) * timedelta(hours=8) < (end - first) * 0.99:
                    await backfill_funding(rest, self._market, s, first, end)
                tell(f"loading the open interest of {s}, coin {k} of {len(self.symbols)}")
                try:
                    await self._interest_past(rest, s, first, end)
                except (
                    RestError,
                    ParseError,
                ):  # only the estimates are unknown
                    log.exception("open interest failed", extra={"symbol": s})
        return True

    async def _interest_past(
        self, rest: BybitRestClient, symbol: str, first: datetime, end: datetime
    ) -> None:
        """From new to old, until there is none: it may begin later than the candles."""
        b = end
        while b > first:
            a = max(first, b - INTEREST_PIECE)
            known = len(self._market.open_interest(symbol, "1h", a, b))
            enough = known * HOUR >= (b - a) * 0.98
            if not enough and not await self._load_interest(rest, symbol, a, b) and not known:
                return
            await asyncio.sleep(0)
            b = a

    async def _load_interest(
        self, rest: BybitRestClient, symbol: str, start: datetime, end: datetime
    ) -> int:
        """Only values of at least an hour ago: a newer one might still change, and what is
        stored stays."""
        found = await rest.open_interest(symbol, "1h", start, end)
        old = [x for x in found if x.source_ts <= self._clock() - HOUR]
        self._market.save_open_interest(old)
        return len(old)

    async def interest(self) -> None:
        """Keeps the open interest of every full hour. The first time also the days before, as
        far as the estimate of liquidations looks back."""
        await self._rest_tried.wait()
        if not self._rest_works:
            return
        end = floor(self._clock(), HOUR) - HOUR
        first = end - clusters.WINDOW - timedelta(days=9)
        async with self._rest() as rest:
            for s in self.symbols:
                known = self._market.open_interest(s, "1h", first, end + HOUR)
                since = max(known, default=first)
                if s not in self._interest_seen:
                    hours = (first + k * HOUR for k in range(int((end - first) / HOUR)))
                    since = next((t for t in hours if t not in known), end)
                if end not in known:
                    since = min(since, end - HOUR)
                try:
                    while since < end:
                        until = min(since + INTEREST_PIECE, end)
                        await self._load_interest(rest, s, since, until)
                        since = until
                except (
                    RestError,
                    ParseError,
                ):  # asked again; the others go on
                    log.exception("open interest failed", extra={"symbol": s})
                    continue
                self._interest_seen.add(s)

    async def _first(
        self, rest: BybitRestClient, symbol: str, start: datetime, end: datetime
    ) -> datetime:
        """The start of the first day with candles of a coin, from ``start`` on. Loads its 4H
        candles from new to old until there are none: before its listing there is nothing to ask."""
        h4, piece, b = Timeframe.H4, timedelta(days=160), end
        while b > start:
            a = max(start, b - piece)
            await recover_gaps_rest(rest, self._market, symbol, h4, a, b, self._clock)
            await asyncio.sleep(0)
            if not self._market.bar_count(symbol, h4, a, b):
                break
            b = a
        found = self._market.open_times(symbol, h4, start, end)
        return floor(found[0], timedelta(days=1)) if found else end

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
        self.beat("repair", bars_added=filled, holes_left=left)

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


Calculate = Callable[..., Awaitable[Any]]


class Watcher:
    """Follows strategies without any trade (``backtest.watch``). It only writes its own
    tables: never the paper account, a proposal or the status of a strategy."""

    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        db: str,
        apart: Calculate,
        funding: Callable[[datetime], Awaitable[bool]],
        beat: Callable[..., None],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.cfg, self._db, self._clock = cfg, db, clock
        self._repo, self._apart = WatchRepository(conn), apart
        self._funding, self._beat = funding, beat

    async def work(self) -> None:
        """Everything that is complete by now, a day at a time, and then the results."""
        cfg, now = self.cfg, self._clock()
        for w in watch.register(self._repo, cfg, now):
            log.info("watching without trades", extra={"strategy": w.strategy_id})
        running = watch.current(self._repo, cfg, now)
        if not running:
            return
        while pieces := await self._apart(watch.judge, self._db, cfg, now):
            for period, signals in pieces:
                w = next(x for x in running.values() if x.watch_id == period.watch_id)
                self._repo.add_period(w, period, signals)
                for what, n in period.errors.items():
                    log.error("watching failed", extra={"what": what, "times": n})
        try:
            known = await self._funding(min(w.started_at for w in running.values()))
        except Exception:  # what is not known is counted in the result
            log.exception("funding for the watched strategies failed")
            known = False
        results = await self._apart(watch.measure, self._db, cfg, now)
        for r in results:
            self._repo.put_result(r)
        self._beat(
            "watch",
            strategies=", ".join(running),
            until=min((r.until.isoformat() for r in results), default=None),
            funding_known=known,
        )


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


def open_paper(cfg: AppConfig, conn: sqlite3.Connection, now: datetime) -> PaperEngine | None:
    """The simulated account; a new one the first time. Entries that were waiting when the
    program stopped are cancelled. ``None``: this database holds an account for studies."""
    try:
        if PaperRepository(conn).account() is None:
            paper = PaperEngine.open_account(conn, cfg, AccountKind.PAPER, now)
            log.info("paper account opened", extra={"usdt": str(cfg.account.starting_balance)})
        else:
            paper = PaperEngine(conn, cfg, AccountKind.PAPER)
    except ExecutionError as e:
        log.error("no paper trading", extra={"why": str(e)})
        return None
    for o in paper.pending:
        paper.cancel(o.symbol, now, "the program was stopped while the entry was waiting")
    if paper.positions:
        held = ", ".join(p.symbol for p in paper.positions)
        log.info("open positions found, they are followed again", extra={"coins": held})
    return paper


async def run(
    cfg: AppConfig, conn: sqlite3.Connection, db: str, symbols: Sequence[str], stop: asyncio.Event
) -> Mapping[str, object]:
    tfs, loop = cfg.timeframes, asyncio.get_running_loop()
    paper = open_paper(cfg, conn, utc_now())
    if paper is not None:  # a coin with an open position is always followed
        symbols = list(dict.fromkeys([*symbols, *(p.symbol for p in paper.positions)]))
    frames = [tfs.entry, tfs.momentum, tfs.setup, tfs.trend, tfs.regime]
    topics = build_topics(symbols, frames, cfg.microstructure.orderbook_depth, liquidations=True)
    engine = MicrostructureEngine(cfg.microstructure, cfg.data, symbols)
    market = MarketRepository(conn)
    kept = LiquidationLog(engine, LiquidationRepository(conn), symbols)
    live = LiveMarketData(cfg.data, market, topics, observer=kept)
    upkeep, size = Upkeep(cfg, conn, symbols), largest_notional(cfg)

    def book(s: str, now: datetime) -> MicrostructureAssessment:
        return engine.assess(s, now, size)

    def slippage(s: str, now: datetime) -> Decimal | None:
        found = book(s, now).est_slippage_bps
        return None if found is None else Decimal(str(found))

    def entry_rule(s: str, now: datetime) -> EventRestriction | None:
        """What a waiting entry may do now. ``None``: something is not known, so nothing."""
        h, (fresh, _) = upkeep.last_health, live.entries_allowed(now)
        if not fresh or h is None or not h.entries_allowed or now - h.as_of > 2 * _MINUTE:
            return None
        return event_risk(conn, cfg, s, now).restriction

    # Fresh processes: a copy of this one would share its database connection.
    with ProcessPoolExecutor(cfg.desk.scan_jobs, mp_context=get_context("spawn")) as pool:

        async def scan(
            s: str, t: datetime, m: MicrostructureAssessment | None, b: LiveStress | None
        ) -> tuple[CoinScan, View | None, MarketSnapshot | None]:
            return await loop.run_in_executor(pool, scan_coin, db, cfg, s, t, m, b)

        async def look(
            s: MarketSnapshot,
            c: StrategySignal,
            t: datetime,
            b: LiveStress | None,
            others: tuple[str, ...],
        ) -> Seen:
            return await loop.run_in_executor(pool, look_again, db, cfg, s, c, t, b, others)

        trader = follower = None
        if paper is not None:
            trader = Trader(
                cfg,
                conn,
                paper,
                look=look,
                book=book,
                stress=lambda now: engine.stress(BTC, now),
                open_provider=lambda: open_provider(cfg.committee.ai),
            )
            follower = Follower(
                cfg,
                paper,
                market,
                symbols,
                forming=live.forming,
                tickers=live.latest_ticker,
                slippage=slippage,
                entry_rule=entry_rule,
                fetch=upkeep.missed,
            )
            live.observe(Tee(kept, follower))
        desk = MarketDesk(
            cfg, conn, symbols, live, engine, scan, offer=trader.offer if trader else None
        )

        async def look_at_market() -> None:
            desk.tick()

        async def keep_liquidations() -> None:
            kept.store(subscribed=not live.ws.stats.subscribe_failures)

        async def follow() -> None:
            if follower is not None:
                follower.tick(utc_now())

        async def remember() -> None:
            if trader is not None:
                trader.remember()
                found = await loop.run_in_executor(pool, alternatives, db, cfg, utc_now())
                trader.add_outcomes(found)

        async def beat() -> None:
            if trader is not None and follower is not None:
                trader.beat(follower.holes)

        async def reports() -> None:
            made = await loop.run_in_executor(pool, make_due, db, cfg, utc_now())
            if made:
                log.info("reports made", extra={"periods": ", ".join(made)})

        async def apart(work: Callable[..., Any], *with_: Any) -> Any:
            return await loop.run_in_executor(pool, work, *with_)

        watcher = Watcher(cfg, conn, db, apart, upkeep.funding_since, upkeep.beat)

        def ai() -> tuple[AiProvider | None, str]:
            return trader.ai() if trader is not None else (None, "no paper account")

        trial = TrialRunner(
            cfg, conn, db, ai, upkeep.history, upkeep.funding_since, upkeep.beat, symbols
        )

        d = cfg.desk
        parts = [
            asyncio.create_task(live.run(stop)),
            asyncio.create_task(every(1, stop, "market view", look_at_market)),
            asyncio.create_task(every(1, stop, "open positions", follow)),
            asyncio.create_task(every(5, stop, "trading state", beat)),
            asyncio.create_task(every(5, stop, "liquidations", keep_liquidations)),
            asyncio.create_task(every(300, stop, "open interest", upkeep.interest)),
            asyncio.create_task(every(60, stop, "health", upkeep.health)),
            asyncio.create_task(every(60, stop, "news and calendars", upkeep.poll_events)),
            asyncio.create_task(
                every(d.instruments_hours * 3600, stop, "specifications", upkeep.specifications)
            ),
            asyncio.create_task(every(d.memory_minutes * 60, stop, "trade memory", remember)),
            asyncio.create_task(every(600, stop, "reports", reports)),
            asyncio.create_task(every(d.repair_minutes * 60, stop, "repair", upkeep.fill_holes)),
            asyncio.create_task(every(cfg.watch.minutes * 60, stop, "watching", watcher.work)),
            asyncio.create_task(every(15, stop, "AI trial", trial.work)),
        ]
        await stop.wait()
        if trader is not None:
            await trader.close()
        await trial.close()
        await asyncio.wait(parts, timeout=15)
        for p in parts:
            p.cancel()
        await keep_liquidations()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(desk.finish(), 60)
    return {
        "scans": desk.scans,
        "scans_skipped": desk.skipped,
        "messages": live.ws.stats.messages,
        "disconnects": live.ws.stats.disconnects,
        "bars_stored": live.stats.confirmed_bars_stored,
        "parse_errors": live.stats.parse_errors,
        "candidates": sum(trader.counts.values()) if trader else 0,
        "open_positions": len(paper.positions) if paper else 0,
    }
