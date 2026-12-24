"""What the rules of the AI say, and what that would have done. For separate processes: it reads
and calculates, and writes nothing.

The live moments and the test on stored candles go through the same functions, so a rule cannot
mean something else live than it did in its test.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np

from btcbot.backtest.market import Tape
from btcbot.backtest.signals import NOT_IN_HISTORY, Idea, analyses
from btcbot.backtest.simulate import simulate
from btcbot.btc_influence.engine import BTC, BtcInfluenceEngine
from btcbot.committee.gather import event_risk
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import BTCInfluenceAssessment
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.trading import StrategySignal
from btcbot.contracts.trial import (
    Pick,
    Rule,
    RuleTest,
    TrialDecision,
    TrialEntry,
    YearTest,
)
from btcbot.contracts.watching import WatchedSignal
from btcbot.core.time import floor
from btcbot.quant.analysis import Analysis
from btcbot.storage.db import connect_read_only
from btcbot.storage.market_repo import MarketRepository
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.context import History, Key
from btcbot.trial.clusters import Estimates, load
from btcbot.trial.language import without_clusters
from btcbot.trial.rules import pick_strategy, rule_strategy

#: Of these only candles and indicators are used by what is judged here. Their swings and zones
#: would take nearly all of the time (a test compares the signals with and without).
PLAIN = frozenset({Timeframe.M5, Timeframe.M15, Timeframe.M30})
LIVE = frozenset({Module.MICROSTRUCTURE})  # the order book is shown to the AI, not checked
BEST = 5
Said = dict[str, list[WatchedSignal]]


def _span(cfg: AppConfig, moments: Sequence[datetime]) -> tuple[datetime, datetime]:
    first = moments[0] - timedelta(days=cfg.backtest.context_days)
    return floor(first, timedelta(days=1)), moments[-1]


def _judge(
    db: str,
    cfg: AppConfig,
    symbols: Sequence[str],
    strategies: Mapping[str, Strategy],
    moments: Sequence[datetime],
    live: bool,
    refusals: bool = False,
    estimates: dict[str, Estimates] | None = None,
) -> dict[str, list[WatchedSignal]]:
    """What every strategy says at these closes; NO_TRADE only with ``refusals``, because a year
    of them needs gigabytes. One coin at a time for the same reason. ``live``: with news and
    calendars as known at that moment. ``estimates``: filled with the estimated liquidations of
    the coin that is judged, for strategies that look there."""
    out: dict[str, list[WatchedSignal]] = {k: [] for k in strategies}
    first, last = _span(cfg, moments)
    with closing(connect_read_only(db)) as conn:
        market = MarketRepository(conn)
        btc_only = analyses(market, cfg, (BTC,), first, last, smc=False, plain=PLAIN)
        for symbol in symbols:
            if estimates is not None:
                estimates.clear()
                estimates[symbol] = load(market, symbol, first, last)
            for key, said_ in _one(
                conn, cfg, symbol, strategies, moments, btc_only, live, refusals
            ):
                out[key].append(said_)
    return out


def _one(
    conn: sqlite3.Connection,
    cfg: AppConfig,
    symbol: str,
    strategies: Mapping[str, Strategy],
    moments: Sequence[datetime],
    btc_only: Mapping[Key, Analysis],
    live: bool,
    refusals: bool,
) -> list[tuple[str, WatchedSignal]]:
    """One coin. A function of its own, so that its calculations are gone before the next one."""
    out: list[tuple[str, WatchedSignal]] = []
    first, last = _span(cfg, moments)
    market = MarketRepository(conn)
    found = analyses(market, cfg, (symbol,), first, last, btc_only, smc=False, plain=PLAIN)
    history = History(found, cfg)
    engine = BtcInfluenceEngine(found, cfg.quant, cfg.regime, cfg.btc_influence)
    entry = found.get((symbol, cfg.timeframes.entry))
    if entry is None:
        return []
    for t in moments:
        if entry.bars.find(t - cfg.timeframes.entry.duration) is None:
            continue  # no candle closed here
        memo: dict[Direction, BTCInfluenceAssessment | None] = {}

        def btc(
            d: Direction,
            symbol: str = symbol,
            t: datetime = t,
            engine: BtcInfluenceEngine = engine,
            memo: dict[Direction, BTCInfluenceAssessment | None] = memo,
        ) -> BTCInfluenceAssessment | None:
            if d not in memo:
                memo[d] = engine.assess(symbol, d, t)
            return memo[d]

        events: EventRiskAssessment | None = None
        if live:
            events = event_risk(conn, cfg, symbol, t)
        ctx = history.at(symbol, t, btc, events)
        for key, strategy in strategies.items():
            s = strategy.evaluate(ctx)
            side = None if s.action is SignalAction.NO_TRADE else Direction(s.action.value)
            if side or refusals:
                out.append((key, WatchedSignal(signal=s, btc=btc(side) if side else None)))
    return out


def _speaking(
    cfg: AppConfig,
    rules: Sequence[Rule],
    number: int,
    live: bool,
    estimates: Mapping[str, Estimates],
) -> dict[str, Strategy]:
    without = LIVE if live else NOT_IN_HISTORY
    return {r.name: rule_strategy(cfg, r, number, without, estimates) for r in rules}


def said(
    db: str,
    cfg: AppConfig,
    rules: Sequence[Rule],
    number: int,
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
    live: bool = False,
) -> Said:
    """The signals of each rule at the closes in (start, end] of the candles the rules use."""
    if not rules:
        return {}
    step = min(r.chart.timeframe.duration for r in rules)
    moments, t = [], floor(start, step) + step
    while t <= end:
        moments.append(t)
        t += step
    if not moments:
        return {r.name: [] for r in rules}
    seen: dict[str, Estimates] = {}
    speaking = _speaking(cfg, rules, number, live, seen)
    look = any(without_clusters(r) for r in rules)
    return _judge(db, cfg, symbols, speaking, moments, live, estimates=seen if look else None)


def together(by_rule: Said) -> list[WatchedSignal]:
    """One signal per coin and moment: of the first rule that gave one. Rules that disagree
    about the direction cancel each other."""
    first: dict[tuple[datetime, str], WatchedSignal] = {}
    clash = set()
    for signals in by_rule.values():
        for x in signals:
            key = (x.signal.as_of, x.signal.symbol)
            if first.setdefault(key, x).signal.action is not x.signal.action:
                clash.add(key)
    return [first[k] for k in sorted(first) if k not in clash]


def years(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """The calendar years in [start, end), the first and the last one cut off."""
    out, a = [], start
    while a < end:
        b = min(end, datetime(a.year + 1, 1, 1, tzinfo=UTC))
        out.append((a, b))
        a = b
    return out


@dataclass(frozen=True)
class Played:
    """One account in one part of the test."""

    year: int
    signals: int
    trades: tuple[tuple[float, float], ...]  # result in R and in USDT
    net_pnl: float  # with what is still open at its last price
    max_drawdown_pct: float


def play(
    db: str,
    cfg: AppConfig,
    accounts: Mapping[str, Sequence[WatchedSignal]],
    symbols: Sequence[str],
    part: tuple[datetime, datetime],
    end: datetime,
) -> dict[str, Played]:
    """The signals of one part, each set on a new account of its own. A trade that is open when
    the part ends is followed further, but no candle that closes after ``end`` is used."""
    start, until = part
    out = {}
    with closing(connect_read_only(db)) as conn:
        slow_from = start - timedelta(days=cfg.backtest.context_days)
        tape = Tape(MarketRepository(conn), cfg, end, slow_from)
        for name, signals in accounts.items():
            ideas = [Idea(x.signal, x.btc) for x in signals]
            sim = simulate(ideas, tape, cfg, symbols, start, until)
            out[name] = Played(
                year=start.year,
                signals=sim.signals,
                trades=tuple((float(t.net_r), float(t.net_pnl)) for t in sim.trades),
                net_pnl=float(sim.ending_balance - cfg.account.starting_balance),
                max_drawdown_pct=sim.max_drawdown_pct,
            )
    return out


def figures(parts: Sequence[Played]) -> RuleTest:
    r = sorted(x for p in parts for x, _ in p.trades)
    money = [x for p in parts for _, x in p.trades]
    lost = -sum(x for x in money if x < 0)
    return RuleTest(
        signals=sum(p.signals for p in parts),
        trades=len(r),
        win_rate=sum(x > 0 for x in money) / len(r) if r else None,
        average_r=float(np.mean(r)) if r else None,
        without_best_5=float(np.mean(r[:-BEST])) if len(r) > BEST else None,
        profit_factor=sum(x for x in money if x > 0) / lost if lost else None,
        net_pnl=sum(p.net_pnl for p in parts),
        max_drawdown_pct=max((p.max_drawdown_pct for p in parts), default=0.0),
        years=tuple(
            YearTest(
                year=p.year,
                trades=len(p.trades),
                average_r=float(np.mean([x for x, _ in p.trades])) if p.trades else None,
            )
            for p in parts
        ),
    )


def worth(
    cfg: AppConfig,
    t: RuleTest,
    without_cycle: RuleTest | None = None,
    without_clusters: RuleTest | None = None,
) -> str:
    """Why a rule is not used after its test; empty if it is. The last two: the same rule without
    the halving cycle, and without the estimated liquidations, if it uses them."""
    if t.trades < cfg.trial.min_test_trades:
        return f"only {t.trades} trades in the test, {cfg.trial.min_test_trades} are needed"
    if t.average_r is None or t.average_r <= 0:
        return f"it lost in the test: {t.average_r or 0:+.2f} R on average"
    if t.without_best_5 is None or t.without_best_5 <= 0:
        return f"without its five best trades it lost: {t.without_best_5 or 0:+.2f} R on average"
    for what, other in (
        ("the halving cycle did not help: without it", without_cycle),
        ("the estimated liquidations did not help: without them", without_clusters),
    ):
        if other is not None and (other.average_r or 0) >= t.average_r:
            return (
                f"{what} the average was {other.average_r or 0:+.2f} R instead of"
                f" {t.average_r:+.2f} R"
            )
    return ""


def _unknown(s: Strategy, p: Pick, d: TrialDecision) -> StrategySignal:
    return StrategySignal(
        strategy_id=s.id,
        strategy_version=s.version,
        symbol=p.symbol,
        as_of=d.enters_at,
        snapshot_id=d.decision_id,
        action=SignalAction.NO_TRADE,
        regime=None,
        without=tuple(sorted(s.without)),
        evidence=("the candle after the answer is missing",),
    )


def entries(db: str, cfg: AppConfig, d: TrialDecision) -> list[TrialEntry]:
    """The trades of a decision after the shared checks, at the first close after the answer."""
    out = []
    for p in d.wanted:
        s = pick_strategy(cfg, p, d.decision_id, LIVE)
        found = _judge(db, cfg, (p.symbol,), {"pick": s}, (d.enters_at,), True, True)["pick"]
        x = found[0] if found else WatchedSignal(signal=_unknown(s, p, d), btc=None)
        out.append(TrialEntry(decision_id=d.decision_id, signal=x.signal, btc=x.btc))
    return out
