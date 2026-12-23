"""Phase 9: account, paper execution, state machine and restart (spec §11, §20, §22, §41)."""

# Decimal and int compare exactly.
# mypy: disable-error-code="comparison-overlap"
from __future__ import annotations

import random
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from btcbot.account.engine import Account, AccountError
from btcbot.api.app import create_app
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.paper import AccountKind, LedgerEntry, LedgerKind, MarketStep
from btcbot.contracts.trading import (
    ALLOWED_TRANSITIONS,
    OrderPurpose,
    OrderStatus,
    OrderType,
    TradeState,
)
from btcbot.execution.__main__ import main
from btcbot.execution.engine import ExecutionError, PaperEngine
from btcbot.execution.proposals import propose
from btcbot.quant.series import Bars
from btcbot.risk.engine import Evidence
from btcbot.risk.sizing import Costs
from btcbot.state.machine import CONDITIONS, Facts, StateError, TradeStateMachine
from btcbot.storage.db import connect
from btcbot.storage.paper_repo import PaperRepository, StaleStateError
from btcbot.tournament.fills import follow
from tests.committee_helpers import signal
from tests.paper_helpers import (
    ETH,
    FREE,
    M5,
    SOL,
    D,
    Desk,
    T,
    hourly,
    instrument,
    proposal,
)
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg
from tests.test_risk_engine import complete, paper

S = TradeState
COSTLY = cfg()
FEE, SLIP = D("0.00055"), D("0.0002")


def opened(k: Desk | None = None, side: str = "LONG", **over: Any) -> Desk:
    """A position of 20 at 100 (margin 400), opened in the first step."""
    k = k or Desk()
    assert k.submit(proposal(side, created_at=k.now, **over)).approved
    k.bar(100, 100, 100, 100)
    return k


Row = tuple[float, float, float, float]


def flip(side: str, o: float, h: float, lo: float, c: float) -> Row:
    """The same step seen from the other side of 100."""
    return (o, h, lo, c) if side == "LONG" else (200 - o, 200 - lo, 200 - h, 200 - c)


SIDES = pytest.mark.parametrize("side", ["LONG", "SHORT"])


# ------------------------------------------------------- the complete path
@SIDES
def test_partial_exits_and_stop_moves(side: str) -> None:
    k = opened(side=side)
    s = 1 if side == "LONG" else -1
    assert (k.position().open_quantity, k.position().margin) == (20, 400)
    k.bar(*flip(side, 100, 103, 100, 102))  # touches TP1 at 103, does not trade through it
    assert k.state() is S.OPEN
    k.bar(*flip(side, 102, 103.5, 101, 103))
    p = k.position()
    assert (p.state, p.open_quantity, p.current_stop_loss) == (S.PARTIAL_TP1, 12, 100)
    assert (p.margin, p.realised_pnl) == (240, 24)
    k.bar(*flip(side, 103.5, 105.5, 103.2, 105))
    p = k.position()
    assert (p.state, p.open_quantity, p.realised_pnl) == (S.PARTIAL_TP2, 6, 24 + 30)
    assert p.current_stop_loss == 100 + 3 * s  # the price of TP1
    k.bar(*flip(side, 105, 107.5, 104, 107))
    p = k.position()
    assert (p.state, p.open_quantity, p.margin, p.realised_pnl) == (S.CLOSED, 0, 0, 24 + 30 + 42)
    assert k.equity == 2096
    assert [t.to_state for t in k.repo.transitions("p1")] == [
        S.SETUP_DETECTED, S.ANALYZING, S.AWAITING_CONFIRMATION, S.RISK_APPROVAL, S.ENTRY_PENDING,
        S.OPEN, S.PARTIAL_TP1, S.PARTIAL_TP2, S.CLOSED,
    ]  # fmt: skip
    assert all(t.reason and t.actor for t in k.repo.transitions("p1"))


@SIDES
@pytest.mark.parametrize(
    ("rows", "state", "equity"),
    [
        ([(100, 100, 98, 99)], S.CLOSED, "1960"),  # touching the stop is enough
        ([(100, 104, 98, 100)], S.CLOSED, "1960"),  # stop first
        ([(97, 98, 96, 97)], S.CLOSED, "1940"),  # a gap: filled at the open
        ([(100, 103.5, 99.9, 102)], S.CLOSED, "2024"),  # TP1, and breakeven in the same step
        ([(100.5, 103.5, 100.5, 102), (102, 102, 99, 99)], S.CLOSED, "2024"),
        ([(104, 105.5, 103.5, 105), (105, 106, 102, 103)], S.CLOSED, "2072"),  # rest at TP1
        ([(103, 108, 102, 107)], S.CLOSED, "2072"),  # the raised stop counts in this step too
        ([(100, 101, 99, 99)], S.OPEN, "1980"),  # equity includes the open loss
    ],
)
def test_stops(side: str, rows: list[Any], state: S, equity: str) -> None:
    k = opened(side=side)
    for r in rows:
        k.bar(*flip(side, *r))
    assert (k.state(), k.equity) == (state, D(equity))


def test_breakeven_covers_the_fees_and_never_passes_tp1() -> None:
    k = opened(Desk(cfg(costs={"base_slippage_bps": 0})))
    k.bar(101, 103.5, 101, 103)
    assert k.position().current_stop_loss == D("100.11")  # 100 x (1 + 2 x 0.055%)
    k = Desk(cfg(costs={"base_slippage_bps": 0}))
    k.submit(proposal(stop="99.96", take_profits=("100.06", "100.10", "100.14")))
    k.bar(100, 100, 100, 100)
    k.bar("100.07", "100.09", "100.07", "100.08")
    assert k.position().current_stop_loss == D("100.06")
    for key in ("breakeven_after_tp1", "stop_to_tp1_after_tp2"):
        k = opened(Desk(cfg(costs=FREE.costs.model_dump(), take_profit={key: False})))
        k.bar(101, 103.5, 101, 103)
        after_1 = k.position().current_stop_loss
        k.bar(103, 105.5, 102, 105)
        assert (after_1, k.position().current_stop_loss) == (
            (98, 103) if key == "breakeven_after_tp1" else (100, 100)
        )


# ---------------------------------------------------------------- entries
@SIDES
@pytest.mark.parametrize(
    ("row", "why"),
    [
        ((97, 99, 96, 98), "opened beyond the stop"),
        ((98, 99, 96, 98), "opened beyond the stop"),
        ((100.51, 101, 100, 101), "the price moved away before the entry"),
    ],
)
def test_market_entry_can_be_missed(side: str, row: Any, why: str) -> None:
    k = Desk()
    k.submit(proposal(side))
    k.bar(*flip(side, *row))
    assert k.state() is S.CANCELLED
    assert k.repo.transitions("p1")[-1].reason == why
    assert k.engine.snapshot(k.now).trades_today == 0


def test_a_target_already_reached_is_a_missed_entry() -> None:
    k = Desk(cfg(costs=FREE.costs.model_dump(), strategies__common={"max_entry_drift_r": "0.9"}))
    k.submit(proposal(take_profits=(101, 105, 107)))
    k.bar(101, 101, 101, 101)
    assert k.state() is S.CANCELLED


@SIDES
def test_a_worse_fill_makes_the_position_smaller_not_riskier(side: str) -> None:
    k = Desk()
    a = k.submit(proposal(side, stop=str(92 if side == "LONG" else 108)))
    assert a.quantity == D("12.5")
    k.bar(*flip(side, 101, 101, 101, 101))  # 1 worse: 9 instead of 8 per unit
    p = k.position()
    assert p.initial_quantity == D("11.11")
    assert p.risk_at_entry <= 100
    k = Desk()
    k.submit(proposal(side, stop=str(92 if side == "LONG" else 108)))
    k.bar(*flip(side, 99, 99, 99, 99))  # better: never more than approved
    assert k.position().initial_quantity == D("12.5")


@SIDES
def test_limit_entry_needs_a_trade_through_its_price(side: str) -> None:
    k = Desk()
    k.submit(proposal(side, order_type="LIMIT"))
    k.bar(*flip(side, 101, 102, 100, 101))  # touched only
    assert k.state() is S.ENTRY_PENDING
    k.bar(*flip(side, 101, 104, 99.9, 103.5))
    p = k.position()
    # Filled at the limit. The target in this step may have been reached before the fill.
    assert (p.state, p.entry_price, p.open_quantity) == (S.OPEN, 100, 20)
    k.bar(*flip(side, 103.5, 103.6, 103, 103))
    assert k.state() is S.PARTIAL_TP1


@SIDES
def test_limit_entry_and_stop_in_one_step(side: str) -> None:
    k = Desk()
    k.submit(proposal(side, order_type="LIMIT"))
    k.bar(*flip(side, 101, 102, 97, 101))
    assert (k.state(), k.equity) == (S.CLOSED, 1960)


def test_limit_fees_and_marketable_limit() -> None:
    k = Desk(COSTLY)
    k.submit(proposal(order_type="LIMIT"))
    k.bar(101, 101, 99.9, 100)
    f = k.repo.fills()[0]
    assert (f.maker, f.price, f.slippage) == (True, 100, 0)
    assert f.fee == f.quantity * 100 * D("0.0002")
    k = Desk(COSTLY)
    k.submit(proposal(order_type="LIMIT"))
    k.bar(99, 100, 99, 100)  # better than the limit: filled at once, as a taker
    f = k.repo.fills()[0]
    assert (f.maker, f.price) == (False, 99 * (1 + SLIP))
    assert f.fee == (f.quantity * f.price * FEE).quantize(D("1e-8"))
    k = Desk(COSTLY)
    k.submit(proposal(order_type="LIMIT"))
    k.bar("99.99", 100, "99.99", 100)  # slippage cannot take a limit order past its limit
    assert k.repo.fills()[0].price == 100


def test_unfilled_orders_expire() -> None:
    k = Desk()
    k.submit(proposal(order_type="LIMIT"))
    for _ in range(3):
        k.bar(101, 102, 100.5, 101)
    assert k.state() is S.ENTRY_PENDING
    k.bar(99, 101, 99, 100)  # after 15 minutes, even at a good price
    assert k.state() is S.CANCELLED
    o = k.repo.orders()[0]
    assert (o.status, o.filled_qty) == (OrderStatus.EXPIRED, 0)
    k = Desk()
    k.submit(proposal())
    k.now += M5  # no market data for five minutes
    k.bar(100, 100, 100, 100)
    assert k.state() is S.CANCELLED


def test_trades_before_the_order_cannot_fill_it() -> None:
    k = Desk()
    k.submit(proposal())
    k.engine.step(
        MarketStep(symbol=ETH, start=T - timedelta(seconds=1), end=T + M5, open=D(100),
                   high=D(100), low=D(100), close=D(100), volume=D(10**9)), None,
    )  # fmt: skip
    assert k.state() is S.ENTRY_PENDING


def test_cancel_by_hand() -> None:
    k = Desk()
    k.submit(proposal())
    assert k.engine.cancel(ETH, k.now, "changed my mind")
    assert k.state() is S.CANCELLED
    assert not k.engine.cancel(ETH, k.now, "again")
    k.audit()
    k = opened()
    assert not k.engine.cancel(ETH, k.now, "too late")
    assert k.state() is S.OPEN


# ------------------------------------------------------------ partial fills
def test_an_entry_can_fill_in_part_and_never_grows() -> None:
    k = Desk()
    k.submit(proposal())
    k.bar(100, 100, 100, 100, v=50)  # 10% of 50
    p, o = k.position(), k.repo.orders()[0]
    assert (p.initial_quantity, p.margin) == (5, 100)
    assert (o.status, o.filled_qty, o.quantity) == (OrderStatus.CANCELLED, 5, 20)
    assert o.reason == "5.00 filled, the rest cancelled"
    k.bar(100, 100, 100, 100)
    assert k.position().open_quantity == 5
    assert [t.quantity for t in k.repo.orders()[1:]] == [2, D("1.5"), D("1.5")]


def test_too_little_volume_is_no_fill() -> None:
    k = Desk()
    k.submit(proposal())
    k.bar(100, 100, 100, 100, v=0)
    assert k.state() is S.CANCELLED
    k = Desk()
    k.submit(proposal(order_type="LIMIT"))
    k.bar(101, 101, 99, 100, v="0.2")  # 0.02: cannot be closed in three parts
    assert k.state() is S.ENTRY_PENDING
    k.bar(101, 101, 99, 100)
    assert k.state() is S.OPEN


def test_a_target_can_fill_in_part() -> None:
    k = opened()
    k.bar(101, 103.5, 101, 103, v=30)  # 3 of the 8
    p = k.position()
    assert (p.state, p.open_quantity, p.current_stop_loss) == (S.OPEN, 17, 98)
    k.restart()
    k.bar(103, 108, 103, 103, v=70)  # 5 for TP1, then 2 of the 6 for TP2
    p = k.position()
    assert (p.state, p.open_quantity) == (S.PARTIAL_TP1, 10)
    k.bar(98, 98, 97, 97, v=0)  # a stop always fills
    assert k.state() is S.CLOSED
    assert k.equity == 2000 + 8 * 3 + 2 * 5 - 10 * 2
    by = {o.purpose: o for o in k.repo.orders()}
    assert (by[OrderPurpose.TP2].status, by[OrderPurpose.TP2].filled_qty) == (
        OrderStatus.CANCELLED, 2,
    )  # fmt: skip
    assert by[OrderPurpose.TP3].status is OrderStatus.CANCELLED


# ---------------------------------------------------------- fees and funding
@SIDES
def test_fees_and_slippage(side: str) -> None:
    k = Desk(COSTLY)
    k.submit(proposal(side))
    k.bar(100, 100, 100, 100)
    k.bar(*flip(side, 98, 98, 98, 98))
    s = 1 if side == "LONG" else -1
    fill, out = 100 * (1 + s * SLIP), (100 - 2 * s) * (1 - s * SLIP)
    p = k.position()
    q = p.initial_quantity
    cent = D("1e-8")
    assert p.entry_price == fill
    assert p.fees_paid == (fill * q * FEE).quantize(cent) + (out * q * FEE).quantize(cent)
    assert p.realised_pnl == (s * (out - fill) * q).quantize(cent)
    assert p.slippage_paid == (D(198 if side == "LONG" else 202) * SLIP * q).quantize(cent)
    assert k.equity == 2000 + p.realised_pnl - p.fees_paid
    # The loss is what was planned, apart from the part reserved for funding.
    assert abs(p.risk_at_entry + p.net_pnl - D("0.0003") * fill * q) < D("1e-6")


@SIDES
def test_measured_slippage_only_makes_it_worse(side: str) -> None:
    for bps, used in ((D(10), D("0.001")), (D(0), SLIP)):
        k = Desk(COSTLY)
        k.submit(proposal(side))
        k.bar(100, 100, 100, 100, slippage_bps=bps)
        s = 1 if side == "LONG" else -1
        assert k.position().entry_price == 100 * (1 + s * used)


F = datetime(2026, 12, 21, 16, tzinfo=UTC)  # a funding moment


@SIDES
@pytest.mark.parametrize("rate", ["0.0001", "-0.0001"])
def test_funding(side: str, rate: str) -> None:
    k = Desk(at=F - M5)
    opened(k, side)
    rates = {F: D(rate), F - M5: D(1), F + M5: D(1)}
    k.bar(101 if side == "LONG" else 99, 101, 99, 100, funding=rates)
    s = 1 if side == "LONG" else -1
    price = 101 if side == "LONG" else 99
    p = k.position()
    assert p.funding_paid == s * D(rate) * 20 * price  # a long pays a positive rate
    assert k.equity == 2000 - p.funding_paid
    assert p.missing_funding == 0


def test_funding_is_not_due_at_the_moment_of_entry_or_after_closing() -> None:
    k = Desk(at=F)
    k.submit(proposal(created_at=F))
    k.bar(100, 100, 100, 100, funding={F: D(1)})
    assert k.position().funding_paid == 0
    k.bar(98, 98, 98, 98)
    k.now = F + timedelta(hours=8)
    k.bar(98, 98, 98, 98, funding={k.now: D(1)})
    assert k.position().funding_paid == 0


def test_funding_after_a_partial_exit_uses_what_is_left() -> None:
    k = opened(Desk(at=F - 2 * M5))
    k.bar(101, 103.5, 101, 103)
    k.bar(103, 103, 103, 103, funding={F: D("0.001")})
    assert k.position().funding_paid == D("0.001") * 12 * 103


def test_unknown_funding_and_missing_data_are_counted() -> None:
    k = opened(Desk(at=F - M5))
    k.bar(100, 100, 100, 100)
    assert (k.position().missing_funding, k.position().data_gaps) == (1, 0)
    k.now = F + timedelta(hours=16, minutes=5)  # two more moments passed without data
    k.bar(100, 100, 100, 100, funding={F + timedelta(hours=8): D("0.001")})
    p = k.position()
    assert (p.missing_funding, p.data_gaps, p.funding_paid) == (2, 1, 2)


# -------------------------------------------------- simulated liquidation
@SIDES
def test_a_gap_past_the_margin_loses_the_margin_and_no_more(side: str) -> None:
    k = opened(side=side)
    k.bar(*flip(side, 50, 51, 49, 50))
    p = k.position()
    assert (p.state, p.realised_pnl, k.equity) == (S.CLOSED, -400, 1600)
    assert k.repo.fills()[-1].purpose is OrderPurpose.LIQUIDATION
    assert "simulated liquidation" in k.repo.transitions("p1")[-1].reason
    k = opened(side=side)
    k.bar(*flip(side, 81, 81, 81, 81))  # a gap that leaves some margin is a stop
    assert k.repo.fills()[-1].purpose is OrderPurpose.STOP


# --------------------------------------------------------- account and lock
def test_the_accounting_model() -> None:
    k = opened()
    k.bar(100, 101, 100, 101)
    s = k.engine.snapshot(k.now)
    assert (s.wallet_balance, s.unrealised_pnl, s.equity) == (2000, 20, 2020)
    assert (s.used_margin, s.available_margin) == (400, 1600)  # an open profit is not usable
    k.bar(101, 101, 99, 99)
    s = k.engine.snapshot(k.now)
    assert (s.equity, s.available_margin) == (1980, 1580)  # an open loss is
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now))
    assert k.engine.snapshot(k.now).available_margin == 1580 - 396  # reserved for the entry


def lock_by(k: Desk) -> None:
    """Lose 300 of 2,000 in one gap: exactly the limit of 15%."""
    k.bar(85, 85, 85, 85)


def test_daily_loss_lock() -> None:
    k = opened(stop="98")
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now, order_type="LIMIT"))
    k.bar("85.05", "85.05", "85.05", "85.05")
    assert not k.engine.snapshot(k.now).daily_loss_locked  # 299 lost
    k = opened(stop="98")
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now, order_type="LIMIT"))
    lock_by(k)
    s = k.engine.snapshot(k.now)
    assert s.daily_loss_locked
    assert k.state("p2") is S.CANCELLED  # pending entries are withdrawn
    assert k.repo.transitions("p2")[-1].reason == "daily loss lock"
    day = k.repo.days()[-1]
    assert day.locked_at == k.now
    assert day.lock_reason == "daily loss 300.00 USDT reached the limit of 300.00"
    a = k.submit(proposal(symbol=SOL, proposal_id="p3", created_at=k.now))
    assert a.checks["day_open"] is False
    assert a.risk_tier.value == "CRITICAL"


def test_the_lock_keeps_its_first_moment() -> None:
    k = opened()
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now))
    k.bar(100, 100, 100, 100, symbol=SOL, tick=False)
    lock_by(k)
    first = k.repo.days()[-1]
    k.now += M5
    k.bar(90, 90, 90, 90, symbol=SOL)  # loses more on the same day
    assert k.state("p2") is S.CLOSED
    assert k.repo.days()[-1] == first.model_copy(update={"trades": 2})


def test_account_rules() -> None:
    a = Account("Europe/Brussels")
    with pytest.raises(AccountError, match="not started"):
        _ = a.today
    assert a.roll(T, D(2000))
    assert not a.roll(T - timedelta(days=1), D(1))  # a day never comes back
    assert a.today.start_of_day_equity == 2000
    e = LedgerEntry(entry_id="start", at=T, trading_day=date(2026, 12, 21),
                    kind=LedgerKind.START, amount=D(2000))  # fmt: skip
    a.book(e)
    with pytest.raises(AccountError, match="already booked"):
        a.book(e)
    with pytest.raises(AccountError, match="no price to value ETHUSDT"):
        a.snapshot(T, opened().engine.positions, {})


def test_a_pending_entry_does_not_block_its_own_margin() -> None:
    c = cfg(costs=FREE.costs.model_dump(), paper={"funding_reserve_pct": 0},
            risk={"max_margin_per_trade_pct": 50})  # fmt: skip
    k = opened(Desk(c), stop="99")
    k.submit(proposal(symbol=SOL, proposal_id="p2", stop="99", created_at=k.now))
    k.bar(100, 100, 100, 100, tick=False)
    k.bar(100, 100, 100, 100, symbol=SOL)
    assert [p.margin for p in k.engine.positions] == [1000, 1000]


def test_a_stop_is_never_moved_back() -> None:
    k = opened()
    p = k.position().model_copy(update={"current_stop_loss": D(104)})
    for o in k.repo.orders()[1:]:
        assert k.engine._next_stop(p, o, D("0.01"), Costs.of(FREE)) == 104


def test_open_losses_lock_the_day_and_positions_stay_managed() -> None:
    c = cfg(costs=FREE.costs.model_dump(), paper={"funding_reserve_pct": 0},
            risk={"max_daily_loss_pct": 10})  # fmt: skip
    k = Desk(c)
    k.submit(proposal(stop="90"))
    k.submit(proposal(symbol=SOL, proposal_id="p2", stop="90"))
    k.bar(100, 100, 100, 100, tick=False)
    k.bar(100, 100, 100, 100, symbol=SOL)
    k.bar("90.01", "90.01", "90.01", "90.01", tick=False)
    assert not k.engine.snapshot(k.now).daily_loss_locked
    k.bar("89.9", "89.9", "89.9", "89.9", symbol=SOL)
    assert k.engine.snapshot(k.now).daily_loss_locked
    assert k.state("p1") is S.OPEN
    k.bar(116, 116, 116, 116)  # still managed: the first target is taken
    assert k.state("p1") is S.PARTIAL_TP1
    # A recovery on the same day does not unlock it.
    assert k.engine.snapshot(k.now).daily_loss_locked


def test_a_restart_does_not_reset_the_day() -> None:
    k = opened()
    lock_by(k)
    before = k.engine.snapshot(k.now)
    k.restart()
    assert k.engine.snapshot(k.now) == before
    assert before.daily_loss_locked
    a = k.submit(proposal(proposal_id="p2", created_at=k.now))
    assert a.checks["day_open"] is False
    assert a.checks["daily_trades"] is True


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("UPDATE daily_risk_state SET locked_at_ms=NULL", "cannot be reset"),
        ("UPDATE daily_risk_state SET start_of_day_equity='1'", "cannot be reset"),
        ("UPDATE daily_risk_state SET trades=0", "cannot be reset"),
        ("DELETE FROM daily_risk_state", "cannot be reset"),
        ("UPDATE account_ledger SET amount='1'", "append-only"),
        ("DELETE FROM account_ledger", "append-only"),
        ("UPDATE paper_fills SET payload=''", "append-only"),
        ("DELETE FROM paper_fills", "append-only"),
        ("UPDATE state_transitions SET reason=''", "append-only"),
        ("DELETE FROM state_transitions", "append-only"),
        ("UPDATE risk_approvals SET approved=1", "append-only"),
        ("DELETE FROM risk_approvals", "append-only"),
        ("UPDATE trade_proposals SET payload=''", "append-only"),
        ("DELETE FROM trade_proposals", "append-only"),
        ("DELETE FROM trade_states", "append-only"),
        ("UPDATE paper_account SET kind='PAPER'", "fixed"),
    ],
)
def test_the_database_itself_refuses_to_forget(sql: str, message: str) -> None:
    k = opened()
    lock_by(k)
    with pytest.raises(sqlite3.IntegrityError, match=message):
        k.conn.execute(sql)


def test_the_day_starts_at_midnight_in_brussels() -> None:
    k = Desk(at=datetime(2026, 12, 21, 22, 50, tzinfo=UTC))
    opened(k)
    lock_by(k)  # until 23:00 UTC, which is midnight in Brussels
    s = k.engine.snapshot(k.now)
    assert (s.trading_day, s.daily_loss_locked, s.trades_today) == ("2026-12-21", True, 1)
    a = k.submit(proposal(proposal_id="p2", created_at=k.now))
    assert a.approved
    s = k.engine.snapshot(k.now)
    assert (s.trading_day, s.daily_loss_locked, s.trades_today) == ("2026-12-22", False, 0)
    assert s.start_of_day_equity == 1700
    assert [d.locked for d in k.repo.days()] == [True, False]


def test_an_open_position_over_midnight() -> None:
    k = opened(Desk(at=datetime(2026, 12, 21, 22, 50, tzinfo=UTC)))
    k.bar(100, 101, 100, 101)
    k.bar(101, 101, 100, 100, funding={k.now: D("0.001")})
    d = k.repo.days()[-1]
    assert (d.trading_day, d.start_of_day_equity, d.trades) == (date(2026, 12, 22), 2020, 0)
    assert k.repo.ledger()[-1].trading_day == date(2026, 12, 22)


def test_summer_time() -> None:
    k = Desk(at=datetime(2027, 6, 1, 21, 55, tzinfo=UTC))  # 23:55 in Brussels
    k.bar(1, 1, 1, 1)
    assert k.engine.snapshot(k.now).trading_day == "2027-06-01"
    k.bar(1, 1, 1, 1)
    assert k.engine.snapshot(k.now).trading_day == "2027-06-02"


# ------------------------------------------------------------------- limits
def test_two_positions_at_most() -> None:
    k = opened()
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now, order_type="LIMIT"))
    a = k.submit(proposal(symbol="BTCUSDT", proposal_id="p3", created_at=k.now))
    assert a.rejection_reasons == ("2 positions are open or pending",)
    assert k.engine.cancel(SOL, k.now, "test")
    assert k.submit(proposal(symbol="BTCUSDT", proposal_id="p4", created_at=k.now)).approved


def test_three_trades_a_day_counted_at_the_fill() -> None:
    k = Desk()
    n = 0

    def trade(fill: bool) -> bool:
        nonlocal n
        n += 1
        ok = k.submit(proposal(proposal_id=f"t{n}", created_at=k.now)).approved
        if ok:
            k.bar(*((100, 100, 98, 99) if fill else (97, 97, 97, 97)))
        return ok

    assert [trade(f) for f in (True, False, True, False)] == [True] * 4
    k.restart()
    assert trade(True)
    assert k.engine.snapshot(k.now).trades_today == 3
    a = k.submit(proposal(proposal_id="t9", created_at=k.now))
    assert a.rejection_reasons == ("3 of 3 trades of today are used or pending",)
    k.now = datetime(2026, 12, 21, 23, tzinfo=UTC)
    assert k.submit(proposal(proposal_id="t10", created_at=k.now)).approved


def test_a_pending_entry_uses_up_a_trade() -> None:
    k = Desk()
    for i in (1, 2):
        k.submit(proposal(proposal_id=f"t{i}", created_at=k.now))
        k.bar(100, 100, 98, 99)
    k.submit(proposal(symbol=SOL, proposal_id="t3", created_at=k.now))
    a = k.submit(proposal(proposal_id="t4", created_at=k.now))
    assert a.checks["daily_trades"] is False


def test_limits_are_checked_again_at_the_fill() -> None:
    """An approval from before midnight or before a loss is not a right to enter."""
    c = cfg(costs=FREE.costs.model_dump(), paper={"funding_reserve_pct": 0},
            risk={"max_daily_loss_pct": 10})  # fmt: skip
    k = opened(Desk(c), stop="90")  # 10 at 100, risk 100
    k.submit(proposal(symbol=SOL, proposal_id="p2", stop="90", created_at=k.now))
    k.bar(84, 84, 84, 84, tick=False)  # a gap: 160 lost, 40 left until the lock
    k.bar(100, 100, 100, 100, symbol=SOL)
    p = k.position("p2")
    assert (p.initial_quantity, p.risk_at_entry) == (4, 40)


def test_open_risk_of_a_new_day_can_hold_back_an_approved_entry() -> None:
    c = cfg(costs=FREE.costs.model_dump(), paper={"funding_reserve_pct": 0},
            risk={"max_daily_loss_pct": 10})  # fmt: skip
    k = Desk(c, at=datetime(2026, 12, 21, 22, 45, tzinfo=UTC))
    opened(k, stop="90")
    k.bar(100, "114.9", 100, "114.9")  # +149, all of it at risk again after midnight
    p = proposal(symbol=SOL, proposal_id="p2", stop="90", created_at=k.now, order_type="LIMIT")
    assert k.submit(p).approved
    k.bar("114.9", "114.9", "114.9", "114.9")
    k.bar("114.9", "114.9", "114.9", "114.9", tick=False)
    k.bar(101, 101, 99, 100, symbol=SOL)  # traded through, but 249 at risk is over the limit
    assert k.state("p2") is S.ENTRY_PENDING
    k.bar(89, 89, 89, 89)
    assert k.state("p1") is S.CLOSED


# ------------------------------------------------------------------- events
def test_event_restrictions_on_a_pending_entry() -> None:
    k = Desk()
    k.submit(proposal(order_type="LIMIT"))
    k.bar(101, 101, 99, 100, rule=EventRestriction.BLOCK_NEW_ENTRIES)
    assert k.state() is S.ENTRY_PENDING  # it may not fill
    k.bar(101, 101, 99, 100, rule=EventRestriction.NO_TRADE)
    assert k.state() is S.CANCELLED
    k = Desk()
    k.submit(proposal(order_type="LIMIT"))
    k.bar(101, 101, 99, 100, rule=EventRestriction.CAUTION)
    assert k.state() is S.OPEN


def test_events_never_touch_an_open_position() -> None:
    k = opened()
    k.bar(101, 103.5, 101, 103, rule=EventRestriction.NO_TRADE)
    assert k.state() is S.PARTIAL_TP1


# ------------------------------------------------------- restart recovery
PATH = [
    (100, 100, 100, 100), (100, 102, 99, 101), (101, 103.5, 101, 103), (103, 104, 102, 104),
    (104, 105.2, 103.5, 105), (105, 106, 104, 104), (104, 104, 102.5, 103),
]  # fmt: skip


def test_a_restart_after_every_step_changes_nothing(tmp_path: Path) -> None:
    def run(restart: bool, path: Path) -> list[str]:
        k = Desk(COSTLY, path=str(path))
        k.submit(proposal(order_type="LIMIT", entry_price="100"))
        for r in PATH:
            if restart:
                k.conn.close()
                k.conn = connect(path)
                k.repo = PaperRepository(k.conn)
                k.restart()
            k.bar(*r, funding={T + 3 * M5: D("0.0001")})
        return [line for line in k.conn.iterdump() if "schema_migrations" not in line]

    one, two = run(False, tmp_path / "a.sqlite"), run(True, tmp_path / "b.sqlite")
    assert one == two
    assert any("CLOSED" in x for x in one)


@pytest.mark.parametrize("table", ["paper_fills", "account_ledger", "paper_positions",
                                   "paper_orders", "state_transitions", "paper_marks",
                                   "daily_risk_state"])  # fmt: skip
def test_a_crash_halfway_a_step_leaves_no_trace(table: str) -> None:
    k = Desk(COSTLY)
    k.submit(proposal())
    before = list(k.conn.iterdump())
    k.conn.execute(
        f"CREATE TEMP TRIGGER crash BEFORE INSERT ON main.{table}"
        " BEGIN SELECT RAISE(ABORT, 'crash'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="crash"):
        k.bar(100, 100, 100, 100)
    assert list(k.conn.iterdump()) == before
    assert k.state() is S.ENTRY_PENDING
    k.conn.execute("DROP TRIGGER crash")
    k.bar(100, 100, 100, 100)  # the same engine goes on, and so would a new one
    assert k.state() is S.OPEN
    assert len(k.repo.fills()) == 1


def test_a_second_process_with_old_state_is_refused() -> None:
    k = Desk()
    other = PaperEngine(k.conn, k.cfg, k.kind)
    k.submit(proposal())
    with pytest.raises(StaleStateError):
        other.submit(proposal(symbol=SOL, proposal_id="p2"), evidence(SOL), k.now)
    # It loaded the current state again, and now knows of the pending entry.
    assert [o.symbol for o in other.pending] == [ETH]


def evidence(symbol: str = ETH) -> Any:
    return Evidence(instrument=instrument(symbol), hourly=hourly())


# --------------------------------------------------------------- duplicates
def test_the_same_proposal_twice_is_one_order() -> None:
    k = Desk()
    first = k.submit(proposal())
    assert k.submit(proposal()) == first
    k.bar(100, 100, 100, 100)
    k.restart()
    assert k.submit(proposal()) == first
    assert len([o for o in k.repo.orders() if o.purpose is OrderPurpose.ENTRY]) == 1
    with pytest.raises(ExecutionError, match="used before"):
        k.submit(proposal(stop="97"))


def test_one_setup_is_entered_once() -> None:
    k = opened()
    k.bar(98, 98, 98, 98)
    again = proposal(proposal_id="p2", setup_id="p1", created_at=k.now)
    k.restart()
    assert k.submit(again).rejection_reasons == ("this setup was already entered",)
    # The same name in another strategy is another setup.
    other = again.model_copy(update={"strategy_id": "trend", "proposal_id": "p3"})
    assert k.submit(other).approved


def test_a_rejected_setup_may_be_offered_again() -> None:
    k = Desk()
    assert not k.submit(proposal(), instrument=None).approved
    assert k.submit(proposal(proposal_id="p2", setup_id="p1")).approved


def test_one_trade_per_coin() -> None:
    for fill in (False, True):
        k = Desk()
        k.submit(proposal())
        if fill:
            k.bar(100, 100, 100, 100)
        a = k.submit(proposal("SHORT", proposal_id="p2", created_at=k.now))
        assert a.rejection_reasons == ("ETHUSDT already has a position or a pending entry",)


def test_the_database_refuses_duplicates_too() -> None:
    k = opened()
    m = TradeStateMachine(k.repo)
    for pid, symbol, setup in (("x", ETH, "new"), ("y", SOL, "p1")):
        m.begin(pid, symbol, "pullback", setup, T)
        seen = Facts(snapshot_id="s", confirmed=True)
        for to in (S.SETUP_DETECTED, S.ANALYZING, S.AWAITING_CONFIRMATION, S.RISK_APPROVAL):
            m.move(pid, to, T, "test", "test", seen)
        found = k.repo.approval("p1")
        assert found is not None
        o = k.repo.orders()[0]
        facts = Facts(approval=found[0], order=o)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            m.move(pid, S.ENTRY_PENDING, T, "test", "test", facts)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        k.repo.add_ledger(
            LedgerEntry(entry_id="start", at=T, trading_day=date(2026, 12, 21),
                        kind=LedgerKind.START, amount=D(1))
        )  # fmt: skip
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        k.repo.add_fill(k.repo.fills()[0])


def test_a_step_is_processed_once() -> None:
    k = opened()
    m = MarketStep(symbol=ETH, start=k.now, end=k.now + M5, open=D(101), high=D("103.5"),
                   low=D(101), close=D(103), volume=D(1000))  # fmt: skip
    k.engine.step(m, None)
    dump = list(k.conn.iterdump())
    k.engine.step(m, None)
    k.restart()
    k.engine.step(m, None)
    assert list(k.conn.iterdump()) == dump
    late = m.model_copy(update={"start": m.start + M5 / 2, "end": m.end + M5 / 2})
    with pytest.raises(ExecutionError, match="overlaps"):
        k.engine.step(late, None)


# ------------------------------------------------------------ state machine
def test_every_step_that_means_something_has_a_condition() -> None:
    allowed = {(a, b) for a, to in ALLOWED_TRANSITIONS.items() for b in to}
    assert set(CONDITIONS) <= allowed
    without = {b for a, b in allowed - set(CONDITIONS)}
    assert without == {S.CANCELLED, S.REJECTED}  # giving up needs a reason, nothing else
    for need in CONDITIONS.values():
        assert need[1](Facts()) is (need is CONDITIONS[(S.RISK_APPROVAL, S.REJECTED)])


def walk(k: Desk, *to: S) -> TradeStateMachine:
    m = TradeStateMachine(k.repo)
    m.begin("w", SOL, "x", "s", T)
    for x in to:
        m.move("w", x, T, "test", "test", Facts(snapshot_id="s", confirmed=True))
    return m


TO_RISK = (S.SETUP_DETECTED, S.ANALYZING, S.AWAITING_PULLBACK, S.AWAITING_CONFIRMATION,
           S.RISK_APPROVAL)  # fmt: skip


def test_no_state_can_be_skipped() -> None:
    k = Desk()
    m = walk(k)
    for to in (S.OPEN, S.ENTRY_PENDING, S.CLOSED, S.RISK_APPROVAL):
        with pytest.raises(StateError, match="not allowed"):
            m.move("w", to, T, "test", "test", Facts())
    with pytest.raises(StateError, match="unknown"):
        m.move("nothing", S.SETUP_DETECTED, T, "test", "test", Facts())
    with pytest.raises(StateError, match="needs"):
        m.move("w", S.SETUP_DETECTED, T, "test", "test", Facts())
    assert k.repo.transitions("w") == []


def test_no_entry_without_the_approval_for_exactly_this_order() -> None:
    k = Desk()
    a = k.submit(proposal())
    o = k.repo.orders()[0]
    m = walk(k, *TO_RISK)
    no = a.model_copy(update={"approved": False})
    bad = [
        Facts(order=o),
        Facts(approval=a),
        Facts(approval=no, order=o),
        Facts(approval=a, order=o.model_copy(update={"quantity": a.quantity + 1})),
        Facts(approval=a, order=o.model_copy(update={"proposal_id": "other"})),
        Facts(approval=a, order=o.model_copy(update={"purpose": OrderPurpose.STOP})),
    ]
    for f in bad:
        with pytest.raises(StateError, match="Risk Engine approved"):
            m.move("w", S.ENTRY_PENDING, T, "test", "test", f)
    with pytest.raises(StateError, match="did not approve"):
        m.move("w", S.REJECTED, T, "test", "test", Facts(approval=a))
    m.move("w", S.ENTRY_PENDING, T, "test", "test", Facts(approval=a, order=o))
    with pytest.raises(StaleStateError):  # time never runs back
        m.move("w", S.CANCELLED, T - M5, "test", "test", Facts(order=o))


def test_position_states_follow_the_orders() -> None:
    k = opened()
    m, o, p = TradeStateMachine(k.repo), k.repo.orders(), k.position()
    tp1 = o[1].model_copy(update={"status": OrderStatus.FILLED})
    empty = p.model_copy(update={"open_quantity": 0})
    for f in (
        Facts(),
        Facts(order=o[1], position=p),
        Facts(order=o[0], position=p),
        Facts(order=tp1),
        Facts(order=tp1, position=empty),
    ):
        with pytest.raises(StateError, match="TP1"):
            m.move("p1", S.PARTIAL_TP1, k.now, "test", "test", f)
    with pytest.raises(StateError, match="nothing is left"):
        m.move("p1", S.CLOSED, k.now, "test", "test", Facts(position=p))


# ---------------------------------------------- the same as the signal replay
def random_bars(rng: random.Random, n: int = 60) -> Bars:
    price, rows = 100.0, []
    for i in range(n):
        o = price + (rng.gauss(0, 0.8) if rng.random() < 0.1 else 0)
        c = o + rng.gauss(0, 0.7)
        h, lo = max(o, c) + abs(rng.gauss(0, 0.4)), min(o, c) - abs(rng.gauss(0, 0.4))
        rows.append(
            candle(
                i, round(o, 2), round(h, 2), round(lo, 2), round(c, 2), v=10**9, start=T
            ).model_copy(update={"symbol": ETH})
        )
        price = c
    return Bars.from_candles(rows)


def test_agrees_with_the_signal_replay_on_random_markets() -> None:
    """Two separate implementations of the same fill rules must give the same result in R."""
    rng, closed, kinds = random.Random(3), 0, set[str]()
    fine = instrument(tick_size="0.0000000001", qty_step="0.00000001")
    for n in range(250):
        side = rng.choice(["LONG", "SHORT"])
        s = 1 if side == "LONG" else -1
        stop = D(rng.choice(["0.8", "1.5", "2.5"]))
        sig = signal(
            side,
            symbol=ETH,
            as_of=T,
            setup_id=f"s{n}",
            entry_price=D(100),
            stop_loss=100 - s * stop,
            take_profits=tuple(100 + s * stop * D(x) for x in ("1.5", "2.5", "3.5")),
            risk={**signal().risk.model_dump(), "stop_distance": stop},  # type: ignore[union-attr]
        )
        b = random_bars(rng)
        rates = {T + i * M5: D(str(round(rng.gauss(0, 1e-4), 8))) for i in range(0, 60, 7)}
        want = follow(sig, b, b.close_time(len(b) - 1), COSTLY, rates)
        k = Desk(COSTLY)
        p = propose(sig, fine, T)
        assert k.submit(p, instrument=fine).approved
        for i in range(len(b)):
            m = MarketStep(symbol=ETH, start=b.open_time[i], end=b.close_time(i),
                           open=b.open_d[i], high=b.high_d[i], low=b.low_d[i],
                           close=b.close_d[i], volume=D(10**9))  # fmt: skip
            k.engine.step(m, None, rates)
        if isinstance(want, str):
            assert k.state(p.proposal_id) is S.CANCELLED, want
            continue
        pos = k.position(p.proposal_id)
        assert pos.entry_price == want.fill_price
        assert pos.closed_at == want.closed_at
        if want.closed_at is None:
            continue
        closed += 1
        unit = abs(pos.entry_price - pos.initial_stop_loss) * pos.initial_quantity
        assert float(pos.net_pnl / unit) == pytest.approx(float(want.net_r), abs=1e-6)
        assert float(pos.funding_paid / unit) == pytest.approx(float(want.funding_r), abs=1e-6)
        got = [f.purpose.value for f in k.repo.fills()][1:]
        assert got == [e.kind.value for e in want.exits]
        kinds |= set(got)
    assert closed > 150
    assert kinds == {"STOP", "TP1", "TP2", "TP3"}


# ---------------------------------------------------------------- proposals
def test_prices_are_rounded_away_from_the_entry() -> None:
    def make(side: str, entry: str, stop: str, *tps: str, **over: Any) -> Any:
        risk = {**signal().risk.model_dump(), "stop_distance": abs(D(entry) - D(stop))}  # type: ignore[union-attr]
        return signal(side, entry_price=D(entry), stop_loss=D(stop), risk=risk,
                      take_profits=tuple(D(x) for x in tps), **over)  # fmt: skip

    i = instrument(tick_size="0.5")
    p = propose(make("LONG", "100.3", "98.3", "103.3", "105.3", "107.3"), i, T)
    assert (p.entry_price, p.stop_loss) == (100, 98)
    assert p.take_profits == (D("103.5"), D("105.5"), D("107.5"))
    p = propose(make("SHORT", "100.3", "102.3", "97.3", "95.3", "93.3"), i, T)
    assert (p.entry_price, p.stop_loss) == (D("100.5"), D("102.5"))
    assert p.take_profits == (97, 95, 93)
    assert p.order_type is OrderType.MARKET
    study = make("LONG", "100", "98", "103", "105", "107", without=("events",))
    assert propose(study, i, T).without == ("events",)
    with pytest.raises(ValueError, match="three targets"):
        propose(signal(), i, T)
    with pytest.raises(ValueError, match="another symbol"):
        propose(signal(symbol=SOL), i, T)


# ------------------------------------------------------------- account kinds
def test_an_account_keeps_its_kind_and_is_opened_once() -> None:
    k = Desk()
    with pytest.raises(ExecutionError, match="already holds"):
        PaperEngine.open_account(k.conn, k.cfg, AccountKind.PAPER, T)
    with pytest.raises(ExecutionError, match="STUDY"):
        PaperEngine(k.conn, k.cfg, AccountKind.PAPER)
    with pytest.raises(ExecutionError, match="open one first"):
        PaperEngine(connect(":memory:"), k.cfg, AccountKind.PAPER)


def test_a_paper_account_does_not_fill_when_events_are_unknown() -> None:
    p, known = complete()
    k = paper()
    assert k.submit(p, **known).approved
    k.bar(100, 100, 100, 100, rule=None)
    assert k.state() is S.ENTRY_PENDING


def test_a_complete_paper_trade() -> None:
    p, known = complete()
    k = paper()
    k.submit(p, **known)
    k.bar(100, 100, 100, 100, rule=EventRestriction.NONE)
    k.bar(98, 98, 98, 98, rule=None)  # unknown events never stop the management
    assert (k.state(), k.equity) == (S.CLOSED, 1960)


# --------------------------------------------------------------- CLI and API
def test_cli_and_api(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "x.sqlite"
    assert main(["--db", str(db), "status"]) == 1
    web = TestClient(create_app(db=db), base_url="http://127.0.0.1")
    empty = web.get("/api/v1/account").json()
    assert (empty["execution_mode"], empty["account"]) == ("paper", None)
    assert web.get("/api/v1/positions").json()["open"] == []
    assert main(["--db", str(db), "open"]) == 0
    assert main(["--db", str(db), "open"]) == 1
    assert '"wallet_balance": "2000.0"' in capsys.readouterr().out
    assert web.get("/api/v1/account").json()["kind"] == "PAPER"

    path = tmp_path / "study.sqlite"
    k = Desk(path=str(path))
    opened(k)
    k.bar(100, 101, 100, 101)
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now))
    web = TestClient(create_app(db=path), base_url="http://127.0.0.1")
    a = web.get("/api/v1/account").json()["account"]
    assert (D(a["equity"]), D(a["used_margin"])) == (2020, 804)  # 400, and 20% of 2,020
    body = web.get("/api/v1/positions").json()
    assert D(body["open"][0]["unrealised_pnl"]) == 20
    assert [o["symbol"] for o in body["pending"]] == [SOL]
    k.bar(98, 98, 98, 98)
    assert D(web.get("/api/v1/positions").json()["closed"][0]["net_pnl"]) == -40
    for url in ("/api/v1/account", "/api/v1/positions"):
        assert web.post(url).status_code == 405
        assert web.delete(url).status_code == 405
    capsys.readouterr()
    assert main(["--db", str(path), "history", "p1"]) == 0
    assert '"to_state": "CLOSED"' in capsys.readouterr().out


# ------------------------------------------- a trade that ends at a moving stop
@SIDES
def test_without_targets_only_the_moving_stop_ends_the_trade(side: str) -> None:
    k = opened(side=side, take_profits=())
    s = 1 if side == "LONG" else -1

    def line(away: float) -> bool:
        return k.engine.tighten(ETH, D(100) + s * D(str(away)), k.now)

    assert not [o for o in k.repo.orders() if o.purpose.value != "ENTRY"]
    k.bar(*flip(side, 100, 120, 99, 119))  # far beyond every usual target
    assert (k.state(), k.position().open_quantity) == (S.OPEN, 20)
    assert not line(-3)  # further away than the stop of 2: refused
    assert k.position().current_stop_loss == 100 - 2 * s
    assert line(30)  # beyond the price: closes at the next open, not at the line
    k.restart()
    assert k.position().current_stop_loss == 100 + 30 * s
    k.bar(*flip(side, 118, 119, 117, 118))
    assert k.state() is S.CLOSED
    assert k.equity == 2000 + 20 * 18


@SIDES
def test_the_stop_is_filled_at_the_line_it_was_moved_to(side: str) -> None:
    k = opened(side=side, take_profits=())
    s = 1 if side == "LONG" else -1
    k.bar(*flip(side, 100, 112, 100, 111))
    assert k.engine.tighten(ETH, D(100) + s * D("9.996"), k.now)
    assert k.position().current_stop_loss == 100 + s * D("9.99")  # to the side of more room
    k.audit()
    assert not k.engine.tighten(ETH, D(100) + s * D("9.996"), k.now)  # nothing new
    k.bar(*flip(side, 111, 112, 109, 110))
    assert (k.state(), k.equity) == (S.CLOSED, 2000 + 20 * D("9.99"))


def test_a_stop_cannot_be_moved_in_the_past_or_for_a_trade_with_targets() -> None:
    k = opened(take_profits=())
    with pytest.raises(ExecutionError, match="past"):
        k.engine.tighten(ETH, D(99), k.now - timedelta(seconds=1))
    with pytest.raises(ExecutionError, match="no position"):
        k.engine.tighten("SOLUSDT", D(99), k.now)
    with pytest.raises(ExecutionError, match="without targets"):
        opened().engine.tighten(ETH, D(99), T + 2 * M5)


def test_a_trade_without_targets_needs_one_minimum_order_not_three() -> None:
    small = instrument(min_order_qty="15", qty_step="1")
    assert not Desk().submit(proposal(), instrument=small).approved
    assert Desk().submit(proposal(take_profits=()), instrument=small).approved


def test_the_signal_replay_leaves_a_moving_stop_to_the_backtest() -> None:
    s = signal(take_profits=(), risk={**signal().risk.model_dump(), "reward_to_risk": ()})  # type: ignore[union-attr]
    bars = Bars.from_candles([candle(0, 100, 101, 99, 100)])
    assert "backtest only" in str(follow(s, bars, bars.close_time(0), cfg(), {}))
    assert propose(s, instrument(s.symbol), T).take_profits == ()
