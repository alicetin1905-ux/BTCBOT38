"""Paper execution engine. Simulated fills on public market data; there is no other mode.

Fill rules (the same as ``tournament.fills``, DECISION_LOG D-078, plus size):

* a market entry fills at the first price after the order, plus slippage;
* a limit entry or target fills only if the market trades *through* its price;
* at most ``max_participation`` of the traded volume can fill an entry or a target;
* an entry that fills in part keeps that part, and the rest is cancelled: a position never
  grows;
* stop first: a step that touches the stop and a target counts as stopped;
* a stop fills completely, with slippage, and at the open after a gap.

Every call is one transaction. A crash leaves the state before the call or after it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from btcbot.account.engine import Account, cash, unrealised
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Contract, Direction, Side
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.market import Instrument
from btcbot.contracts.paper import AccountKind, Fill, LedgerEntry, LedgerKind, MarketStep
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.trading import (
    AccountSnapshot,
    OrderPurpose,
    OrderStatus,
    OrderType,
    PaperOrder,
    PaperPosition,
    RiskApproval,
    TradeProposal,
    TradeState,
)
from btcbot.core.time import local_date
from btcbot.risk.engine import Evidence, RiskEngine, Situation
from btcbot.risk.portfolio import Exposure
from btcbot.risk.sizing import ONE, Costs, ceil_to, floor_to, sign, split
from btcbot.state.machine import Facts, TradeStateMachine
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.strategy_repo import StrategyRepository

ZERO = Decimal(0)
S, P = TradeState, OrderPurpose
_ACTOR = "execution"
_FUNDING_EVERY = 8 * 3600  # seconds; used only to notice that a rate is missing
_TARGETS = ((P.TP1, S.PARTIAL_TP1), (P.TP2, S.PARTIAL_TP2), (P.TP3, S.CLOSED))


class ExecutionError(RuntimeError):
    pass


@dataclass
class _Trade:
    """What belongs to one open or pending trade, loaded from storage."""

    proposal: TradeProposal
    approval: RiskApproval
    instrument: Instrument
    slippage_bps: Decimal | None


@dataclass
class _Book:
    """All state in memory. Always a copy of what is stored."""

    version: int
    equity: Decimal  # at the last valuation
    account: Account
    positions: dict[str, PaperPosition] = field(default_factory=dict)  # by symbol
    entries: dict[str, PaperOrder] = field(default_factory=dict)  # pending, by symbol
    targets: dict[str, list[PaperOrder]] = field(default_factory=dict)  # by symbol
    trades: dict[str, _Trade] = field(default_factory=dict)  # by proposal id
    marks: dict[str, tuple[Decimal, datetime]] = field(default_factory=dict)


def _with[C: Contract](x: C, update: dict[str, Any]) -> C:
    """A changed copy, validated again: a change that breaks a rule is refused."""
    return type(x).model_validate({**dict(x), **update})


def _side(d: Direction, opening: bool) -> Side:
    return Side.BUY if (d is Direction.LONG) == opening else Side.SELL


class PaperEngine:
    """One simulated account in one database. PAPER ONLY."""

    def __init__(self, conn: sqlite3.Connection, cfg: AppConfig, kind: AccountKind) -> None:
        self._repo, self._cfg, self._kind = PaperRepository(conn), cfg, kind
        self._strategies = StrategyRepository(conn)
        self._risk = RiskEngine(cfg, kind)
        self._machine = TradeStateMachine(self._repo)
        self._zone = cfg.reporting.timezone
        found = self._repo.account()
        if found is None:
            raise ExecutionError("there is no paper account yet: open one first")
        if found[0] is not kind:
            raise ExecutionError(f"this database holds a {found[0].value} account")
        self._book: _Book | None = None
        _ = self._b

    @staticmethod
    def open_account(
        conn: sqlite3.Connection, cfg: AppConfig, kind: AccountKind, at: datetime
    ) -> PaperEngine:
        """A new account with the configured balance. An existing account is never replaced."""
        repo = PaperRepository(conn)
        if repo.account() is not None:
            raise ExecutionError("this database already holds an account")
        repo.create(
            kind,
            LedgerEntry(
                entry_id="start",
                at=at,
                trading_day=local_date(at, cfg.reporting.timezone),
                kind=LedgerKind.START,
                amount=cfg.account.starting_balance,
            ),
        )
        return PaperEngine(conn, cfg, kind)

    # -------------------------------------------------------------- loading
    @property
    def _b(self) -> _Book:
        """The state in memory. After a failure it is loaded again, also if that takes several
        attempts because the database cannot be read either."""
        if self._book is None:
            self._book = self._load()
        return self._book

    def _load(self) -> _Book:
        repo = self._repo
        found = repo.account()
        if found is None:
            raise ExecutionError("the paper account is gone")
        _, version, equity, _ = found
        b = _Book(version, equity, Account.load(self._zone, repo.ledger(), repo.days()))
        b.positions = {p.symbol: p for p in repo.positions(open_only=True)}
        b.marks = repo.marks()
        for o in repo.orders(live_only=True):
            if o.purpose is P.ENTRY:
                b.entries[o.symbol] = o
            else:
                b.targets.setdefault(o.symbol, []).append(o)
        busy = {x.proposal_id for x in b.positions.values()}
        busy |= {x.proposal_id for x in b.entries.values()}
        for pid in busy:
            proposal, stored = repo.proposal(pid), repo.approval(pid)
            if proposal is None or stored is None:
                raise ExecutionError(f"the record of {pid} is incomplete")
            approval, context = stored
            bps = context["slippage_bps"]
            b.trades[pid] = _Trade(
                proposal,
                approval,
                Instrument.model_validate_json(json.dumps(context["instrument"])),
                None if bps is None else Decimal(bps),
            )
        return b

    # -------------------------------------------------------------- reading
    @property
    def positions(self) -> tuple[PaperPosition, ...]:
        return tuple(self._b.positions.values())

    def mark(self, symbol: str) -> tuple[Decimal, datetime] | None:
        """The last price of this coin and the end of the market step it came from."""
        return self._b.marks.get(symbol)

    @property
    def pending(self) -> tuple[PaperOrder, ...]:
        return tuple(self._b.entries.values())

    @property
    def equity(self) -> Decimal:
        """At the last valuation."""
        return self._b.equity

    def snapshot(self, at: datetime) -> AccountSnapshot:
        """The account at the last known prices."""
        return self._snapshot(self._b, at, self._reserved(self._b))

    def _snapshot(self, b: _Book, at: datetime, reserved: Decimal) -> AccountSnapshot:
        prices = {k: v[0] for k, v in b.marks.items()}
        return b.account.snapshot(at, b.positions.values(), prices, reserved)

    @staticmethod
    def _reserved(b: _Book, but: str | None = None) -> Decimal:
        return sum(
            (
                b.trades[o.proposal_id].approval.required_margin
                for k, o in b.entries.items()
                if k != but
            ),
            ZERO,
        )

    def _held(self, b: _Book) -> list[Exposure]:
        return [
            Exposure(
                p.symbol,
                p.direction,
                p.open_quantity,
                b.marks[p.symbol][0],
                p.current_stop_loss,
                p.margin,
            )
            for p in b.positions.values()
        ]

    def _waiting(self, b: _Book, but: str | None = None) -> list[Exposure]:
        trades = [b.trades[o.proposal_id] for k, o in b.entries.items() if k != but]
        return [self._risk.exposure(x.proposal, x.approval) for x in trades]

    # ----------------------------------------------------------- new trades
    def submit(self, p: TradeProposal, e: Evidence, at: datetime) -> RiskApproval:
        """Judge a proposal and, if approved, place a simulated entry order.

        Sending the same proposal again changes nothing and returns the first answer.
        """
        known = self._repo.proposal(p.proposal_id)
        if known is not None:
            stored = self._repo.approval(p.proposal_id)
            if known != p or stored is None:
                raise ExecutionError(f"{p.proposal_id} was used before for another proposal")
            return stored[0]
        try:
            return self._submit(p, e, at)
        except BaseException:
            self._book = None  # half changed: read again before the next use
            raise

    def _submit(self, p: TradeProposal, e: Evidence, at: datetime) -> RiskApproval:
        b, repo, go = self._b, self._repo, self._machine
        b.account.roll(at, b.equity)
        used = repo.setup_entered(p.strategy_id, p.setup_id)
        judged = self._risk.judge(p, e, self._situation(at, self._approved(p), used), at)
        a = judged.approval
        with repo.change(b.version, b.equity, at):
            repo.save_day(b.account.today)
            repo.add_proposal(p)
            repo.add_approval(a, judged.context)
            key, seen = p.proposal_id, Facts(snapshot_id=p.snapshot_id)
            go.begin(key, p.symbol, p.strategy_id, p.setup_id, at)
            go.move(key, S.SETUP_DETECTED, at, f"setup {p.setup_id}", p.strategy_id, seen)
            go.move(key, S.ANALYZING, at, f"snapshot {p.snapshot_id}", _ACTOR, seen)
            go.move(key, S.AWAITING_CONFIRMATION, at, "sent for confirmation", _ACTOR, seen)
            if a.checks.get("committee", self._kind is AccountKind.STUDY):
                who = f"committee decision {p.committee_decision_id}"
                why = who if p.committee_decision_id else "study account: no committee"
                yes = Facts(confirmed=True)
                go.move(key, S.RISK_APPROVAL, at, why, _ACTOR, yes)
            if not a.approved:
                why = "; ".join(a.rejection_reasons)
                go.move(key, S.REJECTED, at, why, "risk", Facts(approval=a))
            else:
                self._place(b, p, a, e, at)
        b.version += 1
        return a

    def _situation(self, at: datetime, approved: bool, setup_used: bool) -> Situation:
        b, fresh = self._b, timedelta(seconds=self._cfg.paper.max_proposal_age_seconds)
        return Situation(
            account=self._snapshot(b, at, self._reserved(b)),
            held=self._held(b),
            pending=self._waiting(b),
            strategy_approved=approved,
            setup_used=setup_used,
            values_current=all(timedelta(0) <= at - b.marks[s][1] <= fresh for s in b.positions),
        )

    def no_room(self, symbol: str, at: datetime) -> tuple[str, ...]:
        """Why the Risk Engine would refuse any trade in this coin now. Empty = there is room.

        To avoid useless work, not a permission: ``submit`` judges everything again."""
        account = self._b.account
        day = account.day
        try:
            account.roll(at, self._b.equity)  # judged as ``submit`` would, but nothing is kept
            found = self._risk.capacity(symbol, self._situation(at, True, False))
        finally:
            account.day = day
        return tuple(why for _, ok, why in found if not ok)

    def _approved(self, p: TradeProposal) -> bool:
        history = self._strategies.status_history(p.strategy_id, p.strategy_version)
        return bool(history) and history[0][0] is StrategyStatus.APPROVED

    def _place(
        self, b: _Book, p: TradeProposal, a: RiskApproval, e: Evidence, at: datetime
    ) -> None:
        assert e.instrument is not None  # an approval without it is impossible
        limit, c = p.order_type is OrderType.LIMIT, self._cfg.paper
        wait = (
            timedelta(minutes=c.limit_entry_timeout_minutes)
            if limit
            else timedelta(seconds=c.market_entry_timeout_seconds)
        )
        o = PaperOrder(
            order_id=f"{p.proposal_id}/ENTRY",
            proposal_id=p.proposal_id,
            symbol=p.symbol,
            side=_side(p.direction, opening=True),
            order_type=p.order_type,
            quantity=a.quantity,
            limit_price=p.entry_price if limit else None,
            reduce_only=False,
            purpose=P.ENTRY,
            status=OrderStatus.PENDING,
            created_at=at,
            expires_at=at + wait,
        )
        why = f"risk approved {a.quantity} at {a.risk_tier.value}, limited by {a.limited_by}"
        facts = Facts(approval=a, order=o)
        self._machine.move(p.proposal_id, S.ENTRY_PENDING, at, why, "risk", facts)
        self._repo.save_order(o)
        b.entries[p.symbol] = o
        b.trades[p.proposal_id] = _Trade(p, a, e.instrument, e.slippage_bps)

    def cancel(self, symbol: str, at: datetime, reason: str) -> bool:
        """Withdraw a pending entry. Open positions cannot be cancelled."""
        b = self._b
        if symbol not in b.entries:
            return False
        try:
            with self._repo.change(b.version, b.equity, at):
                self._drop(b, symbol, at, OrderStatus.CANCELLED, reason)
            b.version += 1
        except BaseException:
            self._book = None  # half changed: read again before the next use
            raise
        return True

    def _drop(self, b: _Book, symbol: str, at: datetime, how: OrderStatus, why: str) -> None:
        o = _with(b.entries.pop(symbol), {"status": how, "reason": why})
        at = max(at, o.created_at)
        self._repo.save_order(o)
        self._machine.move(o.proposal_id, S.CANCELLED, at, why, _ACTOR, Facts(order=o))
        del b.trades[o.proposal_id]

    def tighten(self, symbol: str, level: Decimal, at: datetime) -> bool:
        """Move the stop of a trade without targets to the line of its strategy, known at ``at``.

        Only ever towards the price: a level further away changes nothing. It counts from the
        next step; a price already beyond it closes the trade at the open."""
        b = self._b
        pos = b.positions.get(symbol)
        if pos is None or pos.take_profits:
            raise ExecutionError(f"{symbol} has no position without targets")
        last = b.marks[symbol][1]
        if at < last:
            raise ExecutionError(f"a stop at {at} cannot change the past before {last}")
        s, tick = sign(pos.direction), b.trades[pos.proposal_id].instrument.tick_size
        level = floor_to(level, tick) if s > 0 else ceil_to(level, tick)
        if level <= 0 or s * (level - pos.current_stop_loss) <= 0:
            return False
        try:
            with self._repo.change(b.version, b.equity, at):
                b.positions[symbol] = pos = _with(pos, {"current_stop_loss": level})
                self._repo.save_position(pos)
            b.version += 1
        except BaseException:
            self._book = None  # half changed: read again before the next use
            raise
        return True

    # -------------------------------------------------------------- a step
    def step(
        self,
        m: MarketStep,
        restriction: EventRestriction | None,
        funding: Mapping[datetime, Decimal] | None = None,
    ) -> None:
        """Everything that happens to one symbol during ``m``.

        ``restriction`` is the event restriction at the start of the step. ``None`` means
        unknown: then no entry fills, except in a study account. ``funding`` maps funding
        moments to rates known by then.
        """
        try:
            self._step(m, restriction, funding or {})
        except BaseException:
            self._book = None  # half changed: read again before the next use
            raise

    def _step(
        self,
        m: MarketStep,
        restriction: EventRestriction | None,
        funding: Mapping[datetime, Decimal],
    ) -> None:
        b, sym = self._b, m.symbol
        mark = b.marks.get(sym)
        if mark is not None and m.start < mark[1]:
            if m.end <= mark[1]:
                return  # already processed, for example sent again after a restart
            raise ExecutionError(f"{sym}: a step from {m.start} overlaps {mark[1]}")
        new_day = b.account.day is None or (
            local_date(m.start, self._zone) > b.account.today.trading_day
        )
        if sym not in b.positions and sym not in b.entries and not new_day:
            return
        with self._repo.change(b.version, b.equity, m.end):
            b.account.roll(m.start, b.equity)
            fresh = False
            if sym in b.positions:
                self._funding(b, m, funding, mark)
            elif sym in b.entries:
                fresh = self._enter(b, m, restriction)
            if sym in b.positions:
                self._exits(b, m, fresh)
            b.marks[sym] = (m.close, m.end)
            self._repo.save_mark(sym, m.close, m.end)
            self._value(b, m.end)
            self._repo.save_day(b.account.today)
        b.version += 1

    def _value(self, b: _Book, at: datetime) -> None:
        """New equity, and the daily lock if the limit is reached."""
        prices = {k: v[0] for k, v in b.marks.items()}
        open_pnl = sum((unrealised(p, prices[k]) for k, p in b.positions.items()), ZERO)
        b.equity = b.account.wallet + cash(open_pnl)
        self._repo.set_equity(b.equity)
        if b.account.check_lock(b.equity, at, self._cfg.risk.max_daily_loss_pct):
            for symbol in list(b.entries):
                self._drop(b, symbol, at, OrderStatus.CANCELLED, "daily loss lock")

    # ---------------------------------------------------------------- entry
    def _enter(self, b: _Book, m: MarketStep, restriction: EventRestriction | None) -> bool:
        """Fill the pending entry if the market allows it. True if a position was opened."""
        o = b.entries[m.symbol]
        x = b.trades[o.proposal_id]
        p, i, d = x.proposal, x.instrument, x.proposal.direction
        assert o.expires_at is not None

        def drop(why: str, how: OrderStatus = OrderStatus.CANCELLED) -> bool:
            self._drop(b, m.symbol, m.start, how, why)
            return False

        if m.start < o.created_at:
            return False  # these trades happened before the order existed
        study = self._kind is AccountKind.STUDY
        rule = restriction or (
            EventRestriction.NONE if study else EventRestriction.BLOCK_NEW_ENTRIES
        )
        if rule is EventRestriction.NO_TRADE:
            return drop("event risk: no trade")
        if m.start >= o.expires_at:
            return drop("not filled in time", OrderStatus.EXPIRED)
        if rule is EventRestriction.BLOCK_NEW_ENTRIES:
            return False
        costs = Costs.of(self._cfg, max(x.slippage_bps or ZERO, m.slippage_bps or ZERO))
        s = sign(d)
        if s * (m.open - p.stop_loss) <= 0:
            return drop("opened beyond the stop")
        maker = False
        if o.limit_price is None:
            drift = self._cfg.strategies.common.max_entry_drift_r * p.risk_per_unit
            if s * (m.open - p.entry_price) > drift:
                return drop("the price moved away before the entry")
            reference, price = m.open, costs.entry(d, m.open)
        else:
            if s * (m.open - o.limit_price) < 0:  # can be filled at once, as a taker
                reference = m.open
                price = min(costs.entry(d, m.open) * s, o.limit_price * s) * s
            elif s * ((m.low if s > 0 else m.high) - o.limit_price) < 0:
                reference = price = o.limit_price
                maker = True
            else:
                return False
        if p.take_profits and s * (p.take_profits[0] - price) <= 0:
            return drop("the price moved away before the entry")
        held = [h.at_risk(costs) for h in (*self._held(b), *self._waiting(b, but=m.symbol))]
        account = self._snapshot(b, m.start, self._reserved(b, but=m.symbol))
        q = self._risk.fit(
            p,
            x.approval,
            i,
            price,
            account,
            at_risk=sum(held, ZERO),
            most=self._cfg.paper.max_participation * m.volume,
            costs=costs,
        )
        if q <= 0:
            # A limit order may wait for more volume. A market order is filled now or never.
            return False if o.limit_price is not None else drop("no size possible at this price")
        self._open(b, m, x, o, q, reference, price, maker, costs)
        return True

    def _open(
        self,
        b: _Book,
        m: MarketStep,
        x: _Trade,
        o: PaperOrder,
        q: Decimal,
        reference: Decimal,
        price: Decimal,
        maker: bool,
        costs: Costs,
    ) -> None:
        p, a = x.proposal, x.approval
        rate = max(ZERO, self._cfg.costs.maker_fee_pct / 100) if maker else costs.fee
        fee = cash(price * q * rate)
        full = q == o.quantity
        o = _with(
            o,
            {
                "position_id": p.proposal_id,
                "filled_qty": q,
                "avg_fill_price": price,
                "fees": fee,
                "status": OrderStatus.FILLED if full else OrderStatus.CANCELLED,
                "reason": None if full else f"{q} filled, the rest cancelled",
            },
        )
        pos = PaperPosition(
            position_id=p.proposal_id,
            proposal_id=p.proposal_id,
            strategy_id=p.strategy_id,
            strategy_version=p.strategy_version,
            setup_id=p.setup_id,
            symbol=p.symbol,
            direction=p.direction,
            state=S.OPEN,
            entry_price=price,
            initial_stop_loss=p.stop_loss,
            current_stop_loss=p.stop_loss,
            take_profits=p.take_profits,
            initial_quantity=q,
            open_quantity=q,
            leverage=a.leverage,
            margin=cash(price * q / a.leverage),
            fees_paid=fee,
            slippage_paid=cash(abs(price - reference) * q),
            risk_at_entry=self._risk.loss_at_stop(p.direction, price, p.stop_loss, q, costs),
            opened_at=m.start,
        )
        del b.entries[p.symbol]
        b.positions[p.symbol] = pos
        # Until the end of this step the fill price is the last known price.
        b.marks[p.symbol] = (reference, m.start)
        b.account.count_trade()
        self._book_fill(b, m, m.start, pos, o, reference, price, q, fee, ZERO, maker)
        why = f"filled {q} of {o.quantity} at {price}"
        facts = Facts(order=o, position=pos)
        self._machine.move(p.proposal_id, S.OPEN, m.start, why, _ACTOR, facts)
        self._repo.save_order(o)
        levels, parts, kinds = (
            p.take_profits,
            tuple[Decimal, ...](),
            _TARGETS[: len(p.take_profits)],
        )
        if levels:
            parts = split(q, self._cfg.take_profit.close_fractions, x.instrument.qty_step)
        b.targets[p.symbol] = [
            PaperOrder(
                order_id=f"{p.proposal_id}/{purpose.value}",
                proposal_id=p.proposal_id,
                position_id=p.proposal_id,
                symbol=p.symbol,
                side=_side(p.direction, opening=False),
                order_type=OrderType.LIMIT,
                quantity=part,
                limit_price=level,
                reduce_only=True,
                purpose=purpose,
                status=OrderStatus.PENDING,
                created_at=m.start,
            )
            for (purpose, _), part, level in zip(kinds, parts, levels, strict=True)
        ]
        for t in b.targets[p.symbol]:
            self._repo.save_order(t)
        if not levels:
            del b.targets[p.symbol]  # as after a restart
        self._repo.save_position(pos)

    # ---------------------------------------------------------------- money
    def _ledger(
        self,
        b: _Book,
        m: MarketStep,
        at: datetime,
        name: str,
        kind: LedgerKind,
        amount: Decimal,
        position_id: str,
    ) -> None:
        if amount == 0:
            return
        e = LedgerEntry(
            entry_id=name,
            at=at,
            trading_day=b.account.today.trading_day,
            kind=kind,
            amount=amount,
            position_id=position_id,
        )
        b.account.book(e)
        self._repo.add_ledger(e)

    def _book_fill(
        self,
        b: _Book,
        m: MarketStep,
        at: datetime,
        pos: PaperPosition,
        o: PaperOrder,
        reference: Decimal,
        price: Decimal,
        q: Decimal,
        fee: Decimal,
        pnl: Decimal,
        maker: bool = False,
    ) -> None:
        fill = Fill(
            fill_id=f"{o.order_id}@{int(m.start.timestamp() * 1000)}",
            order_id=o.order_id,
            position_id=pos.position_id,
            symbol=pos.symbol,
            side=o.side,
            purpose=o.purpose,
            at=at,
            reference_price=reference,
            price=price,
            quantity=q,
            fee=fee,
            maker=maker,
            slippage=cash(abs(price - reference) * q),
        )
        self._repo.add_fill(fill)
        self._ledger(b, m, at, f"{fill.fill_id}/fee", LedgerKind.FEE, -fee, pos.position_id)
        self._ledger(b, m, at, f"{fill.fill_id}/pnl", LedgerKind.PNL, pnl, pos.position_id)

    def _funding(
        self,
        b: _Book,
        m: MarketStep,
        rates: Mapping[datetime, Decimal],
        mark: tuple[Decimal, datetime] | None,
    ) -> None:
        """Funding moments since the last step, on the size held at that moment."""
        pos = b.positions[m.symbol]
        since = mark[1] if mark is not None else m.start
        first = -(-int(since.timestamp()) // _FUNDING_EVERY) * _FUNDING_EVERY
        usual = range(first, int(m.end.timestamp()) + 1, _FUNDING_EVERY)
        moments = {t for t in rates if since <= t < m.end}
        known = {int(t.timestamp()) for t in moments}
        missing = sum(1 for t in usual if t not in known and t < m.end.timestamp())
        paid = ZERO
        for t in sorted(moments):
            value = pos.open_quantity * m.open
            amount = cash(sign(pos.direction) * rates[t] * value)
            paid += amount
            name = f"{pos.position_id}/funding@{int(t.timestamp() * 1000)}"
            self._ledger(b, m, m.start, name, LedgerKind.FUNDING, -amount, pos.position_id)
        gap = m.start > since
        if paid or missing or gap:
            pos = _with(
                pos,
                {
                    "funding_paid": pos.funding_paid + paid,
                    "missing_funding": pos.missing_funding + missing,
                    "data_gaps": pos.data_gaps + int(gap),
                },
            )
            b.positions[m.symbol] = pos
            self._repo.save_position(pos)

    # ---------------------------------------------------------------- exits
    def _exits(self, b: _Book, m: MarketStep, fresh: bool) -> None:
        pos = b.positions[m.symbol]
        x, s = b.trades[pos.proposal_id], sign(pos.direction)
        costs = Costs.of(self._cfg, max(x.slippage_bps or ZERO, m.slippage_bps or ZERO))
        best, bad = (m.high, m.low) if s > 0 else (m.low, m.high)
        # A resting limit entry can fill anywhere in the step: the best price may have been
        # before it, the worst price may have been after it.
        limit = fresh and x.proposal.order_type is OrderType.LIMIT
        gone = pos.entry_price - s * cash(pos.margin / pos.open_quantity)
        if not fresh and s * (m.open - gone) <= 0:
            self._close(b, m, P.LIQUIDATION, m.open, gone, ZERO)
            return
        gap = m.open if not limit and s * (m.open - pos.current_stop_loss) < 0 else None
        room = self._cfg.paper.max_participation * m.volume
        while m.symbol in b.positions:
            pos = b.positions[m.symbol]
            if s * (bad - pos.current_stop_loss) <= 0:
                level = pos.current_stop_loss if gap is None else gap
                self._close(b, m, P.STOP, level, costs.exit(pos.direction, level), costs.fee)
                return
            if not pos.take_profits:
                return  # only the stop ends this trade
            target = b.targets[m.symbol][0]
            assert target.limit_price is not None
            if limit or s * (best - target.limit_price) <= 0:
                return
            q = min(target.quantity - target.filled_qty, floor_to(room, x.instrument.qty_step))
            if q <= 0:
                return
            room -= q
            self._take(b, m, target, q, costs, x.instrument.tick_size)

    def _take(
        self, b: _Book, m: MarketStep, o: PaperOrder, q: Decimal, costs: Costs, tick: Decimal
    ) -> None:
        """A target fills, completely or in part."""
        assert o.limit_price is not None
        price, sym = o.limit_price, m.symbol
        fee = cash(price * q * costs.fee)
        filled = o.filled_qty + q
        done = filled == o.quantity
        o = _with(
            o,
            {
                "filled_qty": filled,
                "avg_fill_price": price,
                "fees": o.fees + fee,
                "status": OrderStatus.FILLED if done else OrderStatus.PARTIALLY_FILLED,
            },
        )
        pos = self._reduce(b, m, o, price, price, q, fee)
        self._repo.save_order(o)
        if not done:
            b.targets[sym][0] = o
            return
        b.targets[sym].pop(0)
        state = dict(_TARGETS)[o.purpose]
        if pos.open_quantity == 0:
            self._finish(b, m, pos, o, "the last target was reached")
            return
        pos = _with(
            pos, {"state": state, "current_stop_loss": self._next_stop(pos, o, tick, costs)}
        )
        b.positions[sym] = pos
        why = f"{o.purpose.value} at {price}, stop now {pos.current_stop_loss}"
        facts = Facts(order=o, position=pos)
        self._machine.move(pos.proposal_id, state, m.end, why, _ACTOR, facts)
        self._repo.save_position(pos)

    def _next_stop(self, pos: PaperPosition, o: PaperOrder, tick: Decimal, costs: Costs) -> Decimal:
        """A stop only ever moves in the direction of the trade."""
        assert pos.take_profits  # a target was filled
        c, s, tp1 = self._cfg.take_profit, sign(pos.direction), pos.take_profits[0]
        new = pos.current_stop_loss
        if o.purpose is P.TP1 and c.breakeven_after_tp1:
            even = pos.entry_price * (ONE + s * 2 * costs.fee)
            even = ceil_to(even, tick) if s > 0 else floor_to(even, tick)
            new = min(even * s, tp1 * s) * s
        elif o.purpose is P.TP2 and c.stop_to_tp1_after_tp2:
            new = tp1
        return max(new * s, pos.current_stop_loss * s) * s

    def _close(
        self,
        b: _Book,
        m: MarketStep,
        purpose: OrderPurpose,
        level: Decimal,
        price: Decimal,
        fee_rate: Decimal,
    ) -> None:
        """Close everything that is left, at a stop or at the simulated liquidation."""
        pos = b.positions[m.symbol]
        q = pos.open_quantity
        fee = cash(price * q * fee_rate)
        o = PaperOrder(
            order_id=f"{pos.position_id}/{purpose.value}",
            proposal_id=pos.proposal_id,
            position_id=pos.position_id,
            symbol=pos.symbol,
            side=_side(pos.direction, opening=False),
            order_type=OrderType.MARKET,
            quantity=q,
            reduce_only=True,
            purpose=purpose,
            status=OrderStatus.FILLED,
            created_at=m.start,
            filled_qty=q,
            avg_fill_price=price,
            fees=fee,
        )
        pos = self._reduce(b, m, o, level, price, q, fee)
        self._repo.save_order(o)
        what = "stop" if purpose is P.STOP else "simulated liquidation"
        self._finish(b, m, pos, o, f"{what} at {price}")

    def _reduce(
        self,
        b: _Book,
        m: MarketStep,
        o: PaperOrder,
        reference: Decimal,
        price: Decimal,
        q: Decimal,
        fee: Decimal,
    ) -> PaperPosition:
        pos = b.positions[m.symbol]
        pnl = cash(sign(pos.direction) * (price - pos.entry_price) * q)
        left = pos.open_quantity - q
        update: dict[str, Any] = {
            "open_quantity": left,
            "margin": cash(pos.entry_price * left / pos.leverage),
            "realised_pnl": pos.realised_pnl + pnl,
            "fees_paid": pos.fees_paid + fee,
            "slippage_paid": pos.slippage_paid + cash(abs(price - reference) * q),
        }
        if left == 0:
            update |= {"state": S.CLOSED, "closed_at": m.end}
        pos = _with(pos, update)
        self._book_fill(b, m, m.end, pos, o, reference, price, q, fee, pnl)
        b.positions[m.symbol] = pos
        self._repo.save_position(pos)
        return pos

    def _finish(self, b: _Book, m: MarketStep, pos: PaperPosition, o: PaperOrder, why: str) -> None:
        for t in b.targets.pop(m.symbol, []):
            ended = {"status": OrderStatus.CANCELLED, "reason": "the position was closed"}
            self._repo.save_order(_with(t, ended))
        del b.positions[m.symbol]
        del b.trades[pos.proposal_id]
        facts = Facts(order=o, position=pos)
        self._machine.move(
            pos.proposal_id, S.CLOSED, m.end, f"{why}, net {pos.net_pnl:.2f} USDT", _ACTOR, facts
        )
