"""Five-agent committee contracts.

The committee score is an analytical quality score, not a win probability.
The committee cannot size positions or approve risk; it only produces a
recommendation consumed by the Supervisor and the independent Risk Engine.
"""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    Direction,
    NonEmptyStr,
    NonNegativeDecimal,
    Score,
    SignalAction,
    Symbol,
    UnitInterval,
    UtcDatetime,
)
from btcbot.contracts.trading import StrategySignal


class AgentRole(StrEnum):
    TREND = "TREND"
    LIQUIDITY_SMC = "LIQUIDITY_SMC"
    MOMENTUM_VOLUME = "MOMENTUM_VOLUME"
    RISK_CONTRARIAN = "RISK_CONTRARIAN"
    HEAD_TRADER = "HEAD_TRADER"


class ReviewerRole(StrEnum):
    """Asks through the same line as the committee, but is not a member of it."""

    TRADE_SUPERVISOR = "TRADE_SUPERVISOR"


class TrialRole(StrEnum):
    """The AI trial (D-154). It uses the same line and budget, never the committee."""

    READER = "READER"  # reads the candles of one coin
    STRATEGIST = "STRATEGIST"  # writes the strategies
    TRADER = "TRADER"  # decides live
    SECOND_READER = "SECOND_READER"  # looks for the mistake in a trade
    PRACTICE = "PRACTICE"  # chooses the best chance for the practice account, always


#: Score component (configuration key) -> the agent that supplies it.
COMPONENT_ROLES: dict[str, AgentRole] = {
    "trend": AgentRole.TREND,
    "liquidity_smc": AgentRole.LIQUIDITY_SMC,
    "momentum_volume": AgentRole.MOMENTUM_VOLUME,
    "head_trader": AgentRole.HEAD_TRADER,
    "risk_execution": AgentRole.RISK_CONTRARIAN,
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class MarketSnapshot(Contract):
    """The one timestamped view of the market that every agent receives.

    ``payload`` is canonical JSON built by code. ``snapshot_id`` is the hash of the
    content, so a changed snapshot can never keep its id.
    """

    snapshot_id: NonEmptyStr
    symbol: Symbol
    as_of: UtcDatetime
    payload: NonEmptyStr
    permitted: tuple[Direction, ...]  # directions the quantitative filters leave open
    blockers: tuple[NonEmptyStr, ...] = ()  # reasons why no trade is possible at all
    candidates: tuple[StrategySignal, ...] = ()

    @staticmethod
    def content_id(content: dict[str, Any]) -> str:
        """Hash of ``content``: this contract in JSON form, without its id."""
        body = {k: v for k, v in content.items() if k != "snapshot_id"}
        return hashlib.sha256(canonical_json(body).encode()).hexdigest()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.snapshot_id != self.content_id(self.model_dump(mode="json")):
            raise ValueError("snapshot_id does not match the snapshot content")
        if any(c.symbol != self.symbol or c.as_of > self.as_of for c in self.candidates):
            raise ValueError("a candidate must be for the same symbol and not from the future")
        if any(c.action is SignalAction.NO_TRADE for c in self.candidates):
            raise ValueError("a NO_TRADE signal is not a candidate")
        ids = [c.strategy_id for c in self.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("one candidate per strategy")
        return self


class CallStage(StrEnum):
    INITIAL = "INITIAL"
    CHALLENGE = "CHALLENGE"
    REVISED = "REVISED"
    FINAL = "FINAL"  # Head Trader synthesis
    REVIEW = "REVIEW"  # Trade Supervisor, after the committee
    TRIAL = "TRIAL"  # a question of the AI trial


class CallStatus(StrEnum):
    RESERVED = "RESERVED"  # sent, or lost in a crash: counted at its full reservation
    OK = "OK"
    INVALID = "INVALID"  # answered, but not usable as an assessment
    REFUSED = "REFUSED"
    TRUNCATED = "TRUNCATED"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"


class AiCall(Contract):
    """One request to an AI provider: what was sent, what came back, what it cost."""

    call_id: NonEmptyStr
    decision_id: NonEmptyStr
    snapshot_id: NonEmptyStr
    symbol: Symbol
    stage: CallStage
    role: AgentRole | ReviewerRole | TrialRole
    attempt: int = Field(ge=1)
    provider: NonEmptyStr
    model_id: NonEmptyStr
    prompt_version: NonEmptyStr
    request_id: NonEmptyStr  # hash of everything that was sent
    text_ids: tuple[NonEmptyStr, ...]  # hashes of the stored request parts, in order
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    status: CallStatus = CallStatus.RESERVED
    reserved_usd: NonNegativeDecimal
    cost_usd: NonNegativeDecimal | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    stop_reason: str | None = None
    provider_request_id: str | None = None
    raw_text: str | None = None
    detail: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        open_ = self.status is CallStatus.RESERVED
        if open_ != (self.cost_usd is None) or open_ != (self.finished_at is None):
            raise ValueError("cost and finish time are set if and only if the call is settled")
        return self


class AgentAssessment(Contract):
    agent_role: AgentRole
    stage: Literal["INITIAL", "REVISED"]
    snapshot_id: NonEmptyStr  # every agent must see the same timestamped snapshot
    as_of: UtcDatetime
    direction: SignalAction
    score: Score
    confidence: Score  # uncalibrated unless explicitly calibrated (Phase 11)
    evidence: tuple[NonEmptyStr, ...] = Field(min_length=1)  # checked against the snapshot
    rejected_evidence: tuple[NonEmptyStr, ...] = ()  # did not match the snapshot; not counted
    contradictions: tuple[str, ...] = ()
    missing_data: tuple[str, ...] = ()
    invalidation: str | None = None
    recommendation: NonEmptyStr
    veto: bool = False
    veto_reason: str | None = None
    prompt_version: NonEmptyStr
    model_id: str | None = None
    raw_response: str | None = None  # preserved verbatim for audit

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.veto and self.agent_role is not AgentRole.RISK_CONTRARIAN:
            raise ValueError("only the Risk and Contrarian Analyst holds veto authority")
        return self


class DebateEntry(Contract):
    from_role: AgentRole
    to_role: AgentRole | None  # None = addressed to the whole committee
    argument: NonEmptyStr
    at: UtcDatetime
    evidence: tuple[NonEmptyStr, ...] = ()
    rejected_evidence: tuple[NonEmptyStr, ...] = ()


class CommitteeOutcome(StrEnum):
    CANDIDATE = "CANDIDATE"  # passes the committee; the Risk Engine still decides
    BELOW_THRESHOLD = "BELOW_THRESHOLD"
    NO_TRADE = "NO_TRADE"  # the committee itself recommends no trade
    VETOED = "VETOED"
    BLOCKED = "BLOCKED"  # quantitative filters or limits left nothing to decide
    INCOMPLETE = "INCOMPLETE"  # an agent gave no usable answer
    UNAVAILABLE = "UNAVAILABLE"  # no AI: budget, limits, time or provider


class CommitteeDecision(Contract):
    decision_id: NonEmptyStr
    snapshot_id: NonEmptyStr
    as_of: UtcDatetime
    completed_at: UtcDatetime
    outcome: CommitteeOutcome
    research: bool = False  # analysis for study; can never lead to a trade
    initial_assessments: tuple[AgentAssessment, ...]
    debate: tuple[DebateEntry, ...] = ()
    revised_assessments: tuple[AgentAssessment, ...] = ()
    missing_agents: tuple[AgentRole, ...] = ()
    disagreements: tuple[str, ...] = ()
    blockers: tuple[NonEmptyStr, ...] = ()
    component_weights: dict[str, UnitInterval]
    component_scores: dict[str, Score] = Field(default_factory=dict)  # empty = not scored
    reject_below: Score
    high_quality_at: Score
    final_score: Score | None = None
    recommended_action: SignalAction | None = None  # what the Head Trader proposed
    strategy_id: str | None = None
    final_action: SignalAction
    risk_veto: bool
    rationale: NonEmptyStr
    cost_usd: NonNegativeDecimal = Decimal(0)

    @property
    def high_quality(self) -> bool:
        return self.outcome is CommitteeOutcome.CANDIDATE and (
            self.final_score is not None and self.final_score >= self.high_quality_at
        )

    @model_validator(mode="after")
    def _check(self) -> Self:
        for stage_name, group in (
            ("INITIAL", self.initial_assessments),
            ("REVISED", self.revised_assessments),
        ):
            roles = [a.agent_role for a in group]
            if len(roles) != len(set(roles)):
                raise ValueError(f"duplicate agent role in {stage_name} assessments")
            if any(a.stage != stage_name for a in group):
                raise ValueError(f"assessment stage mismatch in {stage_name} group")
        all_assessments = (*self.initial_assessments, *self.revised_assessments)
        if any(a.snapshot_id != self.snapshot_id or a.as_of != self.as_of for a in all_assessments):
            raise ValueError("all agents must assess the same market snapshot")
        if set(self.component_weights) != set(COMPONENT_ROLES):
            raise ValueError("component weights must cover exactly the committee components")
        if not math.isclose(sum(self.component_weights.values()), 1.0, abs_tol=1e-9):
            raise ValueError("component weights must sum to 1")
        self._check_score()
        vetoed = any(a.veto for a in all_assessments)
        if vetoed and not self.risk_veto:
            raise ValueError("an agent veto was recorded but risk_veto is False")
        if self.risk_veto and self.final_action is not SignalAction.NO_TRADE:
            raise ValueError("a risk veto forces NO_TRADE")
        self._check_trade()
        return self

    def _check_score(self) -> None:
        if (self.final_score is None) != (not self.component_scores):
            raise ValueError("a final score needs component scores, and the other way round")
        if self.final_score is None:
            return
        if set(self.component_scores) != set(self.component_weights):
            raise ValueError("component scores and weights must cover the same components")
        total = sum(self.component_weights[k] * s for k, s in self.component_scores.items())
        if not math.isclose(total, self.final_score, abs_tol=1e-6):
            raise ValueError("final_score must be the weighted sum of the component scores")
        revised = {a.agent_role: a for a in self.revised_assessments}
        for name, role in COMPONENT_ROLES.items():
            a = revised.get(role)
            supports = a is not None and a.direction == self.recommended_action
            if self.component_scores[name] != (a.score if a is not None and supports else 0.0):
                raise ValueError(f"component {name} must be the support of {role.value}")

    def _check_trade(self) -> None:
        """Everything that must hold before a direction may leave the committee."""
        trade = self.final_action is not SignalAction.NO_TRADE
        if trade != (self.outcome is CommitteeOutcome.CANDIDATE):
            raise ValueError("LONG/SHORT if and only if the outcome is CANDIDATE")
        if not trade:
            return
        for group in (self.initial_assessments, self.revised_assessments):
            if {a.agent_role for a in group} != set(AgentRole):
                raise ValueError("a trade needs a valid answer of every agent in every round")
        if self.missing_agents or self.blockers or self.research:
            raise ValueError("missing agents, blockers or research mode force NO_TRADE")
        if self.final_score is None or self.final_score < self.reject_below:
            raise ValueError("a score below the threshold forces NO_TRADE")
        if self.recommended_action is not self.final_action:
            raise ValueError("the final action must be the one the Head Trader recommended")
        if not self.strategy_id:
            raise ValueError("a trade must name the strategy it comes from")
