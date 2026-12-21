from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    LiquidityLevel,
    MarketStructure,
    MicrostructureAssessment,
    SwingPoint,
)
from btcbot.contracts.events import NewsEvent

T = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def swing(confirmed_at: datetime) -> SwingPoint:
    return SwingPoint(
        kind="HIGH", price="100", pivot_open_time=T - timedelta(hours=3), confirmed_at=confirmed_at
    )


def test_swing_cannot_confirm_before_its_pivot() -> None:
    with pytest.raises(ValidationError):
        swing(T - timedelta(hours=4))


def test_structure_rejects_lookahead_swing() -> None:
    with pytest.raises(ValidationError, match="lookahead"):
        MarketStructure(
            symbol="BTCUSDT",
            timeframe="60",
            as_of=T,
            swings=(swing(T + timedelta(minutes=1)),),
            trend_bias="NEUTRAL",
        )


def test_structure_accepts_swing_confirmed_at_as_of() -> None:
    s = MarketStructure(
        symbol="BTCUSDT",
        timeframe="60",
        as_of=T,
        swings=(swing(T),),
        trend_bias="NEUTRAL",
    )
    assert len(s.swings) == 1


def liquidity(**over: Any) -> LiquidityLevel:
    base: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "kind": "FAIR_VALUE_GAP",
        "timeframe": "15",
        "price_low": "3000",
        "price_high": "3010",
        "detected_at": T,
        "directional_context": "BULLISH",
        "status": "CONFIRMED",
        "rule_id": "fvg.three_candle.v1",
        "invalidation_rule": "15m close below price_low",
    }
    return LiquidityLevel.model_validate({**base, **over})


def test_liquidity_zone_validity() -> None:
    assert liquidity().is_valid
    inv = liquidity(status="INVALIDATED", invalidated_at=T + timedelta(minutes=15))
    assert not inv.is_valid
    with pytest.raises(ValidationError):
        liquidity(price_low="3020")
    with pytest.raises(ValidationError):
        liquidity(status="INVALIDATED")  # missing invalidated_at
    with pytest.raises(ValidationError):
        liquidity(status="INVALIDATED", invalidated_at=T - timedelta(minutes=1))


def micro(**over: Any) -> MicrostructureAssessment:
    base: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "as_of": T,
        "state": "BALANCED",
        "book_synchronised": True,
        "quality_score": 70,
        "imbalance": 0.1,
        "reasons": ["spread 0.2 bps, depth stable"],
    }
    return MicrostructureAssessment.model_validate({**base, **over})


def test_unsynchronised_book_cannot_claim_pressure() -> None:
    with pytest.raises(ValidationError):
        micro(book_synchronised=False, state="BUY_PRESSURE")
    micro(book_synchronised=False, state="DATA_UNAVAILABLE", quality_score=None)
    with pytest.raises(ValidationError):
        micro(state="DATA_UNAVAILABLE", quality_score=50)
    with pytest.raises(ValidationError):
        micro(imbalance=1.5)


def btc(**over: Any) -> BTCInfluenceAssessment:
    base: dict[str, Any] = {
        "as_of": T,
        "target_symbol": "SOLUSDT",
        "direction_evaluated": "LONG",
        "stance": "SUPPORTIVE",
        "score": 80,
        "requires_additional_confirmation": False,
        "btc_shock_detected": False,
        "reasons": ["BTC 1H HH/HL intact"],
    }
    return BTCInfluenceAssessment.model_validate({**base, **over})


def test_btc_opposition_requires_extra_confirmation() -> None:
    btc()
    with pytest.raises(ValidationError):
        btc(stance="OPPOSING", score=20)
    btc(stance="OPPOSING", score=20, requires_additional_confirmation=True)
    with pytest.raises(ValidationError):
        btc(btc_shock_detected=True)
    with pytest.raises(ValidationError):
        btc(stance="UNAVAILABLE")  # score must be None
    with pytest.raises(ValidationError):
        btc(correlation=0.8)  # no sample size


def test_btc_unavailable_and_rejection_rules() -> None:
    with pytest.raises(ValidationError):
        btc(stance="UNAVAILABLE", score=None)  # missing context needs confirmation
    btc(stance="UNAVAILABLE", score=None, requires_additional_confirmation=True)
    with pytest.raises(ValidationError):
        btc(reject_recommended=True)  # rejection only for adverse stances
    btc(stance="OPPOSING", score=10, requires_additional_confirmation=True, reject_recommended=True)
    with pytest.raises(ValidationError):
        btc(features={"x": float("nan")})


def test_btc_assessment_cannot_size_or_approve() -> None:
    from btcbot.contracts.analysis import BTCInfluenceAssessment

    names = set(BTCInfluenceAssessment.model_fields)
    forbidden = {"size", "quantity", "leverage", "margin", "approved", "approve", "risk_pct"}
    assert not names & forbidden
    words = ("position", "qty", "quantity", "leverage", "approv", "notional", "margin")
    assert not any(w in n for n in names for w in words)


def news(**over: Any) -> NewsEvent:
    base: dict[str, Any] = {
        "event_id": "e1",
        "dedup_key": "fomc-2026-12",
        "source_name": "Federal Reserve",
        "source_url": "https://www.federalreserve.gov/",
        "source_tier": 2,
        "title": "FOMC statement",
        "category": "CENTRAL_BANK",
        "published_at": T,
        "retrieved_at": T,
        "verification_status": "CONFIRMED",
        "reliability": 95,
        "expected_impact": "HIGH",
    }
    return NewsEvent.model_validate({**base, **over})


def test_news_has_no_trade_direction() -> None:
    fields = set(NewsEvent.model_fields)
    assert not fields & {"direction", "action", "signal", "side"}
    with pytest.raises(ValidationError):
        news(direction="LONG")


def test_social_media_needs_corroboration() -> None:
    with pytest.raises(ValidationError):
        news(source_tier=9)
    news(source_tier=9, verification_status="REPORTED_UNVERIFIED")
    news(source_tier=9, corroborating_event_ids=["e7"])


def test_repetition_cannot_corroborate_its_original() -> None:
    with pytest.raises(ValidationError):
        news(original_report_id="e0", corroborating_event_ids=["e0"])


# ------------------------------------------------------ Phase 3: point-in-time views


def _event(**kw: Any) -> Any:
    from btcbot.contracts.analysis import StructureEvent

    base: dict[str, Any] = {
        "type": "BOS",
        "direction": "BULLISH",
        "level": "100",
        "swing_pivot_time": T - timedelta(hours=2),
        "detected_at": T,
        "rule_id": "r",
        "invalidation_rule": "x",
        "invalidation_price": "95",
    }
    return StructureEvent(**(base | kw))


def test_structure_event_validators_and_as_of() -> None:
    with pytest.raises(ValidationError):
        _event(detected_at=T - timedelta(hours=2))  # not after its pivot
    with pytest.raises(ValidationError):
        _event(invalidated_at=T - timedelta(minutes=1))
    e = _event(invalidated_at=T + timedelta(hours=1))
    assert e.as_of(T - timedelta(seconds=1)) is None
    mid = e.as_of(T + timedelta(minutes=30))
    assert mid is not None and mid.invalidated_at is None  # invalidation not yet known
    assert e.as_of(T + timedelta(hours=1)) == e


def test_structure_zone_as_of_and_validity() -> None:
    from btcbot.contracts.analysis import StructureZone

    kw: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "timeframe": "5",
        "kind": "SUPPORT",
        "price_low": "99",
        "price_high": "100",
        "detected_at": T,
        "directional_context": "BULLISH",
        "rule_id": "r",
        "invalidation_rule": "x",
        "touches": 2,
    }
    with pytest.raises(ValidationError):
        StructureZone(**kw, status="INVALIDATED")  # status without a time
    with pytest.raises(ValidationError):
        StructureZone(**kw, status="CONFIRMED", invalidated_at=T + timedelta(hours=1))
    with pytest.raises(ValidationError):
        StructureZone(**(kw | {"touches": 0}), status="CONFIRMED")
    z = StructureZone(**kw, status="INVALIDATED", invalidated_at=T + timedelta(hours=1))
    assert not z.is_valid
    assert z.as_of(T - timedelta(seconds=1)) is None
    early = z.as_of(T + timedelta(minutes=5))
    assert early is not None and early.is_valid and early.invalidated_at is None
    assert z.valid_at(T) and not z.valid_at(T + timedelta(hours=1))
    assert z.as_of(T + timedelta(hours=2)) == z


def test_market_structure_rejects_future_invalidation() -> None:
    e = _event(invalidated_at=T + timedelta(hours=1))
    with pytest.raises(ValidationError, match="lookahead"):
        MarketStructure(
            symbol="BTCUSDT",
            timeframe="5",
            as_of=T + timedelta(minutes=5),
            swings=(),
            events=(e,),
            trend_bias="BULLISH",
        )
