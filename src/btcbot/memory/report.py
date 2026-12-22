"""What the memory says at a moment. Good decisions and good results are counted apart."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.contracts.memory import Alternative, DecisionKind, DecisionRecord, Outcome
from btcbot.memory.alternatives import lessons, one_per_setup
from btcbot.memory.calibration import calibrate, scored
from btcbot.storage.memory_repo import MemoryRepository


def process_and_result(
    records: list[DecisionRecord], results: dict[str, Outcome]
) -> dict[str, dict[str, int]]:
    """Was the decision made with all information, and did it earn? The two are independent:
    one is known at the decision, the other only afterwards."""
    out = {k: {"profit": 0, "loss": 0} for k in ("complete", "incomplete")}
    for r in records:
        o = results.get(r.record_id)
        if r.kind is DecisionKind.TRADE and o is not None and o.filled:
            row = out["complete" if r.complete else "incomplete"]
            row["profit" if o.net_r > 0 else "loss"] += 1
    return out


def missed(records: list[DecisionRecord], signalled: dict[str, Outcome]) -> dict[str, Any]:
    """Refused trades followed on paper, per gate that stopped them. Profit here does not
    mean that the refusal was wrong."""
    out: dict[str, Any] = {}
    for r in one_per_setup([r for r in records if r.kind is DecisionKind.REJECTED]):
        o = signalled.get(r.record_id)
        if o is None or not o.filled or r.stopped_by is None:
            continue
        row = out.setdefault(r.stopped_by.value, {"refused": 0, "would_have_won": 0, "sum_r": 0})
        row["refused"] += 1
        row["would_have_won"] += o.net_r > 0
        row["sum_r"] += o.net_r
    return out


def overview(
    memory: MemoryRepository,
    cfg: AppConfig,
    at: datetime,
    strategy_id: str | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Everything known at ``at``; later decisions and results are not read."""
    records = [r for r in memory.records(at, strategy_id) if version in (None, r.strategy_version)]
    ids = {r.record_id for r in records}

    def known(a: Alternative | None) -> dict[str, Outcome]:
        return {k: o for k, o in memory.outcomes(at, a).items() if k in ids}

    by: dict[Alternative, dict[str, Outcome]] = {a: known(a) for a in Alternative}
    signalled = by[Alternative.AS_SIGNALLED]
    per_version = sorted({(r.strategy_id, r.strategy_version) for r in records if r.strategy_id})
    return {
        "as_of": at,
        "decisions": dict(Counter(f"{r.source} {r.kind.value}" for r in records)),
        "process_and_result": process_and_result(records, known(None)),
        "refused_trades": missed(records, signalled),
        "alternatives": {
            f"{s} {v}": [
                x.model_dump(mode="json")
                for x in lessons(
                    [r for r in records if (r.strategy_id, r.strategy_version) == (s, v)], by, cfg
                )
            ]
            for s, v in per_version
        },
        "calibration": calibrate(scored(records, signalled, at), at, cfg).model_dump(mode="json"),
        "note": "Observations on simulated trades, not advice. Nothing here changes a strategy,"
        " a setting or a limit.",
    }
