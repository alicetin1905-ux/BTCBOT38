"""The Trade Supervisor: the last look at a proposal before the Risk Engine.

A review can only make a trade smaller or stop it. It has no field for a size, a higher
risk or a wider limit, so there is nothing it could loosen.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    Direction,
    NonEmptyStr,
    Symbol,
    UtcDatetime,
)
from btcbot.contracts.trading import RiskTier


class SupervisorVerdict(StrEnum):
    """Ordered by strictness."""

    APPROVE = "APPROVE"
    CONDITIONAL_APPROVAL = "CONDITIONAL_APPROVAL"  # only below the slippage in the review
    REDUCE_RISK = "REDUCE_RISK"  # at most the risk of ``least_tier``
    NO_TRADE = "NO_TRADE"  # something needed for a judgement is missing
    REJECT = "REJECT"  # this trade is not good enough

    @property
    def rank(self) -> int:
        return list(SupervisorVerdict).index(self)

    @property
    def allows(self) -> bool:
        return self.rank < SupervisorVerdict.NO_TRADE.rank


class ReviewArea(StrEnum):
    """What must be examined every time (spec §18). AI is the separate opinion of a model."""

    EVIDENCE = "EVIDENCE"
    DISAGREEMENT = "DISAGREEMENT"
    ANALOGUES = "ANALOGUES"
    MARKET = "MARKET"
    EXECUTION = "EXECUTION"
    NEWS = "NEWS"
    VALIDATION = "VALIDATION"
    AI = "AI"


class Finding(Contract):
    area: ReviewArea
    verdict: SupervisorVerdict | None  # None: examined, but it says nothing either way
    reason: NonEmptyStr


class SupervisorReview(Contract):
    review_id: NonEmptyStr
    proposal_id: NonEmptyStr
    decision_id: NonEmptyStr | None  # of the committee
    snapshot_id: NonEmptyStr
    symbol: Symbol
    direction: Direction
    completed_at: UtcDatetime
    findings: tuple[Finding, ...] = Field(min_length=1)
    verdict: SupervisorVerdict
    least_tier: RiskTier = RiskTier.NORMAL  # the Risk Engine uses this tier or a stricter one
    max_slippage_bps: Decimal | None = Field(default=None, gt=0)
    ai_model: str | None = None  # None: no model gave an opinion

    @model_validator(mode="after")
    def _check(self) -> Self:
        v = SupervisorVerdict
        if {f.area for f in self.findings} != set(ReviewArea):
            raise ValueError("a review examines every area")
        given = [f.verdict for f in self.findings if f.verdict is not None]
        if not given or self.verdict is not max(given, key=lambda x: x.rank):
            raise ValueError("the verdict is the strictest finding")
        reduce = any(f.verdict is v.REDUCE_RISK for f in self.findings)
        if reduce != (self.least_tier is not RiskTier.NORMAL):
            raise ValueError("a lower risk tier if and only if a finding asks for it")
        conditional = any(f.verdict is v.CONDITIONAL_APPROVAL for f in self.findings)
        if conditional != (self.max_slippage_bps is not None):
            raise ValueError("a condition if and only if a finding sets one")
        return self
