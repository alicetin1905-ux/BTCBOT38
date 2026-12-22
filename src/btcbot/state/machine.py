"""The states of a trade (spec section 20). Every step has a condition and a record.

``ALLOWED_TRANSITIONS`` says which steps exist. This module says what must be true for
each of them, and writes state and audit record together.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from btcbot.contracts.trading import (
    ALLOWED_TRANSITIONS,
    OrderPurpose,
    OrderStatus,
    PaperOrder,
    PaperPosition,
    RiskApproval,
    StateTransition,
    TradeState,
)
from btcbot.storage.paper_repo import PaperRepository

S = TradeState


class StateError(RuntimeError):
    """A step that is not allowed, or whose condition is not met."""


@dataclass(frozen=True, slots=True)
class Facts:
    """What a transition can rely on. Give only what is true at this moment."""

    snapshot_id: str | None = None  # the market view that was analysed
    confirmed: bool = False  # setup confirmed, and judged by the committee where required
    approval: RiskApproval | None = None
    order: PaperOrder | None = None
    position: PaperPosition | None = None


def _refused(f: Facts) -> bool:
    return f.approval is None or not f.approval.approved


def _approved(f: Facts) -> bool:
    a, o = f.approval, f.order
    return (
        a is not None
        and a.approved
        and o is not None
        and o.purpose is OrderPurpose.ENTRY
        and o.proposal_id == a.proposal_id
        and o.quantity <= a.quantity
    )


def _opened(f: Facts) -> bool:
    return (
        f.order is not None
        and f.order.purpose is OrderPurpose.ENTRY
        and f.position is not None
        and f.position.open_quantity == f.position.initial_quantity == f.order.filled_qty
    )


def _nothing_filled(f: Facts) -> bool:
    return f.order is not None and f.order.filled_qty == 0


def _took(purpose: OrderPurpose) -> Callable[[Facts], bool]:
    def check(f: Facts) -> bool:
        return (
            f.order is not None
            and f.order.purpose is purpose
            and f.order.status is OrderStatus.FILLED
            and f.position is not None
            and f.position.open_quantity > 0
        )

    return check


def _flat(f: Facts) -> bool:
    return f.position is not None and f.position.open_quantity == 0


def _analysed(f: Facts) -> bool:
    return f.snapshot_id is not None


#: (what must be true, check). Steps that only stop something need a reason, no more.
CONDITIONS: dict[tuple[TradeState, TradeState], tuple[str, Callable[[Facts], bool]]] = {
    (S.SCANNING, S.SETUP_DETECTED): ("a strategy found a setup on a known snapshot", _analysed),
    (S.SETUP_DETECTED, S.ANALYZING): ("the analysis uses a known snapshot", _analysed),
    (S.ANALYZING, S.AWAITING_PULLBACK): ("the analysis uses a known snapshot", _analysed),
    (S.ANALYZING, S.AWAITING_CONFIRMATION): ("the analysis uses a known snapshot", _analysed),
    (S.AWAITING_PULLBACK, S.AWAITING_CONFIRMATION): ("a known snapshot", _analysed),
    (S.AWAITING_CONFIRMATION, S.RISK_APPROVAL): (
        "the setup is confirmed",
        lambda f: f.confirmed,
    ),
    (S.RISK_APPROVAL, S.ENTRY_PENDING): (
        "the Risk Engine approved, and the order is not larger than approved",
        _approved,
    ),
    (S.RISK_APPROVAL, S.REJECTED): ("the Risk Engine did not approve", _refused),
    (S.ENTRY_PENDING, S.OPEN): ("the entry order was filled", _opened),
    (S.ENTRY_PENDING, S.CANCELLED): ("nothing was filled", _nothing_filled),
    (S.OPEN, S.PARTIAL_TP1): ("the TP1 order is completely filled", _took(OrderPurpose.TP1)),
    (S.PARTIAL_TP1, S.PARTIAL_TP2): ("the TP2 order is completely filled", _took(OrderPurpose.TP2)),
    (S.OPEN, S.CLOSED): ("nothing is left open", _flat),
    (S.PARTIAL_TP1, S.CLOSED): ("nothing is left open", _flat),
    (S.PARTIAL_TP2, S.CLOSED): ("nothing is left open", _flat),
}


class TradeStateMachine:
    def __init__(self, repo: PaperRepository) -> None:
        self._repo = repo

    def begin(
        self, entity_id: str, symbol: str, strategy_id: str, setup_id: str, at: datetime
    ) -> None:
        self._repo.begin_state(entity_id, symbol, strategy_id, setup_id, at)

    def state(self, entity_id: str) -> TradeState | None:
        return self._repo.state(entity_id)

    def move(
        self, entity_id: str, to: TradeState, at: datetime, reason: str, actor: str, facts: Facts
    ) -> None:
        now = self._repo.state(entity_id)
        if now is None:
            raise StateError(f"unknown trade {entity_id}")
        if to not in ALLOWED_TRANSITIONS[now]:
            raise StateError(f"{entity_id}: {now.value} -> {to.value} is not allowed")
        needed = CONDITIONS.get((now, to))
        if needed is not None and not needed[1](facts):
            raise StateError(f"{entity_id}: {now.value} -> {to.value} needs: {needed[0]}")
        self._repo.move_state(
            StateTransition(
                entity_id=entity_id, from_state=now, to_state=to, at=at, reason=reason, actor=actor
            )
        )
