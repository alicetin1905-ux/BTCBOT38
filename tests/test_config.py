from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from btcbot.config.loader import ConfigError, fingerprint, load_config, parse_config


def test_default_config_matches_specified_initial_values() -> None:
    cfg = load_config().config
    r = cfg.risk
    assert cfg.execution.mode == "paper"
    assert cfg.account.starting_balance == Decimal(2000)
    assert r.risk_per_trade_pct == Decimal(5)
    assert r.max_margin_per_trade_pct == Decimal(20)
    assert r.max_leverage == Decimal(5)
    assert r.max_new_trades_per_day == 3
    assert r.max_simultaneous_positions == 2
    assert r.max_daily_loss_pct == Decimal(15)
    assert (r.tiers.normal_pct, r.tiers.elevated_pct, r.tiers.severe_pct, r.tiers.critical_pct) == (
        Decimal(5),
        Decimal("2.5"),
        Decimal("1.25"),
        Decimal(0),
    )
    assert cfg.reporting.timezone == "Europe/Brussels"
    assert len(cfg.universe.symbols) == 10


def test_values_are_exact_decimals_not_floats() -> None:
    cfg = load_config().config
    assert isinstance(cfg.risk.risk_per_trade_pct, Decimal)
    assert sum(cfg.take_profit.close_fractions) == Decimal(1)


def test_derived_margin_cap_interaction() -> None:
    """At 20% margin x 5x leverage the max notional equals 100% of equity, so
    the full 5% risk budget is only usable for stops >= 5% away."""
    r = load_config().config.risk
    assert r.max_notional_pct == Decimal(100)
    assert r.min_stop_pct_for_full_risk == Decimal(5)


def test_fingerprint_is_stable_and_sensitive(default_toml: str) -> None:
    a = parse_config(default_toml)
    assert fingerprint(a) == fingerprint(parse_config(default_toml))
    b = parse_config(default_toml.replace("max_leverage = 5.0", "max_leverage = 4.0"))
    assert fingerprint(a) != fingerprint(b)


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ('mode = "paper"', 'mode = "live"', "mode"),
        ("normal_pct = 5.0", "normal_pct = 4.0", "normal_pct must equal"),
        ("elevated_pct = 2.5", "elevated_pct = 6.0", "non-increasing"),
        ("critical_pct = 0.0", "critical_pct = 0.5", "critical_pct"),
        ("max_margin_per_trade_pct = 20.0", "max_margin_per_trade_pct = 60.0", "exceeds 100%"),
        ("max_daily_loss_pct = 15.0", "max_daily_loss_pct = 8.0", "daily loss"),
        ("max_simultaneous_positions = 2", "max_simultaneous_positions = 4", "worst-case"),
        ("max_leverage = 5.0", "max_leverage = 0.5", "max_leverage"),
        ("close_fractions = [0.40, 0.30, 0.30]", "close_fractions = [0.5, 0.3, 0.3]", "sum"),
        ("r_multiples = [1.5, 2.5, 3.5]", "r_multiples = [2.5, 1.5, 3.5]", "ascending"),
        ("min_pct = 0.15", "min_pct = 0.5", "min_pct"),
        ("trend = 0.25", "trend = 0.30", "sum to exactly 1"),
        ("reject_below = 75.0", "reject_below = 90.0", "reject_below"),
        ('timezone = "Europe/Brussels"', 'timezone = "Mars/Olympus"', "unknown timezone"),
        ('regime = "240"', 'regime = "15"', "descend"),
        ('"BNBUSDT",', '"BTCUSDT",', "duplicate"),
        ("min_history_days = 365", "min_history_days = 90", "min_history_days"),
        ('intrabar_assumption = "STOP_FIRST"', 'intrabar_assumption = "TP_FIRST"', "intrabar"),
        ("[risk]\n", "[risk]\nsurprise = 1\n", "surprise"),
        ("ema_slow = 50", "ema_slow = 250", "ema_fast < ema_slow < ema_trend"),
        ("macd_fast = 12", "macd_fast = 30", "macd_fast"),
        ("swing_right = 3 ", "swing_right = 0 ", "swing_right"),
        ("displacement_min_body_ratio = 0.6", "displacement_min_body_ratio = 1.5", "body_ratio"),
        ("low_volatility_percentile = 20.0", "low_volatility_percentile = 90.0", "below high"),
        ("contraction_ratio = 0.67", "contraction_ratio = 1.2", "contraction_ratio"),
        ("weight_momentum_15m = 0.20", "weight_momentum_15m = 0.25", "sum to exactly 1"),
        (
            "min_correlation_samples = 72\nsupportive",
            "min_correlation_samples = 500\nsupportive",
            "exceeds",
        ),
        ("max_correlation = 0.70", "max_correlation = 1.0", "max_correlation"),
        ("severe_loss_share = 0.66", "severe_loss_share = 0.33", "severe_loss_share"),
        ("min_correlation_samples = 72\nstress", "min_correlation_samples = 200\nstress", "fit in"),
        ("maintenance_margin_pct = 2.0", "maintenance_margin_pct = 20.0", "leaves no room"),
        ("max_stop_to_liquidation = 0.80", "max_stop_to_liquidation = 1.0", "max_stop"),
        ("reject_at = 25.0", "reject_at = 45.0", "reject_at"),
        ("supportive_at = 60.0", "supportive_at = 45.0", "supportive_at"),
    ],
)
def test_invalid_or_contradictory_config_rejected(
    default_toml: str, old: str, new: str, why: str
) -> None:
    assert old in default_toml, f"fixture drift: {old!r} not in default.toml"
    with pytest.raises(ConfigError, match=why):
        parse_config(default_toml.replace(old, new, 1))


def test_malformed_toml_and_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="malformed"):
        parse_config("risk = [")
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_env_var_selects_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default_toml: str
) -> None:
    alt = tmp_path / "alt.toml"
    alt.write_text(default_toml.replace('config_version = "1.0.0"', 'config_version = "1.0.1"'))
    monkeypatch.setenv("BTCBOT_CONFIG", str(alt))
    assert load_config().config.config_version == "1.0.1"


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        (
            'ws_public_url = "wss://stream.bybit.com/v5/public/linear"',
            'ws_public_url = "wss://stream.bybit.com/v5/private"',
            "public linear",
        ),
        (
            'rest_base_url = "https://api.bybit.com"',
            'rest_base_url = "http://api.bybit.com"',
            "rest_base_url",
        ),
        (
            'rest_base_url = "https://api.bybit.com"',
            'rest_base_url = "https://evil.example.com"',
            "rest_base_url",
        ),
        (
            'archive_base_url = "https://public.bybit.com"',
            'archive_base_url = "https://example.org"',
            "archive_base_url",
        ),
        ("ws_ping_interval_seconds = 20.0", "ws_ping_interval_seconds = 45.0", "ping interval"),
        ("rest_max_requests_per_second = 5.0", "rest_max_requests_per_second = 500.0", "rest_max"),
    ],
)
def test_data_endpoints_restricted_to_bybit_public(
    default_toml: str, old: str, new: str, why: str
) -> None:
    assert old in default_toml
    with pytest.raises(ConfigError, match=why):
        parse_config(default_toml.replace(old, new, 1))
