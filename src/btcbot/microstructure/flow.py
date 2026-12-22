"""Public trade flow (spec 13.2): aggressor volumes, CVD, acceleration, sizes,
price response and exhaustion.

Windows use the arrival time, one clock for books and trades. ``coverage``
starts at the first trade message after a (re)connection or a lost message:
a window that is not fully covered yields None, never a partial figure passed
off as a full one. Block trades are negotiated off the book and are excluded.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from btcbot.config.models import MicrostructureConfig
from btcbot.contracts.common import Side
from btcbot.contracts.market import PublicTrade


@dataclass(frozen=True, slots=True)
class Print:
    at: datetime
    trade_id: str
    price: Decimal
    notional: Decimal
    side: Side


@dataclass(frozen=True, slots=True)
class Window:
    seconds: int
    trades: int
    buy: Decimal
    sell: Decimal
    move_bps: float  # last price vs the first price in the window

    @property
    def total(self) -> Decimal:
        return self.buy + self.sell

    @property
    def cvd(self) -> Decimal:
        return self.buy - self.sell

    @property
    def delta(self) -> float:
        """Signed share of the volume, in [-1, 1]; 0 without trades."""
        return float(self.cvd / self.total) if self.total else 0.0

    @property
    def rate(self) -> float:
        return float(self.total) / self.seconds


@dataclass(frozen=True, slots=True)
class Exhaustion:
    direction: int  # the flow direction that is running out: +1 buyers, -1 sellers
    kind: str


@dataclass(frozen=True, slots=True)
class FlowState:
    coverage_seconds: float
    trades: int  # trades available within the long window
    short: Window | None = None
    prior: Window | None = None  # the long window without the short one
    long: Window | None = None
    acceleration: float | None = None  # short rate / prior rate
    median_trade: Decimal | None = None
    p90_trade: Decimal | None = None
    max_trade: Decimal | None = None
    large_share: float | None = None  # volume share of trades >= multiple x median
    exhaustion: Exhaustion | None = None

    @property
    def buy_sell_ratio(self) -> float | None:
        w = self.long
        return float(w.buy / w.sell) if w is not None and w.sell else None


def window(prints: Sequence[Print], seconds: int) -> Window:
    zero = Decimal(0)
    buy = sum((p.notional for p in prints if p.side is Side.BUY), zero)
    sell = sum((p.notional for p in prints if p.side is Side.SELL), zero)
    move = float((prints[-1].price / prints[0].price - 1) * 10_000) if prints else 0.0
    return Window(seconds, len(prints), buy, sell, move)


def find_exhaustion(
    short: Window, prior: Window, long: Window, cfg: MicrostructureConfig
) -> Exhaustion | None:
    """Absorption: strong one-sided flow that does not move price.
    Fading: a strong move with flow whose flow then dries up or flips."""
    strong, move = float(cfg.exhaustion_delta), float(cfg.exhaustion_move_bps)
    if abs(long.delta) >= strong:
        d = 1 if long.delta > 0 else -1
        if d * long.move_bps < move:
            return Exhaustion(d, "absorption")
    if abs(prior.delta) >= strong:
        d = 1 if prior.delta > 0 else -1
        slowed = short.rate <= float(cfg.exhaustion_rate_ratio) * prior.rate
        if d * prior.move_bps >= move and (slowed or d * short.delta < 0):
            return Exhaustion(d, "fading")
    return None


class TradeFlow:
    def __init__(self, cfg: MicrostructureConfig) -> None:
        self.cfg = cfg
        self.block_trades = 0
        self.duplicates = 0
        self._prints: deque[Print] = deque()
        self._ids: set[str] = set()
        self.covered_since: datetime | None = None
        self.last_at: datetime | None = None
        self.session_cvd = Decimal(0)

    def reset(self) -> None:
        """A hole in the stream: CVD and windows may not continue across it."""
        self._prints.clear()
        self._ids.clear()
        self.covered_since = self.last_at = None
        self.session_cvd = Decimal(0)

    def add(self, trades: Sequence[PublicTrade]) -> list[Print]:
        """Record trades; returns the ones that count (no duplicates or blocks)."""
        new = []
        for t in trades:
            if self.covered_since is None:
                self.covered_since = t.ingest_ts
            self.last_at = t.ingest_ts
            if t.is_block_trade:
                self.block_trades += 1
                continue
            if t.trade_id in self._ids:
                self.duplicates += 1
                continue
            p = Print(t.ingest_ts, t.trade_id, t.price, t.price * t.size, t.taker_side)
            self._ids.add(p.trade_id)
            self._prints.append(p)
            self.session_cvd += p.notional if p.side is Side.BUY else -p.notional
            new.append(p)
        if self.last_at is not None:
            self._trim(self.last_at)
        return new

    def _trim(self, now: datetime) -> None:
        cut = now - timedelta(seconds=self.cfg.flow_long_seconds)
        while self._prints and self._prints[0].at <= cut:
            self._ids.discard(self._prints.popleft().trade_id)

    def covers(self, now: datetime, seconds: int) -> bool:
        return self.covered_since is not None and now - self.covered_since >= timedelta(
            seconds=seconds
        )

    def traded_since(self, cut: datetime) -> Decimal:
        return sum((p.notional for p in self._prints if p.at > cut), Decimal(0))

    def state(self, now: datetime) -> FlowState:
        cfg = self.cfg
        if self.covered_since is None:
            return FlowState(0.0, 0)
        lo = now - timedelta(seconds=cfg.flow_long_seconds)
        mid = now - timedelta(seconds=cfg.flow_short_seconds)
        everything = [p for p in self._prints if lo < p.at <= now]
        covered = (now - self.covered_since).total_seconds()
        n = len(everything)
        if not self.covers(now, cfg.flow_short_seconds):
            return FlowState(covered, n)
        recent = [p for p in everything if p.at > mid]
        short = window(recent, cfg.flow_short_seconds)
        if not self.covers(now, cfg.flow_long_seconds):
            return FlowState(covered, n, short=short)
        long = window(everything, cfg.flow_long_seconds)
        prior = window(
            everything[: n - len(recent)], cfg.flow_long_seconds - cfg.flow_short_seconds
        )
        if not everything:
            return FlowState(covered, 0, short=short, prior=prior, long=long)
        sizes = sorted(p.notional for p in everything)
        med = median(sizes)
        big = sum((s for s in sizes if s >= med * cfg.large_trade_multiple), Decimal(0))
        return FlowState(
            coverage_seconds=covered,
            trades=n,
            short=short,
            prior=prior,
            long=long,
            acceleration=short.rate / prior.rate if prior.total else None,
            median_trade=med,
            p90_trade=sizes[min(n - 1, (n * 9) // 10)],
            max_trade=sizes[-1],
            large_share=float(big / long.total),
            exhaustion=find_exhaustion(short, prior, long, cfg),
        )
