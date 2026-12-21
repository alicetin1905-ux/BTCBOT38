"""Rule-based regime classifier (spec §12).

Primary label (never from a single indicator):

* BULL_TREND: structure trend bullish AND close > EMA(slow) AND
  EMA(fast) > EMA(slow) AND momentum > 0. BEAR_TREND mirrored.
* RANGE otherwise.

Secondary labels:

* HIGH / LOW_VOLATILITY: mid-rank percentile of the current ATR% among the
  last ``volatility_lookback`` bars of the segment.
* VOLATILITY_EXPANSION / CONTRACTION: Bollinger bandwidth now vs
  ``bandwidth_lag`` bars ago.
* TREND_EXHAUSTION: a still-valid exhaustion event detected within the last
  ``exhaustion_window`` bars.

Not an input: BTC influence (Phase 4). EVENT_DRIVEN is added by the event
engine (``events.risk.with_event_label``), which this layer may not import.
Insufficient warm-up gives no regime at all (fail-closed).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from btcbot.config.models import RegimeConfig
from btcbot.contracts.analysis import MarketRegime, RegimeLabel, StructureEventType
from btcbot.contracts.common import Bias
from btcbot.quant.analysis import Analysis


@dataclass(frozen=True, slots=True)
class RegimeResult:
    regime: MarketRegime | None
    reasons: tuple[str, ...]  # why there is no regime, when ``regime`` is None


def classify(a: Analysis, i: int, cfg: RegimeConfig) -> RegimeResult:
    """Regime at bar ``i`` (known at the close of bar ``i``)."""
    b, ind = a.bars, a.indicators
    seg = b.segment_of(i)
    need = {
        "ema_fast": ind.ema_fast[i],
        "ema_slow": ind.ema_slow[i],
        "momentum": ind.momentum[i],
        "atr_pct": ind.atr_pct[i],
    }
    missing = sorted(k for k, v in need.items() if not np.isfinite(v))
    window = ind.atr_pct[max(seg.start, i - cfg.volatility_lookback + 1) : i + 1]
    window = window[np.isfinite(window)]
    if missing:
        return RegimeResult(None, (f"warm-up incomplete: {', '.join(missing)} undefined",))
    if len(window) < cfg.volatility_lookback:
        return RegimeResult(
            None,
            (f"warm-up incomplete: {len(window)}/{cfg.volatility_lookback} ATR% values",),
        )

    close = float(b.close[i])
    fast, slow, mom = (float(need[k]) for k in ("ema_fast", "ema_slow", "momentum"))
    trend = a.structure.trend[i]
    reasons: list[str] = []
    if trend is Bias.BULLISH and close > slow and fast > slow and mom > 0:
        primary = RegimeLabel.BULL_TREND
        reasons.append("structure bullish, close > EMA slow, EMA fast > EMA slow, momentum > 0")
    elif trend is Bias.BEARISH and close < slow and fast < slow and mom < 0:
        primary = RegimeLabel.BEAR_TREND
        reasons.append("structure bearish, close < EMA slow, EMA fast < EMA slow, momentum < 0")
    else:
        primary = RegimeLabel.RANGE
        reasons.append(
            f"trend conditions not aligned (structure {trend.value}, close vs EMA slow "
            f"{close - slow:+.2f}, EMA fast vs slow {fast - slow:+.2f}, momentum {mom:+.4f})"
        )

    current = float(need["atr_pct"])
    # Mid-rank percentile: ties count half, so a flat window sits at 50, not 100.
    below = float(np.count_nonzero(window < current))
    ties = float(np.count_nonzero(window == current))
    pct = 100.0 * (below + 0.5 * ties) / len(window)
    features = {
        "close": close,
        "ema_fast": fast,
        "ema_slow": slow,
        "momentum": mom,
        "atr_pct": current,
        "atr_pct_percentile": pct,
        "trend_bias": {Bias.BULLISH: 1.0, Bias.BEARISH: -1.0, Bias.NEUTRAL: 0.0}[trend],
    }
    secondary: list[RegimeLabel] = []
    if pct >= float(cfg.high_volatility_percentile):
        secondary.append(RegimeLabel.HIGH_VOLATILITY)
        reasons.append(f"ATR% at percentile {pct:.0f} of the last {len(window)} bars")
    elif pct <= float(cfg.low_volatility_percentile):
        secondary.append(RegimeLabel.LOW_VOLATILITY)
        reasons.append(f"ATR% at percentile {pct:.0f} of the last {len(window)} bars")

    lag = i - cfg.bandwidth_lag
    if lag >= seg.start:
        now, before = float(ind.bb_bandwidth[i]), float(ind.bb_bandwidth[lag])
        if np.isfinite(now) and np.isfinite(before) and before > 0:
            ratio = now / before
            features["bandwidth_ratio"] = ratio
            if ratio >= float(cfg.expansion_ratio):
                secondary.append(RegimeLabel.VOLATILITY_EXPANSION)
                reasons.append(f"Bollinger bandwidth x{ratio:.2f} over {cfg.bandwidth_lag} bars")
            elif ratio <= float(cfg.contraction_ratio):
                secondary.append(RegimeLabel.VOLATILITY_CONTRACTION)
                reasons.append(f"Bollinger bandwidth x{ratio:.2f} over {cfg.bandwidth_lag} bars")

    t = b.close_time(i)
    since = max(seg.start, i - cfg.exhaustion_window + 1)
    for idx, ev in a.structure.events:
        if ev.type is not StructureEventType.EXHAUSTION or not since <= idx <= i:
            continue
        seen = ev.as_of(t)
        if seen is not None and seen.invalidated_at is None:
            secondary.append(RegimeLabel.TREND_EXHAUSTION)
            reasons.append(f"{ev.direction.value.lower()} exhaustion at {ev.level} ({ev.rule_id})")
            break

    regime = MarketRegime(
        symbol=b.symbol,
        timeframe=b.timeframe,
        as_of=t,
        primary=primary,
        secondary=tuple(secondary),
        features=features,
        reasons=tuple(reasons),
    )
    return RegimeResult(regime, ())
