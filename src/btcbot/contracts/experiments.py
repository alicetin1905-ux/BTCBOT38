"""Proposals of the Strategy Challenger and the record of testing them.

A proposal is text and numbers. It changes nothing: a person decides, and only after all
stages of the validation (spec §19).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import Contract, NonEmptyStr, Symbol, UtcDatetime
from btcbot.contracts.research import Sample, StageVerdict


class Weakness(Contract):
    """A part of the trades that loses more than chance explains."""

    strategy_id: NonEmptyStr
    kind: NonEmptyStr  # symbol, direction, regime, costs
    key: NonEmptyStr
    sample: Sample
    statement: NonEmptyStr


class ProposalKind(StrEnum):
    PARAMETER = "PARAMETER"
    UNIVERSE = "UNIVERSE"  # leave out a coin
    FILTER = "FILTER"  # needs new code
    ENTRY = "ENTRY"  # needs new code
    NEW_STRATEGY = "NEW_STRATEGY"  # needs new code


class ChangeProposal(Contract):
    proposal_id: NonEmptyStr
    created_at: UtcDatetime
    author: NonEmptyStr  # "challenger", or the name of a person
    strategy_id: NonEmptyStr
    base_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    kind: ProposalKind
    hypothesis: str = Field(min_length=20)  # why it should work, written before the test
    changes: dict[NonEmptyStr, Any] = Field(default_factory=dict)  # "common.min_room_r": "2.0"
    exclude_symbols: tuple[Symbol, ...] = ()
    evidence: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @property
    def testable(self) -> bool:
        """The existing code can run it. Otherwise it is an idea that needs programming."""
        return bool(self.changes or self.exclude_symbols)

    @model_validator(mode="after")
    def _check(self) -> Self:
        k = ProposalKind
        if (self.kind is k.PARAMETER) != bool(self.changes):
            raise ValueError("parameter changes if and only if this is a PARAMETER proposal")
        if (self.kind is k.UNIVERSE) != bool(self.exclude_symbols):
            raise ValueError("excluded coins if and only if this is a UNIVERSE proposal")
        return self


class Conclusion(StrEnum):
    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    READY_FOR_FINAL_TEST = "READY_FOR_FINAL_TEST"  # all stages on the development period passed


class Experiment(Contract):
    """One attempt. Recorded before it runs, so that an unwelcome result cannot disappear."""

    experiment_id: NonEmptyStr
    proposal_id: NonEmptyStr
    strategy_id: NonEmptyStr
    attempt: int = Field(ge=2)  # the original version was the first look at this history
    candidate_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    parameter_hash: NonEmptyStr
    config_fingerprint: NonEmptyStr
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    period_start: UtcDatetime
    data_end: UtcDatetime
    confidence_pct: float = Field(gt=0, lt=100)  # rises with every attempt
    started_at: UtcDatetime


class ExperimentResult(Contract):
    experiment_id: NonEmptyStr
    run_id: NonEmptyStr
    conclusion: Conclusion
    verdicts: tuple[StageVerdict, ...]
    trades: int = Field(ge=0)
    average_r: float | None = None
    finished_at: UtcDatetime
