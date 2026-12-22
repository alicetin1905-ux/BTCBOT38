"""From a strategy signal to a trade proposal with prices the exchange would accept."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    MicrostructureAssessment,
    MicrostructureState,
)
from btcbot.contracts.committee import CommitteeDecision
from btcbot.contracts.common import Direction, SignalAction
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.market import Instrument
from btcbot.contracts.trading import OrderType, StrategySignal, Targets, TradeProposal
from btcbot.risk.sizing import ceil_to, floor_to


def propose(
    s: StrategySignal,
    i: Instrument,
    at: datetime,
    order_type: OrderType = OrderType.MARKET,
    decision: CommitteeDecision | None = None,
    events: EventRiskAssessment | None = None,
    btc: BTCInfluenceAssessment | None = None,
    microstructure: MicrostructureAssessment | None = None,
) -> TradeProposal:
    """Rounds away from the entry: the stop is never tighter and no target nearer than the
    strategy asked. A limit entry rounds to the price that is harder to fill."""
    if s.action is SignalAction.NO_TRADE or s.entry_price is None or s.stop_loss is None:
        raise ValueError("only a LONG or SHORT signal can become a proposal")
    if i.symbol != s.symbol:
        raise ValueError("the contract specifications are for another symbol")
    if len(s.take_profits) not in (0, 3) or s.setup_id is None:
        raise ValueError("a proposal needs a setup, and three targets or none")
    long, tick = s.action is SignalAction.LONG, i.tick_size

    def down(x: Decimal) -> Decimal:
        return floor_to(x, tick)

    def up(x: Decimal) -> Decimal:
        return ceil_to(x, tick)

    entry, stop = (
        (down(s.entry_price), down(s.stop_loss))
        if long
        else (
            up(s.entry_price),
            up(s.stop_loss),
        )
    )
    targets: Targets = ()
    if s.take_profits:
        a, b, c = (up(x) if long else down(x) for x in s.take_profits)
        targets = (a, b, c)
    return TradeProposal(
        proposal_id=f"{s.strategy_id}:{s.symbol}:{s.setup_id}:{at:%Y%m%dT%H%M%S}",
        symbol=s.symbol,
        direction=Direction(s.action.value),
        strategy_id=s.strategy_id,
        strategy_version=s.strategy_version,
        setup_id=s.setup_id,
        snapshot_id=decision.snapshot_id if decision else s.snapshot_id,
        created_at=at,
        order_type=order_type,
        entry_price=entry,
        stop_loss=stop,
        take_profits=targets,
        committee_decision_id=decision.decision_id if decision else None,
        committee_score=decision.final_score if decision else None,
        btc_influence_score=btc.score if btc else None,
        microstructure_state=(
            microstructure.state if microstructure else MicrostructureState.DATA_UNAVAILABLE
        ),
        event_risk_score=events.score if events else None,
        without=s.without,
        evidence=s.evidence,
    )
