"""Turn stored decisions into memory records.

Everything comes from tables that are written at the decision and never change afterwards:
the proposal, the judgement of the Risk Engine with its inputs, the committee decision with
its snapshot, and the review of the supervisor. A record is made once and kept.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.committee import CommitteeDecision, CommitteeOutcome, MarketSnapshot
from btcbot.contracts.common import Bias, Direction
from btcbot.contracts.memory import (
    DecisionKind,
    DecisionRecord,
    Fact,
    Gate,
    Outcome,
    SetupFeatures,
    digest,
)
from btcbot.contracts.supervision import SupervisorReview
from btcbot.contracts.trading import RiskApproval, StrategySignal, TradeProposal, TradeState
from btcbot.core.time import ensure_utc, to_epoch_ms
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.memory_repo import ACCOUNT, MemoryRepository
from btcbot.storage.paper_repo import PaperRepository

PAPER = "PAPER"
#: The market around a proposal, for accounts without committee snapshots.
Look = Callable[[TradeProposal], SetupFeatures]


def _json(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _number(x: Any) -> float | None:
    return float(x) if isinstance(x, int | float | str) and x != "" else None


def features(
    snapshot: MarketSnapshot, cfg: AppConfig, direction: Direction | None, strategy: str | None
) -> SetupFeatures:
    """From the snapshot that the committee saw."""
    body = json.loads(snapshot.payload)
    tf = body.get("timeframes", {})
    high, fast = tf.get(cfg.timeframes.regime.value, {}), tf.get(cfg.timeframes.momentum.value, {})
    trend = tf.get(cfg.timeframes.trend.value, {})
    regime = high.get("regime", {}).get("primary")
    btc = body.get("btc_influence", {}).get(direction.value, {}) if direction else {}
    chosen = next((c for c in snapshot.candidates if c.strategy_id == strategy), None)
    return SetupFeatures(
        regime=RegimeLabel(regime) if regime else None,
        trend_4h=Bias(high["trend"]) if high.get("trend") else None,
        rsi=_number(fast.get("indicators", {}).get("rsi")),
        relative_volume=_number(fast.get("indicators", {}).get("relative_volume")),
        atr_pct=_number(trend.get("indicators", {}).get("atr_pct")),
        btc_score=_number(btc.get("score")),
        spread_bps=_number((body.get("microstructure") or {}).get("spread_bps")),
        room_r=chosen.risk.room_r if chosen and chosen.risk else None,
        stop_atr=chosen.risk.stop_distance_atr if chosen and chosen.risk else None,
    )


def _committee_facts(d: CommitteeDecision, s: MarketSnapshot) -> list[Fact]:
    return [
        Fact(name="snapshot", as_of=s.as_of, payload=s.model_dump_json()),
        Fact(name="committee", as_of=d.completed_at, payload=d.model_dump_json()),
    ]


def _stopped(a: RiskApproval) -> Gate | None:
    if a.approved:
        return None
    for name, gate in (("committee", Gate.COMMITTEE), ("supervisor", Gate.SUPERVISOR)):
        if a.checks.get(name) is False:
            return gate
    return Gate.RISK_ENGINE


def from_proposal(
    p: TradeProposal,
    a: RiskApproval,
    context: Mapping[str, Any],
    *,
    source: str,
    decision: CommitteeDecision | None,
    snapshot: MarketSnapshot | None,
    review: SupervisorReview | None,
    seen: SetupFeatures,
) -> DecisionRecord:
    """A concrete trade that reached the Risk Engine, approved or not."""
    t = a.decided_at
    rest = {k: v for k, v in context.items() if k not in ("btc", "events", "regime")}
    facts = [
        Fact(name="proposal", as_of=p.created_at, payload=p.model_dump_json()),
        Fact(
            name="risk",
            as_of=t,
            payload=_json({"approval": a.model_dump(mode="json"), "context": rest}),
        ),
    ]
    if decision is not None and snapshot is not None:
        facts += _committee_facts(decision, snapshot)
    if review is not None:
        facts.append(
            Fact(name="supervisor", as_of=review.completed_at, payload=review.model_dump_json())
        )
    for name in ("btc", "events"):
        if context.get(name) is not None:
            at = ensure_utc(datetime.fromisoformat(context[name]["as_of"]))
            facts.append(Fact(name=name, as_of=at, payload=_json(context[name])))
    # The Risk Engine refuses information dated after the decision. It was not knowledge.
    later = [f.name for f in facts if f.as_of > t]
    reasons = a.rejection_reasons
    if reasons and later:
        reasons += (f"dated after the decision, not used: {', '.join(later)}",)
    return DecisionRecord.build(
        source=source,
        subject=p.proposal_id,
        kind=DecisionKind.TRADE if a.approved else DecisionKind.REJECTED,
        symbol=p.symbol,
        as_of=t,
        strategy_id=p.strategy_id,
        strategy_version=p.strategy_version,
        setup_id=p.setup_id,
        direction=p.direction,
        entry_price=p.entry_price,
        stop_loss=p.stop_loss,
        take_profits=p.take_profits,
        stopped_by=_stopped(a),
        reasons=reasons,
        disagreements=tuple(x for x in decision.disagreements if x) if decision else (),
        waived=a.waived,
        committee_score=decision.final_score if decision else None,
        features=seen,
        facts=tuple(f for f in facts if f.as_of <= t),
        code_version=context.get("code_version") or "not recorded",
        config_fingerprint=a.config_fingerprint,
    )


def _wanted(d: CommitteeDecision, s: MarketSnapshot) -> StrategySignal | None:
    """The concrete trade that was on the table when the committee said no."""
    if d.recommended_action is None:
        return None
    return next(
        (
            c
            for c in s.candidates
            if c.strategy_id == d.strategy_id
            and c.action is d.recommended_action
            and (len(c.take_profits), c.setup_id is None) == (3, False)  # else never a proposal
        ),
        None,
    )


def from_committee(
    d: CommitteeDecision,
    settings: str,
    s: MarketSnapshot,
    cfg: AppConfig,
    source: str,
    changed: tuple[str, ...] = (),
) -> DecisionRecord:
    """A decision of the committee that did not become a proposal. ``changed``: the committee
    said yes, and this is why the trading loop said no after it."""
    c = _wanted(d, s)
    direction = Direction(c.action.value) if c else None
    concrete: dict[str, Any] = {}
    if c is not None:
        concrete = {
            "strategy_id": c.strategy_id,
            "strategy_version": c.strategy_version,
            "setup_id": c.setup_id,
            "direction": direction,
            "entry_price": c.entry_price,
            "stop_loss": c.stop_loss,
            "take_profits": c.take_profits,
        }
    return DecisionRecord.build(
        source=source,
        subject=f"committee {d.decision_id}",
        kind=DecisionKind.REJECTED if c else DecisionKind.NO_TRADE,
        symbol=s.symbol,
        as_of=d.completed_at,
        stopped_by=Gate.TRADING_LOOP if changed else Gate.COMMITTEE,
        reasons=changed or (f"{d.outcome.value}: {d.rationale}", *d.blockers),
        disagreements=tuple(x for x in d.disagreements if x),
        committee_score=d.final_score,
        features=features(s, cfg, direction, c.strategy_id if c else None),
        facts=tuple(_committee_facts(d, s)),
        code_version="not recorded",
        config_fingerprint=digest(json.loads(settings)),
        **concrete,
    )


def collect(
    conn: sqlite3.Connection,
    into: MemoryRepository,
    cfg: AppConfig,
    source: str = PAPER,
    look: Look | None = None,
    wanted: Callable[[TradeProposal, RiskApproval], bool] = lambda p, a: True,
) -> int:
    """Remember every decision of this account that is not remembered yet."""
    paper, committee, reviews = (
        PaperRepository(conn),
        CommitteeRepository(conn),
        MemoryRepository(conn),
    )
    new = 0
    used: set[str] = set()
    for p in paper.proposals():
        if p.committee_decision_id:
            used.add(p.committee_decision_id)
        found = paper.approval(p.proposal_id)
        if found is None or not wanted(p, found[0]) or into.knows(source, p.proposal_id):
            continue
        a, context = found
        stored = committee.decision(p.committee_decision_id) if p.committee_decision_id else None
        d = stored[0] if stored else None
        s = committee.snapshot(d.snapshot_id) if d else None
        if look is not None:
            seen = look(p)
        elif s is not None:
            seen = features(s, cfg, p.direction, p.strategy_id)
        else:
            seen = SetupFeatures(regime=context.get("regime"))
        r = from_proposal(
            p, a, context,
            source=source, decision=d, snapshot=s,
            review=reviews.review(p.proposal_id), seen=seen,
        )  # fmt: skip
        new += into.remember(r)
    refused = LiveRepository(conn).refused_without_proposal()
    for did in committee.decision_ids(limit=-1):
        if did in used or into.knows(source, f"committee {did}"):
            continue
        stored = committee.decision(did)
        assert stored is not None
        d, settings = stored
        s = committee.snapshot(d.snapshot_id)
        changed = refused.get(did, ()) if d.outcome is CommitteeOutcome.CANDIDATE else ()
        # Without either, a candidate is still on its way to the Risk Engine.
        if s is None or (d.outcome is CommitteeOutcome.CANDIDATE and not changed):
            continue
        new += into.remember(from_committee(d, settings, s, cfg, source, changed))
    return new


def results(conn: sqlite3.Connection, into: MemoryRepository, source: str = PAPER) -> int:
    """Store what became of remembered trades, once it is final."""
    paper, new = PaperRepository(conn), 0
    positions = {x.proposal_id: x for x in paper.positions()}
    for p in paper.proposals():
        r = into.about(source, p.proposal_id)
        if r is None or r.kind is not DecisionKind.TRADE or ACCOUNT in into.has(r.record_id):
            continue
        x = positions.get(p.proposal_id)
        if x is not None and x.closed_at is not None:
            unit = abs(x.entry_price - x.initial_stop_loss) * x.initial_quantity
            o = Outcome(
                record_id=r.record_id,
                alternative=None,
                known_at=x.closed_at,
                filled=True,
                net_r=(x.net_pnl / unit).quantize(Decimal("1e-12")),
                detail=f"closed, {x.net_pnl:.2f} USDT",
            )
        elif paper.state(p.proposal_id) is TradeState.CANCELLED:
            last = paper.transitions(p.proposal_id)[-1]
            if to_epoch_ms(last.at) <= to_epoch_ms(r.as_of):
                continue  # cancelled at the same moment: nothing was learned
            o = Outcome(
                record_id=r.record_id,
                alternative=None,
                known_at=last.at,
                filled=False,
                net_r=Decimal(0),
                detail=f"not entered: {last.reason}",
            )
        else:
            continue
        new += into.add_outcome(o)
    return new
