"""Microstructure confirmation of breakouts and pullbacks (spec 13.5).

Combines closed-candle evidence (displacement, relative volume, pullback
depth) with live order-flow evidence into a score of 0-100. The verdict is
supporting evidence for a strategy, never an approval.

Candles only supply candle facts here. Order-book facts come from a
``MicrostructureAssessment`` made from received or recorded books.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import numpy as np

from btcbot.config.models import MicrostructureConfig, PullbackConfig
from btcbot.contracts.analysis import (
    ConfirmationVerdict,
    EntryConfirmation,
    MicrostructureAssessment,
    MicrostructureState,
    SetupKind,
)
from btcbot.contracts.common import Direction, Side
from btcbot.quant.analysis import Analysis

State = MicrostructureState


@dataclass(frozen=True, slots=True)
class CandleEvidence:
    """Facts from bars closed by ``as_of``. ``missing`` names what was not there."""

    as_of: datetime
    missing: str | None = None
    failure: str | None = None  # the setup does not (or no longer) exist
    bars_since: int = 0  # closed bars after the breakout bar
    body_atr: float = 0.0  # breakout body in ATR, positive in the trade direction
    relative_volume: float = 0.0
    extreme: float = 0.0  # best price since the breakout
    pullback_volume_ratio: float | None = None  # mean later volume / breakout volume


def candle_evidence(
    a: Analysis, direction: Direction, level: Decimal, now: datetime, cfg: MicrostructureConfig
) -> CandleEvidence:
    """Locate the most recent close through ``level`` using closed bars only."""
    b = a.bars
    n = b.closed_by(now)
    if n == 0:
        return CandleEvidence(now, missing="closed candles")
    last = n - 1
    if b.close_time(last) <= now - b.timeframe.duration:
        return CandleEvidence(now, missing=f"recent candles (last close {b.close_time(last)})")
    d = 1.0 if direction is Direction.LONG else -1.0
    beyond = d * (b.close - float(level)) > 0
    if not beyond[last]:
        return CandleEvidence(now, failure=f"last close is not beyond the level {level}")
    start = b.segment_of(last).start
    first = max(start + 1, last - cfg.breakout_max_age_bars)
    j = next((i for i in range(last, first - 1, -1) if beyond[i] and not beyond[i - 1]), None)
    if j is None:
        return CandleEvidence(
            now, failure=f"no close through {level} in the last {cfg.breakout_max_age_bars} bars"
        )
    # ATR before the breakout bar: the bar must not dilute its own yardstick.
    atr, rv = float(a.indicators.atr[j - 1]), float(a.indicators.relative_volume[j])
    if not (np.isfinite(atr) and np.isfinite(rv) and atr > 0):
        return CandleEvidence(now, missing="ATR / relative volume (warm-up)")
    side = b.high if d > 0 else -b.low
    later = b.volume[j + 1 : last + 1]
    return CandleEvidence(
        as_of=now,
        bars_since=last - j,
        body_atr=d * float(b.close[j] - b.open[j]) / atr,
        relative_volume=rv,
        extreme=d * float(np.max(side[j : last + 1])),
        pullback_volume_ratio=(
            float(np.mean(later) / b.volume[j]) if len(later) and b.volume[j] > 0 else None
        ),
    )


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def pullback_depth_score(depth_pct: float, cfg: PullbackConfig) -> float:
    """1 at the reference depth, 0.5 at the configured limits, 0 outside them."""
    lo, ref, hi = float(cfg.min_pct), float(cfg.reference_pct), float(cfg.max_pct)
    if not lo <= depth_pct <= hi:
        return 0.0
    span = ref - lo if depth_pct < ref else hi - ref
    return 1.0 if span == 0 else 1.0 - 0.5 * abs(depth_pct - ref) / span


def confirm(
    setup: SetupKind,
    direction: Direction,
    level: Decimal,
    candles: CandleEvidence,
    micro: MicrostructureAssessment,
    cfg: MicrostructureConfig,
    pullback: PullbackConfig,
) -> EntryConfirmation:
    if candles.as_of != micro.as_of:
        raise ValueError("candle and microstructure evidence must be for the same moment")
    f = micro.features
    d = 1.0 if direction is Direction.LONG else -1.0

    def result(
        verdict: ConfirmationVerdict,
        score: float | None,
        reasons: list[str],
        components: dict[str, float] | None = None,
        missing: tuple[str, ...] = (),
    ) -> EntryConfirmation:
        return EntryConfirmation(
            symbol=micro.symbol,
            as_of=micro.as_of,
            setup=setup,
            direction=direction,
            breakout_level=level,
            verdict=verdict,
            score=score,
            components=components or {},
            microstructure_state=micro.state,
            unavailable_inputs=missing,
            reasons=tuple(reasons),
        )

    # Measured danger comes first: it holds whether or not other inputs are complete.
    if micro.reject_recommended:
        return result(ConfirmationVerdict.REJECTED, 0.0, list(micro.reasons))
    missing = list(micro.unavailable_inputs)
    if candles.missing:
        missing.append(candles.missing)
    if micro.state is not State.DATA_UNAVAILABLE and micro.cvd is None:
        covered = f.get("flow_coverage_s", 0.0)
        missing.append(f"CVD window ({covered:.0f} of {cfg.flow_long_seconds} s collected)")
    if micro.state is State.DATA_UNAVAILABLE or missing:
        return result(
            ConfirmationVerdict.UNAVAILABLE,
            None,
            ["cannot confirm without: " + "; ".join(missing or ["microstructure"])],
            missing=tuple(missing or ["microstructure"]),
        )

    entry = next(
        q for q in micro.execution if (q.side is Side.BUY) == (direction is Direction.LONG)
    )
    exhausted = f.get("exhaustion", 0.0) * d > 0
    cap = 0.5 if exhausted else 1.0  # flow that is running out is no support
    stable = min(f["bid_depth_vs_median"], f["ask_depth_vs_median"])
    cost = entry.total_cost_bps if entry.total_cost_bps is not None else float("inf")
    comp = {
        "displacement": _clip(candles.body_atr / float(cfg.displacement_full_atr)),
        "relative_volume": _clip(
            (candles.relative_volume - 1) / (float(cfg.relative_volume_full) - 1)
        ),
        "imbalance": _clip((1 + d * f["imbalance_mean"]) / 2),
        "aggressive_flow": min(cap, _clip((1 + d * f["flow_short_delta"]) / 2)),
        "cvd": min(cap, _clip((1 + d * f["flow_long_delta"]) / 2)),
        "spread_behaviour": _clip(1 / max(f["spread_vs_median"], 1.0)),
        "liquidity_stability": min(0.5 if "suspicious_sides" in f else 1.0, _clip(stable)),
        "execution_cost": _clip(1 - cost / float(cfg.max_total_cost_bps)),
    }
    blocks, notes = [], []
    if candles.failure:
        blocks.append(candles.failure)
        comp["displacement"] = comp["relative_volume"] = 0.0
    if setup is SetupKind.BREAKOUT:
        if not candles.failure and candles.bars_since > 0:
            blocks.append(
                f"the breakout is {candles.bars_since} bars old: evaluate it as a pullback"
            )
    else:
        comp["pullback_quality"] = 0.0
        if not candles.failure:
            assert micro.mid_price is not None
            mid = float(micro.mid_price)
            depth = d * (candles.extreme - mid) / candles.extreme * 100
            if d * (mid - float(level)) <= 0:
                blocks.append(f"price {mid:g} is back through the level {level}")
            else:
                ratio = candles.pullback_volume_ratio
                quiet = 1.0 if ratio is None else 1 - 0.5 * _clip(ratio)
                comp["pullback_quality"] = pullback_depth_score(depth, pullback) * quiet
                notes.append(f"retraced {depth:.2f}% from the extreme {candles.extreme:g}")
                if comp["pullback_quality"] == 0:
                    blocks.append(
                        f"retracement {depth:.2f}% outside {pullback.min_pct}-{pullback.max_pct}%"
                    )
    against = State.SELL_PRESSURE if d > 0 else State.BUY_PRESSURE
    if micro.state is against:
        blocks.append(f"{micro.state.value} against {direction.value}")
    elif d * f["pressure"] <= 0:
        # Without this, neutral flow plus good candles would confirm both directions.
        blocks.append(f"order flow (pressure {f['pressure']:+.2f}) does not lean {direction.value}")
    if exhausted:
        notes.append("flow in the trade direction shows exhaustion")

    weights = {k: float(getattr(cfg.weights, k)) for k in comp}
    score = 100 * sum(weights[k] * v for k, v in comp.items()) / sum(weights.values())
    score = max(0.0, min(100.0, score))
    enough = score >= float(cfg.confirm_at)
    reasons = [f"{setup.value} {direction.value} score {score:.1f} (needs {cfg.confirm_at})"]
    reasons += [f"not confirmed: {b}" for b in blocks] + notes
    verdict = (
        ConfirmationVerdict.CONFIRMED
        if enough and not blocks
        else ConfirmationVerdict.NOT_CONFIRMED
    )
    if verdict is ConfirmationVerdict.CONFIRMED:
        reasons.append("supporting evidence only; it does not approve a trade")
    return result(verdict, score, reasons, comp)
