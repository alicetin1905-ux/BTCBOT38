"""Judges one proposal. Independent of strategies and AI; nothing can overrule it.

Every check runs and is recorded, also after the first failure. Missing information is a
failure. Only in a study account can the checks named in ``WAIVABLE`` be waived, and the
approval then names them.

The risk tier only goes down from the configured ceiling. No input can raise a limit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import btcbot
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import BTCInfluenceAssessment, BTCStance, RegimeLabel
from btcbot.contracts.committee import CommitteeDecision, CommitteeOutcome
from btcbot.contracts.common import Direction, SignalAction
from btcbot.contracts.events import EventRestriction, EventRiskAssessment
from btcbot.contracts.market import Instrument
from btcbot.contracts.operations import SystemHealth
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.supervision import SupervisorReview
from btcbot.contracts.trading import (
    AccountSnapshot,
    OrderType,
    RiskApproval,
    RiskTier,
    TradeProposal,
)
from btcbot.quant.series import Bars
from btcbot.risk.portfolio import Exposure, assess, loss_budget, related
from btcbot.risk.sizing import (
    Costs,
    floor_to,
    largest,
    liquidation_distance,
    loss_per_unit,
    sign,
    split,
)

ZERO = Decimal(0)
#: Checks a study of history may skip, because the information does not exist for it.
WAIVABLE = frozenset(
    {
        "complete_strategy",
        "exit_supported",
        "strategy_approved",
        "committee",
        "supervisor",
        "events_allow",
        "btc_allows",
        "regime_known",
        "instrument_current",
        "system_healthy",
    }
)
_TIERS = list(RiskTier)


@dataclass(frozen=True)
class Evidence:
    """What is known at the decision. ``None`` means unknown, never "fine"."""

    instrument: Instrument | None = None
    decision: CommitteeDecision | None = None
    events: EventRiskAssessment | None = None
    btc: BTCInfluenceAssessment | None = None
    regime: RegimeLabel | None = None
    hourly: Mapping[str, Bars] = field(default_factory=dict)  # closed 1H bars per coin
    slippage_bps: Decimal | None = None  # measured in the order book
    review: SupervisorReview | None = None  # can only stop a trade or lower its risk
    system: SystemHealth | None = None  # the watchdog, at the decision


@dataclass(frozen=True)
class Situation:
    """The account at the decision, given by the execution engine."""

    account: AccountSnapshot
    held: Sequence[Exposure]  # open positions
    pending: Sequence[Exposure]  # entries that may still fill
    setup_used: bool
    strategy_approved: bool  # read from the registry, never taken from the proposer
    values_current: bool  # every open position has a recent price


@dataclass(frozen=True)
class Judgement:
    approval: RiskApproval
    context: dict[str, Any]  # for the record: tier reasons, exposure, instrument


class RiskEngine:
    def __init__(self, cfg: AppConfig, kind: AccountKind) -> None:
        self._cfg, self._kind = cfg, kind
        self._fingerprint = fingerprint(cfg)

    # ----------------------------------------------------------------- tier
    def tier(self, e: Evidence, account: AccountSnapshot) -> tuple[RiskTier, list[str]]:
        found: list[tuple[RiskTier, str]] = []

        def lower(tier: RiskTier, why: str) -> None:
            found.append((tier, why))

        r = self._cfg.risk
        lost = max(ZERO, -account.daily_pnl)
        share = lost / (account.start_of_day_equity * r.max_daily_loss_pct / 100)
        if account.daily_loss_locked or share >= 1:
            lower(RiskTier.CRITICAL, "the daily loss limit is reached")
        elif share >= self._cfg.portfolio.severe_loss_share:
            lower(RiskTier.SEVERE, f"{share:.0%} of the daily loss limit is used")
        elif share >= self._cfg.portfolio.elevated_loss_share:
            lower(RiskTier.ELEVATED, f"{share:.0%} of the daily loss limit is used")
        if e.events is not None and e.events.restriction is EventRestriction.CAUTION:
            lower(RiskTier.ELEVATED, "event risk: caution")
        elif e.events is not None and not e.events.entries_allowed:
            lower(RiskTier.CRITICAL, "event risk: no new entries")
        if e.regime is RegimeLabel.EVENT_DRIVEN:
            lower(RiskTier.SEVERE, "event-driven market")
        elif e.regime in (RegimeLabel.HIGH_VOLATILITY, RegimeLabel.VOLATILITY_EXPANSION):
            lower(RiskTier.ELEVATED, f"market regime {e.regime.value}")
        if e.btc is not None and (e.btc.stance is BTCStance.HIGH_RISK or e.btc.btc_shock_detected):
            lower(RiskTier.SEVERE, "BTC shock or high BTC risk")
        elif e.btc is not None and e.btc.requires_additional_confirmation:
            lower(RiskTier.ELEVATED, "BTC does not confirm the trade")
        if e.review is not None and not e.review.verdict.allows:
            lower(RiskTier.CRITICAL, f"the supervisor says {e.review.verdict.value}")
        elif e.review is not None and e.review.least_tier is not RiskTier.NORMAL:
            lower(e.review.least_tier, "the supervisor asks for less risk")
        worst = max((t for t, _ in found), key=_TIERS.index, default=RiskTier.NORMAL)
        return worst, [why for _, why in found]

    def _tier_pct(self, tier: RiskTier) -> Decimal:
        t = self._cfg.risk.tiers
        return {
            RiskTier.NORMAL: t.normal_pct,
            RiskTier.ELEVATED: t.elevated_pct,
            RiskTier.SEVERE: t.severe_pct,
            RiskTier.CRITICAL: ZERO,
        }[tier]

    # ------------------------------------------------------------- decision
    def judge(self, p: TradeProposal, e: Evidence, s: Situation, t: datetime) -> Judgement:
        cfg, a = self._cfg, s.account
        checks: dict[str, bool] = {}
        reasons: dict[str, str] = {}

        def check(name: str, ok: bool, why: str) -> None:
            checks[name] = ok
            if not ok:
                reasons[name] = why

        age = t - p.created_at
        limit = timedelta(seconds=cfg.paper.max_proposal_age_seconds)
        check("fresh", timedelta(0) <= age <= limit, "the proposal is too old, or not from now")
        check("complete_strategy", not p.without, "the strategy ran with checks switched off")
        check(
            "exit_supported",
            bool(p.take_profits),
            "no targets: only a study can move the stop along the line of a strategy",
        )
        check("strategy_approved", s.strategy_approved, "the strategy version is not approved")
        check(*self._committee(p, e.decision))
        check(*self._supervisor(p, e, t))
        check(
            "events_allow",
            e.events is not None
            and e.events.symbol == p.symbol
            and timedelta(0) <= t - e.events.as_of <= limit
            and e.events.entries_allowed,
            "event risk is unknown, or blocks new entries",
        )
        check(
            "btc_allows",
            e.btc is not None
            and e.btc.target_symbol == p.symbol
            and e.btc.direction_evaluated is p.direction
            and timedelta(0) <= t - e.btc.as_of <= limit
            and not e.btc.reject_recommended,
            "the BTC context is unknown, old, or against this trade",
        )
        check("regime_known", e.regime is not None, "the market regime is unknown")
        check(*self._system(e.system, t))
        for name, ok, why in self.capacity(p.symbol, s):
            check(name, ok, why)
        busy = [*s.held, *s.pending]
        check("new_setup", not s.setup_used, "this setup was already entered")
        check(*self._correlation(p, busy, e, t))
        tier, why_tier = self.tier(e, a)
        check("tier", tier is not RiskTier.CRITICAL, "critical risk: no trade")
        sized = self._size(p, e, s, tier, check, t)

        waived: tuple[str, ...] = ()
        if self._kind is AccountKind.STUDY:
            waived = tuple(k for k, ok in checks.items() if not ok and k in WAIVABLE)
            checks = {k: v for k, v in checks.items() if k not in waived}
        failed = tuple(reasons[k] for k, ok in checks.items() if not ok)
        if failed:
            sized |= {"quantity": ZERO, "notional": ZERO, "required_margin": ZERO}
            sized |= {"risk_amount": ZERO, "est_fees": ZERO, "est_slippage": ZERO}
        approval = RiskApproval(
            proposal_id=p.proposal_id,
            decided_at=t,
            approved=not failed,
            risk_tier=tier,
            risk_pct_applied=self._tier_pct(tier),
            waived=waived,
            checks=checks,
            rejection_reasons=failed,
            config_fingerprint=self._fingerprint,
            **sized,
        )
        after = list(busy)
        if approval.approved:
            after.append(self.exposure(p, approval))
        context = {
            "tier_reasons": why_tier,
            "account": a.model_dump(mode="json"),
            "portfolio": assess(after, a, e.hourly, t, cfg).model_dump(mode="json"),
            "instrument": e.instrument.model_dump(mode="json") if e.instrument else None,
            "decision_id": e.decision.decision_id if e.decision else None,
            "review_id": e.review.review_id if e.review else None,
            "slippage_bps": str(e.slippage_bps) if e.slippage_bps is not None else None,
            # For the trade memory: what was known at this moment.
            "code_version": btcbot.__version__,
            "regime": e.regime.value if e.regime else None,
            "btc": e.btc.model_dump(mode="json") if e.btc else None,
            "events": e.events.model_dump(mode="json") if e.events else None,
        }
        return Judgement(approval, context)

    @staticmethod
    def exposure(p: TradeProposal, a: RiskApproval) -> Exposure:
        return Exposure(
            p.symbol, p.direction, a.quantity, p.entry_price, p.stop_loss, a.required_margin
        )

    def capacity(self, symbol: str, s: Situation) -> list[tuple[str, bool, str]]:
        """Is there room for one more trade, whatever it is? (check, passed, why not)"""
        a, r = s.account, self._cfg.risk
        busy = [*s.held, *s.pending]
        entries = a.trades_today + len(s.pending)
        return [
            ("day_open", not a.daily_loss_locked, "the daily loss limit is reached"),
            (
                "daily_trades",
                entries < r.max_new_trades_per_day,
                f"{entries} of {r.max_new_trades_per_day} trades of today are used or pending",
            ),
            (
                "positions",
                len(busy) < r.max_simultaneous_positions,
                f"{len(busy)} positions are open or pending",
            ),
            (
                "symbol_free",
                all(x.symbol != symbol for x in busy),
                f"{symbol} already has a position or a pending entry",
            ),
            ("values_current", s.values_current, "an open position has no recent price"),
        ]

    def _system(self, h: SystemHealth | None, t: datetime) -> tuple[str, bool, str]:
        """The watchdog must allow new positions, and must have looked just now."""
        limit = timedelta(seconds=self._cfg.paper.max_proposal_age_seconds)
        if h is None or not timedelta(0) <= t - h.as_of <= limit:
            return "system_healthy", False, "the state of the system is unknown or old"
        why = ", ".join(c.name for c in h.blocking)
        return "system_healthy", h.entries_allowed, f"the watchdog blocks new positions: {why}"

    def _committee(self, p: TradeProposal, d: CommitteeDecision | None) -> tuple[str, bool, str]:
        ok = (
            d is not None
            and d.outcome is CommitteeOutcome.CANDIDATE
            and not d.research
            and not d.risk_veto
            and d.decision_id == p.committee_decision_id
            and d.snapshot_id == p.snapshot_id
            and d.strategy_id == p.strategy_id
            and d.final_action is SignalAction(p.direction.value)
            and d.final_score is not None
            and d.final_score >= self._cfg.committee.reject_below
            and d.completed_at <= p.created_at
        )
        return "committee", ok, "no committee decision supports exactly this trade"

    @staticmethod
    def _supervisor(p: TradeProposal, e: Evidence, t: datetime) -> tuple[str, bool, str]:
        r = e.review
        if r is None:
            return "supervisor", False, "the supervisor has not reviewed this trade"
        same = (
            (r.proposal_id, r.decision_id, r.snapshot_id, r.symbol, r.direction)
            == (p.proposal_id, p.committee_decision_id, p.snapshot_id, p.symbol, p.direction)
        ) and p.created_at <= r.completed_at <= t
        if not same:
            return "supervisor", False, "the review of the supervisor is about another trade"
        if not r.verdict.allows:
            why = "; ".join(f.reason for f in r.findings if f.verdict is r.verdict)
            return "supervisor", False, f"the supervisor says {r.verdict.value}: {why}"
        most = r.max_slippage_bps
        if most is not None and (e.slippage_bps is None or e.slippage_bps > most):
            return "supervisor", False, f"the slippage is unknown or above {most} basis points"
        return "supervisor", True, ""

    def _correlation(
        self, p: TradeProposal, busy: Sequence[Exposure], e: Evidence, t: datetime
    ) -> tuple[str, bool, str]:
        most = float(self._cfg.portfolio.max_correlation)
        for x in busy:
            if x.symbol == p.symbol:
                continue  # refused by symbol_free
            c = related(p.symbol, x.symbol, e.hourly, t, self._cfg)
            if c is None or c.rho is None:
                return "correlation", False, f"correlation with {x.symbol} is unknown"
            same = c.rho * sign(p.direction) * sign(x.direction)
            if same > most:
                why = f"the same bet as {x.symbol}: correlation {same:.2f} above {most:.2f}"
                return "correlation", False, why
        return "correlation", True, ""

    # ----------------------------------------------------------------- size
    def _size(
        self,
        p: TradeProposal,
        e: Evidence,
        s: Situation,
        tier: RiskTier,
        check: Any,
        t: datetime,
    ) -> dict[str, Any]:
        cfg, a, i = self._cfg, s.account, e.instrument
        budget = max(ZERO, a.equity) * self._tier_pct(tier) / 100
        margin = max(ZERO, a.equity) * cfg.risk.max_margin_per_trade_pct / 100
        out: dict[str, Any] = {
            "risk_budget": budget,
            "max_margin": margin,
            "max_notional": ZERO,
            "leverage": ZERO,
            "quantity": ZERO,
            "notional": ZERO,
            "required_margin": ZERO,
            "risk_amount": ZERO,
            "est_fees": ZERO,
            "est_slippage": ZERO,
        }
        known = i is not None and i.symbol == p.symbol and i.is_trading
        check("instrument", known, "the contract specifications are unknown, or not tradable")
        if i is None or not known:
            return out
        oldest = t - timedelta(days=cfg.paper.max_instrument_age_days)
        check(
            "instrument_current",
            oldest <= i.retrieved_at <= t,
            "the contract specifications are too old",
        )
        levels = (p.entry_price, p.stop_loss, *p.take_profits)
        check(
            "price_steps",
            all(x % i.tick_size == 0 for x in levels),
            "a price is not a multiple of the tick size",
        )
        leverage = min(cfg.risk.max_leverage, i.max_leverage)
        room = liquidation_distance(leverage, cfg.paper.maintenance_margin_pct)
        check(
            "stop_before_liquidation",
            p.risk_per_unit / p.entry_price <= room * cfg.paper.max_stop_to_liquidation,
            "the stop is too close to the simulated liquidation price",
        )
        costs = Costs.of(cfg, e.slippage_bps)
        market = p.order_type is OrderType.MARKET
        fill = costs.entry(p.direction, p.entry_price) if market else p.entry_price
        loss = loss_per_unit(p.direction, fill, p.stop_loss, costs)
        already = sum((x.at_risk(costs) for x in (*s.held, *s.pending)), ZERO)
        day_left = max(ZERO, loss_budget(a, cfg) - already)
        limits = {
            "risk budget": largest(budget, loss, i.qty_step),
            "daily loss limit": largest(day_left, loss, i.qty_step),
            "maximum margin": largest(margin * leverage, fill, i.qty_step),
            "available margin": largest(a.available_margin * leverage, fill, i.qty_step),
            "exchange maximum": floor_to(i.max_order_qty, i.qty_step),
        }
        name = min(limits, key=lambda k: limits[k])
        q = limits[name]
        out |= {
            "risk_budget": min(budget, day_left),
            "max_margin": min(margin, a.available_margin),
            "max_notional": min(margin, a.available_margin) * leverage,
            "leverage": leverage,
            "limited_by": name,
        }
        ok = self._tradable(q, fill, i, p)
        check("size", ok, f"the size allowed by the {name} is below the minimum order")
        if ok:
            out |= {
                "quantity": q,
                "notional": q * fill,
                "required_margin": q * fill / leverage,
                "risk_amount": q * loss,
                "est_fees": q * costs.fee * (fill + costs.exit(p.direction, p.stop_loss)),
                "est_slippage": q * costs.slippage * (p.stop_loss + p.entry_price * market),
            }
        return out

    def _tradable(self, q: Decimal, price: Decimal, i: Instrument, p: TradeProposal) -> bool:
        """Large enough to enter, and to close in the three parts of the targets."""
        if i.min_notional is not None and q * price < i.min_notional:
            return False
        if not p.take_profits:
            return q >= i.min_order_qty
        parts = split(q, self._cfg.take_profit.close_fractions, i.qty_step)
        return min(parts) >= i.min_order_qty

    @staticmethod
    def loss_at_stop(d: Direction, fill: Decimal, stop: Decimal, q: Decimal, c: Costs) -> Decimal:
        return q * loss_per_unit(d, fill, stop, c)

    def fit(
        self,
        p: TradeProposal,
        a: RiskApproval,
        i: Instrument,
        fill: Decimal,
        account: AccountSnapshot,
        at_risk: Decimal,
        most: Decimal,
        costs: Costs,
    ) -> Decimal:
        """The size at the real fill price, never above what was approved. 0 = no entry.

        A worse price, a smaller balance or more open risk since the approval makes it
        smaller. ``most`` is what the market can fill, ``at_risk`` the other positions.
        """
        cfg = self._cfg.risk
        if (
            account.daily_loss_locked
            or account.trades_today >= cfg.max_new_trades_per_day
            or account.open_positions >= cfg.max_simultaneous_positions
        ):
            return ZERO
        loss = loss_per_unit(p.direction, fill, p.stop_loss, costs)
        equity = max(ZERO, account.equity)
        risk = min(
            a.risk_budget,
            equity * a.risk_pct_applied / 100,
            loss_budget(account, self._cfg) - at_risk,
        )
        margin = min(
            a.max_margin, equity * cfg.max_margin_per_trade_pct / 100, account.available_margin
        )
        q = min(
            a.quantity,
            floor_to(most, i.qty_step),
            largest(risk, loss, i.qty_step),
            largest(min(a.max_notional, margin * a.leverage), fill, i.qty_step),
        )
        return q if q > 0 and self._tradable(q, fill, i, p) else ZERO
