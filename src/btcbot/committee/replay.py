"""Rebuild a stored decision from its stored snapshot, settings and answers.

The committee runs again, but every answer comes from the record. A request that
is not byte for byte the recorded one finds no answer, so a match proves that the
same questions with the same answers give the same decision.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from btcbot.committee.engine import REHEARSAL, Committee
from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage, ProviderError
from btcbot.config.models import CommitteeConfig
from btcbot.contracts.committee import (
    AiCall,
    CallStage,
    CallStatus,
    CommitteeDecision,
    CommitteeOutcome,
)
from btcbot.storage.committee_repo import CommitteeRepository, text_id
from btcbot.storage.db import connect

NOT_RECORDED = "this request is not in the record"


@dataclass(frozen=True)
class Verification:
    reproduced: bool | None  # None = nothing to repeat, see ``findings``
    findings: tuple[str, ...]


class RecordedAnswers:
    name = "record"

    def __init__(self, calls: Sequence[AiCall]) -> None:
        self._left: dict[str, list[AiCall]] = defaultdict(list)
        for c in sorted(calls, key=lambda c: c.attempt):
            self._left[c.request_id].append(c)

    @property
    def unused(self) -> int:
        return sum(len(v) for v in self._left.values())

    async def complete(self, request: AiRequest) -> AiAnswer:
        queue = self._left.get(request.request_id)
        if not queue:
            raise ProviderError(NOT_RECORDED)
        c = queue.pop(0)
        if c.raw_text is None:
            raise ProviderError(
                c.detail or "", retryable=bool(queue), timed_out=c.status is CallStatus.TIMEOUT
            )
        return AiAnswer(
            text=c.raw_text,
            stop_reason=c.stop_reason,
            model=c.model_id,
            usage=AiUsage(
                c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cache_write_tokens
            ),
        )


def _comparable(d: CommitteeDecision) -> dict[str, Any]:
    out = d.model_dump(mode="json", exclude={"decision_id", "completed_at", "cost_usd"})
    for e in out["debate"]:
        del e["at"]
    return out


async def _no_wait(_: float) -> None:
    await asyncio.sleep(0)


async def verify(repo: CommitteeRepository, decision_id: str) -> Verification:
    found = repo.decision(decision_id)
    if found is None:
        raise KeyError(f"unknown decision {decision_id}")
    decision, settings = found
    snapshot = repo.snapshot(decision.snapshot_id)  # its id is checked against its content
    if snapshot is None:
        return Verification(False, ("the snapshot is not stored",))
    # The Trade Supervisor asks after the committee has finished.
    calls = [c for c in repo.calls(decision_id) if c.stage is not CallStage.REVIEW]
    broken = [
        f"{c.role.value} {c.stage.value}: the stored request is incomplete or changed"
        for c in calls
        if any((repo.text(t) is None or text_id(repo.text(t) or "") != t) for t in c.text_ids)
        or text_id("\n".join(c.text_ids)) != c.request_id
    ]
    if broken:
        return Verification(False, tuple(broken))
    if not calls or decision.outcome is CommitteeOutcome.UNAVAILABLE:
        return Verification(None, (f"stopped before a result: {decision.rationale}",))

    cfg = CommitteeConfig.model_validate_json(settings)
    free = cfg.ai.model_copy(
        update={"max_decisions_per_day": 1, "min_minutes_between_decisions": 0}
    )
    record = RecordedAnswers(calls)
    conn = connect(":memory:")
    try:
        again = await Committee(
            cfg.model_copy(update={"ai": free}),
            record,
            CommitteeRepository(conn),
            clock=lambda: calls[0].started_at,
            sleep=_no_wait,
        ).decide(snapshot, research=decision.research, rehearse=REHEARSAL in decision.blockers)
    finally:
        conn.close()
    a, b = _comparable(decision), _comparable(again)
    different = [f"{k} differs" for k in a if a[k] != b[k]]
    if NOT_RECORDED in again.rationale:
        different.append("the current code asks something else than was recorded")
    if record.unused:
        different.append(f"{record.unused} recorded answers were not used")
    return Verification(not different, tuple(different))
