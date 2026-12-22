"""The review of one proposal: the rules in code, then one question to a model.

The model can only make the verdict stricter. If it was asked and gave no usable answer,
there is no trade. The result goes to the Risk Engine, which decides on its own.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from btcbot.committee.prompts import shared_text
from btcbot.committee.provider import AiProvider, AiRequest
from btcbot.committee.replies import Evidence, Text, check_evidence, leaves
from btcbot.committee.requests import AiLine, Subject, UnusableAnswerError
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import CallStage, ReviewerRole
from btcbot.contracts.supervision import (
    Finding,
    ReviewArea,
    SupervisorReview,
    SupervisorVerdict,
)
from btcbot.contracts.trading import RiskTier
from btcbot.core.time import ensure_utc, utc_now
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.supervisor.prompts import PROMPT_VERSION, SCHEMA, SYSTEM, task_text
from btcbot.supervisor.rules import Case, examine, slippage_limit

V = SupervisorVerdict


class ReviewReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    evidence: Annotated[list[Evidence], Field(max_length=12)]
    strongest_objection: Text
    verdict: Literal["APPROVE", "REDUCE_RISK", "NO_TRADE", "REJECT"]
    reason: Text


class Supervisor:
    def __init__(
        self,
        cfg: AppConfig,
        provider: AiProvider | None,
        calls: CommitteeRepository,
        memory: MemoryRepository,
        *,
        why_no_provider: str = "no AI provider",
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._cfg, self._provider, self._why = cfg, provider, why_no_provider
        self._memory, self._clock = memory, clock
        self._line = AiLine(cfg.committee.ai, provider, calls, clock, sleep)

    async def review(self, c: Case) -> SupervisorReview:
        """The verdict, stored before it is returned. Never raises for a missing answer."""
        findings = examine(c, self._cfg, ensure_utc(self._clock()))
        opinion, model = await self._opinion(c, findings)
        findings.append(opinion)
        given = [f.verdict for f in findings if f.verdict is not None]
        lower = given.count(V.REDUCE_RISK)
        conditional = V.CONDITIONAL_APPROVAL in given
        p = c.proposal
        review = SupervisorReview(
            review_id=uuid.uuid4().hex,
            proposal_id=p.proposal_id,
            decision_id=p.committee_decision_id,
            snapshot_id=p.snapshot_id,
            symbol=p.symbol,
            direction=p.direction,
            completed_at=ensure_utc(self._clock()),
            findings=tuple(findings),
            verdict=max(given, key=lambda v: v.rank),
            least_tier=(RiskTier.NORMAL, RiskTier.ELEVATED, RiskTier.SEVERE)[min(lower, 2)],
            max_slippage_bps=(
                slippage_limit(c.microstructure, self._cfg)
                if conditional and c.microstructure
                else None
            ),
            ai_model=model,
        )
        self._memory.add_review(review)
        return review

    async def _opinion(self, c: Case, findings: list[Finding]) -> tuple[Finding, str | None]:
        def finding(verdict: SupervisorVerdict | None, reason: str) -> Finding:
            return Finding(area=ReviewArea.AI, verdict=verdict, reason=reason)

        if not self._cfg.supervisor.ask_ai:
            return finding(None, "not asked: switched off"), None
        if any(f.verdict is not None and not f.verdict.allows for f in findings):
            return finding(None, "not asked: the rules already stop this trade"), None
        if self._provider is None:
            return finding(V.NO_TRADE, self._why), None
        assert c.decision is not None  # otherwise a rule has stopped it
        assert c.snapshot is not None
        known = leaves(c.snapshot.payload)
        ai, seconds = self._cfg.committee.ai, float(self._cfg.supervisor.call_timeout_seconds)
        request = AiRequest(
            stage=CallStage.REVIEW,
            role=ReviewerRole.TRADE_SUPERVISOR,
            model=ai.model,
            effort=ai.effort,
            max_output_tokens=ai.max_output_tokens,
            system=SYSTEM,
            shared=shared_text(c.snapshot),
            task=task_text(c, findings),
            schema=SCHEMA,
            timeout_seconds=seconds,
        )

        def read(text: str) -> ReviewReply:
            r = ReviewReply.model_validate_json(text)
            good, _ = check_evidence(r.evidence, known)
            # An objection counts as it is. Approval must rest on something that is true.
            if r.verdict == "APPROVE" and not good:
                raise UnusableAnswerError("an approval without one verified fact")
            return r

        about = Subject(
            c.decision.decision_id, c.snapshot.snapshot_id, c.snapshot.symbol, PROMPT_VERSION
        )
        try:
            async with asyncio.timeout(seconds):  # all attempts together
                a = await self._line.ask(about, request, read)
        except TimeoutError:
            return finding(V.NO_TRADE, "the model did not answer in time"), None
        if a.value is None:
            why = a.problems[-1][1] if a.problems else "no answer"
            return finding(V.NO_TRADE, f"no usable answer of the model: {why}"), None
        r = a.value
        text = f"{r.reason} Strongest objection: {r.strongest_objection}"
        return finding(V(r.verdict), text), ai.model
