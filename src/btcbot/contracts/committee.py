"""Five-agent committee contracts.

The committee score is an analytical quality score, not a win probability.
The committee cannot size positions or approve risk; it only produces a
recommendation consumed by the Supervisor and the independent Risk Engine.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    NonEmptyStr,
    Score,
    SignalAction,
    UnitInterval,
    UtcDatetime,
)


class AgentRole(StrEnum):
    TREND = "TREND"
    LIQUIDITY_SMC = "LIQUIDITY_SMC"
    MOMENTUM_VOLUME = "MOMENTUM_VOLUME"
    RISK_CONTRARIAN = "RISK_CONTRARIAN"
    HEAD_TRADER = "HEAD_TRADER"


class AgentAssessment(Contract):
    agent_role: AgentRole
    stage: Literal["INITIAL", "REVISED"]
    snapshot_id: NonEmptyStr  # every agent must see the same timestamped snapshot
    as_of: UtcDatetime
    direction: SignalAction
    score: Score
    confidence: Score  # uncalibrated unless explicitly calibrated (Phase 11)
    evidence: tuple[NonEmptyStr, ...] = Field(min_length=1)
    contradictions: tuple[str, ...] = ()
    missing_data: tuple[str, ...] = ()
    invalidation: str | None = None
    recommendation: NonEmptyStr
    veto: bool = False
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


class CommitteeDecision(Contract):
    decision_id: NonEmptyStr
    snapshot_id: NonEmptyStr
    as_of: UtcDatetime
    initial_assessments: tuple[AgentAssessment, ...]
    debate: tuple[DebateEntry, ...] = ()
    revised_assessments: tuple[AgentAssessment, ...] = ()
    missing_agents: tuple[AgentRole, ...] = ()
    disagreements: tuple[str, ...] = ()
    component_weights: dict[str, UnitInterval]
    component_scores: dict[str, Score]
    final_score: Score
    final_action: SignalAction
    risk_veto: bool
    rationale: NonEmptyStr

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
        if any(a.snapshot_id != self.snapshot_id for a in all_assessments):
            raise ValueError("all agents must assess the same market snapshot")
        if not math.isclose(sum(self.component_weights.values()), 1.0, abs_tol=1e-9):
            raise ValueError("component weights must sum to 1")
        if set(self.component_scores) != set(self.component_weights):
            raise ValueError("component scores and weights must cover the same components")
        vetoed = any(a.veto for a in all_assessments)
        if vetoed and not self.risk_veto:
            raise ValueError("an agent veto was recorded but risk_veto is False")
        if self.risk_veto and self.final_action is not SignalAction.NO_TRADE:
            raise ValueError("a risk veto forces NO_TRADE")
        return self
