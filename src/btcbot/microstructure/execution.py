"""Execution quality of a proposed size (spec 13.4)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from btcbot.config.models import MicrostructureConfig
from btcbot.contracts.analysis import ExecutionQuality
from btcbot.contracts.common import Side
from btcbot.microstructure import metrics as m
from btcbot.microstructure.book import BookView


def evaluate(
    book: BookView, side: Side, notional: Decimal, at: datetime, cfg: MicrostructureConfig
) -> ExecutionQuality:
    """Estimate the cost of a market order and judge it against the limits."""
    fill = m.walk(book, side, notional)
    levels = book.asks if side is Side.BUY else book.bids
    best, mid = levels[0][0], book.mid
    spread = m.spread_bps(book)
    # Depth within the allowed slippage, not a fixed number of levels: 20 levels
    # span 1 bps on one symbol and 50 bps on another.
    share = float(notional) / m.band_depth(levels, best, cfg.max_slippage_bps)
    slippage = impact = total = None
    problems = []
    if fill.average is None or fill.worst is None:
        problems.append(
            f"visible book holds only {fill.filled:.0f} of {notional:.0f} USDT "
            f"on {len(levels)} levels"
        )
    else:
        slippage = float(abs(fill.average - best) / mid * m.BPS)
        impact = float(abs(fill.worst - best) / mid * m.BPS)
        total = float(abs(fill.average - mid) / mid * m.BPS)
        if slippage > cfg.max_slippage_bps:
            problems.append(f"slippage {slippage:.2f} bps > {cfg.max_slippage_bps}")
        if total > cfg.max_total_cost_bps:
            problems.append(f"spread + slippage {total:.2f} bps > {cfg.max_total_cost_bps}")
    if spread > cfg.max_spread_bps:
        problems.append(f"spread {spread:.2f} bps > {cfg.max_spread_bps}")
    if share > cfg.max_depth_share:
        problems.append(
            f"size is {share:.1%} of the depth within {cfg.max_slippage_bps} bps "
            f"> {cfg.max_depth_share:.0%}"
        )
    ok = f"{side.value} {notional:.0f} USDT: all limits met"
    return ExecutionQuality(
        symbol=book.symbol,
        as_of=at,
        side=side,
        notional_usdt=notional,
        complete=fill.complete,
        levels_used=fill.levels,
        average_price=fill.average,
        spread_cost_bps=spread / 2,
        slippage_bps=slippage,
        impact_bps=impact,
        total_cost_bps=total,
        depth_share=share,
        adequate=not problems,
        reasons=tuple(f"{side.value}: {p}" for p in problems) or (ok,),
    )
