"""Phase 11: the Trade Supervisor. The model answers are written by the tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage, ProviderError
from btcbot.committee.replay import verify
from btcbot.config.loader import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    MicrostructureAssessment,
    RegimeLabel,
)
from btcbot.contracts.committee import (
    AgentRole,
    CallStage,
    CallStatus,
    CommitteeDecision,
    CommitteeOutcome,
    MarketSnapshot,
)
from btcbot.contracts.common import Direction
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.memory import Analogues
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.supervision import ReviewArea, SupervisorReview, SupervisorVerdict
from btcbot.contracts.trading import RiskTier, TradeProposal
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.supervisor import prompts
from btcbot.supervisor.engine import Supervisor
from btcbot.supervisor.rules import RULES, Case, cost_r, examine
from tests.committee_helpers import EVIDENCE, NOW, Room, Scripted, answer, make_snapshot
from tests.memory_helpers import V, review_of
from tests.paper_helpers import proposal
from tests.strategy_helpers import cfg

A = ReviewArea
SECOND = timedelta(seconds=1)
YES = {
    "evidence": EVIDENCE,
    "strongest_objection": "the 15M trend is down",
    "verdict": "APPROVE",
    "reason": "no decisive objection",
}


@lru_cache
def meeting() -> tuple[MarketSnapshot, CommitteeDecision]:
    s = make_snapshot()
    return s, Room().decide(s)


def trade(**over: Any) -> TradeProposal:
    _, d = meeting()
    base: dict[str, Any] = {
        "snapshot_id": d.snapshot_id,
        "committee_decision_id": d.decision_id,
        "committee_score": d.final_score,
        "created_at": NOW,
    }
    return proposal(**{**base, **over})


def analogues(**over: Any) -> Analogues:
    base: dict[str, Any] = {
        "as_of": NOW,
        "strategy_id": "pullback",
        "strategy_version": "0.1.0",
        "direction": "LONG",
        "regime": "BULL_TREND",
        "found": 60,
        "candidates": 200,
        "sufficient": True,
        "average_r": 0.2,
        "low": 0.05,
        "high": 0.4,
        "win_rate": 0.5,
        "limitations": ("synthetic",),
    }
    return Analogues.model_validate({**base, **over})


def btc(**over: Any) -> BTCInfluenceAssessment:
    base: dict[str, Any] = {
        "as_of": NOW,
        "target_symbol": "ETHUSDT",
        "direction_evaluated": "LONG",
        "stance": "SUPPORTIVE",
        "score": 80.0,
        "requires_additional_confirmation": False,
        "btc_shock_detected": False,
        "reasons": ("synthetic",),
    }
    return BTCInfluenceAssessment.model_validate({**base, **over})


def book(**over: Any) -> MicrostructureAssessment:
    base: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "as_of": NOW,
        "state": "BALANCED",
        "book_synchronised": True,
        "est_slippage_bps": 1.0,
        "reasons": ("synthetic",),
    }
    return MicrostructureAssessment.model_validate({**base, **over})


def events(rule: str = "NONE", **over: Any) -> EventRiskAssessment:
    base: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "as_of": NOW,
        "score": 10.0,
        "restriction": rule,
        "reasons": ("synthetic",),
    }
    return EventRiskAssessment.model_validate({**base, **over})


def case(**over: Any) -> Case:
    s, d = meeting()
    base: dict[str, Any] = {
        "proposal": trade(),
        "snapshot": s,
        "decision": d,
        "analogues": analogues(),
        "regime": RegimeLabel.BULL_TREND,
        "btc": btc(),
        "microstructure": book(),
        "events": events(),
        "status": StrategyStatus.APPROVED,
    }
    return Case(**{**base, **over})


class Office:
    """A supervisor with its own database and a clock that stands still."""

    def __init__(self, script: Any = YES, c: AppConfig | None = None, delay: float = 0) -> None:
        self.room = Room()
        self.provider = Scripted(script if callable(script) else lambda _: script, delay)
        self.memory = MemoryRepository(self.room.repo._conn)
        self.cfg = c or cfg()

        async def sleep(_: float) -> None:
            return None

        self.supervisor = Supervisor(
            self.cfg, self.provider, self.room.repo, self.memory, clock=lambda: NOW, sleep=sleep
        )

    def review(self, c: Case | None = None) -> SupervisorReview:
        return asyncio.run(self.supervisor.review(c or case()))


def finding(r: SupervisorReview, area: ReviewArea) -> Any:
    return next(f for f in r.findings if f.area is area)


# ---------------------------------------------------------------- the rules
def test_a_good_trade_is_approved_and_stored() -> None:
    o = Office()
    r = o.review()
    assert (r.verdict, r.least_tier, r.max_slippage_bps) == (V.APPROVE, RiskTier.NORMAL, None)
    assert {f.area for f in r.findings} == set(A)
    assert r.ai_model == "claude-haiku-5-5"
    assert o.memory.review("p1") == r


def _agents(*directions: str) -> CommitteeDecision:
    """The decision with other directions in the revised round. Not a valid decision any
    more, which is the point: the supervisor looks for itself."""
    _, d = meeting()
    revised = tuple(
        a.model_copy(update={"direction": Direction(x)})
        for a, x in zip(d.revised_assessments, directions, strict=True)
    )
    return d.model_copy(update={"revised_assessments": revised})


def _quotes(**over: Any) -> CommitteeDecision:
    _, d = meeting()
    changed = tuple(a.model_copy(update=over) for a in d.revised_assessments)
    return d.model_copy(update={"revised_assessments": changed})


def _faults() -> list[tuple[ReviewArea, SupervisorVerdict | None, dict[str, Any]]]:
    _, d = meeting()
    opposed = {"requires_additional_confirmation": True}
    few = {"found": 5, "sufficient": False, "average_r": None, "win_rate": None,
           "low": None, "high": None}  # fmt: skip
    old = NOW - timedelta(minutes=2)
    late = NOW + SECOND
    return [
        (A.EVIDENCE, V.NO_TRADE, {"decision": None}),
        (A.EVIDENCE, V.NO_TRADE, {"snapshot": None}),
        (A.EVIDENCE, V.REJECT, {"proposal": trade(snapshot_id="other")}),
        (A.EVIDENCE, V.REJECT, {"proposal": trade(committee_decision_id="other")}),
        (A.EVIDENCE, V.REJECT, {"proposal": trade(side="SHORT")}),
        (A.EVIDENCE, V.REJECT, {"proposal": trade(strategy_id="trend")}),
        (A.EVIDENCE, V.REJECT, {"proposal": trade(symbol="SOLUSDT")}),
        (A.EVIDENCE, V.REJECT,
         {"decision": d.model_copy(update={"outcome": CommitteeOutcome.NO_TRADE})}),
        (A.EVIDENCE, V.REJECT, {"decision": d.model_copy(update={"completed_at": late})}),
        (A.EVIDENCE, V.REDUCE_RISK, {"decision": _quotes(rejected_evidence=("x=1: wrong",))}),
        (A.EVIDENCE, V.NO_TRADE, {"decision": _quotes(evidence=())}),
        (A.DISAGREEMENT, V.REJECT, {"decision": d.model_copy(update={"risk_veto": True})}),
        (A.DISAGREEMENT, V.REDUCE_RISK, {"decision": _agents("SHORT", *["LONG"] * 4)}),
        (A.DISAGREEMENT, V.REJECT, {"decision": _agents("SHORT", "SHORT", *["LONG"] * 3)}),
        (A.ANALOGUES, V.NO_TRADE, {"analogues": None}),
        (A.ANALOGUES, V.NO_TRADE, {"analogues": analogues(strategy_version="0.2.0")}),
        (A.ANALOGUES, V.NO_TRADE, {"analogues": analogues(strategy_id="trend")}),
        (A.ANALOGUES, V.NO_TRADE, {"analogues": analogues(direction="SHORT")}),
        (A.ANALOGUES, V.NO_TRADE, {"analogues": analogues(as_of=late)}),
        (A.ANALOGUES, None, {"analogues": analogues(**few)}),
        (A.ANALOGUES, V.REDUCE_RISK, {"analogues": analogues(average_r=-0.1, low=-0.3)}),
        (A.ANALOGUES, V.REJECT, {"analogues": analogues(average_r=-0.3, low=-0.5, high=-0.1)}),
        (A.MARKET, V.NO_TRADE, {"regime": None}),
        (A.MARKET, V.NO_TRADE, {"btc": None}),
        (A.MARKET, V.NO_TRADE, {"btc": btc(as_of=old)}),
        (A.MARKET, V.NO_TRADE, {"btc": btc().model_copy(update={"score": None})}),
        (A.MARKET, V.NO_TRADE, {"btc": btc(target_symbol="SOLUSDT")}),
        (A.MARKET, V.NO_TRADE, {"btc": btc(direction_evaluated="SHORT")}),
        (A.MARKET, V.REDUCE_RISK, {"btc": btc(stance="OPPOSING", **opposed)}),
        (A.MARKET, V.REDUCE_RISK, {"btc": btc(btc_shock_detected=True, **opposed)}),
        (A.MARKET, V.REDUCE_RISK, {"regime": RegimeLabel.EVENT_DRIVEN}),
        (A.MARKET, V.REJECT,
         {"btc": btc(stance="HIGH_RISK", reject_recommended=True, **opposed)}),
        (A.EXECUTION, V.NO_TRADE, {"microstructure": None}),
        (A.EXECUTION, V.NO_TRADE, {"microstructure": book(as_of=old)}),
        (A.EXECUTION, V.NO_TRADE, {"microstructure": book(as_of=late)}),
        (A.EXECUTION, V.NO_TRADE, {"microstructure": book(symbol="SOLUSDT")}),
        (A.EXECUTION, V.NO_TRADE, {"microstructure": book(est_slippage_bps=None)}),
        (A.EXECUTION, V.NO_TRADE,
         {"microstructure": book(state="DATA_UNAVAILABLE", book_synchronised=False)}),
        (A.EXECUTION, V.REJECT,
         {"microstructure": book(state="LIQUIDITY_UNSTABLE", reject_recommended=True)}),
        (A.EXECUTION, V.REDUCE_RISK, {"microstructure": book(state="SELL_PRESSURE")}),
        (A.EXECUTION, V.APPROVE, {"microstructure": book(state="BUY_PRESSURE")}),
        (A.EXECUTION, V.CONDITIONAL_APPROVAL, {"microstructure": book(est_slippage_bps=12.34)}),
        (A.NEWS, V.NO_TRADE, {"events": None}),
        (A.NEWS, V.NO_TRADE, {"events": events(as_of=old)}),
        (A.NEWS, V.NO_TRADE, {"events": events(symbol="SOLUSDT")}),
        (A.NEWS, V.REDUCE_RISK, {"events": events("CAUTION")}),
        (A.NEWS, V.REJECT, {"events": events("BLOCK_NEW_ENTRIES")}),
        (A.NEWS, V.REJECT, {"events": events("NO_TRADE")}),
        (A.VALIDATION, V.REJECT, {"status": None}),
        (A.VALIDATION, V.REJECT, {"status": StrategyStatus.IN_VALIDATION}),
        (A.VALIDATION, V.REJECT, {"proposal": trade(without=("EVENT_RISK",))}),
    ]  # fmt: skip


@pytest.mark.parametrize(("area", "verdict", "over"), _faults())
def test_every_area_is_examined(area: Any, verdict: Any, over: dict[str, Any]) -> None:
    c = case(**over)
    found = {f.area: f.verdict for f in examine(c, cfg(), NOW)}
    assert found[area] is verdict
    r = Office().review(c)
    if verdict is not None:
        assert r.verdict.rank >= verdict.rank
        assert r.verdict.allows or r.verdict in (V.NO_TRADE, V.REJECT)


def test_every_rule_has_its_own_area() -> None:
    good = [f.area for f in examine(case(), cfg(), NOW)]
    assert [*good, A.AI] == list(A)
    assert len(RULES) == len(A) - 1


def test_one_objection_lowers_the_risk_and_two_lower_it_more() -> None:
    one = Office().review(case(events=events("CAUTION")))
    two = Office().review(case(events=events("CAUTION"), regime=RegimeLabel.EVENT_DRIVEN))
    assert (one.verdict, one.least_tier) == (V.REDUCE_RISK, RiskTier.ELEVATED)
    assert (two.verdict, two.least_tier) == (V.REDUCE_RISK, RiskTier.SEVERE)


def test_the_condition_is_the_slippage_that_was_measured() -> None:
    r = Office().review(case(microstructure=book(est_slippage_bps=12.34)))
    assert (r.verdict, r.max_slippage_bps) == (V.CONDITIONAL_APPROVAL, Decimal("12.4"))
    # Entry 100, stop 98: two fees of 0.055% and two times 12.34 basis points, over 2%.
    c = cfg(costs={"taker_fee_pct": "0.055"})
    assert cost_r(trade(), 12.34, c) == pytest.approx((0.0011 + 0.002468) / 0.02)


# ---------------------------------------------------------------- the model
@pytest.mark.parametrize("verdict", ["REDUCE_RISK", "NO_TRADE", "REJECT"])
def test_the_model_can_make_the_verdict_stricter(verdict: str) -> None:
    r = Office({**YES, "verdict": verdict, "evidence": []}).review()
    assert r.verdict is V(verdict)
    assert "no decisive objection" in finding(r, A.AI).reason


def test_the_model_cannot_lift_an_objection_of_the_rules() -> None:
    r = Office().review(case(events=events("CAUTION")))
    assert finding(r, A.AI).verdict is V.APPROVE
    assert r.verdict is V.REDUCE_RISK


@pytest.mark.parametrize("claim", ["CONDITIONAL_APPROVAL", "APPROVE_MORE", "INCREASE_RISK"])
def test_other_verdicts_do_not_exist(claim: str) -> None:
    assert Office({**YES, "verdict": claim}).review().verdict is V.NO_TRADE


def test_more_fields_than_asked_are_refused() -> None:
    assert Office({**YES, "risk_pct": 10}).review().verdict is V.NO_TRADE


def _raises(e: Exception) -> Any:
    def script(_: AiRequest) -> Any:
        raise e

    return script


@pytest.mark.parametrize(
    "script",
    [
        _raises(ProviderError("down")),
        _raises(ProviderError("busy", retryable=True)),
        _raises(RuntimeError("bug")),
        "not json",
        {**YES, "evidence": []},  # approval without a fact
        {**YES, "evidence": [{"ref": "timeframes.240.trend", "value": "BEARISH", "claim": "x"}]},
        {**YES, "evidence": [{"ref": "price.tomorrow", "value": "1", "claim": "x"}]},
        lambda r: AiAnswer(json.dumps(YES), "refusal", r.model, AiUsage(1, 1)),
        lambda r: AiAnswer(json.dumps(YES), "end_turn", "another-model", AiUsage(1, 1)),
    ],
)
def test_no_usable_answer_means_no_trade(script: Any) -> None:
    r = Office(script).review()
    assert r.verdict is V.NO_TRADE
    assert r.ai_model is None


def test_too_late_means_no_trade() -> None:
    o = Office(delay=1, c=cfg(supervisor={"call_timeout_seconds": "0.05"}))
    r = o.review()
    assert r.verdict is V.NO_TRADE
    assert "in time" in finding(r, A.AI).reason
    calls = o.room.repo.calls(meeting()[1].decision_id)
    assert [c.status for c in calls] == [CallStatus.TIMEOUT]
    assert calls[0].cost_usd == calls[0].reserved_usd  # counted in full: the cost is unknown


def test_without_a_provider_there_is_no_trade() -> None:
    o = Office()
    s = Supervisor(
        o.cfg, None, o.room.repo, o.memory, why_no_provider="no login", clock=lambda: NOW
    )
    r = asyncio.run(s.review(case()))
    assert (r.verdict, finding(r, A.AI).reason) == (V.NO_TRADE, "no login")


def test_the_model_is_not_asked_when_the_rules_say_no_or_it_is_off() -> None:
    o = Office()
    assert o.review(case(events=None)).verdict is V.NO_TRADE
    assert o.provider.requests == []
    off = Office(c=cfg(supervisor={"ask_ai": False}))
    r = off.review()
    assert (r.verdict, finding(r, A.AI).verdict, r.ai_model) == (V.APPROVE, None, None)
    assert off.provider.requests == []


def test_the_budget_is_shared_with_the_committee() -> None:
    c = cfg()
    raw = c.model_dump()
    raw["committee"]["ai"]["monthly_budget_usd"] = Decimal("0.0001")
    raw["trial"]["monthly_budget_usd"] = Decimal("0.0001")
    o = Office(c=AppConfig.model_validate(raw))
    assert o.review().verdict is V.NO_TRADE
    assert o.provider.requests == []


def test_the_question_holds_the_case_and_is_kept() -> None:
    o = Office()
    s, d = meeting()
    o.review()
    (q,) = o.provider.requests
    assert s.payload in q.shared
    for text in (
        '"stop_loss":"98"',
        "FINDINGS OF THE RULES",
        '"average_r":0.2',
        "long on a pullback",
    ):
        assert text in q.task
    (call,) = o.room.repo.calls(d.decision_id)
    assert (call.stage, call.role.value) == (CallStage.REVIEW, "TRADE_SUPERVISOR")
    assert [o.room.repo.text(t) for t in call.text_ids] == list(q.texts)


def test_a_review_does_not_disturb_the_replay_of_the_committee() -> None:
    room = Room()
    s = make_snapshot()
    d = room.decide(s)
    memory = MemoryRepository(room.repo._conn)
    p = trade(committee_decision_id=d.decision_id)
    sup = Supervisor(cfg(), Scripted(lambda _: YES), room.repo, memory, clock=lambda: NOW)
    asyncio.run(sup.review(case(proposal=p, decision=d, snapshot=s)))
    assert asyncio.run(verify(room.repo, d.decision_id)).reproduced is True


def test_changed_instructions_need_a_new_version() -> None:
    """Update the hash only together with PROMPT_VERSION."""
    text = "\n".join([prompts.SYSTEM, prompts.TASK, json.dumps(prompts.SCHEMA)])
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    assert (prompts.PROMPT_VERSION, digest) == ("supervisor-1", "d85899adf6c6be2c")


# ------------------------------------------------------------- the contract
def test_a_review_cannot_say_more_than_its_findings() -> None:
    p = trade()
    good = review_of(p, NOW, V.REDUCE_RISK)
    for wrong in (
        {"verdict": "APPROVE"},
        {"least_tier": "NORMAL"},
        {"max_slippage_bps": Decimal(3)},
        {"findings": good.findings[:-1]},
    ):
        with pytest.raises(ValueError):
            SupervisorReview.model_validate({**good.model_dump(), **wrong})
    # There is no way to ask for more: no field for a size, a percentage or a leverage.
    assert not {"quantity", "risk_pct", "leverage", "max_margin"} & set(
        SupervisorReview.model_fields
    )


def test_a_review_is_kept_once_and_unchanged() -> None:
    o = Office()
    r = o.review()
    with pytest.raises(Exception, match="UNIQUE"):
        o.review()
    for sql in (
        "UPDATE supervisor_reviews SET verdict='APPROVE'",
        "DELETE FROM supervisor_reviews",
    ):
        with pytest.raises(Exception, match="append-only"):
            o.room.repo._conn.execute(sql)
    assert o.memory.review("p1") == r


def test_the_review_must_fit_in_the_life_of_a_proposal() -> None:
    raw = load_config().config.model_dump()
    raw["supervisor"]["call_timeout_seconds"] = raw["paper"]["max_proposal_age_seconds"]
    with pytest.raises(ValueError, match="review"):
        AppConfig.model_validate(raw)


def test_the_supervisor_is_not_a_member_of_the_committee() -> None:
    assert "TRADE_SUPERVISOR" not in {r.value for r in AgentRole}


# ------------------------------------------------ the check with the real model
@pytest.mark.parametrize("fails", [None, CallStage.FINAL, CallStage.REVIEW])
def test_the_check_with_the_real_model_asks_every_kind_of_question(
    tmp_path: Path, fails: CallStage | None
) -> None:
    from tests.real_model import SITUATION, check

    payload = json.loads(MarketSnapshot.model_validate_json(SITUATION.read_text()).payload)
    trends = {
        f"timeframes.{t}.trend": payload["timeframes"][t]["trend"] for t in ("15", "30", "240")
    }
    facts = [{"ref": k, "value": v, "claim": "the trend"} for k, v in trends.items()]

    def script(q: AiRequest) -> Any:
        if q.stage is fails:
            return "no JSON"
        if q.stage is CallStage.REVIEW:
            return YES
        if q.stage is CallStage.CHALLENGE:
            return answer(q)
        no: dict[str, Any] = {"direction": "NO_TRADE", "invalidation": None, "evidence": facts}
        if q.stage is CallStage.FINAL:
            no["strategy_id"] = None
        if q.stage is CallStage.INITIAL and q.role is AgentRole.RISK_CONTRARIAN:
            no |= {"veto": True, "veto_reason": "the calendar is unknown"}
        return answer(q, **no)

    ai = Scripted(script)
    out = asyncio.run(check(cfg(), ai, str(tmp_path / "check.sqlite"), case()))
    assert {q.stage for q in ai.requests} == set(CallStage) - {CallStage.TRIAL}
    assert out["passed"] is (fails is None)
    assert out["committee"]["decision"]["final_action"] == "NO_TRADE"
    json.dumps(out, default=str)
