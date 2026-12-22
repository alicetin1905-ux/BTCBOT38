"""Performance in R, the leaderboard and ablation. Nothing here can change a strategy."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

import numpy as np

from btcbot.config.models import TournamentConfig
from btcbot.contracts.tournament import Ablation, AblationVerdict, Performance, SignalTrade


def performance(
    trades: Sequence[SignalTrade], cfg: TournamentConfig, start: datetime, end: datetime, need: int
) -> Performance:
    """Figures of the closed trades. ``need`` = trades required for any conclusion."""
    closed = sorted((t for t in trades if t.closed_at), key=lambda t: (t.closed_at, t.symbol))
    r = np.array([float(t.net_r) for t in closed], dtype=np.float64)
    n = len(r)

    def total(name: str) -> Decimal:
        return sum((getattr(t, name) for t in closed), Decimal(0))

    sums = {k: total(k) for k in ("net_r", "gross_r", "fees_r", "slippage_r", "funding_r")}
    notes = []
    if n < need:
        notes.append(f"{n} closed trades, {need} needed: no conclusion possible")
    unknown = sum(t.missing_funding for t in closed)
    if unknown:
        notes.append(f"funding unknown at {unknown} moments and not included")
    if n == 0:
        return Performance(trades=0, sufficient=False, max_drawdown_r=0, notes=tuple(notes), **sums)

    equity = np.concatenate(([0.0], np.cumsum(r)))
    drawdown = float(np.max(np.maximum.accumulate(equity) - equity))
    mean, wins, losses = float(np.mean(r)), float(r[r > 0].sum()), float(-r[r < 0].sum())
    out: dict[str, float] = {}
    if n >= 2:
        sd = float(np.std(r, ddof=1))
        half = float(cfg.confidence_z) * sd / math.sqrt(n)
        out |= {"lower_bound_r": mean - half, "upper_bound_r": mean + half}
        down = math.sqrt(float(np.mean(np.minimum(r, 0) ** 2)))
        if sd > 0:
            out["sharpe_per_trade"] = mean / sd
        if down > 0:
            out["sortino_per_trade"] = mean / down
    if losses > 0:
        out["profit_factor"] = wins / losses
    else:
        notes.append("no losing trades: profit factor undefined")
    days = (end - start).total_seconds() / 86400
    if days < cfg.calmar_min_days:
        notes.append(f"Calmar needs {cfg.calmar_min_days} days, this period has {days:.0f}")
    elif drawdown > 0:
        out["calmar"] = mean * n / (days / 365) / drawdown
    months: dict[str, float] = {}
    for t, x in zip(closed, r, strict=True):
        key = f"{t.closed_at:%Y-%m}"
        months[key] = months.get(key, 0.0) + float(x)
    if len(months) >= 2:
        out["profitable_months"] = sum(v > 0 for v in months.values()) / len(months)
    return Performance(
        trades=n,
        sufficient=n >= need,
        win_rate=float(np.mean(r > 0)),
        average_r=mean,
        max_drawdown_r=drawdown,
        notes=tuple(notes),
        **sums,
        **out,
    )


def ranking(results: dict[str, Performance]) -> dict[str, int]:
    """Rank by the lower confidence bound of the average result, not by profit.

    Without a sufficient sample there is no rank. A rank promotes nothing.
    """
    ranked = [(k, p) for k, p in results.items() if p.sufficient and p.lower_bound_r is not None]
    ranked.sort(key=lambda x: (-(x[1].lower_bound_r or 0.0), x[0]))
    return {k: n for n, (k, _) in enumerate(ranked, 1)}


def compare(
    module: str,
    with_it: Sequence[SignalTrade],
    without_it: Sequence[SignalTrade],
    cfg: TournamentConfig,
    start: datetime,
    end: datetime,
) -> Ablation:
    """Does the module add measurable value? The two samples are treated as independent.

    They overlap, which makes the interval too wide rather than too narrow.
    """
    a = performance(with_it, cfg, start, end, cfg.min_trades)
    b = performance(without_it, cfg, start, end, cfg.min_trades)
    if not (a.sufficient and b.sufficient):
        return Ablation(
            module=module,
            verdict=AblationVerdict.INSUFFICIENT_SAMPLE,
            reason=f"{a.trades} trades with and {b.trades} without it; {cfg.min_trades} needed",
            without=b,
        )
    x, y = (
        np.array([float(t.net_r) for t in s if t.closed_at], dtype=np.float64)
        for s in (with_it, without_it)
    )
    diff = float(np.mean(x) - np.mean(y))
    half = float(cfg.confidence_z) * math.sqrt(
        float(np.var(x, ddof=1)) / len(x) + float(np.var(y, ddof=1)) / len(y)
    )
    low, high = diff - half, diff + half
    verdict = (
        AblationVerdict.HELPS
        if low > 0
        else AblationVerdict.HARMS
        if high < 0
        else AblationVerdict.NO_EVIDENCE
    )
    return Ablation(
        module=module,
        verdict=verdict,
        reason=f"average result differs {diff:+.3f} R ({low:+.3f} to {high:+.3f})",
        without=b,
        difference_r=diff,
        difference_low=low,
        difference_high=high,
    )
