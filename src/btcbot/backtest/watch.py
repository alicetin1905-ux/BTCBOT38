"""Follow strategies on live prices without any trade, with the rules of the complete validation.

Three steps, repeated: name what is followed (``wanted``), judge the closes that are complete
(``judge``), and calculate what all signals so far would have done (``measure``). The first
write goes through the process that owns the database; the last two only read.

The signals of a close depend on nothing but the candles closed by then, and the history before
it starts at a fixed moment of the day. So it does not matter when, or in how many parts, the
closes are judged. HYPOTHETICAL: nothing here is an order, also not on the paper account.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from types import MappingProxyType

import numpy as np

from btcbot.backtest.identity import SIGNAL_CODE, code_digest, sha
from btcbot.backtest.market import Tape
from btcbot.backtest.metrics import result
from btcbot.backtest.signals import NOT_IN_HISTORY, Found, Idea, analyses, scan
from btcbot.backtest.simulate import simulate
from btcbot.btc_influence.engine import BTC
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.research import BacktestSegment
from btcbot.contracts.trading import PaperPosition
from btcbot.contracts.watching import Watch, WatchedSignal, WatchPeriod, WatchResult
from btcbot.core.time import floor
from btcbot.data.ingest import missing_ranges
from btcbot.storage.db import connect_read_only
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.strategies.base import Strategy
from btcbot.strategies.catalog import STRATEGIES

M5, DAY = Timeframe.M5.duration, timedelta(days=1)
BEST = 5
#: Settings outside the strategy itself that can change a signal or a result.
RULES = (
    "account", "risk", "take_profit", "pullback", "costs", "portfolio", "paper", "backtest",
    "timeframes", "quant", "regime", "btc_influence",
)  # fmt: skip
LIMITATIONS = (
    "hypothetical: no order was placed, also not on the paper account",
    "order books, news and calendars were not used",
    "contract steps are read from the candles; leverage and minimum value are assumptions",
)
Piece = tuple[WatchPeriod, list[WatchedSignal]]


def _followed(cfg: AppConfig) -> dict[str, Strategy]:
    known = {c.id: c for c in STRATEGIES}
    unknown = set(cfg.watch.strategies) - known.keys()
    if unknown:
        raise ValueError(f"cannot watch an unknown strategy: {', '.join(sorted(unknown))}")
    return {i: known[i](cfg, NOT_IN_HISTORY) for i in cfg.watch.strategies}


def wanted(cfg: AppConfig, now: datetime) -> list[Watch]:
    """What the settings ask to follow, as watches that would start now."""
    raw, start = cfg.model_dump(mode="json"), floor(now, M5)
    symbols = tuple(cfg.universe.symbols)
    rules = sha({"symbols": sorted(symbols), **{k: raw[k] for k in RULES}})
    return [
        Watch(
            watch_id=f"watch-{sha([s.id, s.version, s.parameter_hash(), rules, start])[:20]}",
            strategy_id=s.id,
            strategy_version=s.version,
            parameter_hash=s.parameter_hash(),
            rules_hash=rules,
            symbols=symbols,
            started_at=start,
        )
        for s in _followed(cfg).values()
    ]


def _same(a: Watch, b: Watch) -> bool:
    return (a.strategy_version, a.parameter_hash, a.rules_hash) == (
        b.strategy_version,
        b.parameter_hash,
        b.rules_hash,
    )


def current(repo: WatchRepository, cfg: AppConfig, now: datetime) -> dict[str, Watch]:
    """The watches that go on: the newest of a strategy, if nothing about it has changed."""
    stored = repo.newest()
    return {
        w.strategy_id: old
        for w in wanted(cfg, now)
        if (old := stored.get(w.strategy_id)) is not None and _same(old, w)
    }


def register(repo: WatchRepository, cfg: AppConfig, now: datetime) -> list[Watch]:
    """Start what is not followed yet. Returns the new ones."""
    running = current(repo, cfg, now)
    new = [w for w in wanted(cfg, now) if w.strategy_id not in running]
    for w in new:
        repo.start(w)
    return new


# ------------------------------------------------------------------ judging
def complete(
    repo: MarketRepository,
    cfg: AppConfig,
    symbols: Sequence[str],
    a: datetime,
    b: datetime,
    now: datetime,
) -> tuple[datetime, int]:
    """Until when every bar is there, and how many that never came are accepted as missing.

    A bar can still arrive: over REST within the hour, else from the archive a day later."""
    t = cfg.timeframes
    patience = now - timedelta(hours=cfg.watch.wait_hours)
    absent: list[datetime] = []
    for s in dict.fromkeys((*symbols, BTC)):
        if repo.last_open_time(s, t.entry) is None:
            continue  # its history was never loaded: there is nothing to wait for
        for tf in (t.entry, t.momentum, t.setup, t.trend, t.regime):
            # The bars that close in (a, b].
            first = floor(a, tf.duration)
            for x, y in missing_ranges(repo, s, tf, first, floor(b, tf.duration)):
                while x <= y:
                    absent.append(x + tf.duration)
                    x += tf.duration
    late = [x for x in absent if a < x <= b and x > patience]
    end = min([b, *(x - M5 for x in late)])
    return end, sum(a < x <= end for x in absent)


def judge(db: str, cfg: AppConfig, now: datetime) -> list[Piece]:
    """The next closes, at most to the end of one UTC day, of the watches that are furthest
    behind. Empty when there is nothing to judge yet. Reads only; for a separate process."""
    with closing(connect_read_only(db)) as conn:
        watches, market = WatchRepository(conn), MarketRepository(conn)
        behind: dict[datetime, list[Watch]] = {}
        for w in current(watches, cfg, now).values():
            behind.setdefault(watches.judged_until(w) or w.started_at, []).append(w)
        for a in sorted(behind):
            day = floor(a, DAY)
            symbols = behind[a][0].symbols  # the rules, so the coins, are the same for all
            last = min(day + DAY, floor(now, M5))
            b, missing = complete(market, cfg, symbols, a, last, now)
            if b <= a:
                continue
            first = day - timedelta(days=cfg.backtest.context_days)
            all_ = _followed(cfg)
            who = {w.strategy_id: all_[w.strategy_id] for w in behind[a]}
            btc, found = analyses(market, cfg, (BTC,), first, b), Found()
            for s in symbols:  # one coin at a time: all of them together need much memory
                found.add(scan(analyses(market, cfg, (s,), first, b, btc), cfg, who, (s,), a, b))
            code = code_digest(SIGNAL_CODE)
            return [
                (
                    WatchPeriod(
                        watch_id=w.watch_id,
                        start=a,
                        end=b,
                        judged_at=now,
                        evaluations=found.evaluations,
                        errors={
                            k: n
                            for k, n in found.errors.items()
                            if k.startswith(f"{w.strategy_id}:")
                        },
                        missing_bars=missing,
                        code=code,
                    ),
                    [
                        WatchedSignal(signal=x.signal, btc=x.btc)
                        for x in found.ideas.get(w.strategy_id, [])
                    ],
                )
                for w in behind[a]
            ]
    return []


# ---------------------------------------------------------------- measuring
def _without_best(values: Sequence[float]) -> float | None:
    rest = sorted(values)[:-BEST]
    return float(np.mean(rest)) if rest else None


def measure(db: str, cfg: AppConfig, now: datetime) -> list[WatchResult]:
    """Every watch on a new account of its own, from its start until its last judged close."""
    out = []
    with closing(connect_read_only(db)) as conn:
        repo, market = WatchRepository(conn), MarketRepository(conn)
        for w in current(repo, cfg, now).values():
            until = repo.judged_until(w)
            if until is not None:
                out.append(_played(market, cfg, w, repo.signals(w.watch_id), until, now))
    return out


def _played(
    market: MarketRepository,
    cfg: AppConfig,
    w: Watch,
    said: Sequence[WatchedSignal],
    until: datetime,
    now: datetime,
) -> WatchResult:
    strategy = _followed(cfg)[w.strategy_id]
    return play(
        market,
        cfg,
        w.watch_id,
        (w.strategy_id, w.strategy_version),
        w.symbols,
        said,
        w.started_at,
        until,
        now,
        LIMITATIONS,
        exits={strategy.id: strategy} if strategy.trails else {},
    )


def play(
    market: MarketRepository,
    cfg: AppConfig,
    name: str,
    strategy: tuple[str, str],
    symbols: Sequence[str],
    said: Sequence[WatchedSignal],
    start: datetime,
    until: datetime,
    now: datetime,
    limitations: tuple[str, ...],
    exits: Mapping[str, Strategy] = MappingProxyType({}),
) -> WatchResult:
    """What these signals would have done on a new account, open positions included."""
    still: list[PaperPosition] = []

    def keep(account: sqlite3.Connection) -> None:
        still.extend(p for p in PaperRepository(account).positions() if p.closed_at is None)

    sim = simulate(
        [Idea(x.signal, x.btc) for x in said],
        Tape(market, cfg, until),
        cfg,
        symbols,
        start,
        until,
        keep=keep,
        exits=exits,
    )
    figures = result(
        sim,
        cfg,
        run_id=name,
        strategy=strategy,
        data_id=f"candles until {until.isoformat()}",
        code=code_digest(),
        segment=BacktestSegment.FULL,
        limitations=limitations,
    )
    return WatchResult(
        watch_id=name,
        until=until,
        calculated_at=now,
        result=figures,
        average_without_best_5=_without_best([float(t.net_r) for t in sim.trades]),
        trades=tuple(sim.trades),
        open_positions=tuple(still),
    )
