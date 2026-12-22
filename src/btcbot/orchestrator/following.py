"""Follow open positions and pending entries on every public trade.

Trades become market steps of a few seconds for the paper engine. The steps of a coin join
without a gap. If trades were missed (a broken connection, a restart), the 5M bars of that
time are used, as far as they exist, before the live trades go on:

* a bar that lies completely in the missed time counts as it is;
* a bar that lies partly in it can hit the stop but never fill a target: its extreme may be
  from before the interruption, and the doubt is never to the advantage of the account;
* without a bar the time stays a hole. It is counted in the position, and the stop is judged
  at the first price after it.

A pending entry does not survive a hole: it is cancelled.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.market import (
    Candle,
    LiquidationEvent,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
    Ticker,
)
from btcbot.contracts.paper import MarketStep
from btcbot.core.time import floor
from btcbot.data.live import MarketObserver
from btcbot.execution.engine import PaperEngine
from btcbot.storage.market_repo import MarketRepository

log = logging.getLogger("btcbot.desk")
M5 = Timeframe.M5
MS = timedelta(milliseconds=1)
HOUR = timedelta(hours=1)
INTERRUPTED = "the trades of this coin were interrupted"
#: Missing bars of an interruption: fetch them for this coin and period, if that is possible.
Fetch = Callable[[str, datetime, datetime], Awaitable[None]]
Prices = tuple[Decimal, Decimal, Decimal, Decimal, Decimal]  # open, high, low, close, volume


class Tee:
    """Gives every message to both. The first one keeps the order book and may ask for a new one."""

    def __init__(self, book: MarketObserver, trades: Follower) -> None:
        self._book, self._trades = book, trades

    def on_book(self, book: OrderBookSnapshot | OrderBookUpdate) -> bool:
        return self._book.on_book(book)

    def on_trades(self, trades: Sequence[PublicTrade]) -> None:
        self._trades.on_trades(trades)
        self._book.on_trades(trades)

    def on_liquidations(self, events: Sequence[LiquidationEvent]) -> None:
        self._book.on_liquidations(events)

    def on_lost(self, kind: str, symbol: str, at: datetime) -> None:
        if kind == "publicTrade":
            self._trades.interrupted(symbol)
        self._book.on_lost(kind, symbol, at)

    def on_disconnect(self) -> None:
        self._trades.interrupted()
        self._book.on_disconnect()


@dataclass
class _Coin:
    trades: deque[tuple[datetime, Decimal, Decimal]] = field(default_factory=deque)
    since: datetime | None = None  # from here on every trade was received
    last: tuple[Decimal, datetime] | None = None  # price and time of the last trade used
    cursor: datetime | None = None  # everything before it is in a step
    steps: deque[MarketStep] = field(default_factory=deque)  # made, not yet processed
    asked: asyncio.Task[None] | None = None  # the request for the bars of a hole
    asked_for: datetime | None = None  # the end of that hole
    rates: dict[datetime, Decimal] = field(default_factory=dict)  # funding, by its moment

    def add(self, step: timedelta, end: datetime, slippage: Decimal | None, symbol: str) -> None:
        """One step from the cursor to ``end`` with the trades in between."""
        assert self.cursor is not None
        before, first = self.last, None
        prices: list[Decimal] = []
        volume = Decimal(0)
        while self.trades and self.trades[0][0] < end:
            at, price, size = self.trades.popleft()
            if first is None and at >= self.cursor:
                first = price  # a late trade is from before this step: not its opening price
            prices.append(price)
            volume += size
            self.last = price, at
        assert self.last is not None
        close = self.last[0]
        opening = first if first is not None else (before[0] if before else close)
        self.steps.append(
            MarketStep(
                symbol=symbol,
                start=self.cursor,
                end=end,
                open=opening,
                high=max((*prices, opening, close)),
                low=min((*prices, opening, close)),
                close=close,
                volume=volume,
                slippage_bps=slippage,
            )
        )
        self.cursor = end


class Follower:
    def __init__(
        self,
        cfg: AppConfig,
        paper: PaperEngine,
        market: MarketRepository,
        symbols: Sequence[str],
        *,
        forming: Mapping[tuple[str, Timeframe], Candle],
        tickers: Mapping[str, Ticker],
        slippage: Callable[[str, datetime], Decimal | None],
        entry_rule: Callable[[str, datetime], EventRestriction | None],
        fetch: Fetch | None = None,
    ) -> None:
        d = cfg.desk
        self._step = timedelta(seconds=d.step_seconds)
        self._delay = timedelta(seconds=d.step_delay_seconds)
        self._bar_wait = timedelta(seconds=d.bar_wait_seconds)
        self._silent = timedelta(seconds=float(cfg.data.trade_stale_after_seconds))
        self._paper, self._market = paper, market
        self._forming, self._tickers = forming, tickers
        self._slippage, self._rule, self._fetch = slippage, entry_rule, fetch
        self._coins = {s: _Coin() for s in symbols}
        self.holes = 0

    # ------------------------------------------------------------ messages
    def on_trades(self, trades: Sequence[PublicTrade]) -> None:
        for t in trades:
            c = self._coins.get(t.symbol)
            if c is None or t.is_block_trade:  # agreed outside the order book
                continue
            if c.since is None:
                c.since = t.source_ts
            c.trades.append((t.source_ts, t.price, t.size))

    def interrupted(self, symbol: str | None = None) -> None:
        """Trades may have been missed from now on. What was received still counts."""
        held = {p.symbol for p in self._paper.positions}
        for s, c in self._coins.items():
            if symbol not in (None, s) or c.since is None:
                continue
            if s in held:  # an earlier hole is settled now, with the bars that there are
                self._begin(s, c)
                if c.cursor is not None and c.cursor < c.since:
                    self._catch_up(s, c, None)
            if c.cursor is not None and c.cursor >= c.since and c.trades:
                end = max(t[0] for t in c.trades) + MS
                if end > c.cursor:
                    c.add(self._step, end, None, s)
            c.since = None  # a late trade that is still there counts in the next step

    # -------------------------------------------------------------- one look
    def tick(self, now: datetime) -> None:
        """Make the steps that are due and give them to the engine, in order of time."""
        held = {p.symbol for p in self._paper.positions}
        pending = {o.symbol for o in self._paper.pending}
        for s, c in self._coins.items():
            self._note_funding(s, c)
            if c.since is None:
                if s in pending:
                    self._paper.cancel(s, now, INTERRUPTED)
                continue
            self._make(s, c, now, s in held, s in pending)
        self._process(now)

    def _begin(self, s: str, c: _Coin) -> None:
        """After a restart: go on from the last price that the account knows."""
        if c.cursor is None:
            mark = self._paper.mark(s)
            assert mark is not None  # a position cannot exist without one
            c.last, c.cursor = mark, mark[1]

    def _make(self, s: str, c: _Coin, now: datetime, held: bool, pending: bool) -> None:
        assert c.since is not None
        if held:
            self._begin(s, c)
        if c.cursor is None or c.cursor < c.since:
            if held:
                if not self._catch_up(s, c, now):
                    return  # the trades wait until the missed time is settled
            else:
                if pending and c.cursor is not None:
                    self._paper.cancel(s, now, INTERRUPTED)
                c.cursor = floor(c.since + self._step - MS, self._step)
                while c.trades and c.trades[0][0] < c.cursor:
                    at, price, _ = c.trades.popleft()
                    c.last = price, at
        slippage = self._slippage(s, now) if held or pending else None
        until = now - self._delay
        assert c.cursor is not None
        while (end := floor(c.cursor, self._step) + self._step) <= until:
            quiet = not c.trades or c.trades[0][0] >= end
            if quiet and (c.last is None or end - c.last[1] > self._silent):
                # An old price is not a price: from here it is a hole, until the next trade.
                c.since = c.trades[0][0] if c.trades else None
                return
            c.add(self._step, end, slippage, s)

    # --------------------------------------------------------------- holes
    def _catch_up(self, s: str, c: _Coin, now: datetime | None) -> bool:
        """Steps for the time between the cursor and the first new trade. False: wait for
        the bars. Without ``now`` there is no waiting."""
        a, b = c.cursor, c.since
        assert a is not None
        assert b is not None
        assert c.last is not None
        first = floor(a, M5.duration)
        slots = [first + k * M5.duration for k in range((b - first) // M5.duration + 1)]
        slots = [t for t in slots if t < b]
        bars: dict[datetime, Prices] = dict(self._market.prices(s, M5, first, b))
        now_forming = self._forming.get((s, M5))
        if now_forming is not None and now_forming.source_ts >= b:
            f = now_forming
            bars.setdefault(f.open_time, (f.open, f.high, f.low, f.close, f.volume))
        absent = [t for t in slots if t not in bars]
        if absent and now is not None:
            if c.asked is not None and not c.asked.done():
                return False
            if self._fetch is not None and c.asked_for != b and absent[0] + M5.duration <= now:
                c.asked, c.asked_for = asyncio.create_task(self._ask(s, first, now)), b
                return False
            if now - b < self._bar_wait:
                return False
        # The first price after the hole: what an unfinished bar ends with.
        after = next((p for at, p, _ in c.trades if at >= b), c.last[0])
        for t in slots:
            if t not in bars:
                continue
            o, high, low, close, volume = bars[t]
            start, end = max(a, t), min(b, t + M5.duration)
            whole = start == t and end == t + M5.duration
            if start > t:
                o = c.steps[-1].close if c.steps else c.last[0]
            if end < t + M5.duration:
                close = after
            c.steps.append(
                MarketStep(
                    symbol=s,
                    start=start,
                    end=end,
                    open=o,
                    high=max(high, o, close),
                    low=min(low, o, close),
                    close=close,
                    volume=volume if whole else Decimal(0),
                )
            )
        self.holes += 1
        log.warning(
            "trades were missed while a position was open",
            extra={
                "symbol": s,
                "seconds": int((b - a).total_seconds()),
                "bars_missing": len(absent),
            },
        )
        c.cursor = b
        return True

    async def _ask(self, s: str, first: datetime, now: datetime) -> None:
        assert self._fetch is not None
        try:
            await self._fetch(s, first, now)
        except Exception as e:  # without them the time stays a hole
            log.warning("missed bars not received", extra={"symbol": s, "error": str(e)[:200]})

    # ------------------------------------------------------------- funding
    def _note_funding(self, s: str, c: _Coin) -> None:
        """The last rate that was announced before its moment is the rate that is paid."""
        t = self._tickers.get(s)
        if t is None or t.funding_rate is None or t.next_funding_time is None:
            return
        if t.source_ts < t.next_funding_time:
            c.rates[t.next_funding_time] = t.funding_rate
            if len(c.rates) > 48:
                del c.rates[min(c.rates)]

    def _funding(self, s: str, c: _Coin, m: MarketStep) -> dict[datetime, Decimal]:
        mark = self._paper.mark(s)
        since = min(mark[1], m.start) if mark else m.start
        if floor(since + HOUR - MS, HOUR) >= m.end:
            return {}  # funding is only paid on a whole hour
        return {**c.rates, **self._market.funding_rates(s)}  # an official rate goes first

    # ------------------------------------------------------------- the engine
    def _entry_rule(self, s: str, now: datetime) -> EventRestriction | None:
        try:
            return self._rule(s, now)
        except Exception:
            log.exception("the rule for new entries failed", extra={"symbol": s})
            return None  # unknown: no entry is filled

    def _process(self, now: datetime) -> None:
        rules: dict[str, EventRestriction | None] = {}
        stuck: set[str] = set()
        for m in sorted((m for c in self._coins.values() for m in c.steps), key=lambda m: m.end):
            s, c = m.symbol, self._coins[m.symbol]
            if s in stuck:
                continue
            waiting = any(o.symbol == s for o in self._paper.pending)
            if waiting and s not in rules:
                rules[s] = self._entry_rule(s, now)
            held = any(p.symbol == s for p in self._paper.positions)
            try:
                funding = self._funding(s, c, m) if held else None
                self._paper.step(m, rules.get(s), funding)
            except Exception:
                log.exception("a market step failed", extra={"symbol": s})
                if held or waiting:  # it is tried again: no price may be skipped
                    stuck.add(s)
                    continue
            c.steps.popleft()
