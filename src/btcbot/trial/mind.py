"""Questions of the trial to the AI: over the line and within the budget of the committee, with a
smaller budget of its own. No answer is always possible, and then nothing happens."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from btcbot.btc_influence.engine import BTC
from btcbot.committee.provider import AiProvider, AiRequest, worst_cost
from btcbot.committee.requests import AiLine, Subject
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import CallStage, TrialRole
from btcbot.core.time import utc_now
from btcbot.storage.committee_repo import TRIAL, CommitteeRepository, month_of
from btcbot.trial.prompts import PROMPT_VERSION, SYSTEM

DESIGN, DECIDE, PRACTICE = "design-", "decide-", "practice-"


class NoAnswerError(Exception):
    """The AI gave no usable answer; the text says why."""


def new_id(kind: str) -> str:
    return f"{TRIAL}{kind}{uuid.uuid4().hex}"


@dataclass
class Mind:
    cfg: AppConfig
    provider: AiProvider | None
    repo: CommitteeRepository
    clock: Callable[[], datetime] = utc_now
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    why_no_provider: str = "not set up"

    def __post_init__(self) -> None:
        self._line = AiLine(self.cfg.committee.ai, self.provider, self.repo, self.clock, self.sleep)

    @property
    def model(self) -> str:
        return self.cfg.committee.ai.model

    def closed(self, questions: int) -> str:
        """Why that many questions may not be asked now; empty if they may."""
        if self.provider is None:
            return f"no AI provider: {self.why_no_provider}"
        ai, budget = self.cfg.committee.ai, self.cfg.trial.monthly_budget_usd
        need = questions * worst_cost(
            ai.max_prompt_bytes, self.cfg.trial.max_output_tokens, ai.prices[self.model]
        )
        left = budget - self.repo.trial_spent(month_of(self.clock()))
        if left < need:
            return "the AI budget of the trial for this month is used"
        return ""

    async def ask[R: BaseModel, T](
        self,
        about: str,
        role: TrialRole,
        material: str,
        task: str,
        schema: dict[str, Any],
        kind: type[R],
        check: Callable[[R], T],
        symbol: str = BTC,
    ) -> T:
        """``check`` turns the answer into what is used, or raises ``UnusableAnswerError``."""
        t = self.cfg.trial
        found = await self._line.ask(
            Subject(about, "the AI trial", symbol, PROMPT_VERSION),
            AiRequest(
                stage=CallStage.TRIAL,
                role=role,
                model=self.model,
                effort=self.cfg.committee.ai.effort,
                max_output_tokens=t.max_output_tokens,
                system=SYSTEM,
                shared=material,
                task=task,
                schema=schema,
                timeout_seconds=float(t.call_timeout_seconds),
            ),
            lambda text: check(kind.model_validate_json(text)),
        )
        if found.value is None:
            raise NoAnswerError("; ".join(text for _, text in found.problems)[:600])
        return found.value
