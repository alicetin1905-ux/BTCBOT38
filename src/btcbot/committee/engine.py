"""The committee meeting: five separate assessments, cross-examination, revision,
Head Trader synthesis. Code decides what counts; models only supply opinions.

Every way of not getting a complete, checked set of answers ends in NO_TRADE.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, TypeVar

from pydantic import ValidationError

from btcbot.committee.prompts import (
    PROMPT_VERSION,
    SYSTEM,
    answer_schema,
    shared_text,
    task_text,
)
from btcbot.committee.provider import (
    AiAnswer,
    AiProvider,
    AiRequest,
    AiUsage,
    ProviderError,
    cost_of,
    worst_cost,
)
from btcbot.committee.replies import (
    AssessmentReply,
    ChallengeReply,
    HeadReply,
    Leaf,
    RiskReply,
    check_evidence,
    leaves,
)
from btcbot.committee.scoring import component_scores, disagreements, final_score, weights_of
from btcbot.config.models import CommitteeConfig
from btcbot.contracts.committee import (
    AgentAssessment,
    AgentRole,
    AiCall,
    CallStage,
    CallStatus,
    CommitteeDecision,
    CommitteeOutcome,
    DebateEntry,
    MarketSnapshot,
)
from btcbot.contracts.common import SignalAction
from btcbot.core.time import ensure_utc, from_epoch_ms, utc_now
from btcbot.storage.committee_repo import (
    BudgetExceededError,
    CommitteeRepository,
    month_of,
    text_id,
)

ANALYSTS = tuple(r for r in AgentRole if r is not AgentRole.HEAD_TRADER)
#: Requests of a full meeting without retries: 5 + 5 + 4 + 1.
FULL_MEETING_CALLS = 2 * len(AgentRole) + len(ANALYSTS) + 1
#: Longest wait before a retry; a provider asking for more is treated as unavailable.
_MAX_WAIT_SECONDS = 30.0

T = TypeVar("T")


class UnusableAnswerError(ValueError):
    """The model answered, but not with something that can count."""


@dataclass(frozen=True)
class _Sent[T]:
    value: T | None
    problem: str = ""
    wait: float | None = None  # seconds before a retry; None = a retry is pointless
    exhausted: bool = False


@dataclass
class _Meeting:
    """Working state of one decision."""

    decision_id: str
    snapshot: MarketSnapshot
    known: dict[str, Leaf]
    initial: list[AgentAssessment] = field(default_factory=list)
    debate: list[DebateEntry] = field(default_factory=list)
    revised: list[AgentAssessment] = field(default_factory=list)
    missing: list[AgentRole] = field(default_factory=list)
    #: (round, agent, attempt, text): answers arrive in any order, reports do not.
    problems: list[tuple[int, int, int, str]] = field(default_factory=list)
    unresolved: tuple[str, ...] = ()
    strategy_id: str | None = None
    out_of_budget: bool = False

    def note(
        self, text: str, stage: CallStage | None = None, role: AgentRole | None = None, n: int = 0
    ) -> None:
        self.problems.append(
            (
                list(CallStage).index(stage) if stage else -1,
                list(AgentRole).index(role) if role else -1,
                n,
                text,
            )
        )

    @property
    def report(self) -> list[str]:
        return [p[-1] for p in sorted(self.problems)]


class Committee:
    def __init__(
        self,
        cfg: CommitteeConfig,
        provider: AiProvider | None,
        repo: CommitteeRepository,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        *,
        why_no_provider: str = "not set up",
    ) -> None:
        self.cfg = cfg
        self.provider = provider
        self.why_no_provider = why_no_provider
        self.repo = repo
        self._clock = clock
        self._sleep = sleep
        self._slots = asyncio.Semaphore(cfg.ai.max_concurrent_calls)

    # ------------------------------------------------------------- meeting
    async def decide(
        self, snapshot: MarketSnapshot, *, research: bool = False
    ) -> CommitteeDecision:
        """Hold one meeting and store everything about it.

        ``research`` also studies a snapshot that is blocked or old. Its outcome is
        always NO_TRADE; budget and limits apply as usual.
        """
        now = ensure_utc(self._clock())
        if snapshot.as_of > now:
            raise ValueError("the snapshot is from the future")
        self.repo.save_snapshot(snapshot)
        m = _Meeting(uuid.uuid4().hex, snapshot, leaves(snapshot.payload))
        blockers = list(snapshot.blockers)
        age = now - snapshot.as_of
        if age > timedelta(seconds=self.cfg.ai.max_snapshot_age_seconds):
            blockers.append(f"the snapshot is {age.total_seconds():.0f} seconds old")
        if research:
            blockers.append("research mode")
        if blockers and not research:
            return self._close(m, blockers, research, CommitteeOutcome.BLOCKED)
        if limit := self._limit(m, now):
            m.note(limit)
            return self._close(m, blockers, research, CommitteeOutcome.UNAVAILABLE)
        try:
            async with asyncio.timeout(float(self.cfg.ai.decision_timeout_seconds)):
                await self._rounds(m)
        except TimeoutError:
            m.note(f"no decision within {self.cfg.ai.decision_timeout_seconds} seconds")
            return self._close(m, blockers, research, CommitteeOutcome.UNAVAILABLE)
        return self._close(m, blockers, research, None)

    def _limit(self, m: _Meeting, now: datetime) -> str | None:
        """The first reason why the AI may not be used now."""
        ai = self.cfg.ai
        if self.provider is None:
            return f"no AI provider: {self.why_no_provider}"
        if self.repo.decisions_with_calls(now) >= ai.max_decisions_per_day:
            return f"daily maximum of {ai.max_decisions_per_day} AI decisions reached"
        last = self.repo.last_call_ms(m.snapshot.symbol)
        gap = timedelta(minutes=ai.min_minutes_between_decisions)
        if last is not None and now - from_epoch_ms(last) < gap:
            return f"last AI decision on {m.snapshot.symbol} was less than {gap} ago"
        # Do not start a meeting that the budget cannot finish.
        need = FULL_MEETING_CALLS * max(
            worst_cost(ai.max_prompt_bytes, ai.max_output_tokens, ai.prices[ai.model_for(r)])
            for r in AgentRole
        )
        left = ai.monthly_budget_usd - self.repo.spent(month_of(now))
        if left < need:
            return (
                f"monthly AI budget: {left:.4f} of {ai.monthly_budget_usd} USD left,"
                f" a full meeting could cost {need:.4f}"
            )
        return None

    async def _rounds(self, m: _Meeting) -> None:
        """Each round starts only when every answer of the previous one is usable."""
        first = await self._all(m, AgentRole, lambda r: self._assess(m, CallStage.INITIAL, r))
        m.initial.extend(first)
        if m.missing or any(a.veto for a in first):
            return
        if all(a.direction is SignalAction.NO_TRADE for a in first):
            return  # unanimous and independent: nothing to debate
        exchanged = await self._all(m, AgentRole, lambda r: self._challenge(m, r))
        m.debate.extend(e for group in exchanged for e in group)
        if m.missing:
            return
        second = await self._all(m, ANALYSTS, lambda r: self._assess(m, CallStage.REVISED, r))
        m.revised.extend(second)
        if m.missing or any(a.veto for a in second):
            return
        m.revised.extend(
            await self._all(
                m, (AgentRole.HEAD_TRADER,), lambda r: self._assess(m, CallStage.FINAL, r)
            )
        )

    async def _all(
        self,
        m: _Meeting,
        roles: Sequence[AgentRole] | type[AgentRole],
        ask: Callable[[AgentRole], Awaitable[T | None]],
    ) -> list[T]:
        """Ask all roles at the same time; note who gave no usable answer."""
        order = tuple(roles)
        answers = await asyncio.gather(*(ask(r) for r in order))
        m.missing.extend(r for r, a in zip(order, answers, strict=True) if a is None)
        return [a for a in answers if a is not None]

    # ------------------------------------------------------------- answers
    async def _assess(
        self, m: _Meeting, stage: CallStage, role: AgentRole
    ) -> AgentAssessment | None:
        kind: type[AssessmentReply] = AssessmentReply
        if stage is CallStage.FINAL:
            kind = HeadReply
        elif role is AgentRole.RISK_CONTRARIAN:
            kind = RiskReply
        stage_name: Literal["INITIAL", "REVISED"] = (
            "INITIAL" if stage is CallStage.INITIAL else "REVISED"
        )

        def read(text: str) -> AgentAssessment:
            r = kind.model_validate_json(text)
            good, bad = check_evidence(r.evidence, m.known)
            if len(good) < self.cfg.ai.min_verified_evidence:
                raise UnusableAnswerError(
                    f"only {len(good)} evidence items match the snapshot; rejected: "
                    + ("; ".join(bad) or "none")
                )
            if r.direction is not SignalAction.NO_TRADE and r.invalidation is None:
                raise UnusableAnswerError("a direction without an invalidation")
            veto = isinstance(r, RiskReply) and r.veto
            if isinstance(r, RiskReply) and r.veto and r.veto_reason is None:
                raise UnusableAnswerError("a veto without a reason")
            if isinstance(r, HeadReply):
                self._check_choice(m.snapshot, r)
                m.unresolved, m.strategy_id = tuple(r.unresolved), r.strategy_id
            return AgentAssessment(
                agent_role=role,
                stage=stage_name,
                snapshot_id=m.snapshot.snapshot_id,
                as_of=m.snapshot.as_of,
                direction=r.direction,
                score=r.score,
                confidence=r.confidence,
                evidence=good,
                rejected_evidence=bad,
                contradictions=tuple(r.contradictions),
                missing_data=tuple(r.missing_data),
                invalidation=r.invalidation,
                recommendation=r.recommendation,
                veto=veto,
                veto_reason=r.veto_reason if isinstance(r, RiskReply) else None,
                prompt_version=PROMPT_VERSION,
                model_id=self.cfg.ai.model_for(role),
                raw_response=text,
            )

        # A round is added to the meeting only when it is complete, so the first round
        # sees nothing and nobody sees an answer from his own round.
        task = task_text(stage, role, m.initial, m.debate, m.revised)
        return await self._ask(m, stage, role, task, read)

    @staticmethod
    def _check_choice(s: MarketSnapshot, r: HeadReply) -> None:
        """The Head Trader may only select what the filters and strategies offer."""
        by_id: Mapping[str, SignalAction] = {c.strategy_id: c.action for c in s.candidates}
        if r.direction is SignalAction.NO_TRADE:
            if r.strategy_id is not None:
                raise UnusableAnswerError("NO_TRADE with a selected strategy")
            return
        if r.direction.value not in {d.value for d in s.permitted}:
            raise UnusableAnswerError(f"{r.direction.value} is not a permitted direction")
        if by_id and r.strategy_id is None:
            raise UnusableAnswerError("a direction without a strategy")
        if r.strategy_id is not None and by_id.get(r.strategy_id) is not r.direction:
            raise UnusableAnswerError(f"{r.strategy_id} is not a {r.direction.value} candidate")

    async def _challenge(self, m: _Meeting, role: AgentRole) -> tuple[DebateEntry, ...] | None:
        def read(text: str) -> tuple[DebateEntry, ...]:
            r = ChallengeReply.model_validate_json(text)
            out = []
            for c in r.challenges:
                if c.to_role is role:
                    raise UnusableAnswerError("an agent cannot challenge itself")
                good, bad = check_evidence(c.evidence, m.known)
                out.append(
                    DebateEntry(
                        from_role=role,
                        to_role=c.to_role,
                        argument=c.argument,
                        at=ensure_utc(self._clock()),
                        evidence=good,
                        rejected_evidence=bad,
                    )
                )
            return tuple(out)

        return await self._ask(
            m, CallStage.CHALLENGE, role, task_text(CallStage.CHALLENGE, role, m.initial), read
        )

    # ------------------------------------------------------------ requests
    async def _ask(
        self,
        m: _Meeting,
        stage: CallStage,
        role: AgentRole,
        task: str,
        read: Callable[[str], T],
    ) -> T | None:
        """Send one question, at most ``max_attempts`` times. None = no usable answer."""
        ai = self.cfg.ai
        request = AiRequest(
            stage=stage,
            role=role,
            model=ai.model_for(role),
            effort=ai.effort,
            max_output_tokens=ai.max_output_tokens,
            system=SYSTEM,
            shared=shared_text(m.snapshot),
            task=task,
            schema=answer_schema(stage, role, m.snapshot),
            timeout_seconds=float(ai.call_timeout_seconds),
        )
        who = f"{role.value} {stage.value}"
        if request.prompt_bytes > ai.max_prompt_bytes:
            m.note(f"{who}: prompt of {request.prompt_bytes} bytes is too long", stage, role)
            return None
        for attempt in range(1, ai.max_attempts + 1):
            async with self._slots:
                try:
                    call = self._reserve(m, request, attempt)
                except BudgetExceededError as e:
                    m.out_of_budget = True
                    m.note(f"{who}: {e}", stage, role, attempt)
                    return None
                sent = await self._send(call, request, read)
            if sent.value is not None:
                return sent.value
            m.out_of_budget = m.out_of_budget or sent.exhausted
            m.note(f"{who} attempt {attempt}: {sent.problem}", stage, role, attempt)
            if sent.wait is None or attempt == ai.max_attempts:
                return None
            await self._sleep(sent.wait)
        return None

    def _reserve(self, m: _Meeting, r: AiRequest, attempt: int) -> AiCall:
        assert self.provider is not None
        ai = self.cfg.ai
        call = AiCall(
            call_id=uuid.uuid4().hex,
            decision_id=m.decision_id,
            snapshot_id=m.snapshot.snapshot_id,
            symbol=m.snapshot.symbol,
            stage=r.stage,
            role=r.role,
            attempt=attempt,
            provider=self.provider.name,
            model_id=r.model,
            prompt_version=PROMPT_VERSION,
            request_id=r.request_id,
            text_ids=tuple(text_id(t) for t in r.texts),
            started_at=ensure_utc(self._clock()),
            reserved_usd=worst_cost(r.prompt_bytes, r.max_output_tokens, ai.prices[r.model]),
        )
        self.repo.reserve(call, r.texts, ai.monthly_budget_usd)
        return call

    async def _send(self, call: AiCall, r: AiRequest, read: Callable[[str], T]) -> _Sent[T]:
        """One request. Whatever happens, the call is settled with its real cost, or
        with the full reservation when the real cost is unknown."""
        assert self.provider is not None
        try:
            async with asyncio.timeout(r.timeout_seconds):
                a = await self.provider.complete(r)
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
            cost = cost_of(a.usage, self.cfg.ai.prices[r.model])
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

    def _failed(self, call: AiCall, e: ProviderError) -> _Sent[T]:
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
        self.repo.settle(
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

    # ------------------------------------------------------------ decision
    def _close(
        self,
        m: _Meeting,
        blockers: Sequence[str],
        research: bool,
        forced: CommitteeOutcome | None,
    ) -> CommitteeDecision:
        weights = weights_of(self.cfg.weights)
        revised = {a.agent_role: a for a in m.revised}
        head = revised.get(AgentRole.HEAD_TRADER)
        vetoes = [a for a in (*m.initial, *m.revised) if a.veto]
        action = head.direction if head else None
        scores: dict[str, float] = {}
        total: Decimal | None = None
        if action is not None and action is not SignalAction.NO_TRADE:
            scores = component_scores(action, revised)
            total = final_score(scores, weights)

        if forced is not None:
            outcome, why = forced, "; ".join([*m.report, *blockers])
        elif vetoes:
            outcome, why = CommitteeOutcome.VETOED, f"risk veto: {vetoes[-1].veto_reason}"
        elif m.missing:
            outcome = (
                CommitteeOutcome.UNAVAILABLE if m.out_of_budget else CommitteeOutcome.INCOMPLETE
            )
            why = "; ".join(m.report)
        elif total is None:
            why = "the Head Trader recommends no trade" if head else "all agents prefer no trade"
            outcome = CommitteeOutcome.NO_TRADE
        elif total < self.cfg.reject_below:
            outcome = CommitteeOutcome.BELOW_THRESHOLD
            why = f"score {total:.2f} is below {self.cfg.reject_below}"
        elif blockers:
            outcome, why = CommitteeOutcome.BLOCKED, "; ".join(blockers)
        else:
            outcome = CommitteeOutcome.CANDIDATE
            why = f"score {total:.2f} for {action}; the Risk Engine decides"
        cost = sum(
            (
                c.reserved_usd if c.cost_usd is None else c.cost_usd
                for c in self.repo.calls(m.decision_id)
            ),
            Decimal(0),
        )
        trade = outcome is CommitteeOutcome.CANDIDATE and action is not None
        decision = CommitteeDecision(
            decision_id=m.decision_id,
            snapshot_id=m.snapshot.snapshot_id,
            as_of=m.snapshot.as_of,
            completed_at=ensure_utc(self._clock()),
            outcome=outcome,
            research=research,
            initial_assessments=tuple(m.initial),
            debate=tuple(m.debate),
            revised_assessments=tuple(m.revised),
            missing_agents=tuple(dict.fromkeys(m.missing)),
            disagreements=(
                *disagreements(m.initial, m.revised),
                *(f"{AgentRole.HEAD_TRADER.value}: {u}" for u in m.unresolved),
            ),
            blockers=tuple(blockers),
            component_weights={k: float(w) for k, w in weights.items()},
            component_scores=scores,
            reject_below=float(self.cfg.reject_below),
            high_quality_at=float(self.cfg.high_quality_at),
            final_score=None if total is None else float(total),
            recommended_action=action,
            strategy_id=m.strategy_id if head else None,
            final_action=action if trade and action else SignalAction.NO_TRADE,
            risk_veto=bool(vetoes),
            rationale=why,
            cost_usd=cost,
        )
        self.repo.save_decision(decision, m.snapshot.symbol, self.cfg.model_dump_json())
        return decision
