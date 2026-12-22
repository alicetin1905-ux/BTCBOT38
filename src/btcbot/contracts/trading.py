"""Trading contracts: signals, proposals, risk approval, paper orders/positions,
account snapshots and the trade state machine transition table.

Every order/position contract pins ``execution_mode`` to the literal "paper".
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, computed_field, model_validator

from btcbot.contracts.analysis import MicrostructureState, RegimeLabel
from btcbot.contracts.common import (
    Contract,
    Direction,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Score,
    Side,
    SignalAction,
    Symbol,
    UtcDatetime,
    check_bracket,
)

PaperMode = Literal["paper"]


class TradeState(StrEnum):
    SCANNING = "SCANNING"
    SETUP_DETECTED = "SETUP_DETECTED"
    ANALYZING = "ANALYZING"
    AWAITING_PULLBACK = "AWAITING_PULLBACK"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    RISK_APPROVAL = "RISK_APPROVAL"
    ENTRY_PENDING = "ENTRY_PENDING"
    OPEN = "OPEN"
    PARTIAL_TP1 = "PARTIAL_TP1"
    PARTIAL_TP2 = "PARTIAL_TP2"
    CLOSED = "CLOSED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


_S = TradeState
#: The only legal transitions. Terminal states have no outgoing edges.
ALLOWED_TRANSITIONS: dict[TradeState, frozenset[TradeState]] = {
    _S.SCANNING: frozenset({_S.SETUP_DETECTED}),
    _S.SETUP_DETECTED: frozenset({_S.ANALYZING, _S.CANCELLED, _S.REJECTED}),
    _S.ANALYZING: frozenset(
        {_S.AWAITING_PULLBACK, _S.AWAITING_CONFIRMATION, _S.CANCELLED, _S.REJECTED}
    ),
    _S.AWAITING_PULLBACK: frozenset({_S.AWAITING_CONFIRMATION, _S.CANCELLED, _S.REJECTED}),
    _S.AWAITING_CONFIRMATION: frozenset({_S.RISK_APPROVAL, _S.CANCELLED, _S.REJECTED}),
    _S.RISK_APPROVAL: frozenset({_S.ENTRY_PENDING, _S.REJECTED}),
    _S.ENTRY_PENDING: frozenset({_S.OPEN, _S.CANCELLED}),
    _S.OPEN: frozenset({_S.PARTIAL_TP1, _S.CLOSED}),
    _S.PARTIAL_TP1: frozenset({_S.PARTIAL_TP2, _S.CLOSED}),
    _S.PARTIAL_TP2: frozenset({_S.CLOSED}),
    _S.CLOSED: frozenset(),
    _S.CANCELLED: frozenset(),
    _S.REJECTED: frozenset(),
}
TERMINAL_STATES = frozenset(s for s, nxt in ALLOWED_TRANSITIONS.items() if not nxt)
POSITION_STATES = frozenset({_S.OPEN, _S.PARTIAL_TP1, _S.PARTIAL_TP2, _S.CLOSED})


class StateTransition(Contract):
    entity_id: NonEmptyStr
    from_state: TradeState
    to_state: TradeState
    at: UtcDatetime
    reason: NonEmptyStr
    actor: NonEmptyStr  # module that performed the transition

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.to_state not in ALLOWED_TRANSITIONS[self.from_state]:
            raise ValueError(f"illegal transition {self.from_state} -> {self.to_state}")
        return self


#: Three targets, or none: then only the stop ends the trade, moved by the line of the strategy.
Targets = tuple[PositiveDecimal, PositiveDecimal, PositiveDecimal] | tuple[()]


class SignalRisk(Contract):
    """What the Risk Engine needs to judge a signal. No size: sizing is not a strategy's job."""

    stop_distance: PositiveDecimal  # 1R in price units
    stop_distance_pct: float = Field(gt=0)
    stop_distance_atr: float = Field(gt=0)
    round_trip_cost_bps: float = Field(ge=0)  # fees and slippage, in and out, without funding
    round_trip_cost_r: float = Field(ge=0)
    reward_to_risk: tuple[float, ...]  # gross, per take-profit
    room_r: float | None = None  # to the nearest opposing level; None = none known


class StrategySignal(Contract):
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    symbol: Symbol
    as_of: UtcDatetime
    snapshot_id: NonEmptyStr  # identical for every strategy that saw the same inputs
    action: SignalAction
    regime: RegimeLabel | None  # None only when there is no regime, and so no trade
    setup_id: NonEmptyStr | None = None  # the same setup keeps its id: never entered twice
    entry_price: PositiveDecimal | None = None
    stop_loss: PositiveDecimal | None = None
    take_profits: tuple[PositiveDecimal, ...] = ()
    invalidation: str | None = None
    risk: SignalRisk | None = None
    # Checks that were switched off for a study. Such a signal may never lead to a trade.
    without: tuple[NonEmptyStr, ...] = ()
    evidence: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        levels = (self.entry_price, self.stop_loss, self.risk, self.setup_id)
        if self.action is SignalAction.NO_TRADE:
            if any(v is not None for v in levels) or self.take_profits:
                raise ValueError("NO_TRADE signals carry no price levels")
            return self
        if self.entry_price is None or self.stop_loss is None:
            raise ValueError("LONG/SHORT signals require entry and stop_loss")
        if not self.invalidation:
            raise ValueError("LONG/SHORT signals require an invalidation condition")
        if self.risk is None or self.setup_id is None or self.regime is None:
            raise ValueError("LONG/SHORT signals require risk information, a setup and a regime")
        if self.risk.stop_distance != abs(self.entry_price - self.stop_loss):
            raise ValueError("the risk information must describe this entry and stop")
        if bool(self.risk.reward_to_risk) != bool(self.take_profits):
            raise ValueError("targets and their reward to risk belong together")
        check_bracket(self.action, self.entry_price, self.stop_loss, self.take_profits)
        return self


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class TradeProposal(Contract):
    proposal_id: NonEmptyStr
    symbol: Symbol
    direction: Direction
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    setup_id: NonEmptyStr  # one setup is entered at most once
    snapshot_id: NonEmptyStr
    created_at: UtcDatetime
    order_type: OrderType
    entry_price: PositiveDecimal
    stop_loss: PositiveDecimal
    take_profits: Targets
    committee_decision_id: str | None = None
    committee_score: Score | None = None
    btc_influence_score: Score | None = None
    microstructure_state: MicrostructureState
    event_risk_score: Score | None = None
    # Checks the strategy had switched off. Such a proposal is refused outside a study.
    without: tuple[NonEmptyStr, ...] = ()
    evidence: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        check_bracket(self.direction, self.entry_price, self.stop_loss, self.take_profits)
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def risk_per_unit(self) -> Decimal:
        """1R in price units = |entry - initial stop|."""
        return abs(self.entry_price - self.stop_loss)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def stop_distance_pct(self) -> Decimal:
        return self.risk_per_unit / self.entry_price * Decimal(100)


class RiskTier(StrEnum):
    NORMAL = "NORMAL"
    ELEVATED = "ELEVATED"
    SEVERE = "SEVERE"
    CRITICAL = "CRITICAL"


class RiskApproval(Contract):
    """Output of the independent Risk Engine — the single source of position size."""

    proposal_id: NonEmptyStr
    decided_at: UtcDatetime
    approved: bool
    risk_tier: RiskTier
    risk_pct_applied: NonNegativeDecimal
    quantity: NonNegativeDecimal
    notional: NonNegativeDecimal
    leverage: NonNegativeDecimal
    required_margin: NonNegativeDecimal
    risk_amount: NonNegativeDecimal  # loss at initial stop incl. modelled costs
    # Hard limits for the fill: a worse price makes the position smaller, never riskier.
    risk_budget: NonNegativeDecimal
    max_margin: NonNegativeDecimal
    max_notional: NonNegativeDecimal
    limited_by: NonEmptyStr | None = None  # the limit that decided the size
    waived: tuple[NonEmptyStr, ...] = ()  # checks without data; only valid in a study account
    est_fees: NonNegativeDecimal
    est_slippage: NonNegativeDecimal
    checks: dict[str, bool]
    rejection_reasons: tuple[str, ...] = ()
    config_fingerprint: NonEmptyStr

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.approved:
            if self.risk_tier is RiskTier.CRITICAL:
                raise ValueError("CRITICAL risk tier can never be approved")
            if self.quantity <= 0 or self.leverage <= 0:
                raise ValueError("an approval requires quantity > 0 and leverage > 0")
            if self.rejection_reasons or not self.checks or not all(self.checks.values()):
                raise ValueError("an approval requires every risk check to pass")
            if abs(self.required_margin - self.notional / self.leverage) > Decimal("1e-8"):
                raise ValueError("required_margin must equal notional / leverage")
            if (
                self.risk_amount > self.risk_budget
                or self.required_margin > self.max_margin
                or self.notional > self.max_notional
            ):
                raise ValueError("an approval may not exceed its own limits")
        else:
            if not self.rejection_reasons:
                raise ValueError("a rejection must state its reasons")
            if self.quantity != 0:
                raise ValueError("a rejection must have quantity 0")
        return self


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class OrderPurpose(StrEnum):
    ENTRY = "ENTRY"
    TP1 = "TP1"
    TP2 = "TP2"
    TP3 = "TP3"
    STOP = "STOP"
    LIQUIDATION = "LIQUIDATION"  # simulated; see RISK_SPECIFICATION.md section 8


class PaperOrder(Contract):
    execution_mode: PaperMode = "paper"
    order_id: NonEmptyStr
    proposal_id: NonEmptyStr
    position_id: str | None = None
    symbol: Symbol
    side: Side
    order_type: OrderType
    quantity: PositiveDecimal
    limit_price: PositiveDecimal | None = None
    reduce_only: bool
    purpose: OrderPurpose
    status: OrderStatus
    created_at: UtcDatetime
    expires_at: UtcDatetime | None = None
    reason: str | None = None  # why it ended without a complete fill
    filled_qty: NonNegativeDecimal = Decimal(0)
    avg_fill_price: PositiveDecimal | None = None
    fees: NonNegativeDecimal = Decimal(0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.order_type is OrderType.LIMIT) != (self.limit_price is not None):
            raise ValueError("limit_price is required for LIMIT and forbidden for MARKET")
        if self.reduce_only != (self.purpose is not OrderPurpose.ENTRY):
            raise ValueError("every order except an entry only reduces a position")
        if self.filled_qty > self.quantity:
            raise ValueError("filled_qty exceeds order quantity")
        if (self.filled_qty > 0) != (self.avg_fill_price is not None):
            raise ValueError("avg_fill_price must be set iff something was filled")
        if self.status is OrderStatus.FILLED and self.filled_qty != self.quantity:
            raise ValueError("FILLED requires filled_qty == quantity")
        return self


class PaperPosition(Contract):
    execution_mode: PaperMode = "paper"
    position_id: NonEmptyStr
    proposal_id: NonEmptyStr
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    setup_id: NonEmptyStr
    symbol: Symbol
    direction: Direction
    state: TradeState
    entry_price: PositiveDecimal
    initial_stop_loss: PositiveDecimal
    current_stop_loss: PositiveDecimal
    take_profits: Targets
    initial_quantity: PositiveDecimal
    open_quantity: NonNegativeDecimal
    leverage: PositiveDecimal
    margin: NonNegativeDecimal
    realised_pnl: FinDecimal = Decimal(0)
    fees_paid: NonNegativeDecimal = Decimal(0)
    funding_paid: FinDecimal = Decimal(0)  # positive = paid, negative = received
    slippage_paid: NonNegativeDecimal = Decimal(0)  # part of realised_pnl, for information
    risk_at_entry: NonNegativeDecimal = Decimal(0)  # loss at the initial stop, with costs
    missing_funding: int = Field(default=0, ge=0)  # funding moments without a known rate
    data_gaps: int = Field(default=0, ge=0)  # periods without market data while open
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.state not in POSITION_STATES:
            raise ValueError(f"{self.state} is not a position state")
        check_bracket(self.direction, self.entry_price, self.initial_stop_loss, self.take_profits)
        widened = (
            self.current_stop_loss < self.initial_stop_loss
            if self.direction is Direction.LONG
            else self.current_stop_loss > self.initial_stop_loss
        )
        if widened:
            raise ValueError("stop-loss may never be widened beyond the initial stop")
        if self.open_quantity > self.initial_quantity:
            raise ValueError("open_quantity exceeds initial_quantity (no averaging down)")
        closed = self.state is TradeState.CLOSED
        if closed != (self.closed_at is not None) or (closed and self.open_quantity != 0):
            raise ValueError("CLOSED requires closed_at and open_quantity == 0, and vice versa")
        if not closed and self.open_quantity == 0:
            raise ValueError("a non-closed position must have open quantity")
        return self

    @property
    def net_pnl(self) -> Decimal:
        """Realised result after fees and funding (slippage is in the fill prices)."""
        return self.realised_pnl - self.fees_paid - self.funding_paid


class AccountSnapshot(Contract):
    """Point-in-time account state. Produced only by the Account Engine.

    The accounting model is in RISK_SPECIFICATION.md section 10. This contract fixes
    the identities equity = wallet + unrealised PnL and
    wallet = start + realised PnL - fees - funding.
    """

    execution_mode: PaperMode = "paper"
    as_of: UtcDatetime
    starting_balance: PositiveDecimal
    wallet_balance: FinDecimal  # cash after realised PnL, fees and funding
    unrealised_pnl: FinDecimal
    used_margin: NonNegativeDecimal
    available_margin: NonNegativeDecimal
    realised_pnl_total: FinDecimal
    fees_total: NonNegativeDecimal
    funding_total: FinDecimal
    start_of_day_equity: PositiveDecimal
    trading_day: NonEmptyStr  # ISO date in the reporting timezone
    trades_today: int = Field(ge=0)
    open_positions: int = Field(ge=0)
    daily_loss_locked: bool

    @model_validator(mode="after")
    def _check(self) -> Self:
        cash = self.realised_pnl_total - self.fees_total - self.funding_total
        if self.wallet_balance != self.starting_balance + cash:
            raise ValueError("wallet must equal start + realised PnL - fees - funding")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def equity(self) -> Decimal:
        return self.wallet_balance + self.unrealised_pnl

    @computed_field  # type: ignore[prop-decorator]
    @property
    def daily_pnl(self) -> Decimal:
        return self.equity - self.start_of_day_equity
