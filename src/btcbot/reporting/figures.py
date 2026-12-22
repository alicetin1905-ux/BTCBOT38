"""Results of the paper account. The dashboard and the reports use these same figures.

A win is a position with a positive result after fees, funding and slippage. R = net result
divided by the risk at entry. What cannot be calculated is None, never 0.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

import numpy as np

from btcbot.backtest.metrics import week
from btcbot.backtest.statistics import by_group, mean_interval
from btcbot.config.models import AppConfig
from btcbot.contracts.paper import DailyRiskState
from btcbot.contracts.trading import PaperPosition

ZERO = Decimal(0)
Positions = Sequence[PaperPosition]
Curve = list[tuple[date, Decimal]]


def net_r(p: PaperPosition) -> float | None:
    return float(p.net_pnl / p.risk_at_entry) if p.risk_at_entry > 0 else None


def figures(closed: Positions, cfg: AppConfig) -> dict[str, Any]:
    """Figures of closed positions."""
    n, need = len(closed), cfg.tournament.min_trades
    wins = [p.net_pnl for p in closed if p.net_pnl > 0]
    losses = [p.net_pnl for p in closed if p.net_pnl < 0]

    def total(name: str) -> str:
        return str(sum((getattr(p, name) for p in closed), ZERO))

    out: dict[str, Any] = {
        "trades": n,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "net_pnl": total("net_pnl"),
        "realised_pnl": total("realised_pnl"),
        "fees": total("fees_paid"),
        "funding": total("funding_paid"),
        "slippage": total("slippage_paid"),
        "win_rate": len(wins) / n if n else None,
        "expectancy": str(sum((p.net_pnl for p in closed), ZERO) / n) if n else None,
        "average_win": str(sum(wins, ZERO) / len(wins)) if wins else None,
        "average_loss": str(sum(losses, ZERO) / len(losses)) if losses else None,
        "profit_factor": float(sum(wins, ZERO) / -sum(losses, ZERO)) if losses else None,
        "average_r": None,
        "average_r_low": None,
        "average_r_high": None,
        "sufficient": n >= need,
        "note": "" if n >= need else f"{n} closed trades, {need} needed for any conclusion",
    }
    known = [(p, r) for p in closed if (r := net_r(p)) is not None]
    if known:
        values = [x for _, x in known]
        out["average_r"] = float(np.mean(values))
        v = cfg.validation
        interval = mean_interval(
            values,
            [week(p.opened_at) for p, _ in known],
            v.bootstrap_samples,
            float(v.confidence_pct),
        )
        if interval is not None:
            out["average_r_low"], out["average_r_high"] = interval
    return out


def grouped(
    closed: Positions, key: Callable[[PaperPosition], str], cfg: AppConfig
) -> dict[str, dict[str, Any]]:
    return {k: figures(v, cfg) for k, v in sorted(by_group(closed, key).items())}


# ------------------------------------------------------------------- equity
def equity_curve(days: Sequence[DailyRiskState], last_equity: Decimal) -> Curve:
    """Equity at the end of every recorded day: the start of the next one, or the last value."""
    ends = [d.start_of_day_equity for d in days[1:]] + [last_equity]
    return [(d.trading_day, e) for d, e in zip(days, ends, strict=True)]


def drawdown_pct(start: Decimal, curve: Curve) -> float:
    """Deepest fall from a top, between the end-of-day values."""
    top, worst = start, 0.0
    for _, e in curve:
        top = max(top, e)
        if top > 0:
            worst = max(worst, float((top - e) / top) * 100)
    return worst


def risk_adjusted(start: Decimal, curve: Curve, min_days: int = 30) -> dict[str, Any]:
    """Sharpe and Sortino of daily returns, per year. Days without a record are not filled in."""
    out: dict[str, Any] = {"days": len(curve), "sharpe": None, "sortino": None}
    out["note"] = "" if len(curve) >= min_days else f"{len(curve)} days, {min_days} needed"
    values = [float(start), *(float(e) for _, e in curve)]
    if len(curve) < min_days or min(values) <= 0:
        return out
    x = np.array(values[1:]) / np.array(values[:-1]) - 1
    sd, down = float(np.std(x, ddof=1)), math.sqrt(float(np.mean(np.minimum(x, 0) ** 2)))
    if sd > 0:
        out["sharpe"] = float(np.mean(x)) / sd * math.sqrt(365)
    if down > 0:
        out["sortino"] = float(np.mean(x)) / down * math.sqrt(365)
    return out
