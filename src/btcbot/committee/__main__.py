"""AI committee CLI: ``python -m btcbot.committee --db PATH <command>``.

snapshot  the market view the agents would receive (free, no AI)
decide    hold one meeting; costs money, within the configured monthly budget
spend     what the AI has cost this month and what is left
show      a stored decision with its requests
verify    rebuild a stored decision from the record (free, no AI)

There is no live order book here, so ``decide`` on stored data is only possible
with --research, which never leads to a trade. A snapshot can be saved with --save
and studied again with --file, for example to compare models on the same situation.
The key is read from the variable BTCBOT_ANTHROPIC_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from btcbot.committee.anthropic_provider import AnthropicProvider
from btcbot.committee.engine import Committee
from btcbot.committee.gather import gather
from btcbot.committee.replay import verify
from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import AiCall, CommitteeDecision, MarketSnapshot
from btcbot.core.time import ensure_utc, utc_now
from btcbot.storage.committee_repo import CommitteeRepository, month_of
from btcbot.storage.db import connect


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def usage_summary(calls: list[AiCall]) -> dict[str, Any]:
    return {
        "requests": len(calls),
        "status": dict(Counter(c.status.value for c in calls)),
        "input_tokens": sum(c.input_tokens for c in calls),
        "cache_read_tokens": sum(c.cache_read_tokens for c in calls),
        "cache_write_tokens": sum(c.cache_write_tokens for c in calls),
        "output_tokens": sum(c.output_tokens for c in calls),
        "charged_usd": sum(
            (c.reserved_usd if c.cost_usd is None else c.cost_usd for c in calls), Decimal(0)
        ),
        "problems": [
            f"{c.role.value} {c.stage.value} attempt {c.attempt}: {c.status.value} {c.detail}"
            for c in calls
            if c.detail
        ],
    }


def _decision(d: CommitteeDecision, calls: list[AiCall]) -> dict[str, Any]:
    hide = {g: {"__all__": {"raw_response"}} for g in ("initial_assessments", "revised_assessments")}  # fmt: skip  # noqa: E501
    return {**d.model_dump(mode="json", exclude=hide), "usage": usage_summary(calls)}


async def _decide(
    cfg: AppConfig, repo: CommitteeRepository, s: MarketSnapshot, research: bool
) -> CommitteeDecision:
    provider = AnthropicProvider.from_env()
    try:
        return await Committee(cfg.committee, provider, repo).decide(s, research=research)
    finally:
        if provider is not None:
            await provider.aclose()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.committee", description=__doc__)
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("snapshot", "decide"):
        s = sub.add_parser(name)
        s.add_argument("--symbol", default="BTCUSDT")
        s.add_argument("--at", help="ISO-8601 time with offset (default: now)")
        if name == "snapshot":
            s.add_argument("--save", help="write the snapshot to this file instead of showing it")
        else:
            s.add_argument("--file", help="a saved snapshot, instead of --symbol and --at")
            s.add_argument("--research", action="store_true", help="study only, never a trade")
    sub.add_parser("spend")
    for name in ("show", "verify"):
        s = sub.add_parser(name)
        s.add_argument("decision_id", nargs="?", help="default: the newest")
    a = p.parse_args(argv)

    cfg = load_config().config
    conn = connect(a.db)
    try:
        repo = CommitteeRepository(conn)
        if a.cmd in ("snapshot", "decide"):
            if a.cmd == "decide" and a.file:
                snap = MarketSnapshot.model_validate_json(Path(a.file).read_text("utf-8"))
            else:
                t = ensure_utc(datetime.fromisoformat(a.at)) if a.at else utc_now()
                snap = gather(conn, cfg, a.symbol, t)
            if a.cmd == "snapshot":
                if a.save:
                    Path(a.save).write_text(snap.model_dump_json() + "\n", "utf-8")
                    return 0
                body = snap.model_dump(mode="json", exclude={"payload"})
                size = len(snap.payload.encode())
                _dump({**body, "payload_bytes": size, "payload": json.loads(snap.payload)})
                return 0
            d = asyncio.run(_decide(cfg, repo, snap, a.research))
            _dump(_decision(d, repo.calls(d.decision_id)))
            return 0
        if a.cmd == "spend":
            month, limit = month_of(utc_now()), cfg.committee.ai.monthly_budget_usd
            spent = repo.spent(month)
            _dump(
                {
                    "month_utc": month,
                    "budget_usd": limit,
                    "charged_usd": spent,
                    "left_usd": limit - spent,
                    "decisions_with_ai_today": repo.decisions_with_calls(utc_now()),
                }
            )
            return 0
        newest = repo.decision_ids(1)
        decision_id = a.decision_id or (newest[0] if newest else "")
        found = repo.decision(decision_id)
        if found is None:
            raise SystemExit("no such decision")
        if a.cmd == "show":
            _dump(_decision(found[0], repo.calls(decision_id)))
            return 0
        v = asyncio.run(verify(repo, decision_id))
        _dump({"decision_id": decision_id, "reproduced": v.reproduced, "findings": v.findings})
        return 1 if v.reproduced is False else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
