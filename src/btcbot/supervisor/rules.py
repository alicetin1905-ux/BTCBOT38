"""What the supervisor checks without a model. Every area gives one finding.

Missing information is never "fine": it gives NO_TRADE. A finding of ``None`` means that
the area was examined and says nothing, for example too few comparable setups.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    BTCStance,
    MicrostructureAssessment,
    MicrostructureState,
    RegimeLabel,
)
from btcbot.contracts.committee import CommitteeDecision, CommitteeOutcome, MarketSnapshot
from btcbot.contracts.common import Direction, SignalAction
from btcbot.contracts.events import EventRestriction, EventRiskAssessment
from btcbot.contracts.memory import Analogues
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.supervision import Finding, ReviewArea, SupervisorVerdict
from btcbot.contracts.trading import TradeProposal

A, V = ReviewArea, SupervisorVerdict
_AGAINST = {
    Direction.LONG: MicrostructureState.SELL_PRESSURE,
    Direction.SHORT: MicrostructureState.BUY_PRESSURE,
}


@dataclass(frozen=True)
class Case:
    """Everything the supervisor may look at. ``None`` = not known."""

    proposal: TradeProposal
    snapshot: MarketSnapshot | None = None  # what the committee saw
    decision: CommitteeDecision | None = None
    analogues: Analogues | None = None
    regime: RegimeLabel | None = None
    btc: BTCInfluenceAssessment | None = None
    microstructure: MicrostructureAssessment | None = None
    events: EventRiskAssessment | None = None
    status: StrategyStatus | None = None  # from the registry


def _current(as_of: datetime, cfg: AppConfig, at: datetime) -> bool:
    return timedelta(0) <= at - as_of <= timedelta(seconds=cfg.paper.max_proposal_age_seconds)


def _evidence(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    p, d, s = c.proposal, c.decision, c.snapshot
    if d is None or s is None:
        return Finding(area=A.EVIDENCE, verdict=V.NO_TRADE, reason="no committee decision")
    same = (
        d.outcome is CommitteeOutcome.CANDIDATE
        and d.decision_id == p.committee_decision_id
        and d.snapshot_id == s.snapshot_id == p.snapshot_id
        and d.strategy_id == p.strategy_id
        and d.final_action is SignalAction(p.direction.value)
        and s.symbol == p.symbol
        and d.completed_at <= at
    )
    if not same:
        why = "the committee did not decide exactly this trade"
        return Finding(area=A.EVIDENCE, verdict=V.REJECT, reason=why)
    good = sum(len(a.evidence) for a in d.revised_assessments)
    bad = sum(len(a.rejected_evidence) for a in d.revised_assessments)
    if not good:
        why = "the committee quoted no fact that matches the snapshot"
        return Finding(area=A.EVIDENCE, verdict=V.NO_TRADE, reason=why)
    share = bad / (good + bad)
    why = f"{bad} of {good + bad} quoted facts did not match the snapshot"
    much = share > float(cfg.supervisor.max_rejected_evidence)
    return Finding(area=A.EVIDENCE, verdict=V.REDUCE_RISK if much else V.APPROVE, reason=why)


def _disagreement(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    if c.decision is None:
        return Finding(area=A.DISAGREEMENT, verdict=V.NO_TRADE, reason="no committee decision")
    if c.decision.risk_veto:
        return Finding(area=A.DISAGREEMENT, verdict=V.REJECT, reason="the risk analyst vetoed it")
    other = Direction.SHORT if c.proposal.direction is Direction.LONG else Direction.LONG
    n = sum(a.direction.value == other.value for a in c.decision.revised_assessments)
    if n >= cfg.supervisor.reject_at_opponents:
        verdict = V.REJECT
    else:
        verdict = V.REDUCE_RISK if n else V.APPROVE
    why = f"{n} agents expect the other direction; {len(c.decision.disagreements)} disagreements"
    return Finding(area=A.DISAGREEMENT, verdict=verdict, reason=why)


def _analogues(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    a, p = c.analogues, c.proposal
    asked = (p.strategy_id, p.strategy_version, p.direction)
    if a is None or a.as_of > at or (a.strategy_id, a.strategy_version, a.direction) != asked:
        why = "comparable setups of this strategy version and direction were not looked up"
        return Finding(area=A.ANALOGUES, verdict=V.NO_TRADE, reason=why)
    if a.average_r is None:
        why = f"only {a.found} comparable setups: too few to say anything"
        return Finding(area=A.ANALOGUES, verdict=None, reason=why)
    why = f"{a.found} comparable setups gave {a.average_r:+.2f} R on average"
    if a.high is not None and a.high < 0:
        verdict = V.REJECT
        why += ", and that is more than bad luck"
    else:
        verdict = V.REDUCE_RISK if a.average_r < 0 else V.APPROVE
    return Finding(area=A.ANALOGUES, verdict=verdict, reason=why)


def _market(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    b = c.btc
    if c.regime is None or b is None or b.score is None or not _current(b.as_of, cfg, at):
        why = "the market regime or the BTC context is unknown or old"
        return Finding(area=A.MARKET, verdict=V.NO_TRADE, reason=why)
    if (b.target_symbol, b.direction_evaluated) != (c.proposal.symbol, c.proposal.direction):
        why = "the BTC context is for another trade"
        return Finding(area=A.MARKET, verdict=V.NO_TRADE, reason=why)
    why = f"regime {c.regime.value}, BTC {b.stance.value}"
    if b.reject_recommended:
        return Finding(area=A.MARKET, verdict=V.REJECT, reason=why)
    hard = b.stance in (BTCStance.OPPOSING, BTCStance.HIGH_RISK) or b.btc_shock_detected
    hard = hard or c.regime is RegimeLabel.EVENT_DRIVEN
    return Finding(area=A.MARKET, verdict=V.REDUCE_RISK if hard else V.APPROVE, reason=why)


def _execution(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    m, p = c.microstructure, c.proposal
    if (
        m is None
        or m.symbol != p.symbol
        or not _current(m.as_of, cfg, at)
        or m.state is MicrostructureState.DATA_UNAVAILABLE
        or m.est_slippage_bps is None
    ):
        return Finding(
            area=A.EXECUTION, verdict=V.NO_TRADE, reason="the order book is unknown or old"
        )
    if m.reject_recommended:
        why = f"the order book is not fit to trade: {m.state.value}"
        return Finding(area=A.EXECUTION, verdict=V.REJECT, reason=why)
    if m.state is _AGAINST[p.direction]:
        why = f"the order flow is against the trade: {m.state.value}"
        return Finding(area=A.EXECUTION, verdict=V.REDUCE_RISK, reason=why)
    cost = cost_r(p, m.est_slippage_bps, cfg)
    why = f"entry and exit cost about {cost:.2f} R"
    dear = cost > float(cfg.supervisor.comfortable_cost_r)
    if dear:
        why += "; only if the slippage does not get worse"
    return Finding(
        area=A.EXECUTION, verdict=V.CONDITIONAL_APPROVAL if dear else V.APPROVE, reason=why
    )


def cost_r(p: TradeProposal, slippage_bps: float, cfg: AppConfig) -> float:
    """Fees and slippage of entry and exit, in units of the distance to the stop."""
    slip = max(slippage_bps, float(cfg.costs.base_slippage_bps)) / 10_000
    share = 2 * (float(cfg.costs.taker_fee_pct) / 100 + slip)
    return share * float(p.entry_price / p.risk_per_unit)


def slippage_limit(m: MicrostructureAssessment, cfg: AppConfig) -> Decimal:
    """The condition: what was measured now, in steps of 0.1 basis point."""
    assert m.est_slippage_bps is not None
    now = max(Decimal(str(m.est_slippage_bps)), cfg.costs.base_slippage_bps, Decimal("0.1"))
    return now.quantize(Decimal("0.1"), ROUND_CEILING)


def _news(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    e = c.events
    if e is None or e.symbol != c.proposal.symbol or not _current(e.as_of, cfg, at):
        return Finding(area=A.NEWS, verdict=V.NO_TRADE, reason="the event risk is unknown or old")
    if not e.entries_allowed:
        verdict = V.REJECT
    else:
        caution = e.restriction is not EventRestriction.NONE
        verdict = V.REDUCE_RISK if caution else V.APPROVE
    return Finding(area=A.NEWS, verdict=verdict, reason=f"event risk {e.restriction.value}")


def _validation(c: Case, cfg: AppConfig, at: datetime) -> Finding:
    if c.proposal.without:
        why = "the strategy ran with checks switched off"
        return Finding(area=A.VALIDATION, verdict=V.REJECT, reason=why)
    ok = c.status is StrategyStatus.APPROVED
    why = f"strategy version: {c.status.value if c.status else 'unknown'}"
    return Finding(area=A.VALIDATION, verdict=V.APPROVE if ok else V.REJECT, reason=why)


RULES: tuple[Callable[[Case, AppConfig, datetime], Finding], ...] = (
    _evidence,
    _disagreement,
    _analogues,
    _market,
    _execution,
    _news,
    _validation,
)


def examine(c: Case, cfg: AppConfig, at: datetime) -> list[Finding]:
    return [rule(c, cfg, at) for rule in RULES]
