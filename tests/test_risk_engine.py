"""Phase 9: position sizing, limits, tiers, correlation and stress (spec §10, §11, §41)."""

# Decimal and int compare exactly.
# mypy: disable-error-code="comparison-overlap"
from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any

import pytest

from btcbot.contracts.analysis import BTCInfluenceAssessment, RegimeLabel
from btcbot.contracts.committee import CommitteeDecision
from btcbot.contracts.common import Direction
from btcbot.contracts.events import EventRestriction, EventRiskAssessment
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.supervision import SupervisorVerdict
from btcbot.contracts.trading import AccountSnapshot, RiskTier, TradeProposal, TradeState
from btcbot.risk.engine import WAIVABLE
from btcbot.risk.portfolio import Exposure
from btcbot.risk.sizing import Costs, floor_to, largest, liquidation_distance, loss_per_unit, split
from btcbot.storage.strategy_repo import StrategyRepository
from tests.committee_helpers import Room
from tests.memory_helpers import review_of
from tests.paper_helpers import (
    BTC,
    ETH,
    FREE,
    SOL,
    D,
    Desk,
    T,
    healthy,
    hourly,
    instrument,
    proposal,
)
from tests.strategy_helpers import cfg

COSTLY = cfg()  # the default fees, slippage and funding reserve


# ------------------------------------------------------------ position sizing
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    ("stop_pct", "quantity", "limit"),
    [  # the table of RISK_SPECIFICATION.md section 3, at a price of 100 and without costs
        ("0.5", "20", "maximum margin"),
        ("1", "20", "maximum margin"),
        ("2", "20", "maximum margin"),
        ("8", "12.5", "risk budget"),
        ("12.5", "8", "risk budget"),
    ],
)
def test_size_follows_the_specification(
    side: str, stop_pct: str, quantity: str, limit: str
) -> None:
    stop = D(100) - D(stop_pct) * (1 if side == "LONG" else -1)
    a = Desk().submit(proposal(side, stop=str(stop)))
    assert a.approved
    assert (a.quantity, a.limited_by) == (D(quantity), limit)
    assert a.risk_amount == a.quantity * D(stop_pct)
    assert a.required_margin == a.notional / 5 <= D(400)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_costs_count_against_the_risk_budget(side: str) -> None:
    s = 1 if side == "LONG" else -1
    a = Desk(COSTLY).submit(proposal(side, stop=str(100 - 8 * s)))
    fee, slip, reserve = D("0.00055"), D("0.0002"), D("0.0003")
    fill, out = 100 * (1 + s * slip), (100 - 8 * s) * (1 - s * slip)
    unit = s * (fill - out) + fee * (fill + out) + reserve * fill
    assert a.quantity == floor_to(100 / unit, D("0.01")) < D("12.5")
    assert a.risk_amount == a.quantity * unit <= 100 < (a.quantity + D("0.01")) * unit
    assert a.est_fees == a.quantity * fee * (fill + out)
    assert a.est_slippage == a.quantity * slip * (100 + 100 - 8 * s)
    # A worse slippage in the order book makes the trade smaller; a better one does not help.
    p = proposal(side, stop=str(100 - 8 * s))
    assert Desk(COSTLY).submit(p, slippage_bps=D(30)).quantity < a.quantity
    assert Desk(COSTLY).submit(p, slippage_bps=D(0)).quantity == a.quantity


def test_a_limit_entry_has_no_entry_slippage() -> None:
    c = Costs.of(COSTLY)
    a = Desk(COSTLY).submit(proposal(stop="92", order_type="LIMIT"))
    assert a.risk_amount == a.quantity * loss_per_unit(Direction.LONG, D(100), D(92), c)
    assert a.est_slippage == a.quantity * c.slippage * 92


def test_rounding_is_always_down() -> None:
    assert largest(D(100), D(3), D("0.1")) == D("33.3")
    assert largest(D(-5), D(3), D(1)) == 0
    nines = D("9.999999999999999999999999999")  # divided by 5 this rounds up to 2
    assert nines / 5 == 2
    assert largest(nines, D(5), D(1)) == 1
    # 28 digits round 1/3 of a budget up to a whole step; the size may still not exceed it.
    third = D("0.3333333333333333333333333334")
    assert largest(D(1), third, D(1)) * third <= 1
    assert largest(D(3) - D("1e-27"), D(1), D(1)) * 1 <= D(3) - D("1e-27")
    assert split(D("10.01"), (D("0.4"), D("0.3"), D("0.3")), D("0.01")) == (4, 3, D("3.01"))


@pytest.mark.parametrize(
    ("over", "quantity"),
    [
        ({"qty_step": "0.7"}, "19.6"),  # rounded down to the step
        ({"max_order_qty": "5"}, "5"),
        ({"min_order_qty": "21"}, None),
        ({"min_order_qty": "6.5"}, None),  # 30% of 20 is less than the minimum
        ({"min_order_qty": "6"}, "20"),
        ({"min_notional": "2001"}, None),
        ({"min_notional": "2000"}, "20"),
        ({"status": "PreLaunch"}, None),
        ({"tick_size": "3"}, None),  # 100 is not a possible price
        ({"max_leverage": "2"}, "8"),  # the contract allows less than the configuration
    ],
)
def test_contract_rules(over: dict[str, str], quantity: str | None) -> None:
    a = Desk().submit(proposal(), instrument=instrument(**over))
    assert a.approved == (quantity is not None)
    assert a.quantity == D(quantity or 0)


def test_no_contract_specifications_no_trade() -> None:
    for i in (None, instrument(SOL)):
        a = Desk().submit(proposal(), instrument=i)
        assert not a.approved
        assert a.rejection_reasons == ("the contract specifications are unknown, or not tradable",)


# --------------------------------------------------------- margin and leverage
def test_leverage_never_exceeds_the_configuration() -> None:
    assert Desk().submit(proposal(), instrument=instrument(max_leverage="100")).leverage == 5
    assert Desk().submit(proposal(), instrument=instrument(max_leverage="3")).leverage == 3
    low = cfg(risk={"max_leverage": 2})
    assert Desk(low).submit(proposal()).leverage == 2


def test_margin_of_two_positions_stays_within_the_limits() -> None:
    k = Desk()
    k.submit(proposal())
    k.bar(100, 100, 100, 100)
    k.submit(proposal(symbol=SOL, proposal_id="p2", created_at=k.now))
    k.bar(100, 100, 100, 100, tick=False)
    k.bar(100, 100, 100, 100, symbol=SOL)
    s = k.engine.snapshot(k.now)
    assert (s.used_margin, s.available_margin) == (800, 1200)
    assert all(p.margin == 400 for p in k.engine.positions)


def test_available_margin_limits_the_size() -> None:
    c = cfg(
        risk={"max_margin_per_trade_pct": 50},
        costs=FREE.costs.model_dump(),
        paper=FREE.paper.model_dump(),
    )
    k = Desk(c)
    k.submit(proposal(stop="99"))
    k.bar(100, 100, 100, 100, tick=False)
    k.now += timedelta(minutes=5)
    k.bar("99.5", "99.5", "99.5", "99.5")  # an open loss of 25 lowers what is available
    a = k.submit(proposal(symbol=SOL, proposal_id="p2", stop="99", created_at=k.now))
    assert k.engine.snapshot(k.now).available_margin == 0
    assert a.max_margin == 2000 - 25 - 1000
    assert a.limited_by == "available margin"


def test_stop_must_be_far_from_the_simulated_liquidation() -> None:
    assert liquidation_distance(D(5), D(2)) == D("0.18")
    assert Desk().submit(proposal(stop="85.6")).approved  # 14.4% = 80% of 18%
    a = Desk().submit(proposal(stop="85.5"))
    assert a.rejection_reasons == ("the stop is too close to the simulated liquidation price",)


# --------------------------------------------------------------------- tiers
def btc_view(**over: Any) -> BTCInfluenceAssessment:
    base: dict[str, Any] = {
        "as_of": T,
        "target_symbol": ETH,
        "direction_evaluated": "LONG",
        "stance": "SUPPORTIVE",
        "score": 80.0,
        "requires_additional_confirmation": False,
        "btc_shock_detected": False,
        "reasons": ("synthetic",),
    }
    return BTCInfluenceAssessment.model_validate({**base, **over})


def event_view(rule: str = "NONE", **over: Any) -> EventRiskAssessment:
    base: dict[str, Any] = {
        "symbol": ETH,
        "as_of": T,
        "score": 10.0,
        "restriction": rule,
        "reasons": ("synthetic",),
    }
    return EventRiskAssessment.model_validate({**base, **over})


OPPOSED = {"requires_additional_confirmation": True}


@pytest.mark.parametrize(
    ("known", "tier", "pct"),
    [
        ({}, "NORMAL", "5"),
        ({"regime": RegimeLabel.BULL_TREND}, "NORMAL", "5"),
        ({"regime": RegimeLabel.HIGH_VOLATILITY}, "ELEVATED", "2.5"),
        ({"regime": RegimeLabel.VOLATILITY_EXPANSION}, "ELEVATED", "2.5"),
        ({"regime": RegimeLabel.EVENT_DRIVEN}, "SEVERE", "1.25"),
        ({"events": event_view("CAUTION")}, "ELEVATED", "2.5"),
        ({"btc": btc_view(**OPPOSED)}, "ELEVATED", "2.5"),
        ({"btc": btc_view(stance="HIGH_RISK", **OPPOSED)}, "SEVERE", "1.25"),
        ({"btc": btc_view(btc_shock_detected=True, **OPPOSED)}, "SEVERE", "1.25"),
        (  # the worst one counts, they do not add up
            {"regime": RegimeLabel.EVENT_DRIVEN, "events": event_view("CAUTION")},
            "SEVERE",
            "1.25",
        ),
    ],
)
def test_tiers_only_lower_the_risk(known: dict[str, Any], tier: str, pct: str) -> None:
    a = Desk().submit(proposal(stop="90"), **known)
    assert (a.risk_tier.value, a.risk_pct_applied) == (tier, D(pct))
    assert a.quantity == 2000 * D(pct) / 100 / 10


@pytest.mark.parametrize(
    ("loss", "tier"),
    [("0", "NORMAL"), ("98", "NORMAL"), ("99", "ELEVATED"), ("197", "ELEVATED"), ("198", "SEVERE")],
)
def test_losses_of_the_day_lower_the_tier(loss: str, tier: str) -> None:
    k = lose(D(loss))
    a = k.submit(proposal(symbol=SOL, proposal_id="p9", stop="90", created_at=k.now))
    assert a.risk_tier is RiskTier(tier)


def lose(amount: Decimal) -> Desk:
    """An open position with this open loss, or a stopped one if it is 100 or more."""
    k = Desk()
    k.submit(proposal(stop="95"))
    k.bar(100, 100, 100, 100)
    price = 100 - amount / 20
    k.bar(price, price, price, price)
    return k


# --------------------------------------------------------------- correlation
@pytest.mark.parametrize(
    ("rho", "first", "second", "ok"),
    [
        ("high", "LONG", "LONG", False),
        ("high", "SHORT", "SHORT", False),
        ("high", "LONG", "SHORT", True),  # a hedge is not the same bet twice
        ("low", "LONG", "LONG", True),
    ],
)
@pytest.mark.parametrize("filled", [True, False])
def test_the_same_bet_is_not_made_twice(
    rho: str, first: str, second: str, ok: bool, filled: bool
) -> None:
    k = Desk()
    k.submit(proposal(first), hourly=hourly(rho))
    if filled:
        k.bar(100, 100, 100, 100)
    p = proposal(second, symbol=SOL, proposal_id="p2", created_at=k.now)
    a = k.submit(p, hourly=hourly(rho))
    assert a.approved == ok
    if not ok:
        assert "the same bet as ETHUSDT: correlation 1.00" in a.rejection_reasons[0]


def test_unknown_correlation_is_not_no_correlation() -> None:
    few = {k: b.head(50) for k, b in hourly().items()}
    old = {k: v for k, v in hourly().items() if k != ETH}
    for data in (few, old, {}):
        k = Desk()
        k.submit(proposal())
        a = k.submit(proposal(symbol=SOL, proposal_id="p2"), hourly=data)
        assert a.rejection_reasons == ("correlation with ETHUSDT is unknown",)


# ----------------------------------------------------- exposure and stress
def context(k: Desk, pid: str) -> dict[str, Any]:
    found = k.repo.approval(pid)
    assert found is not None
    portfolio: dict[str, Any] = found[1]["portfolio"]
    return portfolio


def test_exposure_and_stress_are_recorded_with_the_decision() -> None:
    k = Desk()
    k.submit(proposal(), hourly=hourly("high"))
    k.bar(100, 100, 100, 100)
    k.submit(proposal("SHORT", symbol=BTC, proposal_id="p2", stop="110", created_at=k.now),
             hourly=hourly("high"))  # fmt: skip
    x = context(k, "p2")
    assert (D(x["long_notional"]), D(x["short_notional"])) == (2000, 1000)
    assert D(x["open_risk"]) == 20 * 2 + 10 * 10
    assert D(x["used_margin"]) == 600
    assert D(x["loss_budget_left"]) == 300
    assert x["largest_share"] == pytest.approx(2 / 3)
    assert x["correlations"] == {"ETHUSDT BTCUSDT": pytest.approx(1, abs=1e-3)}
    # beta 1, BTC +10%: ETH +200, BTC short -100. BTC -10%: ETH -200, BTC +100.
    assert float(x["stress_up"]) == pytest.approx(0, abs=0.5)
    assert float(x["stress_down"]) == pytest.approx(100, abs=0.5)


def test_stress_is_limited_to_the_margin_and_unknown_without_beta() -> None:
    k = Desk(cfg(costs=FREE.costs.model_dump(), portfolio={"stress_btc_move_pct": 40}))
    k.submit(proposal(symbol=BTC))
    assert D(context(k, "p1")["stress_down"]) == 400  # isolated: 40% of 2,000 is 800
    k = Desk()
    k.submit(proposal(), hourly={})
    assert context(k, "p1")["stress_down"] is None


def test_the_loss_budget_of_the_day_counts_open_risk() -> None:
    c = cfg(
        costs=FREE.costs.model_dump(),
        paper=FREE.paper.model_dump(),
        portfolio={"elevated_loss_share": "0.98", "severe_loss_share": "0.99"},
    )
    k = Desk(c)
    k.submit(proposal(stop="90"))
    k.bar(100, 100, 100, 100)
    k.bar(83, 83, 83, 83)  # stopped by a gap: 10 x 17 = 170 lost, 130 left
    k.submit(proposal(proposal_id="p2", stop="90", created_at=k.now))  # risks 91.5 -> 91.5
    k.bar(100, 100, 100, 100)
    a = k.submit(proposal(symbol=SOL, proposal_id="p3", stop="90", created_at=k.now))
    assert a.limited_by == "daily loss limit"
    assert a.risk_amount <= 130 - D("91.5")
    assert a.quantity == D("3.85")


def test_a_position_never_adds_to_the_loss_budget() -> None:
    beyond = Exposure(ETH, Direction.LONG, D(10), D(100), D(105), D(200))
    assert beyond.at_risk(Costs.of(FREE)) == 0


def test_pending_entries_count_as_open_risk() -> None:
    c = cfg(
        costs=FREE.costs.model_dump(),
        paper=FREE.paper.model_dump(),
        risk={"max_daily_loss_pct": 10},
    )
    k = Desk(c)
    k.submit(proposal(stop="95"))
    k.bar(100, 100, 100, 100)
    k.bar(97, 97, 97, 97)  # 60 lost: 140 left, of which 40 is at risk
    k.submit(proposal(symbol=SOL, proposal_id="p2", stop="95", created_at=k.now))
    k.bar(94, 94, 94, 94)  # 120 lost, 80 left
    pending = k.repo.approval("p2")
    assert pending is not None
    at_risk = pending[0].risk_amount
    a = k.submit(proposal(symbol=BTC, proposal_id="p3", stop="90", created_at=k.now))
    assert a.risk_budget == max(D(0), 80 - at_risk) < 1880 * a.risk_pct_applied / 100


# --------------------------------------------------- the last check, at the fill
def fit(over: dict[str, Any] | None = None, **kw: Any) -> Decimal:
    """Approved: 20 units at 100, stop 95, risk 100. ``over`` changes the account at the fill."""
    k = Desk()
    p = proposal(stop="95")
    a = k.submit(p).model_copy(update=kw.pop("approval", {}))
    raw = k.engine.snapshot(T).model_dump(exclude={"equity", "daily_pnl"})
    raw |= {"used_margin": D(0), "available_margin": D(2000)}
    account = AccountSnapshot.model_construct(**{**raw, **(over or {})})
    known = {"at_risk": D(0), "most": D(1000), "fill": D(100), **kw}
    return k.engine._risk.fit(p, a, instrument(), account=account, costs=Costs.of(FREE), **known)


@pytest.mark.parametrize(
    ("over", "kw", "quantity"),
    [
        ({}, {}, "20"),
        ({"daily_loss_locked": True}, {}, "0"),
        ({"trades_today": 3}, {}, "0"),
        ({"trades_today": 2}, {}, "20"),
        ({"open_positions": 2}, {}, "0"),
        ({"open_positions": 1}, {}, "20"),
        ({}, {"fill": D(99)}, "20"),  # a better price never gives more than approved
        ({}, {"most": D("7.777")}, "7.77"),
        ({}, {"approval": {"risk_budget": D(50)}}, "10"),
        ({"wallet_balance": D(1800)}, {}, "18"),  # 5% of the equity of now, and 20% margin
        ({"wallet_balance": D(1800)}, {"approval": {"risk_pct_applied": D(1)}}, "3.6"),
        ({}, {"at_risk": D(250)}, "10"),  # 50 left until the lock
        ({}, {"at_risk": D(301)}, "0"),
        ({}, {"approval": {"max_notional": D(1500)}}, "15"),
        ({}, {"approval": {"max_margin": D(200)}}, "10"),
        ({"available_margin": D(100)}, {}, "5"),
        ({"available_margin": D(0)}, {}, "0"),
    ],
)
def test_the_size_at_the_fill(over: dict[str, Any], kw: dict[str, Any], quantity: str) -> None:
    assert fit(over, **kw) == D(quantity)


def test_the_margin_limit_at_the_fill_uses_the_equity_of_now() -> None:
    k = {"risk_pct_applied": D(5), "risk_budget": D(1000)}
    # Equity 1,800, all risk limits wide: 20% margin at 5x is 18 units, not 20.
    assert fit({"wallet_balance": D(1800)}, approval=k, fill=D("95.1")) == D("18.92")


def test_old_prices_of_open_positions_block_a_new_trade() -> None:
    k = Desk()
    k.submit(proposal())
    k.bar(100, 100, 100, 100)
    for late, ok in ((60, True), (61, False)):
        k.now += timedelta(seconds=late) - (timedelta(seconds=60) if late == 61 else timedelta(0))
        a = k.submit(proposal(symbol=SOL, proposal_id=f"n{late}", created_at=k.now))
        assert a.checks["values_current"] is ok
        k.engine.cancel(SOL, k.now, "test")


# ---------------------------------------- everything a real paper trade needs
@lru_cache
def meeting() -> CommitteeDecision:
    return Room().decide()


def complete(**over: Any) -> tuple[TradeProposal, dict[str, Any]]:
    d = meeting()
    at = d.completed_at
    base: dict[str, Any] = {
        "snapshot_id": d.snapshot_id,
        "committee_decision_id": d.decision_id,
        "committee_score": d.final_score,
        "created_at": at,
    }
    known = {
        "decision": d,
        "events": event_view(as_of=at),
        "btc": btc_view(as_of=at),
        "regime": RegimeLabel.BULL_TREND,
        "instrument": instrument(retrieved_at=at),
        "system": healthy(at),
    }
    p = proposal(**{**base, **over})
    return p, {**known, "review": review_of(p, p.created_at)}


def paper(status: StrategyStatus = StrategyStatus.APPROVED) -> Desk:
    k = Desk(kind=AccountKind.PAPER, at=meeting().completed_at)
    r = StrategyRepository(k.conn)
    r.add_version("pullback", "0.1.0", "h", T, {})
    r.add_status("pullback", "0.1.0", status, T, "test", "test")
    return k


def test_a_complete_proposal_is_approved_without_waivers() -> None:
    p, known = complete()
    k = paper()
    a = k.submit(p, **known)
    assert a.approved
    assert a.waived == ()
    assert set(a.checks) >= WAIVABLE
    assert k.state() is TradeState.ENTRY_PENDING


def _faults() -> Iterator[Any]:
    at = meeting().completed_at
    d = meeting()
    off = d.model_copy(update={"research": True})
    yield "complete_strategy", {"without": ("microstructure",)}, {}
    yield "committee", {}, {"decision": None}
    yield "committee", {}, {"decision": off}
    yield "committee", {}, {"decision": d.model_copy(update={"risk_veto": True})}
    yield "committee", {}, {"decision": d.model_copy(update={"final_score": 74.9})}
    yield "committee", {}, {"decision": d.model_copy(update={"outcome": "BELOW_THRESHOLD"})}
    yield "committee", {"committee_decision_id": "other"}, {}
    yield "committee", {"snapshot_id": "other"}, {}
    yield "committee", {"strategy_id": "trend"}, {}
    yield "committee", {}, {"decision": d.model_copy(update={"final_action": "SHORT"})}
    yield "committee", {}, {"decision": d.model_copy(update={"completed_at": at + M})}
    good = complete()[0]
    yield "supervisor", {}, {"review": None}
    for v in (SupervisorVerdict.REJECT, SupervisorVerdict.NO_TRADE):
        yield "supervisor", {}, {"review": review_of(good, at, v)}
    for wrong in (
        {"proposal_id": "other"}, {"decision_id": None}, {"snapshot_id": "other"},
        {"symbol": SOL}, {"direction": "SHORT"}, {"completed_at": at + M},
        {"completed_at": at - M},
    ):  # fmt: skip
        yield "supervisor", {}, {"review": review_of(good, at, **wrong)}
    condition = review_of(good, at, SupervisorVerdict.CONDITIONAL_APPROVAL)
    yield "supervisor", {}, {"review": condition}  # the slippage is unknown
    yield "supervisor", {}, {"review": condition, "slippage_bps": D("5.1")}
    yield "events_allow", {}, {"events": None}
    yield "events_allow", {}, {"events": event_view("BLOCK_NEW_ENTRIES", as_of=at)}
    yield "events_allow", {}, {"events": event_view("NO_TRADE", as_of=at)}
    yield "events_allow", {}, {"events": event_view(as_of=at, symbol=SOL)}
    yield "events_allow", {}, {"events": event_view(as_of=at - 2 * M)}
    yield "btc_allows", {}, {"btc": None}
    yield "btc_allows", {}, {"btc": btc_view(as_of=at, target_symbol=SOL)}
    yield "btc_allows", {}, {"btc": btc_view(as_of=at, direction_evaluated="SHORT")}
    yield "btc_allows", {}, {
        "btc": btc_view(as_of=at, stance="OPPOSING", reject_recommended=True, **OPPOSED)
    }  # fmt: skip
    yield "btc_allows", {}, {"btc": btc_view(as_of=at - 2 * M)}
    yield "regime_known", {}, {"regime": None}
    yield "instrument_current", {}, {"instrument": instrument(retrieved_at=at - 8 * 1440 * M)}
    yield "instrument_current", {}, {"instrument": instrument(retrieved_at=at + M)}
    yield "system_healthy", {}, {"system": None}
    yield "system_healthy", {}, {"system": healthy(at, "FAILED")}
    yield "system_healthy", {}, {"system": healthy(at, "UNKNOWN")}
    yield "system_healthy", {}, {"system": healthy(at - 2 * M)}
    yield "system_healthy", {}, {"system": healthy(at + M)}
    yield "fresh", {"created_at": at - 2 * M}, {}
    yield "fresh", {"created_at": at + M}, {}


M = timedelta(minutes=1)


@pytest.mark.parametrize(("name", "over", "known"), list(_faults()))
def test_one_missing_or_wrong_fact_is_enough_to_refuse(
    name: str, over: dict[str, Any], known: dict[str, Any]
) -> None:
    p, base = complete(**over)
    k = paper()
    a = k.submit(p, **{**base, **known})
    assert not a.approved
    assert a.quantity == a.notional == a.required_margin == 0
    assert a.checks[name] is False
    assert k.state() is TradeState.REJECTED
    assert k.engine.pending == ()


def test_a_check_that_is_not_required_does_not_block() -> None:
    p, known = complete()
    at = p.created_at
    for h in (healthy(at, "WARNING"), healthy(at, "FAILED", required=False)):
        assert paper().submit(p, **{**known, "system": h}).approved


def test_room_is_told_in_advance_by_the_same_rules() -> None:
    p, known = complete()
    k = paper()
    at = p.created_at
    assert k.engine.no_room(ETH, at) == ()
    before = k.engine._b.account.day
    assert k.engine.no_room(ETH, at + timedelta(days=1)) == ()
    assert k.engine._b.account.day is before  # asking is not the start of a day
    k.submit(p, **known)
    assert k.engine.no_room(ETH, at) == ("ETHUSDT already has a position or a pending entry",)
    assert k.engine.no_room(SOL, at) == ()


@pytest.mark.parametrize("status", [s for s in StrategyStatus if s is not StrategyStatus.APPROVED])
def test_only_an_approved_strategy_may_trade(status: StrategyStatus) -> None:
    p, known = complete()
    a = paper(status).submit(p, **known)
    assert a.rejection_reasons == ("the strategy version is not approved",)


def test_the_supervisor_can_only_lower_the_risk() -> None:
    p, known = complete(stop="92")  # wide enough for the risk to decide the size
    normal = paper().submit(p, **known)
    small = review_of(p, p.created_at, SupervisorVerdict.REDUCE_RISK)
    a = paper().submit(p, **{**known, "review": small})
    assert a.approved
    assert (a.risk_tier, normal.risk_tier) == (RiskTier.ELEVATED, RiskTier.NORMAL)
    assert 0 < a.quantity < normal.quantity
    assert a.risk_budget == normal.risk_budget / 2
    # A lower tier for another reason is not lifted by an approval.
    fast = {**known, "regime": RegimeLabel.EVENT_DRIVEN}
    assert paper().submit(p, **fast).risk_tier is RiskTier.SEVERE
    b = paper().submit(p, **{**fast, "review": small})
    assert b.risk_tier is RiskTier.SEVERE
    ok = review_of(p, p.created_at, SupervisorVerdict.CONDITIONAL_APPROVAL)
    assert paper().submit(p, **{**known, "review": ok, "slippage_bps": D(5)}).approved


def test_a_refusal_of_the_supervisor_counts_in_a_study_too() -> None:
    """No review can be waived in a study. A review that says no cannot."""
    p = proposal()
    a = Desk().submit(p, review=review_of(p, p.created_at, SupervisorVerdict.REJECT))
    assert not a.approved
    assert a.checks["tier"] is False


def test_a_retired_strategy_was_approved_once_but_may_not_trade() -> None:
    p, known = complete()
    k = paper()
    r = StrategyRepository(k.conn)
    r.add_status("pullback", "0.1.0", StrategyStatus.RETIRED, T, "test", "test")
    assert not k.submit(p, **known).approved


def test_a_study_names_what_it_waived_and_waives_nothing_else() -> None:
    a = Desk().submit(proposal())
    assert set(a.waived) == {
        "strategy_approved", "committee", "supervisor", "events_allow", "btc_allows",
        "regime_known", "system_healthy",
    }  # fmt: skip
    k = Desk()
    k.submit(proposal(), instrument=None)
    assert k.state() is TradeState.REJECTED
    # Known bad news is not "no information": the tier still refuses.
    a = Desk().submit(proposal(), events=event_view(EventRestriction.NO_TRADE.value))
    assert not a.approved
    assert a.checks["tier"] is False


def test_only_a_study_accepts_a_trade_without_targets() -> None:
    """The live process cannot move a stop along a line yet, so the trade would never end well."""
    p, known = complete()
    bare = p.model_copy(update={"take_profits": ()})
    a = paper().submit(bare, **known)
    assert not a.approved
    assert a.checks["exit_supported"] is False
    assert paper().submit(p, **known).approved
    b = Desk().submit(proposal(take_profits=()))
    assert b.approved and "exit_supported" in b.waived
