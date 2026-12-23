"""The interface to an AI provider, and the price of a request."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from btcbot.config.models import PROMPT_OVERHEAD_TOKENS, AiPrice
from btcbot.contracts.committee import (
    AgentRole,
    CallStage,
    ReviewerRole,
    TrialRole,
    canonical_json,
)
from btcbot.storage.committee_repo import text_id

_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class AiRequest:
    """One question without tools, memory or access to anything but its own text."""

    stage: CallStage
    role: AgentRole | ReviewerRole | TrialRole
    model: str
    effort: str
    max_output_tokens: int
    system: str
    shared: str  # the snapshot; the same for every agent, so it can be cached
    task: str
    schema: dict[str, Any]
    timeout_seconds: float

    @property
    def texts(self) -> tuple[str, ...]:
        """Everything that determines the answer, in the order it is stored."""
        settings = canonical_json(
            {
                "model": self.model,
                "effort": self.effort,
                "max_output_tokens": self.max_output_tokens,
                "stage": self.stage.value,
                "role": self.role.value,
            }
        )
        return (self.system, self.shared, self.task, canonical_json(self.schema), settings)

    @property
    def request_id(self) -> str:
        return text_id("\n".join(text_id(t) for t in self.texts))

    @property
    def prompt_bytes(self) -> int:
        return sum(len(t.encode()) for t in self.texts[:4])


@dataclass(frozen=True)
class AiUsage:
    input_tokens: int = 0  # not cached
    output_tokens: int = 0  # includes the model's reasoning
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class AiAnswer:
    text: str
    stop_reason: str | None  # only "end_turn" is a complete answer
    model: str
    usage: AiUsage = field(default_factory=AiUsage)
    request_id: str | None = None


class ProviderError(Exception):
    """The request failed. ``charged`` is False only if it surely cost nothing."""

    def __init__(
        self,
        detail: str,
        *,
        retryable: bool = False,
        charged: bool = True,
        timed_out: bool = False,
        wait_seconds: float | None = None,
        exhausted: bool = False,
    ) -> None:
        super().__init__(detail)
        self.retryable = retryable
        self.charged = charged
        self.timed_out = timed_out
        self.wait_seconds = wait_seconds
        self.exhausted = exhausted  # a usage limit: nothing more to expect for now


class AiProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def complete(self, request: AiRequest) -> AiAnswer: ...


def cost_of(u: AiUsage, p: AiPrice) -> Decimal:
    """Price of the tokens reported by the provider."""
    prompt = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
    if prompt > p.max_prompt_tokens:
        raise ValueError(f"{prompt} prompt tokens: no price configured above {p.max_prompt_tokens}")
    return (
        u.input_tokens * p.input
        + u.cache_write_tokens * p.cache_write
        + u.cache_read_tokens * p.cache_read
        + u.output_tokens * p.output
    ) / _MILLION


def worst_cost(prompt_bytes: int, max_output_tokens: int, p: AiPrice) -> Decimal:
    """Upper bound before sending: every byte a token, all at the dearest input
    rate, and the longest answer allowed."""
    tokens = prompt_bytes + PROMPT_OVERHEAD_TOKENS
    return (
        math.ceil(tokens) * max(p.input, p.cache_write) + max_output_tokens * p.output
    ) / _MILLION
