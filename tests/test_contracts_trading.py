from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from btcbot.contracts.committee import AgentAssessment, CommitteeDecision
from btcbot.contracts.research import BacktestResult, StrategyVersion
from btcbot.contracts.trading import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    AccountSnapshot,
    PaperOrder,
    PaperPosition,
    RiskApproval,
    StateTransition,
    StrategySignal,
    TradeProposal,
    TradeState,
)

T = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------- proposals
def proposal(**over: Any) -> TradeProposal:
    base: dict[str, Any] = {
        "proposal_id": "p1",
        "symbol": "SOLUSDT",
        "direction": "LONG",
        "strategy_id": "breakout",
        "strategy_version": "0.1.0",
        "setup_id": "setup-1",
        "snapshot_id": "snap-1",
        "created_at": T,
        "order_type": "LIMIT",
        "entry_price": "100",
        "stop_loss": "98",
        "take_profits": ["103", "105", "107"],
        "microstructure_state": "BALANCED",
        "evidence": ["daily high breakout confirmed"],
    }
    return TradeProposal.model_validate({**base, **over})


def test_proposal_computes_r_and_stop_pct() -> None:
    p = proposal()
    assert p.risk_per_unit == Decimal(2)
    assert p.stop_distance_pct == Decimal(2)


@pytest.mark.parametrize(
    "over",
    [
        {"stop_loss": "101"},  # LONG stop above entry
        {"take_profits": ["105", "103", "107"]},  # not ascending
        {"take_profits": ["99", "105", "107"]},  # tp1 below entry
        {"direction": "SHORT"},  # LONG-shaped levels for a SHORT
        {"direction": "NO_TRADE"},  # proposals are always LONG or SHORT
        {"evidence": []},
    ],
)
def test_bad_proposals_rejected(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        proposal(**over)


def test_short_bracket_accepted() -> None:
    p = proposal(direction="SHORT", stop_loss="102", take_profits=["97", "95", "93"])
    assert p.risk_per_unit == Decimal(2)


# ------------------------------------------------------------------ signals
def test_no_trade_signal_has_no_levels() -> None:
    base: dict[str, Any] = {
        "strategy_id": "trend",
        "strategy_version": "0.1.0",
        "symbol": "BTCUSDT",
        "as_of": T,
        "snapshot_id": "s",
        "action": "NO_TRADE",
        "regime": "RANGE",
        "evidence": ["no validated strategy for RANGE"],
    }
    StrategySignal.model_validate(base)
    with pytest.raises(ValidationError):
        StrategySignal.model_validate({**base, "entry_price": "100"})
    with pytest.raises(ValidationError):  # LONG without invalidation
        StrategySignal.model_validate(
            {
                **base,
                "action": "LONG",
                "entry_price": "100",
                "stop_loss": "99",
                "take_profits": ["101"],
            }
        )


# ------------------------------------------------------------ risk approval
def approval(**over: Any) -> RiskApproval:
    base: dict[str, Any] = {
        "proposal_id": "p1",
        "decided_at": T,
        "approved": True,
        "risk_tier": "NORMAL",
        "risk_pct_applied": "1",
        "quantity": "10",
        "notional": "1000",
        "leverage": "5",
        "required_margin": "200",
        "risk_amount": "20",
        "risk_budget": "20",
        "max_margin": "200",
        "max_notional": "1000",
        "est_fees": "1.1",
        "est_slippage": "0.2",
        "checks": {"margin_cap": True, "daily_loss": True},
        "config_fingerprint": "abc",
    }
    return RiskApproval.model_validate({**base, **over})


def test_risk_approval_invariants() -> None:
    approval()
    with pytest.raises(ValidationError):
        approval(required_margin="250")  # != notional / leverage
    for low in ({"risk_budget": "19"}, {"max_margin": "199"}, {"max_notional": "999"}):
        with pytest.raises(ValidationError, match="own limits"):
            approval(**low)
    with pytest.raises(ValidationError):
        approval(checks={"margin_cap": True, "daily_loss": False})
    with pytest.raises(ValidationError):
        approval(risk_tier="CRITICAL")
    with pytest.raises(ValidationError):
        approval(approved=False)  # rejection without reasons and with qty
    approval(
        approved=False,
        quantity="0",
        notional="0",
        required_margin="0",
        rejection_reasons=["daily loss lock active"],
        checks={"daily_loss": False},
    )


# ---------------------------------------------------------------- positions
def test_valid_position(valid_position_kwargs: dict[str, Any]) -> None:
    assert PaperPosition(**valid_position_kwargs).execution_mode == "paper"


def test_stop_may_tighten_but_never_widen(valid_position_kwargs: dict[str, Any]) -> None:
    PaperPosition(**{**valid_position_kwargs, "current_stop_loss": Decimal("100")})  # breakeven
    with pytest.raises(ValidationError, match="widened"):
        PaperPosition(**{**valid_position_kwargs, "current_stop_loss": Decimal("97")})


def test_no_averaging_down(valid_position_kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="averaging"):
        PaperPosition(**{**valid_position_kwargs, "open_quantity": Decimal("11")})


def test_closed_position_consistency(valid_position_kwargs: dict[str, Any]) -> None:
    PaperPosition(
        **{
            **valid_position_kwargs,
            "state": "CLOSED",
            "open_quantity": Decimal(0),
            "closed_at": T + timedelta(hours=1),
        }
    )
    with pytest.raises(ValidationError):
        PaperPosition(**{**valid_position_kwargs, "state": "CLOSED"})
    with pytest.raises(ValidationError):  # pre-entry state is not a position state
        PaperPosition(**{**valid_position_kwargs, "state": "AWAITING_PULLBACK"})


# ------------------------------------------------------------------- orders
def test_order_invariants() -> None:
    base: dict[str, Any] = {
        "order_id": "o1",
        "proposal_id": "p1",
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": "1",
        "limit_price": "100",
        "reduce_only": False,
        "purpose": "ENTRY",
        "status": "PENDING",
        "created_at": T,
    }
    PaperOrder.model_validate(base)
    with pytest.raises(ValidationError):
        PaperOrder.model_validate({**base, "limit_price": None})
    with pytest.raises(ValidationError):
        PaperOrder.model_validate({**base, "filled_qty": "2", "avg_fill_price": "100"})
    with pytest.raises(ValidationError):
        PaperOrder.model_validate({**base, "status": "FILLED"})
    with pytest.raises(ValidationError, match="only reduces"):
        PaperOrder.model_validate({**base, "purpose": "STOP"})
    with pytest.raises(ValidationError, match="only reduces"):
        PaperOrder.model_validate({**base, "reduce_only": True})


# ------------------------------------------------------------ state machine
def test_transition_table_covers_every_state() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(TradeState)
    assert {TradeState.CLOSED, TradeState.CANCELLED, TradeState.REJECTED} == TERMINAL_STATES


def test_every_state_reachable_from_scanning() -> None:
    seen, frontier = {TradeState.SCANNING}, [TradeState.SCANNING]
    while frontier:
        for nxt in ALLOWED_TRANSITIONS[frontier.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    assert seen == set(TradeState)


@pytest.mark.parametrize(
    ("src", "dst", "ok"),
    [
        ("RISK_APPROVAL", "ENTRY_PENDING", True),
        ("AWAITING_CONFIRMATION", "ENTRY_PENDING", False),  # cannot bypass risk approval
        ("ANALYZING", "OPEN", False),
        ("CLOSED", "OPEN", False),  # terminal
        ("PARTIAL_TP2", "PARTIAL_TP1", False),
        ("OPEN", "CANCELLED", False),  # open positions are closed, not cancelled
    ],
)
def test_transitions(src: str, dst: str, ok: bool) -> None:
    kwargs: dict[str, Any] = {
        "entity_id": "x",
        "from_state": src,
        "to_state": dst,
        "at": T,
        "reason": "test",
        "actor": "test",
    }
    if ok:
        StateTransition.model_validate(kwargs)
    else:
        with pytest.raises(ValidationError, match="illegal"):
            StateTransition.model_validate(kwargs)


def test_risk_approval_is_unavoidable_on_every_path_to_entry() -> None:
    """Removing RISK_APPROVAL from the graph must disconnect ENTRY_PENDING."""
    seen, frontier = {TradeState.SCANNING}, [TradeState.SCANNING]
    while frontier:
        for nxt in ALLOWED_TRANSITIONS[frontier.pop()]:
            if nxt is TradeState.RISK_APPROVAL:
                continue
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    assert TradeState.ENTRY_PENDING not in seen
    assert TradeState.OPEN not in seen


# ----------------------------------------------------------------- account
def test_account_equity_identity() -> None:
    a = AccountSnapshot.model_validate(
        {
            "as_of": T,
            "starting_balance": "2000",
            "wallet_balance": "1950",
            "unrealised_pnl": "-25",
            "used_margin": "400",
            "available_margin": "1550",
            "realised_pnl_total": "-45",
            "fees_total": "5",
            "funding_total": "0",
            "start_of_day_equity": "2000",
            "trading_day": "2026-12-21",
            "trades_today": 1,
            "open_positions": 1,
            "daily_loss_locked": False,
        }
    )
    assert a.equity == Decimal(1925)
    assert a.daily_pnl == Decimal(-75)
    assert "equity" in a.model_dump()
    raw = a.model_dump(exclude={"equity", "daily_pnl"})
    with pytest.raises(ValidationError, match="wallet must equal"):
        AccountSnapshot.model_validate({**raw, "wallet_balance": Decimal(1960)})


# --------------------------------------------------------------- committee
def assessment(role: str, **over: Any) -> AgentAssessment:
    base: dict[str, Any] = {
        "agent_role": role,
        "stage": "INITIAL",
        "snapshot_id": "snap-1",
        "as_of": T,
        "direction": "LONG",
        "score": 80,
        "confidence": 60,
        "evidence": ["4H HH/HL"],
        "recommendation": "consider long",
        "prompt_version": "v1",
    }
    return AgentAssessment.model_validate({**base, **over})


ROLES = ["TREND", "LIQUIDITY_SMC", "MOMENTUM_VOLUME", "RISK_CONTRARIAN", "HEAD_TRADER"]
WEIGHTS = {
    "trend": 0.25,
    "liquidity_smc": 0.25,
    "momentum_volume": 0.20,
    "head_trader": 0.15,
    "risk_execution": 0.15,
}


def decision(assessments: list[AgentAssessment], **over: Any) -> CommitteeDecision:
    revised = [a.model_copy(update={"stage": "REVISED"}) for a in assessments]
    base: dict[str, Any] = {
        "decision_id": "d1",
        "snapshot_id": "snap-1",
        "as_of": T,
        "completed_at": T,
        "outcome": "CANDIDATE",
        "initial_assessments": assessments,
        "revised_assessments": revised,
        "component_weights": WEIGHTS,
        "component_scores": dict.fromkeys(WEIGHTS, 80.0),
        "reject_below": 75,
        "high_quality_at": 85,
        "final_score": 80,
        "recommended_action": "LONG",
        "strategy_id": "breakout",
        "final_action": "LONG",
        "risk_veto": False,
        "rationale": "aligned",
    }
    return CommitteeDecision.model_validate({**base, **over})


def test_only_risk_agent_may_veto() -> None:
    assessment("RISK_CONTRARIAN", veto=True)
    with pytest.raises(ValidationError, match="veto"):
        assessment("HEAD_TRADER", veto=True)


def test_committee_veto_forces_no_trade() -> None:
    agents = [assessment(r, veto=r == "RISK_CONTRARIAN") for r in ROLES]
    with pytest.raises(ValidationError, match="risk_veto is False"):
        decision(agents)  # veto present but not recorded
    with pytest.raises(ValidationError, match="forces NO_TRADE"):
        decision(agents, risk_veto=True)  # Head Trader cannot override veto
    decision(agents, risk_veto=True, final_action="NO_TRADE", outcome="VETOED")


def test_committee_requires_same_snapshot_and_unique_roles() -> None:
    agents = [assessment(r) for r in ROLES]
    decision(agents)
    with pytest.raises(ValidationError, match="same market snapshot"):
        decision([*agents[:4], assessment("HEAD_TRADER", snapshot_id="snap-2")])
    with pytest.raises(ValidationError, match="duplicate"):
        decision([*agents, assessment("TREND")])
    with pytest.raises(ValidationError, match="sum to 1"):
        decision(agents, component_weights={**WEIGHTS, "trend": 0.5})


# ---------------------------------------------------------------- research
def test_strategy_cannot_be_approved_without_full_validation() -> None:
    base: dict[str, Any] = {
        "strategy_id": "breakout",
        "version": "0.1.0",
        "hypothesis": "h",
        "parameters": {"pullback_pct": "0.3"},
        "parameter_hash": "x",
        "created_at": T,
        "status": "APPROVED",
        "approved_by": "user",
        "approved_at": T,
        "stage_results": [
            {"stage": "BACKTEST", "passed": True, "evidence_ref": "run-1", "evaluated_at": T}
        ],
    }
    with pytest.raises(ValidationError, match="not passed"):
        StrategyVersion.model_validate(base)
    StrategyVersion.model_validate({**base, "status": "RESEARCH"})


def test_backtest_result_accounting_identities() -> None:
    base: dict[str, Any] = {
        "run_id": "r",
        "strategy_id": "s",
        "strategy_version": "0.1.0",
        "config_fingerprint": "f",
        "data_snapshot_id": "d",
        "code_version": "abc",
        "segment": "OUT_OF_SAMPLE",
        "period_start": T,
        "period_end": T + timedelta(days=30),
        "starting_balance": "2000",
        "ending_balance": "2080",
        "gross_pnl": "100",
        "fees": "12",
        "funding": "3",
        "slippage": "5",
        "net_pnl": "80",
        "total_trades": 10,
        "winning_trades": 5,
        "losing_trades": 5,
        "max_drawdown_pct": 4.2,
        "intrabar_assumption": "STOP_FIRST",
    }
    BacktestResult.model_validate(base)
    with pytest.raises(ValidationError, match="net_pnl"):
        BacktestResult.model_validate({**base, "net_pnl": "100"})
    with pytest.raises(ValidationError, match="ending_balance"):
        BacktestResult.model_validate({**base, "ending_balance": "2100"})
