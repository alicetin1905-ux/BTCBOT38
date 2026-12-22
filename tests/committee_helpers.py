"""Scripted AI provider and hand-made snapshots for the Phase 7 tests (test-only).

Nothing here is an AI: the answers are written by the tests. The committee cannot
use this provider outside the tests, because it does not exist in ``src``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from btcbot.committee.engine import Committee
from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage
from btcbot.config.loader import load_config
from btcbot.config.models import CommitteeConfig
from btcbot.contracts.committee import (
    AgentRole,
    CallStage,
    CommitteeDecision,
    MarketSnapshot,
    canonical_json,
)
from btcbot.contracts.common import Direction
from btcbot.contracts.trading import StrategySignal
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
R, S = AgentRole, CallStage
MODEL = "claude-haiku-5-5"
PAYLOAD = {
    "symbol": "ETHUSDT",
    "timeframes": {
        "240": {"trend": "BULLISH", "indicators": {"rsi": 61.234, "macd_hist": 0.0042}},
        "15": {"trend": "BEARISH", "close": 3012.55, "intraday_low": None},
    },
}
EVIDENCE = [
    {"ref": "timeframes.240.trend", "value": "BULLISH", "claim": "the 4H trend is up"},
    {"ref": "timeframes.240.indicators.rsi", "value": "61.2", "claim": "momentum is positive"},
]
Script = Callable[[AiRequest], Any]


def ai_cfg(**over: Any) -> CommitteeConfig:
    """The default settings with changed [committee.ai] values, validated again."""
    raw = load_config().config.committee.model_dump()
    return CommitteeConfig.model_validate({**raw, "ai": {**raw["ai"], **over}})


def signal(action: str = "LONG", strategy: str = "pullback", **over: Any) -> StrategySignal:
    long = action == "LONG"
    base: dict[str, Any] = {
        "strategy_id": strategy,
        "strategy_version": "0.1.0",
        "symbol": "ETHUSDT",
        "as_of": NOW,
        "snapshot_id": "data-1",
        "action": action,
        "regime": "BULL_TREND",
        "entry_price": Decimal(3000),
        "stop_loss": Decimal(2970 if long else 3030),
        "take_profits": (Decimal(3045 if long else 2955),),
        "invalidation": "close beyond the stop",
        "setup_id": "synthetic-1",
        "risk": {
            "stop_distance": Decimal(30),
            "stop_distance_pct": 1.0,
            "stop_distance_atr": 1.5,
            "round_trip_cost_bps": 15.0,
            "round_trip_cost_r": 0.15,
            "reward_to_risk": (1.5,),
        },
        "evidence": ("synthetic",),
    }
    return StrategySignal.model_validate({**base, **over})


def make_snapshot(**over: Any) -> MarketSnapshot:
    content: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "as_of": NOW - timedelta(seconds=10),
        "payload": canonical_json(PAYLOAD),
        "permitted": (Direction.LONG, Direction.SHORT),
        "blockers": (),
        "candidates": (signal(as_of=NOW - timedelta(seconds=10)),),
        **over,
    }
    draft = MarketSnapshot.model_construct(snapshot_id="", **content)
    sid = MarketSnapshot.content_id(draft.model_dump(mode="json"))
    return MarketSnapshot(snapshot_id=sid, **content)


def answer(request: AiRequest, **over: Any) -> dict[str, Any]:
    """A well-formed answer: LONG 85 from everyone, one challenge each."""
    if request.stage is S.CHALLENGE:
        to = next(r for r in R if r is not request.role)
        base: dict[str, Any] = {
            "challenges": [
                {
                    "to_role": to.value,
                    "argument": f"{request.role.value} objects",
                    "evidence": [
                        {"ref": "timeframes.15.trend", "value": "BEARISH", "claim": "15M is down"}
                    ],
                }
            ]
        }
        return {**base, **over}
    base = {
        "direction": "LONG",
        "score": 85,
        "confidence": 60,
        "evidence": EVIDENCE,
        "contradictions": ["the 15M trend is down"],
        "missing_data": [],
        "invalidation": "4H close below 2970",
        "recommendation": "long on a pullback",
    }
    if request.stage is S.FINAL:
        base |= {"strategy_id": "pullback", "unresolved": []}
    elif request.role is R.RISK_CONTRARIAN:
        base |= {"veto": False, "veto_reason": None}
    return {**base, **over}


class Scripted:
    """Answers from ``script``; every request is kept for inspection.

    The script returns a dict (sent as JSON), a string (sent as is), an
    ``AiAnswer``, or raises.
    """

    name = "scripted"

    def __init__(self, script: Script = answer, delay: float = 0.0) -> None:
        self.script = script
        self.delay = delay
        self.requests: list[AiRequest] = []
        self.active = 0
        self.peak = 0

    async def complete(self, request: AiRequest) -> AiAnswer:
        self.requests.append(request)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            out = self.script(request)
        finally:
            self.active -= 1
        if isinstance(out, AiAnswer):
            return out
        text = out if isinstance(out, str) else json.dumps(out)
        return AiAnswer(text, "end_turn", request.model, AiUsage(1000, 500, 200, 100), "req_1")

    def of(self, stage: CallStage) -> list[AiRequest]:
        return [r for r in self.requests if r.stage is stage]


class Room:
    """A committee with its own empty database and a clock that stands still."""

    def __init__(self, script: Script = answer, delay: float = 0.0, **ai: Any) -> None:
        self.provider = Scripted(script, delay)
        self.repo = CommitteeRepository(connect(":memory:"))
        self.now = NOW
        self.waits: list[float] = []

        async def sleep(s: float) -> None:
            self.waits.append(s)

        self.committee = Committee(ai_cfg(**ai), self.provider, self.repo, lambda: self.now, sleep)

    def decide(self, snapshot: MarketSnapshot | None = None, **kw: Any) -> CommitteeDecision:
        return asyncio.run(self.committee.decide(snapshot or make_snapshot(), **kw))


def by(spec: dict[tuple[CallStage, AgentRole], dict[str, Any]]) -> Script:
    """The standard answer, changed for some (stage, role) pairs."""
    return lambda r: answer(r, **spec.get((r.stage, AgentRole(r.role)), {}))
