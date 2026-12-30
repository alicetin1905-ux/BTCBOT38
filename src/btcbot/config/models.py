"""Configuration schema with contradiction checks.

Risk values are Decimal (TOML floats are parsed as Decimal by the loader).
"""

from __future__ import annotations

import itertools
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from btcbot.contracts.committee import AgentRole
from btcbot.contracts.common import Contract, PositiveDecimal, Symbol, Timeframe
from btcbot.contracts.events import MacroKind


class ExecutionConfig(Contract):
    mode: Literal["paper"]  # there is no other accepted value — by design
    exchange: Literal["bybit"]
    market: Literal["linear_usdt_perpetual"]
    margin_mode: Literal["isolated"]


class AccountConfig(Contract):
    starting_balance: PositiveDecimal
    currency: Literal["USDT"]


class RiskTiers(Contract):
    normal_pct: Decimal = Field(ge=0, le=100)
    elevated_pct: Decimal = Field(ge=0, le=100)
    severe_pct: Decimal = Field(ge=0, le=100)
    critical_pct: Decimal = Field(ge=0, le=0)  # critical always means NO TRADE

    @model_validator(mode="after")
    def _monotonic(self) -> Self:
        if not (self.normal_pct >= self.elevated_pct >= self.severe_pct >= self.critical_pct):
            raise ValueError(
                "risk tiers must be non-increasing: normal>=elevated>=severe>=critical"
            )
        return self


class RiskConfig(Contract):
    risk_per_trade_pct: Decimal = Field(gt=0, le=100)
    max_margin_per_trade_pct: Decimal = Field(gt=0, le=100)
    max_leverage: Decimal = Field(ge=1, le=100)
    max_new_trades_per_day: int = Field(ge=1)
    max_simultaneous_positions: int = Field(ge=1)
    max_daily_loss_pct: Decimal = Field(gt=0, lt=100)
    tiers: RiskTiers

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.tiers.normal_pct != self.risk_per_trade_pct:
            raise ValueError("tiers.normal_pct must equal risk_per_trade_pct (the ceiling)")
        if self.max_simultaneous_positions * self.max_margin_per_trade_pct > 100:
            raise ValueError("max positions x max margin per trade exceeds 100% of equity")
        if self.max_simultaneous_positions * self.risk_per_trade_pct > self.max_daily_loss_pct:
            raise ValueError(
                "worst-case simultaneous open risk (positions x risk) exceeds the daily loss limit"
            )
        if self.max_simultaneous_positions > self.max_new_trades_per_day:
            raise ValueError("max simultaneous positions cannot exceed max new trades per day")
        return self

    @property
    def max_notional_pct(self) -> Decimal:
        """Largest position notional as % of equity permitted by the margin cap."""
        return self.max_margin_per_trade_pct * self.max_leverage

    @property
    def min_stop_pct_for_full_risk(self) -> Decimal:
        """Stop distance (%) below which the margin cap, not the risk %, limits size."""
        return self.risk_per_trade_pct / self.max_notional_pct * 100


class TakeProfitConfig(Contract):
    r_multiples: tuple[Decimal, Decimal, Decimal]
    close_fractions: tuple[Decimal, Decimal, Decimal]
    breakeven_after_tp1: bool
    stop_to_tp1_after_tp2: bool

    @model_validator(mode="after")
    def _check(self) -> Self:
        r = self.r_multiples
        if r[0] <= 0 or not (r[0] < r[1] < r[2]):
            raise ValueError("take-profit R multiples must be positive and strictly ascending")
        if any(f <= 0 for f in self.close_fractions) or sum(self.close_fractions) != 1:
            raise ValueError("take-profit close fractions must be positive and sum to exactly 1")
        return self


class PullbackConfig(Contract):
    reference_pct: Decimal = Field(gt=0)
    min_pct: Decimal = Field(gt=0)
    max_pct: Decimal = Field(gt=0)
    volatility_aware: bool
    min_atr: Decimal = Field(ge=0)  # a smaller dip is noise
    max_atr: Decimal = Field(gt=0)  # a deeper one is no pullback any more

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_atr >= self.max_atr:
            raise ValueError("pullback must satisfy min_atr < max_atr")
        if not (self.min_pct <= self.reference_pct <= self.max_pct):
            raise ValueError("pullback must satisfy min_pct <= reference_pct <= max_pct")
        return self


class CommitteeWeights(Contract):
    trend: Decimal = Field(ge=0, le=1)
    liquidity_smc: Decimal = Field(ge=0, le=1)
    momentum_volume: Decimal = Field(ge=0, le=1)
    head_trader: Decimal = Field(ge=0, le=1)
    risk_execution: Decimal = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _sum(self) -> Self:
        total = (
            self.trend
            + self.liquidity_smc
            + self.momentum_volume
            + self.head_trader
            + self.risk_execution
        )
        if total != 1:
            raise ValueError(f"committee weights must sum to exactly 1 (got {total})")
        return self


class AiPrice(Contract):
    """USD per million tokens, for prompts of at most ``max_prompt_tokens``."""

    input: Decimal = Field(gt=0)
    output: Decimal = Field(gt=0)
    cache_write: Decimal = Field(gt=0)
    cache_read: Decimal = Field(gt=0)
    max_prompt_tokens: int = Field(gt=0)


#: Room for what the provider adds to a prompt itself (answer format, headers).
PROMPT_OVERHEAD_TOKENS = 4_000


class CommitteeAiConfig(Contract):
    # claude-code: the user's own Claude subscription; anthropic: a paid API key.
    provider: Literal["claude-code", "anthropic"]
    # claude-code only: stop when this part of a subscription limit is used.
    max_subscription_use: Decimal = Field(gt=0, le=1)
    model: str = Field(min_length=1)
    role_models: dict[AgentRole, str] = Field(default_factory=dict)  # overrides per agent
    effort: Literal["low", "medium", "high"]
    max_output_tokens: int = Field(ge=1_024, le=16_000)  # includes the model's reasoning
    max_prompt_bytes: int = Field(ge=10_000)
    call_timeout_seconds: Decimal = Field(gt=0, le=600)
    decision_timeout_seconds: Decimal = Field(gt=0, le=1_800)
    max_attempts: int = Field(ge=1, le=3)
    max_concurrent_calls: int = Field(ge=1, le=10)
    # Hard maximum chosen by the user (D-008). Raising it is a user decision. With a
    # subscription nothing is billed; it then limits the list-price value (D-070).
    monthly_budget_usd: Decimal = Field(ge=0, le=20)
    max_decisions_per_day: int = Field(ge=0)  # UTC day
    min_minutes_between_decisions: int = Field(ge=0)  # per symbol
    max_snapshot_age_seconds: int = Field(ge=1)
    min_verified_evidence: int = Field(ge=1, le=10)
    prices: dict[str, AiPrice]

    def model_for(self, role: AgentRole) -> str:
        return self.role_models.get(role, self.model)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for model in (self.model, *self.role_models.values()):
            price = self.prices.get(model)
            if price is None:
                raise ValueError(f"no price configured for model {model}")
            # A token is at least one byte, so this keeps every prompt in the price tier.
            if self.max_prompt_bytes + PROMPT_OVERHEAD_TOKENS > price.max_prompt_tokens:
                raise ValueError(f"max_prompt_bytes can exceed the price tier of {model}")
        if self.call_timeout_seconds > self.decision_timeout_seconds:
            raise ValueError("call_timeout_seconds must not exceed decision_timeout_seconds")
        return self


class CommitteeConfig(Contract):
    reject_below: Decimal = Field(gt=0, le=100)
    high_quality_at: Decimal = Field(gt=0, le=100)
    weights: CommitteeWeights
    ai: CommitteeAiConfig

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.reject_below > self.high_quality_at:
            raise ValueError("reject_below must not exceed high_quality_at")
        return self


class UniverseConfig(Contract):
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    discovery_enabled: bool

    @field_validator("symbols")
    @classmethod
    def _unique(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(v) != len(set(v)):
            raise ValueError("duplicate symbols in universe")
        return v


class TimeframeConfig(Contract):
    regime: Timeframe
    trend: Timeframe
    setup: Timeframe
    momentum: Timeframe
    entry: Timeframe

    @model_validator(mode="after")
    def _hierarchy(self) -> Self:
        order = [self.regime, self.trend, self.setup, self.momentum, self.entry]
        durations = [tf.duration for tf in order]
        if any(a <= b for a, b in itertools.pairwise(durations)):
            raise ValueError("timeframes must strictly descend: regime > trend > ... > entry")
        return self


class EventConfig(Contract):
    enabled_sources: tuple[str, ...]
    major_macro: tuple[MacroKind, ...] = Field(min_length=1)
    pre_event_block_minutes: int = Field(ge=0)
    post_event_block_minutes: int = Field(ge=0)
    approach_minutes: Annotated[int, Field(ge=1, le=7 * 1440)]
    aftermath_minutes: Annotated[int, Field(ge=1, le=7 * 1440)]
    block_when_events_unknown: bool
    unknown_risk_score: Annotated[Decimal, Field(gt=0, le=100)]
    news_relevance_hours: Annotated[int, Field(ge=1, le=30 * 24)]
    story_window_hours: Annotated[int, Field(ge=1, le=30 * 24)]
    story_similarity: Decimal = Field(gt=0, le=1)
    repeat_similarity: Decimal = Field(gt=0, le=1)
    min_independent_origins: Annotated[int, Field(ge=2, le=10)]
    impact_low: Annotated[Decimal, Field(ge=0, le=100)]
    impact_medium: Annotated[Decimal, Field(ge=0, le=100)]
    impact_high: Annotated[Decimal, Field(ge=0, le=100)]
    impact_critical: Annotated[Decimal, Field(ge=0, le=100)]
    factor_unverified: Decimal = Field(gt=0, le=1)
    factor_speculation: Decimal = Field(gt=0, le=1)
    factor_btc_event_on_altcoin: Decimal = Field(gt=0, le=1)
    social_score_cap: Annotated[Decimal, Field(ge=0, le=100)]
    caution_at: Annotated[Decimal, Field(gt=0, le=100)]
    critical_min_hold_minutes: Annotated[int, Field(ge=0, le=7 * 1440)]
    stable_window_minutes: Annotated[int, Field(ge=1, le=1440)]
    stable_max_sample_gap_seconds: Annotated[int, Field(ge=1, le=3600)]
    stable_max_volatility_ratio: Decimal = Field(ge=1, le=100)
    stable_max_spread_ratio: Decimal = Field(ge=1, le=100)
    stable_min_depth_ratio: Decimal = Field(gt=0, le=1)
    reaction_bars: Annotated[int, Field(ge=2, le=2000)]
    reaction_baseline_bars: Annotated[int, Field(ge=10, le=10_000)]
    reaction_min_samples: Annotated[int, Field(ge=2, le=1000)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        impacts = (self.impact_low, self.impact_medium, self.impact_high, self.impact_critical)
        if any(a >= b for a, b in itertools.pairwise(impacts)):
            raise ValueError("impact scores must rise from low to critical")
        if self.factor_speculation > self.factor_unverified:
            raise ValueError("speculation cannot weigh more than an unverified report")
        if self.repeat_similarity < self.story_similarity:
            raise ValueError("repeat_similarity must be at least story_similarity")
        if self.approach_minutes < self.pre_event_block_minutes:
            raise ValueError("approach_minutes must cover the block before an event")
        if self.aftermath_minutes < self.post_event_block_minutes:
            raise ValueError("aftermath_minutes must cover the block after an event")
        if self.stable_max_sample_gap_seconds > self.stable_window_minutes * 60:
            raise ValueError("the stability window must hold more than one sample")
        if len(set(self.enabled_sources)) != len(self.enabled_sources):
            raise ValueError("duplicate event source")
        return self


class CostConfig(Contract):
    taker_fee_pct: Decimal = Field(ge=0, lt=1)
    maker_fee_pct: Decimal = Field(gt=-1, lt=1)  # rebates are negative
    base_slippage_bps: Decimal = Field(ge=0)


class PortfolioConfig(Contract):
    """Extra limits next to [risk]. They can only make a trade smaller or refuse it."""

    max_correlation: Decimal = Field(gt=0, lt=1)
    correlation_hours: int = Field(ge=48)
    min_correlation_samples: int = Field(ge=30)
    stress_btc_move_pct: Decimal = Field(gt=0, lt=100)
    elevated_loss_share: Decimal = Field(gt=0, lt=1)
    severe_loss_share: Decimal = Field(gt=0, lt=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.elevated_loss_share >= self.severe_loss_share:
            raise ValueError("elevated_loss_share must be below severe_loss_share")
        if self.min_correlation_samples > self.correlation_hours:
            raise ValueError("min_correlation_samples does not fit in correlation_hours")
        return self


class PaperConfig(Contract):
    """Assumptions of the simulated execution."""

    max_proposal_age_seconds: int = Field(gt=0)
    market_entry_timeout_seconds: int = Field(gt=0)
    limit_entry_timeout_minutes: int = Field(gt=0)
    max_participation: Decimal = Field(gt=0, le=1)
    funding_reserve_pct: Decimal = Field(ge=0, lt=1)
    maintenance_margin_pct: Decimal = Field(gt=0, lt=100)
    max_stop_to_liquidation: Decimal = Field(gt=0, lt=1)
    max_instrument_age_days: int = Field(gt=0)


class BacktestConfig(Contract):
    min_history_days: int = Field(ge=365)
    training_days: int = Field(gt=0)
    validation_days: int = Field(gt=0)
    out_of_sample_days: int = Field(gt=0)
    intrabar_assumption: Literal["STOP_FIRST"]
    holdout_days: int = Field(ge=30)
    context_days: int = Field(ge=45)  # 200 bars of 4H need 34 days
    part_days: int = Field(ge=1)
    spread_bps: Decimal = Field(ge=0, le=100)
    impact_coefficient: Decimal = Field(ge=0, le=10)
    impact_bars: int = Field(ge=1)
    instrument_days: int = Field(ge=7)
    min_notional: Decimal = Field(ge=0)
    adverse_funding_pct: Decimal = Field(ge=0, le=1)


class ValidationConfig(Contract):
    max_drawdown_pct: Decimal = Field(gt=0, le=100)
    min_profit_factor: Decimal = Field(ge=1)
    bootstrap_samples: int = Field(ge=1000)
    confidence_pct: Decimal = Field(ge=90, lt=100)
    min_windows_positive: Decimal = Field(ge=Decimal("0.5"), le=1)
    min_fold_trades: int = Field(ge=1)
    max_overfit_probability: Decimal = Field(gt=0, le=Decimal("0.5"))
    overfit_blocks: int = Field(ge=4, le=16)
    min_variants_positive: Decimal = Field(ge=Decimal("0.5"), le=1)
    cost_multipliers: tuple[Decimal, Decimal]
    monte_carlo_runs: int = Field(ge=1000)
    monte_carlo_max_drawdown_pct: Decimal = Field(gt=0, le=100)
    ruin_loss_pct: Decimal = Field(gt=0, le=100)
    max_ruin_probability: Decimal = Field(ge=0, le=Decimal("0.05"))
    max_loss_probability: Decimal = Field(ge=0, le=Decimal("0.25"))
    min_regimes: int = Field(ge=2)
    min_holdout_trades: int = Field(ge=30)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.overfit_blocks % 2:
            raise ValueError("overfit_blocks must be even")
        if not 1 < self.cost_multipliers[0] <= self.cost_multipliers[1]:
            raise ValueError("cost multipliers must make trading dearer, in rising order")
        return self


_PUBLIC_HOSTS = {
    "rest_base_url": ("https", {"api.bybit.com", "api.bytick.com"}),
    "ws_public_url": ("wss", {"stream.bybit.com"}),
    "archive_base_url": ("https", {"public.bybit.com"}),
}


class DataConfig(Contract):
    rest_base_url: str
    ws_public_url: str
    archive_base_url: str
    db_path: str = Field(min_length=1)
    rest_max_requests_per_second: Decimal = Field(gt=0, le=50)
    rest_timeout_seconds: Decimal = Field(gt=0, le=120)
    rest_max_retries: int = Field(ge=0, le=10)
    ws_ping_interval_seconds: Decimal = Field(gt=0, le=60)
    ws_receive_timeout_seconds: Decimal = Field(gt=0, le=300)
    ws_max_backoff_seconds: Decimal = Field(ge=1, le=600)
    ticker_stale_after_seconds: Decimal = Field(gt=0)
    kline_stale_after_seconds: Decimal = Field(gt=0)
    orderbook_stale_after_seconds: Decimal = Field(gt=0)
    trade_stale_after_seconds: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name, (scheme, hosts) in _PUBLIC_HOSTS.items():
            url = urlsplit(getattr(self, name))
            if url.scheme != scheme or url.hostname not in hosts:
                raise ValueError(f"{name} must be {scheme}:// on one of {sorted(hosts)}")
        if urlsplit(self.ws_public_url).path != "/v5/public/linear":
            raise ValueError("ws_public_url must be the public linear stream /v5/public/linear")
        if self.ws_ping_interval_seconds >= self.ws_receive_timeout_seconds:
            raise ValueError("ws ping interval must be shorter than the receive timeout")
        return self


Period = Annotated[int, Field(ge=1, le=10_000)]


class QuantConfig(Contract):
    sma_period: Period
    ema_fast: Period
    ema_slow: Period
    ema_trend: Period
    rsi_period: Period
    macd_fast: Period
    macd_slow: Period
    macd_signal: Period
    atr_period: Period
    bb_period: Annotated[int, Field(ge=2, le=10_000)]
    bb_std: Decimal = Field(gt=0, le=10)
    relative_volume_period: Period
    momentum_period: Period
    volatility_period: Annotated[int, Field(ge=2, le=10_000)]
    volume_acceleration_period: Period
    swing_left: Annotated[int, Field(ge=1, le=50)]
    swing_right: Annotated[int, Field(ge=1, le=50)]
    equal_tolerance_atr: Decimal = Field(gt=0, le=5)
    sr_tolerance_atr: Decimal = Field(gt=0, le=5)
    sr_swing_lookback: Annotated[int, Field(ge=2, le=1_000)]
    exhaustion_rsi_divergence: Decimal = Field(gt=0, le=100)
    consolidation_bars: Annotated[int, Field(ge=2, le=1_000)]
    consolidation_max_range_atr: Decimal = Field(gt=0, le=50)
    displacement_range_atr: Decimal = Field(gt=0, le=50)
    displacement_min_body_ratio: Decimal = Field(gt=0, le=1)
    fvg_min_size_atr: Decimal = Field(ge=0, le=50)
    order_block_lookback: Annotated[int, Field(ge=1, le=1_000)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.ema_fast < self.ema_slow < self.ema_trend:
            raise ValueError("ema periods must satisfy ema_fast < ema_slow < ema_trend")
        if self.macd_fast >= self.macd_slow:
            raise ValueError("macd_fast must be shorter than macd_slow")
        return self


class RegimeConfig(Contract):
    volatility_lookback: Annotated[int, Field(ge=10, le=10_000)]
    high_volatility_percentile: Decimal = Field(gt=0, lt=100)
    low_volatility_percentile: Decimal = Field(gt=0, lt=100)
    bandwidth_lag: Annotated[int, Field(ge=1, le=1_000)]
    expansion_ratio: Decimal = Field(gt=1, le=100)
    contraction_ratio: Decimal = Field(gt=0, lt=1)
    exhaustion_window: Annotated[int, Field(ge=1, le=1_000)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.low_volatility_percentile >= self.high_volatility_percentile:
            raise ValueError("low_volatility_percentile must be below high_volatility_percentile")
        return self


Weight = Annotated[Decimal, Field(ge=0, le=1)]


class BtcInfluenceConfig(Contract):
    weight_structure_4h: Weight
    weight_regime_4h: Weight
    weight_structure_1h: Weight
    weight_momentum_15m: Weight
    correlation_hours: Annotated[int, Field(ge=24, le=24 * 365)]
    min_correlation_samples: Annotated[int, Field(ge=10, le=24 * 365)]
    supportive_at: Decimal = Field(gt=50, le=100)
    opposing_at: Decimal = Field(ge=0, lt=50)
    reject_at: Decimal = Field(ge=0, lt=50)
    shock_move_bars: Annotated[int, Field(ge=1, le=288)]
    shock_move_sigma: Decimal = Field(gt=0, le=50)
    shock_lookback: Annotated[int, Field(ge=20, le=10_000)]
    shock_relative_volume: Decimal = Field(gt=1, le=1000)
    shock_atr_ratio: Decimal = Field(gt=1, le=100)
    shock_atr_lag: Annotated[int, Field(ge=1, le=1_000)]
    shock_choch_hours: Annotated[int, Field(ge=1, le=168)]
    shock_cooldown_bars: Annotated[int, Field(ge=0, le=1_000)]
    relative_bars: Annotated[int, Field(ge=1, le=24 * 30)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        total = (
            self.weight_structure_4h
            + self.weight_regime_4h
            + self.weight_structure_1h
            + self.weight_momentum_15m
        )
        if total != 1:
            raise ValueError(f"btc_influence weights must sum to exactly 1, got {total}")
        if self.min_correlation_samples > self.correlation_hours:
            raise ValueError("min_correlation_samples exceeds the correlation window")
        if self.reject_at > self.opposing_at:
            raise ValueError("reject_at must not exceed opposing_at")
        return self


Ratio = Annotated[Decimal, Field(gt=0, le=1)]
Seconds = Annotated[int, Field(ge=1, le=86_400)]


class ConfirmationWeights(Contract):
    """Weights of the nine inputs of spec 13.5. ``pullback_quality`` applies to
    pullbacks only; for a breakout the other eight are renormalised."""

    displacement: Weight
    relative_volume: Weight
    imbalance: Weight
    aggressive_flow: Weight
    cvd: Weight
    spread_behaviour: Weight
    liquidity_stability: Weight
    pullback_quality: Weight
    execution_cost: Weight

    @model_validator(mode="after")
    def _sum(self) -> Self:
        total = sum((getattr(self, f) for f in type(self).model_fields), Decimal(0))
        if total != 1:
            raise ValueError(f"confirmation weights must sum to exactly 1, got {total}")
        if self.pullback_quality == 1:
            raise ValueError("pullback_quality cannot carry all the weight")
        return self


class MicrostructureConfig(Contract):
    orderbook_depth: Literal[50, 200, 1000]
    sample_interval_ms: Annotated[int, Field(ge=50, le=10_000)]
    history_seconds: Seconds
    min_history_seconds: Seconds
    max_feed_delay_seconds: Decimal = Field(gt=0, le=60)
    imbalance_levels: Literal[5, 10, 20]
    imbalance_window_seconds: Seconds
    flow_short_seconds: Seconds
    flow_long_seconds: Seconds
    min_trades: Annotated[int, Field(ge=1, le=100_000)]
    large_trade_multiple: Decimal = Field(gt=1, le=10_000)
    exhaustion_delta: Ratio
    exhaustion_move_bps: Decimal = Field(gt=0, le=1000)
    exhaustion_rate_ratio: Ratio
    pressure_weight_imbalance: Weight
    pressure_weight_flow: Weight
    pressure_at: Ratio
    wall_multiple: Decimal = Field(gt=1, le=10_000)
    wall_min_share: Ratio
    wall_max_distance_bps: Decimal = Field(gt=0, le=1000)
    wall_persist_seconds: Seconds
    wall_drop_fraction: Ratio
    wall_rapid_cancel_seconds: Seconds
    wall_link_seconds: Seconds
    wall_size_tolerance: Ratio
    suspicious_cancels: Annotated[int, Field(ge=1, le=1000)]
    stability_band_bps: Decimal = Field(gt=0, le=1000)
    unstable_spread_ratio: Decimal = Field(gt=1, le=1000)
    unstable_spread_min_bps: Decimal = Field(gt=0, le=1000)
    unstable_depth_ratio: Decimal = Field(gt=0, lt=1)
    unstable_hold_seconds: Seconds
    max_spread_bps: Decimal = Field(gt=0, le=1000)
    max_slippage_bps: Decimal = Field(gt=0, le=1000)
    max_total_cost_bps: Decimal = Field(gt=0, le=1000)
    max_depth_share: Ratio
    liquidation_window_seconds: Seconds
    liquidation_min_usdt: Decimal = Field(gt=0)
    liquidation_volume_share: Ratio
    confirm_at: Decimal = Field(gt=0, le=100)
    breakout_max_age_bars: Annotated[int, Field(ge=1, le=1000)]
    displacement_full_atr: Decimal = Field(gt=0, le=100)
    relative_volume_full: Decimal = Field(gt=1, le=1000)
    weights: ConfirmationWeights

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.pressure_weight_imbalance + self.pressure_weight_flow != 1:
            raise ValueError("pressure weights must sum to exactly 1")
        if self.flow_short_seconds >= self.flow_long_seconds:
            raise ValueError("flow_short_seconds must be shorter than flow_long_seconds")
        if self.min_history_seconds > self.history_seconds:
            raise ValueError("min_history_seconds exceeds history_seconds")
        if self.imbalance_window_seconds > self.history_seconds:
            raise ValueError("imbalance window exceeds the kept history")
        if self.sample_interval_ms >= self.min_history_seconds * 1000:
            raise ValueError("sampling must be faster than the minimum history")
        if self.wall_rapid_cancel_seconds >= self.wall_persist_seconds:
            raise ValueError("a rapid cancel must be faster than persistence")
        if self.liquidation_window_seconds > self.flow_long_seconds:
            raise ValueError("liquidations are compared with trade flow: window too long")
        return self


Version = Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]


class CommonStrategyConfig(Contract):
    """Entry confirmation and price-level rules shared by all strategies."""

    confirm_min_body: Decimal = Field(ge=0, le=1)
    strict_relative_volume: Decimal = Field(gt=0)
    stop_buffer_atr: Decimal = Field(ge=0)
    min_stop_atr: Decimal = Field(gt=0)
    max_stop_atr: Decimal = Field(gt=0)
    max_cost_r: Decimal = Field(gt=0, lt=1)
    min_room_r: Decimal = Field(ge=0)
    max_entry_drift_r: Decimal = Field(ge=0, lt=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_stop_atr >= self.max_stop_atr:
            raise ValueError("strategies must satisfy min_stop_atr < max_stop_atr")
        return self


class BreakoutStrategyConfig(Contract):
    version: Version
    max_age_minutes: int = Field(gt=0)
    min_level_age_minutes: int = Field(ge=0)
    min_relative_volume: Decimal = Field(gt=0)
    min_body_atr: Decimal = Field(ge=0)


class TrendStrategyConfig(Contract):
    version: Version
    touch_bars: int = Field(ge=1)
    rsi_min: Decimal = Field(ge=0, lt=100)
    rsi_max: Decimal = Field(gt=0, le=100)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.rsi_min >= self.rsi_max:
            raise ValueError("trend strategy must satisfy rsi_min < rsi_max")
        return self


class SweepStrategyConfig(Contract):
    version: Version
    max_age_minutes: int = Field(gt=0)
    min_rejection: Decimal = Field(ge=0, le=1)
    max_extension_atr: Decimal = Field(gt=0)


class MomentumStrategyConfig(Contract):
    version: Version
    min_relative_volume: Decimal = Field(gt=0)
    min_body_atr: Decimal = Field(ge=0)
    max_extension_atr: Decimal = Field(gt=0)


class DriftStrategyConfig(Contract):
    version: Version
    lookback_bars: int = Field(ge=8, le=336)  # 4H; must fit in backtest.context_days
    stop_atr: Decimal = Field(gt=0)  # before stop_buffer_atr


class SuperflipStrategyConfig(Contract):
    version: Version
    atr_bars: int = Field(ge=2)
    factor: Decimal = Field(gt=0)
    stop_atr: Decimal = Field(gt=0)  # before stop_buffer_atr


class ChandelierStrategyConfig(Contract):
    version: Version
    atr_bars: int = Field(ge=2)
    factor: Decimal = Field(gt=0)
    zlsma_bars: int = Field(ge=2)
    max_stop_atr: Decimal = Field(gt=0)  # instead of the common one: the line is further away


class FollowStrategyConfig(Contract):
    version: Version
    min_btc_atr: Decimal = Field(gt=0)  # one 1H candle of Bitcoin, close to close
    max_share: Decimal = Field(gt=0, lt=1)  # of that, moved by the coin in its own ATR
    stop_atr: Decimal = Field(gt=0)  # before stop_buffer_atr


class AtlasStrategyConfig(Contract):
    version: Version
    min_score: int = Field(gt=0, le=100)  # the limit of ATLAS for LONG; negative for SHORT
    stop_atr: Decimal = Field(gt=0)  # of 2H; further away if its Chandelier line is
    max_stop_atr: Decimal = Field(gt=0)  # of 1H, instead of the common one


class StrategiesConfig(Contract):
    common: CommonStrategyConfig
    breakout: BreakoutStrategyConfig
    trend: TrendStrategyConfig
    sweep: SweepStrategyConfig
    momentum: MomentumStrategyConfig
    drift: DriftStrategyConfig
    superflip: SuperflipStrategyConfig
    chandelier: ChandelierStrategyConfig
    follow: FollowStrategyConfig
    atlas: AtlasStrategyConfig


class TournamentConfig(Contract):
    min_trades: int = Field(ge=30)
    min_trades_per_regime: int = Field(ge=10)
    confidence_z: Decimal = Field(ge=1)
    calmar_min_days: int = Field(ge=180)


class SupervisorConfig(Contract):
    """When the Trade Supervisor lowers the risk or stops a trade. It can do nothing else."""

    ask_ai: bool  # False: the rules in code decide alone
    call_timeout_seconds: Decimal = Field(gt=0, le=120)
    max_rejected_evidence: Weight  # share of the quoted facts that did not match
    reject_at_opponents: Annotated[int, Field(ge=1, le=5)]  # agents for the other direction
    comfortable_cost_r: Decimal = Field(gt=0, lt=1)  # dearer: approval gets a slippage limit


class MemoryConfig(Contract):
    min_analogues: int = Field(ge=30)
    max_analogues: int = Field(ge=30)
    max_distance: Decimal = Field(gt=0, le=10)  # average difference per feature, in spreads
    min_lesson_trades: int = Field(ge=100)
    pullback_wait_bars: Annotated[int, Field(ge=1, le=288)]  # of 5M
    confirmation_wait_bars: Annotated[int, Field(ge=1, le=288)]
    min_calibration_trades: int = Field(ge=100)
    min_bin_trades: int = Field(ge=20)
    max_calibration_error: Decimal = Field(gt=0, le=Decimal("0.1"))

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.max_analogues < self.min_analogues:
            raise ValueError("max_analogues must not be below min_analogues")
        return self


class ChallengerConfig(Contract):
    max_attempts: Annotated[int, Field(ge=2, le=50)]  # per strategy on the same history


class DeskConfig(Contract):
    """The process that follows the market and runs the paper account. No limit is set here."""

    view_seconds: int = Field(ge=1, le=60)
    bar_wait_seconds: int = Field(ge=1, le=120)
    scan_jobs: int = Field(ge=1, le=16)
    repair_minutes: int = Field(ge=5)
    repair_days: int = Field(ge=1, le=60)
    instruments_hours: int = Field(ge=1)
    step_seconds: int = Field(ge=1, le=60)
    step_delay_seconds: int = Field(ge=1, le=10)
    memory_minutes: int = Field(ge=1)


class WatchdogConfig(Contract):
    heartbeat_seconds: int = Field(ge=2)
    follow_seconds: int = Field(ge=10)
    scan_minutes: int = Field(ge=6)  # a scan every five minutes, plus its calculation
    history_days: int = Field(ge=1)
    max_missing_bars: int = Field(ge=0)
    error_minutes: int = Field(ge=1)
    max_spread_bps: float = Field(gt=0)


class WatchConfig(Contract):
    """Strategies that are followed on live prices without any trade, whatever their status."""

    strategies: tuple[str, ...]
    minutes: int = Field(ge=5)
    wait_hours: int = Field(ge=1)

    @field_validator("strategies")
    @classmethod
    def _once(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v):
            raise ValueError("a strategy is watched once")
        return v


class TrialConfig(Contract):
    """The AI trial on accounts of its own. No risk limit is set here: it uses those of all."""

    enabled: bool
    history_from: date
    unseen_days: int = Field(ge=14)
    rounds: int = Field(ge=1, le=5)
    min_test_trades: int = Field(ge=10)
    redesign_days: int = Field(ge=1)
    retry_days: int = Field(ge=1)
    look_hours: Literal[1, 2, 4, 6, 8, 12, 24]
    coins_shown: int = Field(ge=1, le=10)
    max_picks: int = Field(ge=1, le=3)
    max_decisions_per_day: int = Field(ge=1, le=48)
    max_answer_minutes: int = Field(ge=1, le=30)
    own_stop_atr: float = Field(ge=0.75, le=4.0)
    practice: bool
    call_timeout_seconds: Decimal = Field(gt=0, le=600)
    max_output_tokens: int = Field(ge=1_024, le=16_000)
    monthly_budget_usd: Decimal = Field(ge=0, le=20)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.history_from < date(2020, 1, 1):
            raise ValueError("there are no candles of these contracts before 2020")
        if self.retry_days > self.redesign_days:
            raise ValueError("a trend without a strategy is tried again before all are written")
        return self


class ReportingConfig(Contract):
    timezone: str

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {v!r}") from exc
        return v


class AppConfig(Contract):
    config_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    execution: ExecutionConfig
    account: AccountConfig
    risk: RiskConfig
    take_profit: TakeProfitConfig
    pullback: PullbackConfig
    committee: CommitteeConfig
    universe: UniverseConfig
    timeframes: TimeframeConfig
    events: EventConfig
    costs: CostConfig
    portfolio: PortfolioConfig
    paper: PaperConfig
    backtest: BacktestConfig
    validation: ValidationConfig
    data: DataConfig
    quant: QuantConfig
    regime: RegimeConfig
    btc_influence: BtcInfluenceConfig
    microstructure: MicrostructureConfig
    strategies: StrategiesConfig
    tournament: TournamentConfig
    supervisor: SupervisorConfig
    memory: MemoryConfig
    challenger: ChallengerConfig
    desk: DeskConfig
    watchdog: WatchdogConfig
    trial: TrialConfig
    watch: WatchConfig
    reporting: ReportingConfig

    @model_validator(mode="after")
    def _liquidation(self) -> Self:
        if self.paper.maintenance_margin_pct * self.risk.max_leverage >= 100:
            raise ValueError("the maintenance margin leaves no room at the maximum leverage")
        if self.supervisor.call_timeout_seconds >= self.paper.max_proposal_age_seconds:
            raise ValueError("a review may not take longer than a proposal stays valid")
        if self.watchdog.heartbeat_seconds < 3 * self.desk.view_seconds:
            raise ValueError("the watchdog would call a healthy process silent")
        if self.trial.monthly_budget_usd > self.committee.ai.monthly_budget_usd:
            raise ValueError("the AI trial uses a part of the monthly AI budget, not more")
        return self
