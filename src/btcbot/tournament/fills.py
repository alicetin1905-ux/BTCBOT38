"""Follow one signal through closed 5M bars, with one cost model for every strategy.

This is not the paper execution engine of Phase 9: no size, no account, no orders. It
answers "what would this signal have returned, in R", with pessimistic assumptions:

* entry at the open of the next bar plus slippage; missed if that is too far away;
* a bar that touches the stop and a target counts as stopped;
* after a target the stop moves within the same bar, so a bar that also touches the new
  stop closes the rest there;
* targets need a trade *through* the price; every fill pays the taker fee;
* a gap beyond the stop is filled at the open.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction
from btcbot.contracts.tournament import ExitKind, PartialExit, SignalTrade
from btcbot.contracts.trading import StrategySignal
from btcbot.quant.series import Bars

_FUNDING_EVERY = 8 * 3600  # seconds; used only to notice that a rate is missing
_ONE, _BPS = Decimal(1), Decimal(10_000)


@dataclass(frozen=True, slots=True)
class CostModel:
    fee: Decimal  # taker, as a fraction of the traded value
    slippage: Decimal  # as a fraction of the price, for entries and stops

    @staticmethod
    def of(cfg: AppConfig) -> CostModel:
        return CostModel(cfg.costs.taker_fee_pct / 100, cfg.costs.base_slippage_bps / _BPS)


def follow(
    s: StrategySignal,
    bars: Bars,
    end: datetime,
    cfg: AppConfig,
    funding: Mapping[datetime, Decimal],
) -> SignalTrade | str:
    """The trade that follows from a signal, using bars closed by ``end``. Or why there is none."""
    assert s.entry_price is not None
    assert s.stop_loss is not None
    assert s.setup_id is not None
    assert s.regime is not None
    if len(s.take_profits) != 3:
        return "no targets: the exit exists in the backtest only"
    d = _ONE if s.action.value == Direction.LONG.value else -_ONE
    costs, step = CostModel.of(cfg), bars.timeframe.duration
    first, n = bars.find(s.as_of), bars.closed_by(end)
    if first is None or first >= n:
        return "no bar after the signal"
    opened = bars.open_d[first]
    stop, planned_r = s.stop_loss, abs(s.entry_price - s.stop_loss)
    if d * (opened - stop) <= 0:
        return "opened beyond the stop"
    if d * (opened - s.entry_price) > cfg.strategies.common.max_entry_drift_r * planned_r:
        return "entry missed"
    fill = opened * (_ONE + d * costs.slippage)
    tp1, tp2, tp3 = s.take_profits
    if d * (tp1 - fill) <= 0:
        return "entry missed"
    unit = abs(fill - stop)

    kinds = (ExitKind.TP1, ExitKind.TP2, ExitKind.TP3)
    targets = list(zip(kinds, (tp1, tp2, tp3), cfg.take_profit.close_fractions, strict=True))
    left, exits = _ONE, list[PartialExit]()
    gross = paid = Decimal(0)
    fees, slip = costs.fee * fill, abs(fill - opened)
    unknown = 0
    closed: datetime | None = None
    for i in range(first, n):
        t = bars.open_time[i]
        if t != s.as_of + (i - first) * step:
            return "missing candles during the trade"
        if i > first:
            rate = funding.get(t)
            if rate is not None:
                paid += d * rate * bars.open_d[i] * left
            elif int(t.timestamp()) % _FUNDING_EVERY == 0:
                unknown += 1
        best = bars.high_d[i] if d > 0 else bars.low_d[i]
        bad = bars.low_d[i] if d > 0 else bars.high_d[i]
        gap = bars.open_d[i] if d * (bars.open_d[i] - stop) < 0 else None
        while left > 0:
            if d * (bad - stop) <= 0:
                price = stop if gap is None else gap
                kind, part = ExitKind.STOP, left
                got = price * (_ONE - d * costs.slippage)
            elif targets and d * (best - targets[0][1]) > 0:
                kind, price, part = targets.pop(0)
                got = price
            else:
                break
            left -= part
            gross += d * (price - opened) * part
            fees += costs.fee * got * part
            slip += abs(price - got) * part
            exits.append(PartialExit(kind=kind, at=t + step, price=price, fraction=part))
            # A stop only ever moves in the trade direction.
            if kind is ExitKind.TP1 and cfg.take_profit.breakeven_after_tp1:
                even = fill * (_ONE + d * 2 * costs.fee)
                stop = max(stop, min(even, tp1)) if d > 0 else min(stop, max(even, tp1))
            if kind is ExitKind.TP2 and cfg.take_profit.stop_to_tp1_after_tp2:
                stop = max(stop, tp1) if d > 0 else min(stop, tp1)
        if left == 0:
            closed = t + step
            break
    q = Decimal("1e-15")
    g, f, sl, fu = ((x / unit).quantize(q) for x in (gross, fees, slip, paid))
    return SignalTrade(
        strategy_id=s.strategy_id,
        strategy_version=s.strategy_version,
        symbol=s.symbol,
        direction=Direction(s.action.value),
        setup_id=s.setup_id,
        snapshot_id=s.snapshot_id,
        regime=s.regime,
        signal_at=s.as_of,
        opened_at=bars.open_time[first],
        closed_at=closed,
        entry_price=opened,
        fill_price=fill,
        initial_stop=s.stop_loss,
        take_profits=(tp1, tp2, tp3),
        exits=tuple(exits),
        gross_r=g,
        fees_r=f,
        slippage_r=sl,
        funding_r=fu,
        net_r=g - f - sl - fu,
        missing_funding=unknown,
    )
