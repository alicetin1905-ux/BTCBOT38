"""Sending one question to the AI, within the budget and limits of ``[committee.ai]``.

The committee and the Trade Supervisor use the same line, so they share one budget.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from pydantic import ValidationError

from btcbot.committee.provider import (
    AiAnswer,
    AiProvider,
    AiRequest,
    AiUsage,
    ProviderError,
    cost_of,
    worst_cost,
)
from btcbot.config.models import CommitteeAiConfig
from btcbot.contracts.committee import AiCall, CallStatus
from btcbot.core.time import ensure_utc
from btcbot.storage.committee_repo import BudgetExceededError, CommitteeRepository, text_id

#: Longest wait before a retry; a provider asking for more is treated as unavailable.
_MAX_WAIT_SECONDS = 30.0


class UnusableAnswerError(ValueError):
    """The model answered, but not with something that can count."""


@dataclass(frozen=True)
class Subject:
    """What a question is about, for the record."""

    decision_id: str
    snapshot_id: str
    symbol: str
    prompt_version: str


@dataclass
class Answer[T]:
    value: T | None = None
    problems: list[tuple[int, str]] = field(default_factory=list)  # (attempt, text)
    out_of_budget: bool = False


@dataclass(frozen=True)
class _Sent[T]:
    value: T | None
    problem: str = ""
    wait: float | None = None  # seconds before a retry; None = a retry is pointless
    exhausted: bool = False


class AiLine:
    def __init__(
        self,
        ai: CommitteeAiConfig,
        provider: AiProvider | None,
        repo: CommitteeRepository,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._ai, self._provider, self._repo = ai, provider, repo
        self._clock, self._sleep = clock, sleep
        self._slots = asyncio.Semaphore(ai.max_concurrent_calls)

    async def ask[T](self, about: Subject, r: AiRequest, read: Callable[[str], T]) -> Answer[T]:
        """At most ``max_attempts`` times. Without a value there is no usable answer."""
        out, who = Answer[T](), f"{r.role.value} {r.stage.value}"
        if r.prompt_bytes > self._ai.max_prompt_bytes:
            out.problems.append((0, f"{who}: prompt of {r.prompt_bytes} bytes is too long"))
            return out
        for attempt in range(1, self._ai.max_attempts + 1):
            async with self._slots:
                try:
                    call = self._reserve(about, r, attempt)
                except BudgetExceededError as e:
                    out.out_of_budget = True
                    out.problems.append((attempt, f"{who}: {e}"))
                    return out
                sent = await self._send(call, r, read)
            if sent.value is not None:
                out.value = sent.value
                return out
            out.out_of_budget = out.out_of_budget or sent.exhausted
            out.problems.append((attempt, f"{who} attempt {attempt}: {sent.problem}"))
            if sent.wait is None or attempt == self._ai.max_attempts:
                return out
            await self._sleep(sent.wait)
        return out

    def _reserve(self, about: Subject, r: AiRequest, attempt: int) -> AiCall:
        assert self._provider is not None
        price = self._ai.prices[r.model]
        call = AiCall(
            call_id=uuid.uuid4().hex,
            decision_id=about.decision_id,
            snapshot_id=about.snapshot_id,
            symbol=about.symbol,
            stage=r.stage,
            role=r.role,
            attempt=attempt,
            provider=self._provider.name,
            model_id=r.model,
            prompt_version=about.prompt_version,
            request_id=r.request_id,
            text_ids=tuple(text_id(t) for t in r.texts),
            started_at=ensure_utc(self._clock()),
            reserved_usd=worst_cost(r.prompt_bytes, r.max_output_tokens, price),
        )
        self._repo.reserve(call, r.texts, self._ai.monthly_budget_usd)
        return call

    async def _send[T](self, call: AiCall, r: AiRequest, read: Callable[[str], T]) -> _Sent[T]:
        """One request. Whatever happens, the call is settled with its real cost, or
        with the full reservation when the real cost is unknown."""
        assert self._provider is not None
        try:
            async with asyncio.timeout(r.timeout_seconds):
                a = await self._provider.complete(r)
        except asyncio.CancelledError:
            self._settle(call, CallStatus.TIMEOUT, call.reserved_usd, "stopped: out of time")
            raise
        except TimeoutError:
            return self._failed(call, ProviderError("timed out", retryable=True, timed_out=True))
        except ProviderError as e:
            return self._failed(call, e)
        except Exception as e:  # a provider fault must never stop the system
            return self._failed(call, ProviderError(f"{type(e).__name__}: {str(e)[:300]}"))

        value: T | None = None
        status, detail, again = CallStatus.OK, "", False
        cost = call.reserved_usd
        try:
            cost = cost_of(a.usage, self._ai.prices[r.model])
        except ValueError as e:
            status, detail = CallStatus.ERROR, str(e)
        if status is not CallStatus.OK:
            pass
        elif a.model != r.model:
            status, detail = CallStatus.ERROR, f"answered by {a.model}, not {r.model}"
        elif a.stop_reason == "refusal":
            status, detail = CallStatus.REFUSED, "the model refused to answer"
        elif a.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            status, detail, again = CallStatus.TRUNCATED, f"cut off: {a.stop_reason}", True
        elif a.stop_reason != "end_turn":
            status, detail, again = CallStatus.INVALID, f"stopped with {a.stop_reason}", True
        else:
            try:
                value = read(a.text)
            except ValidationError as e:
                first = e.errors(include_url=False, include_input=False)[0]
                where = ".".join(str(x) for x in first["loc"]) or "answer"
                status, detail, again = CallStatus.INVALID, f"{where}: {first['msg']}", True
            except UnusableAnswerError as e:
                status, detail, again = CallStatus.INVALID, str(e), True
        self._settle(call, status, cost, detail or None, a.usage, a)
        return _Sent(value, f"{status.value}: {detail}", 0.0 if again else None)

    def _failed[T](self, call: AiCall, e: ProviderError) -> _Sent[T]:
        status = CallStatus.TIMEOUT if e.timed_out else CallStatus.ERROR
        self._settle(call, status, call.reserved_usd if e.charged else Decimal(0), str(e))
        wait = max(1.0, e.wait_seconds or 0.0)
        again = e.retryable and wait <= _MAX_WAIT_SECONDS
        return _Sent(None, f"{status.value}: {e}", wait if again else None, e.exhausted)

    def _settle(
        self,
        call: AiCall,
        status: CallStatus,
        cost: Decimal,
        detail: str | None,
        usage: AiUsage | None = None,
        answer: AiAnswer | None = None,
    ) -> None:
        u = usage or AiUsage()
        self._repo.settle(
            AiCall.model_validate(
                {
                    **call.model_dump(),
                    "status": status,
                    "cost_usd": cost,
                    "finished_at": ensure_utc(self._clock()),
                    "input_tokens": u.input_tokens,
                    "output_tokens": u.output_tokens,
                    "cache_read_tokens": u.cache_read_tokens,
                    "cache_write_tokens": u.cache_write_tokens,
                    "stop_reason": answer.stop_reason if answer else None,
                    "provider_request_id": answer.request_id if answer else None,
                    "raw_text": answer.text if answer else None,
                    "detail": detail,
                }
            )
        )
