"""Try every kind of question on the real model (OPERATIONS.md, "Check with the real model").

    uv run python -m tests.real_model --db data/real-model.sqlite > data/real-model.json

1. A rehearsal of the committee on a stored real situation: all four rounds, also after a veto.
2. One review by the Trade Supervisor of an INVENTED trade from the tests, in a database that
   is thrown away.

Nothing here can lead to a trade. It uses the subscription or key of this computer.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from btcbot.committee.__main__ import usage_summary
from btcbot.committee.claude_code_provider import ClaudeCodeProvider
from btcbot.committee.engine import Committee
from btcbot.committee.provider import AiProvider
from btcbot.committee.providers import open_provider
from btcbot.committee.replay import verify
from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import AiCall, CallStage, MarketSnapshot
from btcbot.contracts.supervision import ReviewArea
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.supervisor.engine import Supervisor
from btcbot.supervisor.rules import Case
from tests.committee_helpers import NOW
from tests.test_supervisor import case

SITUATION = Path("tests/fixtures/committee/ethusdt_2026-12-21T0000Z.json")


def usage(calls: list[AiCall]) -> dict[str, Any]:
    took = [(c.finished_at - c.started_at).total_seconds() for c in calls if c.finished_at]
    return {**usage_summary(calls), "slowest_answer_seconds": max(took, default=None)}


async def rehearse(cfg: AppConfig, ai: AiProvider, repo: CommitteeRepository) -> dict[str, Any]:
    s = MarketSnapshot.model_validate_json(SITUATION.read_text("utf-8"))
    d = await Committee(cfg.committee, ai, repo).decide(s, rehearse=True)
    calls = repo.calls(d.decision_id)
    v = await verify(repo, d.decision_id)
    return {
        "every_round_held": any(c.stage is CallStage.FINAL for c in calls) and not d.missing_agents,
        "rebuilt_from_the_record": v.reproduced,
        "findings": v.findings,
        "per_round": {
            stage.value: usage([c for c in calls if c.stage is stage])
            for stage in CallStage
            if stage not in (CallStage.REVIEW, CallStage.TRIAL)
        },
        "decision": d.model_dump(mode="json"),
    }


async def review(cfg: AppConfig, ai: AiProvider, c: Case) -> dict[str, Any]:
    conn = connect(":memory:")
    try:
        repo = CommitteeRepository(conn)
        r = await Supervisor(cfg, ai, repo, MemoryRepository(conn), clock=lambda: NOW).review(c)
        assert c.decision is not None
        calls = repo.calls(c.decision.decision_id)
        return {
            "about": "an invented trade",
            "answered": r.ai_model is not None,
            "verdict": r.verdict.value,
            "opinion": next(f.reason for f in r.findings if f.area is ReviewArea.AI),
            "usage": usage_summary(calls),
            "answers": [x.raw_text for x in calls],
        }
    finally:
        conn.close()


async def check(cfg: AppConfig, ai: AiProvider, db: str, c: Case) -> dict[str, Any]:
    conn = connect(db)
    try:
        meeting = await rehearse(cfg, ai, CommitteeRepository(conn))
        verdict = await review(cfg, ai, c)
    finally:
        conn.close()
    good = meeting["every_round_held"] and meeting["rebuilt_from_the_record"]
    passed = bool(good and verdict["answered"])
    return {"passed": passed, "committee": meeting, "supervisor": verdict}


async def _main(db: str, c: Case) -> int:
    cfg = load_config().config
    ai = open_provider(cfg.committee.ai)
    print("Asking the model, this takes a few minutes ...", file=sys.stderr)
    try:
        out = await check(cfg, ai, db, c)
        if isinstance(ai, ClaudeCodeProvider):
            out["subscription_used"] = ai.use
    finally:
        await ai.aclose()
    print(json.dumps(out, indent=2, default=str))
    print("PASSED" if out["passed"] else "NOT PASSED, see the file", file=sys.stderr)
    return 0 if out["passed"] else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(prog="python -m tests.real_model", description=__doc__)
    p.add_argument("--db", required=True)
    sys.exit(asyncio.run(_main(p.parse_args().db, case())))
