"""The one market view all agents receive: built by code, from closed bars only.

Values are copied from the quantitative modules. Nothing is estimated: what is
missing is listed. Lists become numbered objects, so every value has one path
("timeframes.240.indicators.rsi") that an agent can cite and code can check.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    BTCStance,
    LiquidityLevel,
    MicrostructureAssessment,
    MicrostructureState,
    StructureZone,
)
from btcbot.contracts.committee import MarketSnapshot, canonical_json
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.trading import StrategySignal
from btcbot.core.time import ensure_utc
from btcbot.quant.analysis import Analysis
from btcbot.regime.classifier import classify

_BARS, _SWINGS, _EVENTS, _ZONES, _BARS_BACK = 5, 6, 4, 6, 3
_TRACKED = ("rsi", "macd_hist", "atr_pct", "relative_volume", "bb_bandwidth", "momentum")
#: Always missing in this phase; the Risk Engine checks exposure independently.
_NOT_AVAILABLE = ("portfolio exposure (checked separately by the Risk Engine)",)


@dataclass(frozen=True)
class SnapshotInputs:
    symbol: str
    as_of: datetime
    analyses: Mapping[Timeframe, Analysis]
    btc: Mapping[Direction, BTCInfluenceAssessment] = field(default_factory=dict)
    events: EventRiskAssessment | None = None
    microstructure: MicrostructureAssessment | None = None
    candidates: Sequence[StrategySignal] = ()


def _plain(v: Any) -> Any:
    """JSON values with seven significant digits, lists as numbered objects."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float | Decimal):
        x = float(f"{float(v):.7g}")
        return int(x) if x == int(x) and abs(x) < 1e15 else x
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, Mapping):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return {str(n): _plain(x) for n, x in enumerate(v, 1)}
    return str(v)


def _nearest(zones: Sequence[StructureZone | LiquidityLevel], close: float) -> list[dict[str, Any]]:
    """The valid zones closest to the price; ties broken by the newest detection."""

    def distance(z: StructureZone | LiquidityLevel) -> float:
        lo, hi = float(z.price_low), float(z.price_high)
        gap = lo - close if close < lo else hi - close if close > hi else 0.0
        return gap / close * 100

    ranked = sorted(
        zones,
        key=lambda z: (abs(distance(z)), -z.detected_at.timestamp(), z.kind.value, z.price_low),
    )
    return [
        {
            "kind": z.kind.value,
            "low": z.price_low,
            "high": z.price_high,
            "favours": z.directional_context.value,
            "distance_pct": round(distance(z), 3),
            "status": z.status.value,
            "detected_at": z.detected_at,
            "invalidation_price": z.invalidation_price,
        }
        for z in ranked[:_ZONES]
    ]


def _timeframe(a: Analysis, t: datetime, cfg: AppConfig) -> dict[str, Any] | str:
    """One timeframe, or the reason why it cannot be used."""
    snap = a.as_of(t)
    if snap is None:
        return "no closed bar"
    i, b = snap.index, a.bars
    closed = b.close_time(i)
    if t - closed >= b.timeframe.duration:
        return f"stale: last closed bar ended {closed.isoformat()}"
    reg = classify(a, i, cfg.regime)
    first = i - snap.in_segment_bars + 1  # never reach over a gap
    close = float(b.close[i])
    earlier = a.indicators.at(i - _BARS_BACK) if i - _BARS_BACK >= first else {}
    return {
        "last_bar_closed_at": closed,
        "bars_since_gap": snap.in_segment_bars,
        "close": close,
        "trend": snap.trend.value,
        "regime": (
            {
                "primary": reg.regime.primary.value,
                "secondary": [x.value for x in reg.regime.secondary],
                "reasons": list(reg.regime.reasons),
            }
            if reg.regime
            else {"unavailable": list(reg.reasons)}
        ),
        "indicators": dict(snap.indicators),
        f"indicators_{_BARS_BACK}_bars_earlier": {k: earlier[k] for k in _TRACKED if k in earlier},
        "intraday_high": snap.intraday_high,
        "intraday_low": snap.intraday_low,
        "recent_bars_oldest_first": [
            {
                "open": b.open[k],
                "high": b.high[k],
                "low": b.low[k],
                "close": b.close[k],
                "volume": b.volume[k],
            }
            for k in range(max(first, i - _BARS + 1), i + 1)
        ],
        "swings_oldest_first": [
            {"kind": s.kind.value, "price": s.price, "label": s.label, "at": s.pivot_open_time}
            for s in snap.swings[-_SWINGS:]
        ],
        "valid_structure_events_oldest_first": [
            {
                "type": e.type.value,
                "direction": e.direction.value,
                "level": e.level,
                "detected_at": e.detected_at,
                "invalidation_price": e.invalidation_price,
            }
            for e in snap.events
            if e.invalidated_at is None
        ][-_EVENTS:],
        "nearest_zones": _nearest(snap.active_zones, close),
        "nearest_liquidity": _nearest(snap.active_liquidity, close),
    }


def _candidate(c: StrategySignal) -> dict[str, Any]:
    assert c.entry_price is not None
    assert c.stop_loss is not None
    assert c.risk is not None
    return {
        "strategy_version": c.strategy_version,
        "direction": c.action.value,
        "entry": c.entry_price,
        "stop_loss": c.stop_loss,
        "take_profits": c.take_profits,
        "risk": c.risk.model_dump(mode="json"),
        "invalidation": c.invalidation,
        "evidence": c.evidence,
    }


def _check_inputs(x: SnapshotInputs) -> None:
    """Every input must describe this symbol at this moment."""
    t = x.as_of
    wrong = [f"analysis {tf.value}" for tf, a in x.analyses.items()
             if a.bars.symbol != x.symbol or a.bars.timeframe is not tf]  # fmt: skip
    for d, b in x.btc.items():
        if b.target_symbol != x.symbol or b.as_of != t or b.direction_evaluated is not d:
            wrong.append(f"BTC influence {d.value}")
    if x.events is not None and (x.events.symbol != x.symbol or x.events.as_of != t):
        wrong.append("event risk")
    m = x.microstructure
    if m is not None and (m.symbol != x.symbol or m.as_of != t):
        wrong.append("microstructure")
    if any(c.symbol != x.symbol or c.as_of != t for c in x.candidates):
        wrong.append("strategy candidate")
    if any(c.without for c in x.candidates):
        raise ValueError("a signal with switched-off checks can never be a candidate")
    if wrong:
        raise ValueError(f"not from {x.symbol} at {t.isoformat()}: {', '.join(wrong)}")


def build_snapshot(x: SnapshotInputs, cfg: AppConfig) -> MarketSnapshot:
    x = SnapshotInputs(**{**x.__dict__, "as_of": ensure_utc(x.as_of)})
    _check_inputs(x)
    blockers: list[str] = []
    missing: list[str] = list(_NOT_AVAILABLE)

    c = cfg.timeframes
    frames: dict[str, Any] = {}
    for tf in (c.regime, c.trend, c.setup, c.momentum, c.entry):
        a = x.analyses.get(tf)
        found = _timeframe(a, x.as_of, cfg) if a is not None else "not supplied"
        if isinstance(found, str):
            missing.append(f"timeframe {tf.value}: {found}")
            blockers.append(f"timeframe {tf.value}: {found}")
        else:
            frames[tf.value] = found

    permitted: list[Direction] = []
    for d in Direction:
        b = x.btc.get(d)
        if b is None or b.stance is BTCStance.UNAVAILABLE:
            missing.append(f"BTC influence for {d.value}")
        elif not b.reject_recommended:
            permitted.append(d)
    if not permitted:
        blockers.append("BTC influence leaves no direction open")

    if x.events is None:
        missing.append("event risk")
        blockers.append("event risk not assessed")
    elif not x.events.entries_allowed:
        blockers.append(f"event risk: {x.events.restriction.value}")

    m = x.microstructure
    if m is None or m.state is MicrostructureState.DATA_UNAVAILABLE:
        missing.append("live order book and trade flow")
        blockers.append("no live order book and trade flow")
    elif m.reject_recommended:
        blockers.append(f"microstructure: {m.state.value}, rejection recommended")

    candidates = tuple(
        s
        for s in sorted(x.candidates, key=lambda s: s.strategy_id)
        if s.action is not SignalAction.NO_TRADE and Direction(s.action.value) in permitted
    )
    if not candidates:
        blockers.append("no strategy candidate in a permitted direction")

    payload = _plain(
        {
            "symbol": x.symbol,
            "as_of": x.as_of,
            "timeframes": frames,
            "btc_influence": {
                d.value: b.model_dump(mode="json", exclude={"as_of", "target_symbol"})
                for d, b in x.btc.items()
            },
            "event_risk": None
            if x.events is None
            else x.events.model_dump(mode="json", exclude={"as_of", "symbol"}),
            "microstructure": None
            if m is None
            else m.model_dump(mode="json", exclude={"as_of", "symbol"}),
            "strategy_candidates": {s.strategy_id: _candidate(s) for s in candidates},
            "permitted_directions": [d.value for d in permitted],
            "missing": missing,
        }
    )
    content: dict[str, Any] = {
        "symbol": x.symbol,
        "as_of": x.as_of,
        "payload": canonical_json(payload),
        "permitted": tuple(permitted),
        "blockers": tuple(blockers),
        "candidates": candidates,
    }
    draft = MarketSnapshot.model_construct(snapshot_id="", **content)
    sid = MarketSnapshot.content_id(draft.model_dump(mode="json"))
    return MarketSnapshot(snapshot_id=sid, **content)
