"""BTC influence score and assessment (spec §14; rules in IMPLEMENTATION_PLAN.md
Phase 4 and DATA_DICTIONARY.md).

score = 50 + 50 * alignment * coupling, in [0, 100]; 50 is neutral.

* alignment = d * bias (d = +1 LONG, -1 SHORT); bias in [-1, 1] is the
  weighted mean of 4H structure, 4H regime, 1H structure and 15M momentum.
* coupling = clip(rho, 0, 1) from synchronised 1H returns. If rho is
  unknown, opposition counts fully (coupling 1) and support not at all
  (coupling 0): fail-safe in both directions.

Only these specified BTC inputs move the score. Cross-market metrics are
reported as features and do not change it until they are validated.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from btcbot.btc_influence.relative import correlation, cross_trend, ratio, relative_strength
from btcbot.btc_influence.shock import ShockDetector, ShockState
from btcbot.btc_influence.sync import synced
from btcbot.config.models import BtcInfluenceConfig, QuantConfig, RegimeConfig
from btcbot.contracts.analysis import BTCInfluenceAssessment, BTCStance, LiveStress, RegimeLabel
from btcbot.contracts.common import Bias, Direction, Timeframe
from btcbot.quant.analysis import Analysis
from btcbot.regime.classifier import classify

BTC = "BTCUSDT"
ETH = "ETHUSDT"
TF5, TF15, TF1H, TF4H = Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4
REQUIRED = (TF5, TF15, TF1H, TF4H)

#: Inputs §14 names that no available source provides. Reported on every
#: assessment; never estimated.
ALWAYS_UNAVAILABLE = (
    "btc_dominance (no reliable source decided, D-036)",
    "sector_strength (no sector taxonomy source)",
)

#: Older live stress says nothing about now.
MAX_STRESS_AGE = timedelta(minutes=1)

Key = tuple[str, Timeframe]


@dataclass(frozen=True, slots=True)
class BtcContext:
    """BTC state at ``t``. ``missing`` non-empty means unavailable."""

    t: datetime
    missing: tuple[str, ...]
    bias: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()
    shock: ShockState | None = None


def _trend_value(b: Bias) -> float:
    return {Bias.BULLISH: 1.0, Bias.BEARISH: -1.0, Bias.NEUTRAL: 0.0}[b]


class BtcInfluenceEngine:
    def __init__(
        self,
        analyses: Mapping[Key, Analysis],
        quant: QuantConfig,
        regime: RegimeConfig,
        cfg: BtcInfluenceConfig,
    ) -> None:
        self.an = analyses
        self.q, self.r, self.cfg = quant, regime, cfg
        btc5 = analyses.get((BTC, TF5))
        self.shock = (
            ShockDetector(btc5, analyses.get((BTC, TF1H)), cfg) if btc5 is not None else None
        )
        self._contexts: dict[tuple[datetime, tuple[str, ...]], BtcContext] = {}

    # --------------------------------------------------------------- BTC side
    @staticmethod
    def live_factors(live: LiveStress | None, t: datetime) -> tuple[tuple[str, ...], list[str]]:
        """(shock factors, unavailable inputs) from live BTC order-flow stress."""
        if live is not None:
            if live.symbol != BTC:
                raise ValueError(f"BTC shock inputs must be for {BTC}, got {live.symbol}")
            if live.as_of > t:
                raise ValueError(f"live stress from {live.as_of} is later than {t}")
            if t - live.as_of > MAX_STRESS_AGE:
                live = None
        factors, missing = [], []
        spike = live.liquidation_spike if live else None
        shaky = live.liquidity_deteriorating if live else None
        if spike is None:
            missing.append("liquidation_events (no current live input)")
        elif spike:
            factors.append("liquidation spike")
        if shaky is None:
            missing.append("liquidity_deterioration (no current live order book)")
        elif shaky:
            factors.append("order-book liquidity deteriorating")
        return tuple(factors), missing

    def btc_context(self, t: datetime, live: tuple[str, ...] = ()) -> BtcContext:
        """The state of BTC at ``t``: the same for every coin and direction."""
        known = self._contexts.get((t, live))
        if known is None:
            known = self._contexts[(t, live)] = self._btc_context(t, live)
        return known

    def _btc_context(self, t: datetime, live: tuple[str, ...]) -> BtcContext:
        missing: list[str] = []
        snaps = {}
        for tf in REQUIRED:
            a = self.an.get((BTC, tf))
            snap = a.as_of(t, levels=False) if a is not None else None
            if snap is None:
                missing.append(f"BTCUSDT {tf.value} data missing")
                continue
            last_close = snap.bar_open_time + tf.duration
            if last_close <= t - tf.duration:  # a newer bar should have closed by t
                missing.append(
                    f"BTCUSDT {tf.value} data stale (last close {last_close:%Y-%m-%d %H:%M}Z)"
                )
                continue
            snaps[tf] = snap
        if missing:
            return BtcContext(t, tuple(missing))

        a4 = self.an[(BTC, TF4H)]
        reg = classify(a4, snaps[TF4H].index, self.r)
        if reg.regime is None:
            missing.append("BTCUSDT 4H regime unavailable: " + "; ".join(reg.reasons))
        s15 = snaps[TF15]
        mom, vol = s15.indicator("momentum"), s15.indicator("volatility")
        if mom is None or vol is None:
            missing.append("BTCUSDT 15M momentum/volatility in warm-up")
        assert self.shock is not None
        shock = self.shock.state_at(snaps[TF5].index, live)
        if not shock.available:
            missing.append(shock.reason)
        if missing or reg.regime is None or mom is None or vol is None:
            return BtcContext(t, tuple(missing))

        n = self.q.momentum_period
        z = 0.0 if vol <= 0 else math.log1p(mom) / (vol * math.sqrt(n)) / 2.0
        regime_value = {RegimeLabel.BULL_TREND: 1.0, RegimeLabel.BEAR_TREND: -1.0}.get(
            reg.regime.primary, 0.0
        )
        comps = {
            "btc_structure_4h": _trend_value(snaps[TF4H].trend),
            "btc_regime_4h": regime_value,
            "btc_structure_1h": _trend_value(snaps[TF1H].trend),
            "btc_momentum_15m": max(-1.0, min(1.0, z)),
        }
        c = self.cfg
        weights = {
            "btc_structure_4h": float(c.weight_structure_4h),
            "btc_regime_4h": float(c.weight_regime_4h),
            "btc_structure_1h": float(c.weight_structure_1h),
            "btc_momentum_15m": float(c.weight_momentum_15m),
        }
        bias = sum(weights[k] * v for k, v in comps.items())
        reasons = (
            f"BTC 4H structure {snaps[TF4H].trend.value}, 4H regime {reg.regime.primary.value}, "
            f"1H structure {snaps[TF1H].trend.value}, 15M momentum {mom:+.4f} "
            f"(z {comps['btc_momentum_15m']:+.2f}) -> BTC bias {bias:+.2f}",
        )
        return BtcContext(t, (), bias, comps, reasons, shock)

    # ------------------------------------------------------------ assessment
    def assess(
        self,
        target: str,
        direction: Direction,
        t: datetime,
        live: LiveStress | None = None,
    ) -> BTCInfluenceAssessment:
        factors, no_live = self.live_factors(live, t)
        ctx = self.btc_context(t, factors)
        unavailable = [*ALWAYS_UNAVAILABLE, *no_live]
        if ctx.missing:
            return BTCInfluenceAssessment(
                as_of=t,
                target_symbol=target,
                direction_evaluated=direction,
                stance=BTCStance.UNAVAILABLE,
                score=None,
                requires_additional_confirmation=True,
                btc_shock_detected=False,
                unavailable_inputs=tuple(unavailable),
                reasons=(
                    "BTC context unavailable: " + "; ".join(ctx.missing),
                    "missing BTC context requires additional confirmation (fail-closed)",
                ),
            )
        d = 1.0 if direction is Direction.LONG else -1.0
        alignment = d * ctx.bias
        features: dict[str, float] = dict(ctx.components)
        features.update({"btc_bias": ctx.bias, "alignment": alignment})
        reasons = list(ctx.reasons)

        corr_rho: float | None = None
        samples = 0
        if target == BTC:
            coupling = 1.0
            reasons.append("target is BTCUSDT: coupling 1")
        else:
            coupling, corr_rho, samples, note = self._coupling(target, t, alignment, features)
            reasons.append(note)
            if corr_rho is None:
                unavailable.append("correlation (insufficient synchronised sample)")
        self._cross_market(target, t, features, reasons, unavailable)

        score = max(0.0, min(100.0, 50.0 + 50.0 * alignment * coupling))
        features["coupling"] = coupling
        c = self.cfg
        shock = ctx.shock
        assert shock is not None
        if shock.active:
            stance = BTCStance.HIGH_RISK
            reasons.append(shock.reason)
            if factors and live is not None:
                reasons.extend(live.reasons)
            if shock.trigger is not None:
                features["shock_sigma_move"] = shock.trigger.sigma_move
        elif score >= float(c.supportive_at):
            stance = BTCStance.SUPPORTIVE
        elif score <= float(c.opposing_at):
            stance = BTCStance.OPPOSING
        else:
            stance = BTCStance.NEUTRAL
        against = shock.active and shock.direction != 0 and shock.direction * d < 0
        reject = stance in (BTCStance.OPPOSING, BTCStance.HIGH_RISK) and (
            score <= float(c.reject_at) or against
        )
        confirm = stance is not BTCStance.SUPPORTIVE and stance is not BTCStance.NEUTRAL
        reasons.append(
            f"score {score:.1f} = 50 + 50 x alignment {alignment:+.2f} x coupling {coupling:.2f}"
            f" -> {stance.value}"
        )
        if reject:
            reasons.append(
                "rejection recommended: "
                + ("shock against the direction" if against else f"score <= {c.reject_at}")
            )
        if stance is BTCStance.SUPPORTIVE:
            reasons.append("BTC alignment is context only; it does not approve a trade")
        return BTCInfluenceAssessment(
            as_of=t,
            target_symbol=target,
            direction_evaluated=direction,
            stance=stance,
            score=round(score, 4),
            requires_additional_confirmation=confirm or shock.active,
            btc_shock_detected=shock.active,
            correlation=None if corr_rho is None else round(corr_rho, 6),
            correlation_sample_size=samples,
            reject_recommended=reject,
            features={k: v for k, v in features.items() if math.isfinite(v)},
            unavailable_inputs=tuple(unavailable),
            reasons=tuple(reasons),
        )

    def _coupling(
        self, target: str, t: datetime, alignment: float, features: dict[str, float]
    ) -> tuple[float, float | None, int, str]:
        alt, btc = self.an.get((target, TF1H)), self.an[(BTC, TF1H)]
        if alt is None:
            rho, n, req = None, 0, self.cfg.min_correlation_samples
            b = None
        else:
            sync = synced(alt.bars, btc.bars, t, timedelta(hours=self.cfg.correlation_hours))
            corr = correlation(sync, self.cfg.min_correlation_samples)
            rho, n, req, b = corr.rho, corr.samples, corr.required, corr.beta
        if b is not None:
            features["beta_1h"] = b
        if rho is not None:
            features["correlation_1h"] = rho
            return (
                max(0.0, min(1.0, rho)),
                rho,
                n,
                f"correlation {rho:+.2f} over {n} synchronised 1H returns "
                "(association, not causation)",
            )
        coupling = 1.0 if alignment < 0 else 0.0
        return (
            coupling,
            None,
            n,
            f"correlation unknown ({n}/{req} synchronised 1H returns): opposition counts "
            f"fully, support does not (coupling {coupling:.0f})",
        )

    def _cross_market(
        self,
        target: str,
        t: datetime,
        features: dict[str, float],
        reasons: list[str],
        unavailable: list[str],
    ) -> None:
        """Context features only: they do not change the score (unvalidated)."""
        n = self.cfg.relative_bars
        btc = self.an[(BTC, TF1H)]
        alt = self.an.get((target, TF1H))
        if alt is not None and target != BTC:
            rs = relative_strength(alt.bars, btc.bars, t, n)
            sa, sb = alt.as_of(t, levels=False), btc.as_of(t, levels=False)
            if rs is not None:
                features["relative_strength_1h"] = rs
                reasons.append(f"{target} vs BTC over {n}h: {rs:+.2%} (context, not scored)")
            if sa is not None and sb is not None and sa.bar_open_time == sb.bar_open_time:
                rv = ratio(sa.indicator("relative_volume"), sb.indicator("relative_volume"))
                rvol = ratio(sa.indicator("volatility"), sb.indicator("volatility"))
                if rv is not None:
                    features["relative_volume_vs_btc"] = rv
                if rvol is not None:
                    features["relative_volatility_vs_btc"] = rvol
        eth = self.an.get((ETH, TF1H))
        if eth is None:
            unavailable.append("eth_btc (no ETHUSDT 1H data)")
            return
        ct = cross_trend(eth.bars, btc.bars, t, n, self.q.ema_fast, self.q.ema_slow)
        if ct.change is not None:
            features["eth_btc_change"] = ct.change
        if ct.trend is not None:
            features["eth_btc_trend"] = float(ct.trend)
        if ct.change is None and ct.trend is None:
            unavailable.append("eth_btc (insufficient synchronised bars)")
        else:
            reasons.append(
                "ETH/BTC (synthetic ETHUSDT/BTCUSDT) "
                + (f"change {ct.change:+.2%} over {n}h" if ct.change is not None else "")
                + (f", EMA trend {ct.trend:+d}" if ct.trend is not None else "")
                + " (context, not scored)"
            )
