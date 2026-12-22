"""The figures of one simulation (spec §21). What cannot be calculated stays empty."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np

from btcbot.backtest.simulate import Simulation
from btcbot.backtest.statistics import by_group, mean_interval
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.research import (
    BacktestResult,
    BacktestSegment,
    BacktestTrade,
    EquityPoint,
    Slice,
)

ZERO = Decimal(0)


def week(t: datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02}"


def part_of(trades: Sequence[BacktestTrade]) -> Slice:
    return Slice(
        trades=len(trades),
        net_pnl=sum((t.net_pnl for t in trades), ZERO),
        win_rate=sum(t.net_pnl > 0 for t in trades) / len(trades),
        average_r=float(sum((t.net_r for t in trades), ZERO)) / len(trades),
    )


def daily_returns(
    curve: Sequence[EquityPoint], start: date, end: date, first: float
) -> list[float]:
    """Every calendar day counts, also a day without a position (return 0)."""
    known = {p.day: float(p.equity) for p in curve}
    out, before, day = [], first, start
    while day <= end:
        now = known.get(day, before)
        out.append(now / before - 1 if before > 0 else 0.0)
        before, day = now, day + timedelta(days=1)
    return out


def result(
    sim: Simulation,
    cfg: AppConfig,
    *,
    run_id: str,
    strategy: tuple[str, str],
    data_id: str,
    code: str,
    segment: BacktestSegment,
    limitations: tuple[str, ...],
) -> BacktestResult:
    trades, start = sim.trades, cfg.account.starting_balance
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl < 0]
    paid = sim.fees, sim.funding, sim.slippage
    net = sim.ending_balance - start
    out: dict[str, Any] = {}
    if trades:
        r = [float(t.net_r) for t in trades]
        out |= {
            "win_rate": len(wins) / len(trades),
            "expectancy": float(sum((t.net_pnl for t in trades), ZERO)) / len(trades),
            "expectancy_r": float(np.mean(r)),
        }
        v = cfg.validation
        interval = mean_interval(
            r, [week(t.opened_at) for t in trades], v.bootstrap_samples, float(v.confidence_pct)
        )
        if interval is not None:
            out |= {"expectancy_low": interval[0], "expectancy_high": interval[1]}
    if wins:
        out["average_win"] = float(sum((t.net_pnl for t in wins), ZERO)) / len(wins)
    if losses:
        lost = -float(sum((t.net_pnl for t in losses), ZERO))
        out["average_loss"] = -lost / len(losses)
        out["profit_factor"] = float(sum((t.net_pnl for t in wins), ZERO)) / lost
    days = (sim.end - sim.start).days
    if trades and days >= 30:
        last = max(sim.equity[-1].day, sim.end.date())
        x = np.array(daily_returns(sim.equity, sim.start.date(), last, float(start)))
        sd, down = float(np.std(x, ddof=1)), math.sqrt(float(np.mean(np.minimum(x, 0) ** 2)))
        if sd > 0:
            out["sharpe"] = float(np.mean(x)) / sd * math.sqrt(365)
        if down > 0:
            out["sortino"] = float(np.mean(x)) / down * math.sqrt(365)
    ratio = float(sim.ending_balance / start)
    if days >= cfg.tournament.calmar_min_days and sim.max_drawdown_pct > 0 and ratio > 0:
        yearly = (ratio ** (365 / days) - 1) * 100
        out["calmar"] = yearly / sim.max_drawdown_pct
    return BacktestResult(
        run_id=run_id,
        strategy_id=strategy[0],
        strategy_version=strategy[1],
        config_fingerprint=fingerprint(cfg),
        data_snapshot_id=data_id,
        code_version=code,
        segment=segment,
        period_start=sim.start,
        period_end=sim.end,
        starting_balance=start,
        ending_balance=sim.ending_balance,
        gross_pnl=net + sum(paid, ZERO),
        fees=sim.fees,
        funding=sim.funding,
        slippage=sim.slippage,
        net_pnl=net,
        open_at_end=sim.open_at_end,
        total_trades=len(trades),
        winning_trades=len(wins),
        losing_trades=len(losses),
        max_drawdown_pct=sim.max_drawdown_pct,
        intrabar_assumption=cfg.backtest.intrabar_assumption,
        by_direction={k: part_of(v) for k, v in by_group(trades, lambda t: t.direction).items()},
        by_symbol={k: part_of(v) for k, v in by_group(trades, lambda t: t.symbol).items()},
        by_regime={k: part_of(v) for k, v in by_group(trades, lambda t: t.regime).items()},
        by_month={
            k: part_of(v) for k, v in by_group(trades, lambda t: f"{t.closed_at:%Y-%m}").items()
        },
        refusals=dict(sorted(sim.refusals.items())),
        missing_funding=sim.missing_funding,
        data_limitations=limitations,
        **out,
    )
