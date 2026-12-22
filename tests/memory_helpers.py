"""Made-up reviews, records and markets for the Phase 11 tests. Nothing here is real."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from pydantic import TypeAdapter

from btcbot.contracts.memory import DecisionRecord, Fact, Outcome, SetupFeatures
from btcbot.contracts.supervision import Finding, ReviewArea, SupervisorReview, SupervisorVerdict
from btcbot.contracts.trading import RiskTier, TradeProposal
from btcbot.memory.alternatives import Prices

D = Decimal
M5 = timedelta(minutes=5)
V = SupervisorVerdict
Row = tuple[float, float, float, float]


def review_of(
    p: TradeProposal, at: datetime, *verdicts: SupervisorVerdict, **over: Any
) -> SupervisorReview:
    """A review whose first findings have these verdicts and whose others approve."""
    areas = list(ReviewArea)
    given = [*verdicts, *[V.APPROVE] * (len(areas) - len(verdicts))]
    base: dict[str, Any] = {
        "review_id": f"review {p.proposal_id}",
        "proposal_id": p.proposal_id,
        "decision_id": p.committee_decision_id,
        "snapshot_id": p.snapshot_id,
        "symbol": p.symbol,
        "direction": p.direction,
        "completed_at": at,
        "findings": tuple(
            Finding(area=a, verdict=v, reason=f"synthetic {a.value}")
            for a, v in zip(areas, given, strict=True)
        ),
        "verdict": max(given, key=lambda v: v.rank),
        "least_tier": RiskTier.ELEVATED if V.REDUCE_RISK in given else RiskTier.NORMAL,
        "max_slippage_bps": D(5) if V.CONDITIONAL_APPROVAL in given else None,
    }
    return SupervisorReview.model_validate({**base, **over})


def record(at: datetime, setup: str = "s1", side: str = "LONG", **over: Any) -> DecisionRecord:
    """Entry 100, stop 98 (or 102), targets at 1.5, 2.5 and 3.5 R."""
    s = 1 if side == "LONG" else -1
    base: dict[str, Any] = {
        "source": "PAPER",
        "subject": f"p {setup}",
        "kind": "TRADE",
        "symbol": "ETHUSDT",
        "as_of": at,
        "strategy_id": "trend",
        "strategy_version": "1.0.0",
        "setup_id": setup,
        "direction": side,
        "entry_price": D(100),
        "stop_loss": D(100 - 2 * s),
        "take_profits": (D(100 + 3 * s), D(100 + 5 * s), D(100 + 7 * s)),
        "features": SetupFeatures(
            regime="BULL_TREND",
            trend_4h="BULLISH",
            rsi=55,
            relative_volume=1.5,
            atr_pct=0.01,
            btc_score=70,
            room_r=3,
            stop_atr=1,
        ),
        "facts": (Fact(name="proposal", as_of=at, payload="{}"),),
        "code_version": "test",
        "config_fingerprint": "test",
        **over,
    }
    if base["kind"] == "REJECTED":
        base = {"stopped_by": "RISK_ENGINE", "reasons": ("synthetic",), **base}
    # ``build`` wants typed values: let the contract convert each field first.
    typed = {k: _typed(k, v) for k, v in base.items()}
    return DecisionRecord.build(**typed)


def _typed(name: str, value: Any) -> Any:
    f = DecisionRecord.model_fields[name]
    kind: Any = Annotated[f.annotation, *f.metadata] if f.metadata else f.annotation
    return TypeAdapter(kind).validate_python(value)


def result(r: DecisionRecord, net_r: float, after: timedelta = M5, **over: Any) -> Outcome:
    base: dict[str, Any] = {
        "record_id": r.record_id,
        "alternative": "AS_SIGNALLED",
        "known_at": r.as_of + after,
        "filled": True,
        "net_r": D(str(net_r)),
        "detail": "synthetic",
    }
    return Outcome.model_validate({**base, **over})


class Path:
    """5M candles of ETH from a start: the given rows, then flat at the last close."""

    def __init__(self, start: datetime, rows: list[Row], end: datetime | None = None) -> None:
        self.start, self.rows = start, rows
        self.end = end or start + timedelta(days=3)
        self.asked: list[datetime] = []
        self.gap: datetime | None = None

    def bar(self, symbol: str, t: datetime) -> Prices | None:
        self.asked.append(t)
        i = (t - self.start) // M5
        if i < 0 or t + M5 > self.end or t == self.gap:
            return None
        last = self.rows[-1][3]
        row = self.rows[i] if i < len(self.rows) else (last, last, last, last)
        o, h, lo, c = (D(str(x)) for x in row)
        return o, h, lo, c, D(1000)

    def funding(self, symbol: str) -> dict[datetime, Decimal]:
        return {}
