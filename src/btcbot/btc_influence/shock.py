"""BTC shock detection on 5M bars (spec §14).

At bar ``i`` (known at its close), with ``k = shock_move_bars``:

* rapid move: |ln(close[i] / close[i-k])| >= z * sigma1 * sqrt(k), where
  sigma1 is the sample std of the ``shock_lookback`` one-bar log returns
  *before* the move window (so the move does not dilute its own baseline);
* abnormal volume: relative volume >= ``shock_relative_volume``;
* volatility expansion: ATR[i] / ATR[i - lag] >= ``shock_atr_ratio``;
* structural break: a 1H CHoCH detected within ``shock_choch_hours``.

A bar *triggers* on a rapid move, or on at least two of the supporting
factors. A shock stays active for ``shock_cooldown_bars`` after the last
trigger. Its direction is the sign of the k-bar move at that trigger.

Two more supporting factors exist only live: a liquidation spike and
deteriorating order-book liquidity (Phase 5). The caller passes them as
``live`` factors; they count at the latest bar only. Without them (all
history before live operation) they are reported as unavailable, never guessed.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from btcbot.config.models import BtcInfluenceConfig
from btcbot.contracts.analysis import StructureEventType
from btcbot.quant.analysis import Analysis


@dataclass(frozen=True, slots=True)
class Trigger:
    index: int
    move: float  # k-bar log move
    sigma_move: float  # move / (sigma1 * sqrt(k)); 0 if sigma1 is 0
    factors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ShockState:
    available: bool
    active: bool
    direction: int  # +1 up, -1 down, 0 none
    trigger: Trigger | None  # most recent trigger within the cooldown
    reason: str


class ShockDetector:
    def __init__(self, btc5: Analysis, btc1h: Analysis | None, cfg: BtcInfluenceConfig) -> None:
        self.a, self.cfg = btc5, cfg
        b = btc5.bars
        self.logc = np.log(b.close)
        self.choch_times: list[datetime] = sorted(
            e.detected_at
            for _, e in (btc1h.structure.events if btc1h else ())
            if e.type is StructureEventType.CHOCH
        )
        self._cache: dict[int, Trigger | None] = {}

    def evaluable(self, i: int) -> bool:
        seg = self.a.bars.segment_of(i)
        k, lb = self.cfg.shock_move_bars, self.cfg.shock_lookback
        return i - k - lb >= seg.start

    def trigger_at(self, i: int) -> Trigger | None:
        if i in self._cache:
            return self._cache[i]
        out = self._trigger(i) if self.evaluable(i) else None
        self._cache[i] = out
        return out

    def _trigger(self, i: int, live: tuple[str, ...] = ()) -> Trigger | None:
        cfg, ind, lc = self.cfg, self.a.indicators, self.logc
        k = cfg.shock_move_bars
        move = float(lc[i] - lc[i - k])
        base = np.diff(lc[i - k - cfg.shock_lookback : i - k + 1])  # lookback 1-bar returns
        sigma = float(np.std(base, ddof=1))
        scaled = move / (sigma * math.sqrt(k)) if sigma > 0 else 0.0
        factors: list[str] = []
        rapid = sigma > 0 and abs(scaled) >= float(cfg.shock_move_sigma)
        if rapid:
            factors.append(f"rapid move {move:+.4f} ({scaled:+.1f} sigma over {k} bars)")
        rv = float(ind.relative_volume[i])
        if math.isfinite(rv) and rv >= float(cfg.shock_relative_volume):
            factors.append(f"abnormal volume (relative volume {rv:.1f})")
        lag = i - cfg.shock_atr_lag
        if lag >= self.a.bars.segment_of(i).start:
            now, before = float(ind.atr[i]), float(ind.atr[lag])
            expanding = (
                math.isfinite(now)
                and math.isfinite(before)
                and before > 0
                and now / before >= float(cfg.shock_atr_ratio)
            )
            if expanding:
                factors.append(f"volatility expansion (ATR x{now / before:.2f})")
        t = self.a.bars.close_time(i)
        lo = bisect_right(self.choch_times, t - timedelta(hours=cfg.shock_choch_hours))
        hi = bisect_right(self.choch_times, t)
        if hi > lo:
            factors.append(f"1H CHoCH within {cfg.shock_choch_hours} h")
        factors += live
        supporting = len(factors) - (1 if rapid else 0)
        if rapid or supporting >= 2:
            return Trigger(i, move, scaled, tuple(factors))
        return None

    def state_at(self, i: int, live: tuple[str, ...] = ()) -> ShockState:
        """Shock state known at the close of 5M bar ``i``, plus ``live`` factors
        observed since. Live factors can add a shock, never remove one."""
        if not self.evaluable(i):
            need = self.cfg.shock_move_bars + self.cfg.shock_lookback + 1
            return ShockState(False, False, 0, None, f"shock statistics need {need} 5M bars")
        seg = self.a.bars.segment_of(i)
        for j in range(i, max(seg.start, i - self.cfg.shock_cooldown_bars) - 1, -1):
            trig = self.trigger_at(j)
            if j == i and live:
                trig = self._trigger(i, live)
            if trig is not None:
                direction = 1 if trig.move > 0 else -1 if trig.move < 0 else 0
                when = self.a.bars.close_time(j)
                return ShockState(
                    True,
                    True,
                    direction,
                    trig,
                    f"BTC shock at {when:%Y-%m-%d %H:%M}Z: " + "; ".join(trig.factors),
                )
        return ShockState(True, False, 0, None, "no BTC shock")
