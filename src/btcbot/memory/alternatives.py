"""Counterfactuals: what else could have been done, with what was known at that moment.

Two separate steps. ``plans`` makes every alternative from the decision record alone: it
gets no candles, so it cannot know what followed. ``measure`` then follows the plans through
the candles after the decision. One case proves nothing: ``lessons`` only speaks about many.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

import numpy as np

from btcbot.backtest.metrics import week
from btcbot.backtest.statistics import mean_interval
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.memory import (
    Alternative,
    DecisionKind,
    DecisionRecord,
    EntryRule,
    Lesson,
    Outcome,
    Plan,
)
from btcbot.contracts.trading import SignalRisk, StrategySignal
from btcbot.memory.collect import PAPER
from btcbot.quant.series import Bars, Segment
from btcbot.tournament.fills import follow

A, E = Alternative, EntryRule
M5 = Timeframe.M5
_STEP = M5.duration
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_LOOK_DAYS = (2, 8, 32, 128, 512)
Prices = tuple[Decimal, Decimal, Decimal, Decimal, Decimal]


class Market(Protocol):
    """Stored 5M candles. ``end`` = nothing after it may be read."""

    end: datetime

    def bar(self, symbol: str, t: datetime) -> Prices | None: ...
    def funding(self, symbol: str) -> Mapping[datetime, Decimal]: ...


def plans(r: DecisionRecord, cfg: AppConfig) -> list[Plan]:
    """Every alternative for a concrete trade. Each changes one thing."""
    if r.kind is DecisionKind.NO_TRADE:
        return []
    assert r.direction is not None
    assert r.entry_price is not None
    assert r.stop_loss is not None
    m, mine = cfg.memory, r.direction
    other = Direction.SHORT if mine is Direction.LONG else Direction.LONG
    entry, unit = r.entry_price, abs(r.entry_price - r.stop_loss)
    normal = [abs(t - entry) for t in r.take_profits]
    out: list[Plan] = []

    def add(
        a: Alternative,
        d: Direction = mine,
        rule: EntryRule = E.NEXT_OPEN,
        wait: int = 0,
        better: str = "0",  # entry this many R better, same stop and targets
        stop: str = "1",  # distance to the stop in R
        targets: Sequence[Decimal] = normal,
    ) -> None:
        s = 1 if d is Direction.LONG else -1
        first, second, third = (entry + s * t for t in targets)
        loss = entry - s * unit * Decimal(stop)
        if min(loss, third) > 0:  # a price of zero or less does not exist
            out.append(
                Plan(
                    record_id=r.record_id,
                    alternative=a,
                    direction=d,
                    rule=rule,
                    wait_bars=wait,
                    entry_price=entry - s * unit * Decimal(better),
                    stop_loss=loss,
                    take_profits=(first, second, third),
                )
            )

    add(A.AS_SIGNALLED)
    add(A.SMALL_PULLBACK, rule=E.AFTER_PULLBACK, wait=m.pullback_wait_bars, better="0.25")
    add(A.DEEP_PULLBACK, rule=E.AFTER_PULLBACK, wait=m.pullback_wait_bars, better="0.5")
    add(A.SECOND_CONFIRMATION, rule=E.AFTER_CONFIRMATION, wait=m.confirmation_wait_bars)
    add(A.TIGHT_STOP, stop="0.75")
    add(A.WIDE_STOP, stop="1.5")
    add(A.NEAR_TARGETS, targets=[unit * Decimal(x) for x in ("1", "1.5", "2")])
    add(A.FAR_TARGETS, targets=[unit * Decimal(x) for x in ("2", "4", "6")])
    add(A.OPPOSITE, d=other)
    return out


# ----------------------------------------------------------------- what followed
def next_open(t: datetime) -> datetime:
    """The first 5M bar that opens at or after ``t``."""
    return _EPOCH + -((_EPOCH - t) // _STEP) * _STEP


def _bars(market: Market, symbol: str, start: datetime, end: datetime) -> Bars | None:
    """5M bars that open in [start, end). None if the first one is not stored."""
    times: list[datetime] = []
    rows: list[Prices] = []
    t = start
    while t < end:
        row = market.bar(symbol, t)
        if row is not None:
            times.append(t)
            rows.append(row)
        t += _STEP
    if not times or times[0] != start:
        return None
    o, h, lo, c, v = ([r[k] for r in rows] for k in range(5))
    floats = [np.array([float(x) for x in col]) for col in (o, h, lo, c, v)]
    return Bars(
        symbol=symbol,
        timeframe=M5,
        open_time=tuple(times),
        open=floats[0],
        high=floats[1],
        low=floats[2],
        close=floats[3],
        volume=floats[4],
        turnover=np.full(len(times), np.nan),
        open_d=tuple(o),
        high_d=tuple(h),
        low_d=tuple(lo),
        close_d=tuple(c),
        segments=(Segment(0, len(times)),),
    )


@dataclass(frozen=True)
class _Entry:
    at: datetime | None  # the entry order goes in at the open of this bar
    known_at: datetime
    why: str = ""


def _entry(p: Plan, market: Market, symbol: str, start: datetime) -> _Entry | None:
    """When the rule of the plan says enter. Uses only bars that had closed by then.
    None: the candles do not go far enough to say."""
    if p.rule is E.NEXT_OPEN:
        return _Entry(start, start)
    s = 1 if p.direction is Direction.LONG else -1
    for k in range(p.wait_bars):
        t = start + k * _STEP
        row = market.bar(symbol, t)
        if row is None:
            return None
        opened, high, low, close = row[:4]
        worst = low if s > 0 else high
        if s * (worst - p.stop_loss) <= 0:
            return _Entry(None, t + _STEP, "the stop was reached before an entry")
        if p.rule is E.AFTER_PULLBACK:
            yes = s * (close - p.entry_price) <= 0
        else:
            yes = s * (close - opened) > 0 and s * (close - p.entry_price) > 0
        if yes:
            return _Entry(t + _STEP, t + _STEP)
    return _Entry(None, start + p.wait_bars * _STEP, "the price did not come")


def _signal(p: Plan, r: DecisionRecord, at: datetime) -> StrategySignal:
    unit = abs(p.entry_price - p.stop_loss)
    assert r.strategy_id is not None
    assert r.strategy_version is not None
    return StrategySignal(
        strategy_id=r.strategy_id,
        strategy_version=r.strategy_version,
        symbol=r.symbol,
        as_of=at,
        snapshot_id=r.record_id,
        action=SignalAction(p.direction.value),
        regime=r.features.regime or RegimeLabel.RANGE,  # not used for the result
        setup_id=r.setup_id,
        entry_price=p.entry_price,
        stop_loss=p.stop_loss,
        take_profits=p.take_profits,
        invalidation="stop loss",
        risk=SignalRisk(
            stop_distance=unit,
            stop_distance_pct=float(unit / p.entry_price * 100),
            stop_distance_atr=1.0,  # not used for the result
            round_trip_cost_bps=0.0,
            round_trip_cost_r=0.0,
            reward_to_risk=tuple(float(abs(t - p.entry_price) / unit) for t in p.take_profits),
        ),
        without=("COUNTERFACTUAL",),
        evidence=(p.alternative.value,),
    )


def outcome(p: Plan, r: DecisionRecord, market: Market, cfg: AppConfig) -> Outcome | None:
    """None: not known yet, or the candles are missing. Never a guess."""

    def none(known_at: datetime, why: str) -> Outcome:
        return Outcome(
            record_id=p.record_id,
            alternative=p.alternative,
            known_at=known_at,
            filled=False,
            net_r=Decimal(0),
            detail=why,
        )

    start = next_open(r.as_of)
    e = _entry(p, market, r.symbol, start)
    if e is None:
        return None
    if e.at is None:
        return none(e.known_at, e.why)
    s = _signal(p, r, e.at)
    for days in _LOOK_DAYS:
        end = min(e.at + timedelta(days=days), market.end)
        bars = _bars(market, r.symbol, e.at, end)
        if bars is None:
            return None
        t = follow(s, bars, end, cfg, market.funding(r.symbol))
        if isinstance(t, str):
            missing = t.startswith(("no bar", "missing"))
            return None if missing else none(e.at + _STEP, t)
        if t.closed_at is not None:
            exits = "+".join(x.kind.value for x in t.exits)
            return Outcome(
                record_id=p.record_id,
                alternative=p.alternative,
                known_at=t.closed_at,
                filled=True,
                net_r=t.net_r,
                detail=exits + (f"; {t.missing_funding} funding rates unknown"
                                if t.missing_funding else ""),
            )  # fmt: skip
        if end == market.end:
            return None
    return None


def measure(
    records: Sequence[DecisionRecord],
    stored: Callable[[str], set[str]],
    market: Market,
    cfg: AppConfig,
) -> list[Outcome]:
    """The outcomes that are known by now and not stored yet."""
    out = []
    for r in records:
        have = stored(r.record_id)
        for p in plans(r, cfg):
            if p.alternative.value not in have:
                o = outcome(p, r, market, cfg)
                if o is not None:
                    out.append(o)
    return out


# ----------------------------------------------------------------------- lessons
def one_per_setup(records: Sequence[DecisionRecord]) -> list[DecisionRecord]:
    """The same setup is often offered again a few minutes later, and can be in a study and in
    the paper account. It counts once: the first time, of the paper account if it is there."""
    seen: dict[tuple[str | None, ...], DecisionRecord] = {}
    order = sorted(records, key=lambda r: (r.source != PAPER, r.as_of, r.record_id))
    for r in order:
        if r.kind is not DecisionKind.NO_TRADE:
            seen.setdefault((r.strategy_id, r.strategy_version, r.symbol, r.setup_id), r)
    return sorted(seen.values(), key=lambda r: (r.as_of, r.record_id))


def lessons(
    records: Sequence[DecisionRecord],
    outcomes: Mapping[Alternative, Mapping[str, Outcome]],
    cfg: AppConfig,
) -> list[Lesson]:
    """Each alternative minus the trade as signalled, on the same decisions.

    Nine alternatives are compared at once, so each needs a stricter interval (Bonferroni).
    """
    m, v = cfg.memory, cfg.validation
    base = outcomes.get(A.AS_SIGNALLED, {})
    chosen = [r for r in one_per_setup(records) if r.record_id in base]
    out = []
    others = [a for a in A if a is not A.AS_SIGNALLED]
    confidence = 100 - (100 - float(v.confidence_pct)) / len(others)
    for a in others:
        mine = outcomes.get(a, {})
        pairs = [
            (float((mine[k].net_r if k in mine else Decimal(0)) - base[k].net_r), week(r.as_of))
            for r in chosen
            if (k := r.record_id) in mine or a is A.NO_TRADE
        ]
        n = len(pairs)
        interval = None
        if n >= m.min_lesson_trades:
            x, weeks = [p[0] for p in pairs], [p[1] for p in pairs]
            interval = mean_interval(x, weeks, v.bootstrap_samples, confidence)
        if interval is None:
            out.append(Lesson(alternative=a, trades=n, verdict="INSUFFICIENT_SAMPLE"))
            continue
        low, high = interval
        verdict = "HELPS" if low > 0 else "HARMS" if high < 0 else "NO_EVIDENCE"
        out.append(
            Lesson(
                alternative=a,
                trades=n,
                difference_r=float(np.mean([p[0] for p in pairs])),
                low=low,
                high=high,
                verdict=verdict,
            )
        )
    return out
