"""Phase 7 acceptance tests (spec §39) with scripted answers; no AI is called."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import ValidationError

from btcbot.committee import prompts
from btcbot.committee.__main__ import main
from btcbot.committee.anthropic_provider import AnthropicProvider
from btcbot.committee.engine import FULL_MEETING_CALLS, Committee
from btcbot.committee.gather import gather
from btcbot.committee.provider import (
    AiAnswer,
    AiRequest,
    AiUsage,
    ProviderError,
    cost_of,
    worst_cost,
)
from btcbot.committee.replay import verify
from btcbot.committee.replies import Evidence, check_evidence, leaves, same_value
from btcbot.committee.snapshot import SnapshotInputs, build_snapshot
from btcbot.config.loader import ConfigError, load_config, parse_config
from btcbot.contracts.analysis import BTCInfluenceAssessment, MicrostructureAssessment
from btcbot.contracts.committee import (
    AiCall,
    CallStatus,
    CommitteeDecision,
    CommitteeOutcome,
    MarketSnapshot,
)
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.data.resample import resample
from btcbot.quant.analysis import analyse
from btcbot.quant.series import Bars
from btcbot.storage.committee_repo import BudgetExceededError, CommitteeRepository, text_id
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from tests.committee_helpers import (
    EVIDENCE,
    MODEL,
    NOW,
    R,
    Room,
    S,
    ai_cfg,
    answer,
    by,
    make_snapshot,
    signal,
)
from tests.quant_helpers import random_walk

O = CommitteeOutcome  # noqa: E741
NO = {"direction": "NO_TRADE", "invalidation": None}


# ------------------------------------------------- the complete meeting
def test_full_meeting_reaches_a_candidate() -> None:
    room = Room()
    d = room.decide()
    assert (d.outcome, d.final_action, d.final_score) == (O.CANDIDATE, SignalAction.LONG, 85.0)
    assert d.strategy_id == "pullback"
    assert d.high_quality
    assert len(room.provider.requests) == FULL_MEETING_CALLS == 15
    assert [len(room.provider.of(s)) for s in (S.INITIAL, S.CHALLENGE, S.REVISED, S.FINAL)] == [
        5, 5, 4, 1,
    ]  # fmt: skip
    assert len(d.initial_assessments) == len(d.revised_assessments) == len(d.debate) == 5
    calls = room.repo.calls(d.decision_id)
    assert all(c.status is CallStatus.OK and c.raw_text for c in calls)
    assert d.cost_usd == sum(c.cost_usd or 0 for c in calls) == room.repo.spent("2026-12")


# -------------------------------------------- 1. independent execution
def test_first_round_is_independent_and_parallel() -> None:
    marks = {r: f"private thought of {r.value}" for r in R}
    room = Room(lambda q: answer(q, **({} if q.stage is S.CHALLENGE
                else {"recommendation": marks[R(q.role)]})), delay=0.01)  # fmt: skip
    room.decide()
    first = room.provider.of(S.INITIAL)
    assert {q.role for q in first} == set(R)
    assert len({q.task for q in first}) == 5
    for q in first:
        assert not any(m in q.system + q.shared + q.task for m in marks.values())
    assert room.provider.peak == 5
    # From the second round on, everyone sees everyone's first assessment.
    for q in room.provider.of(S.CHALLENGE):
        assert all(m in q.task for m in marks.values())


def test_every_agent_gets_the_same_snapshot_and_no_tools() -> None:
    room, snap = Room(), make_snapshot()
    room.decide(snap)
    assert {q.shared for q in room.provider.requests} == {f"SNAPSHOT (JSON):\n{snap.payload}"}
    assert len({q.system for q in room.provider.requests}) == 1
    assert not any("tool" in f for f in AiRequest.__dataclass_fields__)


# ------------------------------------------------ 2. invalid AI outputs
BAD: dict[str, Any] = {
    "no JSON": "I would go long here.",
    "cut JSON": '{"direction": "LONG"',
    "empty": "",
    "a list": [],
    "unknown direction": {"direction": "BUY"},
    "score too high": {"score": 101},
    "score as text": {"score": "85"},
    "fractional score": {"score": 85.5},
    "extra field": {"leverage": 5},
    "no evidence": {"evidence": []},
    "invented value": {"evidence": [{**e, "value": "99"} for e in EVIDENCE]},
    "invented path": {"evidence": [{**e, "ref": "news.etf"} for e in EVIDENCE]},
    "one fact twice": {"evidence": [EVIDENCE[0], EVIDENCE[0]]},
    "no invalidation": {"invalidation": None},
    "empty recommendation": {"recommendation": ""},
    "veto by the wrong agent": {"veto": True},
}


@pytest.mark.parametrize("name", BAD)
@pytest.mark.parametrize("stage", [S.INITIAL, S.REVISED])
def test_invalid_output_is_never_used_or_repaired(name: str, stage: Any) -> None:
    bad = BAD[name]

    def script(q: AiRequest) -> Any:
        if (q.stage, q.role) != (stage, R.TREND):
            return answer(q)
        return answer(q, **bad) if isinstance(bad, dict) else bad

    room = Room(script)
    d = room.decide()
    assert (d.outcome, d.final_action) == (O.INCOMPLETE, SignalAction.NO_TRADE)
    assert d.missing_agents == (R.TREND,)
    assert d.final_score is None
    mine = [c for c in room.repo.calls(d.decision_id) if c.status is not CallStatus.OK]
    assert [(c.status, c.attempt) for c in mine] == [(CallStatus.INVALID, 1), (CallStatus.INVALID, 2)]  # fmt: skip  # noqa: E501
    assert all(c.raw_text is not None and c.detail for c in mine)  # kept for audit
    group = d.initial_assessments if stage is S.INITIAL else d.revised_assessments
    assert R.TREND not in {a.agent_role for a in group}


def test_a_second_attempt_may_succeed() -> None:
    seen: list[AiRequest] = []

    def script(q: AiRequest) -> Any:
        if (q.stage, q.role) == (S.INITIAL, R.TREND):
            seen.append(q)
            if len(seen) == 1:
                return "nonsense"
        return answer(q)

    d = Room(script).decide()
    assert d.outcome is O.CANDIDATE
    assert seen[0] == seen[1]  # the same question, not a hint about the wanted answer


@pytest.mark.parametrize(
    ("reason", "status", "attempts"),
    [
        ("max_tokens", CallStatus.TRUNCATED, 2),
        ("refusal", CallStatus.REFUSED, 1),
        ("schema_enforcement_failed", CallStatus.INVALID, 2),
        ("tool_use", CallStatus.INVALID, 2),
        (None, CallStatus.INVALID, 2),
    ],
)
def test_only_a_finished_answer_counts(reason: str, status: CallStatus, attempts: int) -> None:
    def script(q: AiRequest) -> Any:
        if (q.stage, q.role) == (S.INITIAL, R.TREND):
            return AiAnswer(json.dumps(answer(q)), reason, q.model, AiUsage(10, 10))
        return answer(q)

    room = Room(script)
    d = room.decide()
    assert d.outcome is O.INCOMPLETE
    bad = [c.status for c in room.repo.calls(d.decision_id) if c.status is not CallStatus.OK]
    assert bad == [status] * attempts


def test_another_model_than_ordered_is_not_accepted() -> None:
    room = Room(lambda q: AiAnswer(json.dumps(answer(q)), "end_turn", "other", AiUsage(1, 1)))
    d = room.decide()
    assert d.outcome is O.INCOMPLETE
    assert "answered by other" in d.rationale


def test_unmatched_evidence_is_shown_but_does_not_count() -> None:
    fake = {"ref": "timeframes.240.indicators.rsi", "value": "80", "claim": "overbought"}
    d = Room(by({(S.INITIAL, R.TREND): {"evidence": [*EVIDENCE, fake]}})).decide()
    trend = d.initial_assessments[0]
    assert len(trend.evidence) == 2
    assert trend.evidence[1] == "timeframes.240.indicators.rsi=61.234: momentum is positive"
    assert trend.rejected_evidence == (
        "timeframes.240.indicators.rsi=80: the snapshot says 61.234 (overbought)",
    )


@pytest.mark.parametrize(
    ("actual", "quoted", "ok"),
    [
        (61.234, "61.234", True), (61.234, "61.2", True), (61.234, "61", True),
        (61.234, "61.3", False), (61.234, "60", False), (61.234, "62", False),
        (0.0042, "0", False), (0.0042, "0.004", False), (0.0042, "0.0042", True),
        (-0.5, "0.5", False), (101234.5, "101,234.5", True), (101234.5, "100000", False),
        (3.2, "3.2%", True), (5, "5.0", True), (1e6, "1E+6", True), (900000, "1E+6", False),
        ("BULLISH", "bullish", True), ("BULLISH", "BULL", False), (None, "null", True),
        (None, "0", False), (True, "true", True), (True, "1", False), (1, "true", False),
        (5, "NaN", False), (5, "Infinity", False), (5, "", False),
    ],
)  # fmt: skip
def test_quoted_values(actual: Any, quoted: str, ok: bool) -> None:
    assert same_value(actual, quoted) is ok


def test_evidence_must_point_at_a_single_value() -> None:
    known = leaves('{"a":{"b":1,"c":{"1":"x"}}}')
    assert known == {"a.b": 1, "a.c.1": "x"}
    good, bad = check_evidence([Evidence(ref="a.c", value="x", claim="c")], known)
    assert not good
    assert len(bad) == 1


# ------------------------------------------- 3. missing agent responses
@pytest.mark.parametrize("role", list(R))
@pytest.mark.parametrize("stage", [s for s in S if s not in (S.REVIEW, S.TRIAL)])
def test_any_missing_answer_means_no_trade(stage: Any, role: Any) -> None:
    def script(q: AiRequest) -> Any:
        if (q.stage, q.role) == (stage, role):
            raise ProviderError("HTTP 400: broken", charged=False)
        return answer(q)

    room = Room(script)
    d = room.decide()
    if (stage is S.REVISED and role is R.HEAD_TRADER) or (
        stage is S.FINAL and role is not R.HEAD_TRADER
    ):
        assert d.outcome is O.CANDIDATE  # that question does not exist
        return
    assert (d.outcome, d.final_action) == (O.INCOMPLETE, SignalAction.NO_TRADE)
    assert d.missing_agents == (role,)
    later = list(S)[list(S).index(stage) + 1 :]
    assert not [q for q in room.provider.requests if q.stage in later]  # no money wasted


def test_provider_faults_never_escape() -> None:
    def script(q: AiRequest) -> Any:
        raise RuntimeError("bug in a library")

    d = Room(script).decide()
    assert (d.outcome, d.final_action) == (O.INCOMPLETE, SignalAction.NO_TRADE)
    assert set(d.missing_agents) == set(R)


def test_retry_waits_as_asked_but_not_forever() -> None:
    def script(wait: float) -> Any:
        def run(q: AiRequest) -> Any:
            raise ProviderError("HTTP 429", retryable=True, charged=False, wait_seconds=wait)

        return run

    room = Room(script(7))
    room.decide()
    assert room.waits == [7.0] * 5
    assert len(room.provider.requests) == 10
    room = Room(script(3600))
    room.decide()
    assert room.waits == []
    assert len(room.provider.requests) == 5
    assert room.repo.spent("2026-12") == 0


def test_slow_answers_and_the_meeting_deadline() -> None:
    room = Room(delay=5, call_timeout_seconds=Decimal("0.02"), max_attempts=1)
    d = room.decide()
    assert d.outcome is O.INCOMPLETE
    calls = room.repo.calls(d.decision_id)
    assert {c.status for c in calls} == {CallStatus.TIMEOUT}
    assert all(c.cost_usd == c.reserved_usd for c in calls)  # may have been billed

    room = Room(delay=5, call_timeout_seconds=Decimal("0.05"),
                decision_timeout_seconds=Decimal("0.05"), max_concurrent_calls=2)  # fmt: skip
    room.committee.cfg = room.committee.cfg.model_copy(
        update={"ai": room.committee.cfg.ai.model_copy(update={"call_timeout_seconds": Decimal(9)})}
    )
    d = room.decide()
    assert (d.outcome, d.final_action) == (O.UNAVAILABLE, SignalAction.NO_TRADE)
    calls = room.repo.calls(d.decision_id)
    assert len(calls) == 2
    assert {c.status for c in calls} == {CallStatus.TIMEOUT}


# ------------------------------------------ 4. contradictory assessments
def test_contradiction_is_kept_and_never_averaged_into_a_trade() -> None:
    d = Room(by({(S.REVISED, R.TREND): {"direction": "SHORT", "score": 95}})).decide()
    # 85 x (1 - 0.25): the SHORT view gives no support to LONG, however sure it is.
    assert d.final_score == pytest.approx(63.75)
    assert d.component_scores["trend"] == 0
    assert (d.outcome, d.final_action) == (O.BELOW_THRESHOLD, SignalAction.NO_TRADE)
    assert d.recommended_action is SignalAction.LONG
    assert d.disagreements == (
        "directions differ: TREND SHORT 95, LIQUIDITY_SMC LONG 85, MOMENTUM_VOLUME LONG 85,"
        " RISK_CONTRARIAN LONG 85, HEAD_TRADER LONG 85",
        "TREND changed from LONG to SHORT after the debate",
    )


def test_head_trader_disagreements_and_both_views_are_kept() -> None:
    d = Room(
        by(
            {
                (S.INITIAL, R.TREND): NO,
                (S.FINAL, R.HEAD_TRADER): {"unresolved": ["15M against 4H"]},
            }
        )
    ).decide()
    assert d.initial_assessments[0].direction is SignalAction.NO_TRADE
    assert d.revised_assessments[0].direction is SignalAction.LONG
    assert d.disagreements == (
        "TREND changed from NO_TRADE to LONG after the debate",
        "HEAD_TRADER: 15M against 4H",
    )


def test_unanimous_no_trade_ends_after_the_first_round() -> None:
    room = Room(lambda q: answer(q, **NO))
    d = room.decide()
    assert (d.outcome, d.rationale) == (O.NO_TRADE, "all agents prefer no trade")
    assert len(room.provider.requests) == 5


def test_an_empty_debate_is_allowed() -> None:
    d = Room(lambda q: answer(q, challenges=[]) if q.stage is S.CHALLENGE else answer(q)).decide()
    assert d.debate == ()
    assert d.outcome is O.CANDIDATE


def test_nobody_challenges_himself() -> None:
    def script(q: AiRequest) -> Any:
        a = answer(q)
        if (q.stage, q.role) == (S.CHALLENGE, R.TREND):
            a["challenges"][0]["to_role"] = "TREND"
        return a

    assert Room(script).decide().missing_agents == (R.TREND,)


@pytest.mark.parametrize(("score", "outcome", "high"), [
    (74, O.BELOW_THRESHOLD, False), (75, O.CANDIDATE, False),
    (84, O.CANDIDATE, False), (85, O.CANDIDATE, True),
])  # fmt: skip
def test_thresholds(score: int, outcome: O, high: bool) -> None:
    d = Room(lambda q: answer(q, **({} if q.stage is S.CHALLENGE else {"score": score}))).decide()
    assert (d.outcome, d.high_quality, d.final_score) == (outcome, high, score)


def test_weights_per_agent() -> None:
    points = {R.TREND: 100, R.LIQUIDITY_SMC: 90, R.MOMENTUM_VOLUME: 80, R.RISK_CONTRARIAN: 60,
              R.HEAD_TRADER: 70}  # fmt: skip
    d = Room(
        lambda q: answer(q, **({} if q.stage is S.CHALLENGE else {"score": points[R(q.role)]}))
    ).decide()
    # 25 + 22.5 + 16 + 10.5 (head, 15%) + 9 (risk, 15%)
    assert d.final_score == pytest.approx(83.0)


# ---------------------------------------------------------- 5. risk veto
@pytest.mark.parametrize(("stage", "requests"), [(S.INITIAL, 5), (S.REVISED, 14)])
def test_veto_is_final(stage: Any, requests: int) -> None:
    room = Room(by({(stage, R.RISK_CONTRARIAN): {"veto": True, "veto_reason": "CPI in 5 min"}}))
    d = room.decide()
    assert (d.outcome, d.final_action, d.risk_veto) == (O.VETOED, SignalAction.NO_TRADE, True)
    assert d.rationale == "risk veto: CPI in 5 min"
    assert len(room.provider.requests) == requests  # nobody is asked to overrule it


@pytest.mark.parametrize("why", ["veto", "unanimous"])
def test_a_rehearsal_holds_every_round_and_never_trades(why: str) -> None:
    veto = {(S.INITIAL, R.RISK_CONTRARIAN): {"veto": True, "veto_reason": "CPI in 5 min"}}
    script = by(veto if why == "veto" else {(S.INITIAL, r): NO for r in R})
    short, room = Room(script), Room(script)
    short.decide(research=True)
    assert {q.stage for q in short.provider.requests} == {S.INITIAL}
    d = room.decide(rehearse=True)
    assert [len(room.provider.of(s)) for s in (S.INITIAL, S.CHALLENGE, S.REVISED, S.FINAL)] == [
        5, 5, 4, 1,
    ]  # fmt: skip
    assert (d.research, d.final_action) == (True, SignalAction.NO_TRADE)
    assert d.outcome is (O.VETOED if why == "veto" else O.BLOCKED)
    assert asyncio.run(verify(room.repo, d.decision_id)).reproduced is True


def test_a_veto_needs_a_reason() -> None:
    d = Room(by({(S.INITIAL, R.RISK_CONTRARIAN): {"veto": True}})).decide()
    assert d.outcome is O.INCOMPLETE


def test_only_the_risk_analyst_is_offered_a_veto() -> None:
    room = Room()
    room.decide()
    offered = {
        (q.stage, q.role) for q in room.provider.requests if "veto" in q.schema["properties"]
    }
    assert offered == {(S.INITIAL, R.RISK_CONTRARIAN), (S.REVISED, R.RISK_CONTRARIAN)}


# ------------------------------------------- 6. Head Trader restrictions
@pytest.mark.parametrize(
    ("choice", "why"),
    [
        ({"strategy_id": "my-own-idea"}, "not a LONG candidate"),
        ({"strategy_id": None}, "without a strategy"),
        ({"direction": "SHORT"}, "not a permitted direction"),
        ({**NO}, "NO_TRADE with a selected strategy"),
        ({"final_score": 99}, "Extra inputs"),
        ({"veto": False}, "Extra inputs"),
        ({"leverage": 5}, "Extra inputs"),
    ],
)
def test_head_trader_cannot_leave_his_mandate(choice: dict[str, Any], why: str) -> None:
    d = Room(by({(S.FINAL, R.HEAD_TRADER): choice})).decide(
        make_snapshot(permitted=(Direction.LONG,))
    )
    assert (d.outcome, d.final_action) == (O.INCOMPLETE, SignalAction.NO_TRADE)
    assert why in d.rationale


def test_head_trader_direction_must_match_the_strategy() -> None:
    d = Room(by({(S.FINAL, R.HEAD_TRADER): {"direction": "SHORT"}})).decide()
    assert "pullback is not a SHORT candidate" in d.rationale


def test_head_trader_alone_cannot_carry_a_trade() -> None:
    def script(q: AiRequest) -> Any:
        if q.stage in (S.INITIAL, S.CHALLENGE):
            return answer(q)
        return answer(q, score=100) if q.role is R.HEAD_TRADER else answer(q, **NO)

    d = Room(script).decide()
    assert (d.outcome, d.final_score) == (O.BELOW_THRESHOLD, 15.0)


def test_head_trader_may_decline() -> None:
    d = Room(by({(S.FINAL, R.HEAD_TRADER): {**NO, "strategy_id": None}})).decide()
    assert (d.outcome, d.final_score) == (O.NO_TRADE, None)


def test_final_answer_format_offers_only_what_is_permitted() -> None:
    snap = make_snapshot(permitted=(Direction.LONG,))
    p = prompts.answer_schema(S.FINAL, R.HEAD_TRADER, snap)["properties"]
    assert p["direction"]["enum"] == ["LONG", "NO_TRADE"]
    assert p["strategy_id"]["anyOf"][0]["enum"] == ["pullback"]


def test_contract_refuses_a_trade_that_skips_a_rule() -> None:
    """Even a faulty engine cannot store a trade against the rules."""
    good = Room().decide().model_dump()
    CommitteeDecision.model_validate(good)
    initial, revised = good["initial_assessments"], good["revised_assessments"]
    for change in (
        {"missing_agents": ("TREND",)},
        {"blockers": ("event",)},
        {"research": True},
        {"strategy_id": None},
        {"reject_below": 90.0},
        {"final_score": 99.0},
        {"component_scores": {**good["component_scores"], "trend": 90.0}},
        {"outcome": "BELOW_THRESHOLD"},
        {"final_action": "SHORT"},
        {"initial_assessments": initial[1:]},
        {"initial_assessments": [{**initial[0], "as_of": NOW}, *initial[1:]]},
        {"revised_assessments": revised[:4]},
        {"revised_assessments": [{**revised[0], "direction": "SHORT"}, *revised[1:]]},
    ):
        with pytest.raises(ValidationError):
            CommitteeDecision.model_validate({**good, **change})


# --------------------------------- filters before AI, limits and budget
@pytest.mark.parametrize("over", [{"blockers": ("event risk",)}, {"as_of": NOW - timedelta(minutes=5), "candidates": ()}])  # fmt: skip  # noqa: E501
def test_blocked_or_old_snapshots_cost_nothing(over: dict[str, Any]) -> None:
    room = Room()
    d = room.decide(make_snapshot(**over))
    assert (d.outcome, d.final_action) == (O.BLOCKED, SignalAction.NO_TRADE)
    assert d.blockers
    assert not room.provider.requests


def test_research_studies_a_blocked_snapshot_but_never_trades() -> None:
    room = Room()
    d = room.decide(make_snapshot(blockers=("event risk",)), research=True)
    assert (d.outcome, d.final_action) == (O.BLOCKED, SignalAction.NO_TRADE)
    assert (d.recommended_action, d.final_score) == (SignalAction.LONG, 85.0)
    d = Room().decide(research=True)  # nothing else in the way
    assert (d.final_action, d.blockers) == (SignalAction.NO_TRADE, ("research mode",))


def test_a_snapshot_from_the_future_is_refused() -> None:
    with pytest.raises(ValueError, match="future"):
        Room().decide(make_snapshot(as_of=NOW + timedelta(seconds=1)))


def test_no_key_means_no_committee() -> None:
    room = Room()
    room.committee.provider = None
    d = room.decide()
    assert (d.outcome, d.final_action) == (O.UNAVAILABLE, SignalAction.NO_TRADE)
    assert d.rationale == "no AI provider: not set up"


def test_daily_maximum_and_pause_per_symbol() -> None:
    room = Room(max_decisions_per_day=2, min_minutes_between_decisions=15)

    def again(minutes: int) -> CommitteeDecision:
        room.now = NOW + timedelta(minutes=minutes)
        return room.decide(make_snapshot(as_of=room.now, candidates=(signal(as_of=room.now),)))

    assert again(0).outcome is O.CANDIDATE
    assert "less than 0:15:00 ago" in again(14).rationale
    assert again(15).outcome is O.CANDIDATE
    assert "daily maximum of 2" in again(60).rationale
    assert again(12 * 60).outcome is O.CANDIDATE  # a new UTC day


def _spend(repo: CommitteeRepository, usd: str, at: Any = NOW, settle: bool = True) -> None:
    call = AiCall(
        call_id=f"c-{usd}-{at}", decision_id="old", snapshot_id="s", symbol="BTCUSDT",
        stage=S.INITIAL, role=R.TREND, attempt=1, provider="scripted", model_id=MODEL,
        prompt_version="x", request_id="r", text_ids=(), started_at=at,
        reserved_usd=Decimal(usd),
    )  # fmt: skip
    repo.reserve(call, (), Decimal(20))
    if settle:
        repo.settle(AiCall.model_validate(
            {**call.model_dump(), "status": "OK", "cost_usd": Decimal(usd), "finished_at": at}
        ))  # fmt: skip


@pytest.mark.parametrize("settle", [True, False])
def test_spent_budget_stops_the_committee(settle: bool) -> None:
    room = Room()
    _spend(room.repo, "19.9", settle=settle)  # an unsettled call counts in full
    d = room.decide()
    assert (d.outcome, d.final_action) == (O.UNAVAILABLE, SignalAction.NO_TRADE)
    assert "monthly AI budget" in d.rationale
    assert not room.provider.requests
    room.now = NOW.replace(year=2027, month=1)
    assert room.decide(
        make_snapshot(as_of=room.now, candidates=(signal(as_of=room.now),))
    ).outcome is O.CANDIDATE  # fmt: skip


def test_parallel_requests_cannot_overspend_together() -> None:
    """The check before a meeting is not enough: retries can cost more."""
    room = Room(lambda q: "nonsense")
    one = worst_cost(5000, 8000, ai_cfg().ai.prices[MODEL])
    room.committee._limit = lambda m, now: None  # type: ignore[method-assign]
    _spend(room.repo, str(Decimal(20) - 3 * one))
    d = room.decide()
    assert d.outcome is O.UNAVAILABLE
    assert room.repo.spent("2026-12") <= 20
    assert 0 < len(room.provider.requests) < 10


def test_ledger_rules() -> None:
    repo = CommitteeRepository(connect(":memory:"))
    _spend(repo, "20")
    with pytest.raises(BudgetExceededError):
        _spend(repo, "0.000000001")
    assert repo.spent("2026-12") == 20
    assert repo.spent("2027-01") == 0
    done = AiCall.model_validate({**_call(repo), "cost_usd": Decimal(0)})
    with pytest.raises(ValueError, match="already settled"):
        repo.settle(done)  # a cost cannot be lowered afterwards


def _call(repo: CommitteeRepository) -> dict[str, Any]:
    return repo.calls("old")[0].model_dump()


def test_cost_by_hand() -> None:
    p = ai_cfg().ai.prices[MODEL]
    # 1M in 0.10, 1M out 0.50, 1M cache read 0.01, 1M cache write 0.125 USD
    assert cost_of(AiUsage(10_000, 2_000, 5_000, 4_000), p) == Decimal("0.00255")
    with pytest.raises(ValueError, match="no price"):
        cost_of(AiUsage(100_001), p)
    assert worst_cost(1000, 8000, p) == (Decimal(5000) * p.cache_write + 4000) / 1_000_000


def test_reservation_covers_the_longest_possible_answer() -> None:
    room = Room()
    d = room.decide()
    p = ai_cfg().ai.prices[MODEL]
    for q, c in zip(room.provider.requests, room.repo.calls(d.decision_id), strict=True):
        most = AiUsage(0, q.max_output_tokens, 0, q.prompt_bytes)
        assert c.reserved_usd >= cost_of(most, p)
        assert c.cost_usd is not None
        assert c.cost_usd < c.reserved_usd


def test_too_long_a_prompt_is_not_sent() -> None:
    room = Room(max_prompt_bytes=10_000)
    d = room.decide(make_snapshot(payload=json.dumps({"x": "y" * 10_000})))
    assert d.outcome is O.INCOMPLETE
    assert "too long" in d.rationale
    assert not room.provider.requests


def test_config_guards(default_toml: str) -> None:
    ai = load_config().config.committee.ai
    assert (ai.model, ai.monthly_budget_usd) == (MODEL, Decimal(20))  # the user's choice, D-008
    for old, new, why in (
        ("monthly_budget_usd = 20.00", "monthly_budget_usd = 20.01", "monthly_budget_usd"),
        ('model = "claude-haiku-5-5"', 'model = "claude-opus-5-6"', "no price configured"),
        ("max_prompt_bytes = 90000", "max_prompt_bytes = 97000", "price tier"),
        ("call_timeout_seconds = 90", "call_timeout_seconds = 301", "must not exceed"),
    ):
        assert old in default_toml
        with pytest.raises(ConfigError, match=why):
            parse_config(default_toml.replace(old, new))


# ----------------------------------- 7. deterministic quantitative inputs
TFS = (Timeframe.H4, Timeframe.H1, Timeframe.M30, Timeframe.M15, Timeframe.M5)
CFG = load_config().config


@pytest.fixture(scope="module")
def market() -> dict[Timeframe, Any]:
    m5 = random_walk(2016, seed=7)  # one week
    end = m5[-1].open_time + timedelta(minutes=5)
    return {tf: m5 if tf is Timeframe.M5 else resample(m5, tf, end, end) for tf in TFS}


def _btc(d: Direction, t: Any, **over: Any) -> BTCInfluenceAssessment:
    base: dict[str, Any] = {
        "as_of": t, "target_symbol": "BTCUSDT", "direction_evaluated": d, "stance": "NEUTRAL",
        "score": 50, "requires_additional_confirmation": False, "btc_shock_detected": False,
        "reasons": ("r",),
    }  # fmt: skip
    return BTCInfluenceAssessment.model_validate({**base, **over})


def _inputs(market: dict[Timeframe, Any], **over: Any) -> SnapshotInputs:
    t = market[Timeframe.M5][-1].open_time + timedelta(minutes=5)
    base: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "as_of": t,
        "analyses": {tf: analyse(Bars.from_candles(c), CFG.quant) for tf, c in market.items()},
        "btc": {d: _btc(d, t) for d in Direction},
        "events": EventRiskAssessment(
            symbol="BTCUSDT", as_of=t, score=0, restriction="NONE", reasons=("calm",)
        ),
        "microstructure": MicrostructureAssessment(
            symbol="BTCUSDT", as_of=t, state="BALANCED", book_synchronised=True,
            quality_score=90, mid_price=Decimal(50000), reasons=("ok",),
        ),
        "candidates": (signal(symbol="BTCUSDT", as_of=t),),
    }  # fmt: skip
    return SnapshotInputs(**{**base, **over})


def test_snapshot_is_complete_deterministic_and_citable(market: dict[Timeframe, Any]) -> None:
    x = _inputs(market)
    a, b = build_snapshot(x, CFG), build_snapshot(_inputs(market), CFG)
    assert a == b
    assert a.blockers == ()
    assert a.permitted == (Direction.LONG, Direction.SHORT)
    known = leaves(a.payload)
    for tf in TFS:
        an = x.analyses[tf]
        at = an.as_of(x.as_of)
        assert at is not None
        assert known[f"timeframes.{tf.value}.close"] == pytest.approx(an.bars.close[-1], rel=1e-6)
        assert known[f"timeframes.{tf.value}.indicators.rsi"] == pytest.approx(
            at.indicator("rsi"), rel=1e-6
        )
        assert known[f"timeframes.{tf.value}.recent_bars_oldest_first.5.close"] == pytest.approx(
            an.bars.close[-1], rel=1e-6
        )
    assert known["strategy_candidates.pullback.risk.reward_to_risk.1"] == 1.5
    assert "portfolio exposure" in str(known["missing.1"])


@pytest.mark.parametrize(
    ("over", "blocker"),
    [
        ({"events": None}, "event risk not assessed"),
        ({"microstructure": None}, "no live order book"),
        ({"btc": {}}, "BTC influence leaves no direction open"),
        ({"candidates": ()}, "no strategy candidate"),
        ({"analyses": {}}, "timeframe 240: not supplied"),
    ],
)
def test_missing_inputs_block_and_are_listed(
    market: dict[Timeframe, Any], over: dict[str, Any], blocker: str
) -> None:
    s = build_snapshot(_inputs(market, **over), CFG)
    assert any(blocker in b for b in s.blockers)
    if "candidates" not in over:
        assert len(json.loads(s.payload)["missing"]) > 1


def test_measured_objections_block(market: dict[Timeframe, Any]) -> None:
    t = _inputs(market).as_of
    against = {"stance": "OPPOSING", "score": 10, "requires_additional_confirmation": True,
               "reject_recommended": True}  # fmt: skip
    btc = {Direction.LONG: _btc(Direction.LONG, t, **against),
           Direction.SHORT: _btc(Direction.SHORT, t)}  # fmt: skip
    s = build_snapshot(_inputs(market, btc=btc), CFG)
    assert s.permitted == (Direction.SHORT,)
    assert s.candidates == ()  # the LONG candidate is not offered any more
    assert s.blockers == ("no strategy candidate in a permitted direction",)
    micro = MicrostructureAssessment(
        symbol="BTCUSDT", as_of=t, state="LIQUIDITY_UNSTABLE", book_synchronised=True,
        quality_score=10, reject_recommended=True, reasons=("thin",),
    )  # fmt: skip
    assert "rejection recommended" in build_snapshot(
        _inputs(market, microstructure=micro), CFG
    ).blockers[0]  # fmt: skip
    risk = EventRiskAssessment(
        symbol="BTCUSDT", as_of=t, score=80, restriction="BLOCK_NEW_ENTRIES", reasons=("CPI",)
    )
    assert build_snapshot(_inputs(market, events=risk), CFG).blockers == (
        "event risk: BLOCK_NEW_ENTRIES",
    )


def test_stale_candles_and_foreign_inputs(market: dict[Timeframe, Any]) -> None:
    x = _inputs(market)
    late = x.as_of + timedelta(minutes=5)
    s = build_snapshot(SnapshotInputs("BTCUSDT", late, x.analyses), CFG)
    assert any(b.startswith("timeframe 5: stale") for b in s.blockers)
    assert not any("timeframe 240" in b for b in s.blockers)
    for wrong in (
        {"symbol": "ETHUSDT"},
        {"as_of": late},
        {"analyses": {Timeframe.H4: x.analyses[Timeframe.H1]}},
        {"btc": {Direction.LONG: x.btc[Direction.SHORT]}},
    ):
        with pytest.raises(ValueError, match="not from"):
            build_snapshot(_inputs(market, **wrong), CFG)


def test_a_changed_snapshot_cannot_keep_its_id() -> None:
    s = make_snapshot()
    with pytest.raises(ValidationError, match="does not match"):
        MarketSnapshot.model_validate({**s.model_dump(), "blockers": ("new",)})
    assert MarketSnapshot.model_validate_json(s.model_dump_json()) == s


def test_gathered_snapshot_does_not_see_later_candles(market: dict[Timeframe, Any]) -> None:
    t = market[Timeframe.M5][1500].open_time + timedelta(minutes=2)  # inside a bar
    ids = []
    for end in (t, None):
        conn = connect(":memory:")
        repo = MarketRepository(conn)
        for tf, candles in market.items():
            repo.upsert_candles(
                [c for c in candles if end is None or c.open_time + tf.duration <= end]
            )
        s = gather(conn, CFG, "BTCUSDT", t)
        ids.append(s.snapshot_id)
        closed = leaves(s.payload)["timeframes.5.last_bar_closed_at"]
        assert closed == (t - timedelta(minutes=2)).isoformat()
    assert ids[0] == ids[1]


# ------------------------------------------- 8. decision reconstruction
SCRIPTS: dict[str, Any] = {
    "candidate": answer,
    "disagreement": by({(S.REVISED, R.TREND): {"direction": "SHORT"}}),
    "veto": by({(S.REVISED, R.RISK_CONTRARIAN): {"veto": True, "veto_reason": "x"}}),
    "invalid": lambda q: "?" if (q.stage, q.role) == (S.CHALLENGE, R.TREND) else answer(q),
}


def _flaky(q: AiRequest) -> Any:
    _flaky.n = getattr(_flaky, "n", 0) + 1  # type: ignore[attr-defined]
    if _flaky.n % 3 == 0:  # type: ignore[attr-defined]
        raise ProviderError("HTTP 529", retryable=True)
    return answer(q)


@pytest.mark.parametrize("name", [*SCRIPTS, "flaky"])
def test_stored_decision_can_be_rebuilt(name: str) -> None:
    room = Room(SCRIPTS.get(name, _flaky))
    d = room.decide()
    assert room.repo.decision(d.decision_id) == (d, room.committee.cfg.model_dump_json())
    v = asyncio.run(verify(room.repo, d.decision_id))
    assert (v.reproduced, v.findings) == (True, ())


@pytest.mark.parametrize("usable", [True, False])
def test_the_order_in_which_answers_arrive_does_not_matter(usable: bool) -> None:
    """Found with the real service: failures were reported in order of arrival."""
    room = Room(answer if usable else lambda q: f"nonsense from {q.role.value}")
    complete = room.provider.complete

    async def last_agent_first(request: AiRequest) -> AiAnswer:
        await asyncio.sleep(0.01 * (len(R) - list(R).index(R(request.role))))
        return await complete(request)

    room.provider.complete = last_agent_first  # type: ignore[method-assign]
    d = room.decide()
    assert d.outcome is (O.CANDIDATE if usable else O.INCOMPLETE)
    v = asyncio.run(verify(room.repo, d.decision_id))
    assert (v.reproduced, v.findings) == (True, ())


def test_all_sent_text_is_stored() -> None:
    room = Room()
    d = room.decide()
    for q, c in zip(room.provider.requests, room.repo.calls(d.decision_id), strict=True):
        assert tuple(room.repo.text(t) for t in c.text_ids) == q.texts
        assert (c.request_id, c.model_id, c.stage, c.role) == (q.request_id, q.model, q.stage, q.role)  # fmt: skip  # noqa: E501


def _tamper(room: Room, sql: str) -> Any:
    d = room.decide()
    room.repo._conn.execute(sql)
    return asyncio.run(verify(room.repo, d.decision_id))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE ai_texts SET body = body || ' '",
        "UPDATE ai_calls SET payload = replace(payload, '\\\"score\\\": 85', '\\\"score\\\": 86')",
        """UPDATE committee_decisions SET config = replace(replace(config,
           '"reject_below":"75.0"', '"reject_below":"99"'),
           '"high_quality_at":"85.0"', '"high_quality_at":"99"')""",
        "DELETE FROM ai_calls WHERE rowid = 15",
        # One more recorded answer than the meeting used.
        "INSERT INTO ai_calls SELECT 'extra', decision_id, symbol, started_at_ms, month, status,"
        " charged_nusd, payload FROM ai_calls WHERE rowid = 15",
    ],
)
def test_reconstruction_notices_changed_records(sql: str) -> None:
    assert _tamper(Room(), sql).reproduced is False


def test_decisions_without_answers_say_why() -> None:
    room = Room()
    d = room.decide(make_snapshot(blockers=("event",)))
    v = asyncio.run(verify(room.repo, d.decision_id))
    assert v.reproduced is None
    assert "event" in v.findings[0]


def test_changed_instructions_need_a_new_version() -> None:
    """Update the hash only together with PROMPT_VERSION."""
    snap = make_snapshot()
    d = Room().decide(snap)
    debate = [e.model_copy(update={"at": NOW}) for e in d.debate]
    told: dict[Any, Any] = {
        S.INITIAL: (),
        S.CHALLENGE: (d.initial_assessments,),
        S.REVISED: (d.initial_assessments, debate),
        S.FINAL: (d.initial_assessments, debate, d.revised_assessments),
    }
    parts = [prompts.SYSTEM, prompts.shared_text(snap)]
    for stage in told:
        for role in R:
            parts.append(prompts.task_text(stage, role, *told[stage]))
            parts.append(json.dumps(prompts.answer_schema(stage, role, snap)))
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]
    assert (prompts.PROMPT_VERSION, digest) == ("committee-1", "14d9e63180dc69bf")


# --------------------------------------------------- the Claude adapter
def _request() -> AiRequest:
    room = Room()
    room.decide()
    return room.provider.requests[0]


def _claude(handler: Any) -> AnthropicProvider:
    return AnthropicProvider(
        "test-key", httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )


def _message(**over: Any) -> dict[str, Any]:
    base = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": MODEL,
        "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                    {"type": "text", "text": '{"a": 1}'}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 22, "cache_read_input_tokens": 33,
                  "cache_creation_input_tokens": 44},
    }  # fmt: skip
    return {**base, **over}


def test_adapter_request_and_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-of-another-program")
    sent: list[httpx2.Request] = []

    def handler(r: httpx2.Request) -> httpx2.Response:
        sent.append(r)
        return httpx2.Response(200, json=_message(), headers={"request-id": "req_9"})

    q = _request()
    a = asyncio.run(_claude(handler).complete(q))
    assert a == AiAnswer('{"a": 1}', "end_turn", MODEL, AiUsage(11, 22, 33, 44), "req_9")
    r = sent[0]
    assert str(r.url) == "https://api.anthropic.com/v1/messages"
    assert r.headers["authorization"] == "Bearer test-key"
    body = json.loads(r.content)
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": q.schema}
    shared, task = body["messages"][0]["content"]
    assert (shared["text"], task["text"]) == (q.shared, q.task)
    assert shared["cache_control"] == {"type": "ephemeral"}
    everything = (r.content.decode() + str(r.headers)).lower()
    assert not any(w in everything for w in ("btcbot", "github", "@"))


@pytest.mark.parametrize(
    ("status", "retryable", "charged"),
    [(400, False, False), (401, False, False), (429, True, False), (500, True, True),
     (529, True, True)],
)  # fmt: skip
def test_adapter_errors(status: int, retryable: bool, charged: bool) -> None:
    n: list[int] = []

    def handler(_: httpx2.Request) -> httpx2.Response:
        n.append(1)
        body = {"type": "error", "error": {"type": "x", "message": "m"}}
        return httpx2.Response(status, json=body, headers={"retry-after": "4"})

    with pytest.raises(ProviderError) as e:
        asyncio.run(_claude(handler).complete(_request()))
    assert (e.value.retryable, e.value.charged, e.value.wait_seconds) == (retryable, charged, 4.0)
    assert len(n) == 1  # no hidden retry outside the budget
    assert "test-key" not in str(e.value)


@pytest.mark.parametrize(
    ("fault", "timed_out"),
    [(httpx2.ReadTimeout("t"), True), (httpx2.ConnectError("c"), False)],
)
def test_adapter_connection_faults_count_as_charged(fault: Exception, timed_out: bool) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise fault

    with pytest.raises(ProviderError) as e:
        asyncio.run(_claude(handler).complete(_request()))
    assert (e.value.charged, e.value.retryable, e.value.timed_out) == (True, True, timed_out)


def test_adapter_key_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-of-another-program")
    monkeypatch.delenv("BTCBOT_ANTHROPIC_API_KEY", raising=False)
    assert AnthropicProvider.from_env() is None
    monkeypatch.setenv("BTCBOT_ANTHROPIC_API_KEY", " k ")
    p = AnthropicProvider.from_env()
    assert p is not None
    assert p._client.api_key == "k"
    assert isinstance(p._client, anthropic.AsyncAnthropic)


# ------------------------------------------------------------------- CLI
def test_cli_without_ai(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "c.sqlite")
    assert main(["--db", db, "decide", "--symbol", "ETHUSDT", "--research"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["outcome"], out["final_action"]) == ("UNAVAILABLE", "NO_TRADE")
    assert out["usage"]["requests"] == 0
    assert "Claude Code is not installed" in out["rationale"]
    assert out["subscription_used"] == {}
    assert main(["--db", db, "check"]) == 1
    assert json.loads(capsys.readouterr().out)["ready"] is False
    assert main(["--db", db, "spend"]) == 0
    assert json.loads(capsys.readouterr().out)["charged_usd"] == "0"
    assert main(["--db", db, "verify"]) == 0
    assert json.loads(capsys.readouterr().out)["reproduced"] is None
    with pytest.raises(SystemExit):
        main(["--db", db, "show", "nope"])


REAL = Path(__file__).parent / "fixtures" / "committee" / "ethusdt_2026-12-21T0000Z.json"


def test_meeting_on_a_real_stored_snapshot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real market data of 2026-12-21, scripted answers of a realistic length."""
    snap = MarketSnapshot.model_validate_json(REAL.read_text("utf-8"))
    known = leaves(snap.payload)
    refs = [f"timeframes.{tf.value}.indicators.rsi" for tf in TFS] + ["timeframes.240.trend"]
    evidence = [{"ref": r, "value": str(known[r]), "claim": "c" * 150} for r in refs]
    long = {
        "evidence": evidence,
        "contradictions": ["c" * 200] * 4,
        "missing_data": ["m" * 100] * 3,
        "recommendation": "r" * 300,
    }

    def script(q: AiRequest) -> Any:
        if q.stage is S.CHALLENGE:
            to = [r.value for r in R if r is not q.role]
            return {
                "challenges": [
                    {"to_role": x, "argument": "a" * 300, "evidence": evidence[:3]} for x in to
                ]
            }
        return answer(q, **long, **({"strategy_id": None} if q.stage is S.FINAL else {}))

    room = Room(script)
    d = room.decide(snap, research=True)
    assert (d.outcome, d.final_action, d.final_score) == (O.BLOCKED, SignalAction.NO_TRADE, 85.0)
    assert not any(a.rejected_evidence for a in (*d.initial_assessments, *d.revised_assessments))
    longest = max(q.prompt_bytes for q in room.provider.requests)
    assert longest < ai_cfg().ai.max_prompt_bytes * 0.8
    assert asyncio.run(verify(room.repo, d.decision_id)).reproduced is True

    args = ["--db", str(tmp_path / "x.sqlite"), "decide", "--research", "--file", str(REAL)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["snapshot_id"] == snap.snapshot_id


def test_text_ids_must_match() -> None:
    repo = CommitteeRepository(connect(":memory:"))
    _spend(repo, "1")
    call = AiCall.model_validate(
        {
            **_call(repo),
            "call_id": "c2",
            "status": "RESERVED",
            "cost_usd": None,
            "finished_at": None,
            "text_ids": (text_id("a"),),
        }
    )
    with pytest.raises(ValueError, match="text_ids"):
        repo.reserve(call, ("b",), Decimal(20))


def test_committee_needs_no_network_or_key_to_exist() -> None:
    Committee(ai_cfg(), None, CommitteeRepository(connect(":memory:")))
