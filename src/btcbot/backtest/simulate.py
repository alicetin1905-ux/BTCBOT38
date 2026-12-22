"""Step 2: signals and bars through the same Risk Engine and paper engine as live trading.

Strictly in order of time. At every 5M moment: first the signals of the bars that have
just closed, then what the market does in the next five minutes. The account is a STUDY
account: checks without historical data are waived and named in every approval.
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType

from btcbot.backtest.market import Tape
from btcbot.backtest.signals import Idea
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction, Timeframe
from btcbot.contracts.paper import AccountKind, Fill
from btcbot.contracts.research import BacktestTrade, EquityPoint
from btcbot.contracts.trading import OrderType, PaperPosition, RiskApproval
from btcbot.execution.engine import PaperEngine
from btcbot.execution.proposals import propose
from btcbot.quant.series import Bars, FloatArray
from btcbot.risk.engine import Evidence
from btcbot.storage.db import connect
from btcbot.storage.paper_repo import PaperRepository
from btcbot.strategies.base import Strategy

_STEP = Timeframe.M5.duration


@dataclass
class Simulation:
    start: datetime
    end: datetime
    trades: list[BacktestTrade] = field(default_factory=list)
    equity: list[EquityPoint] = field(default_factory=list)
    refusals: Counter[str] = field(default_factory=Counter)
    signals: int = 0  # different setups offered
    open_at_end: int = 0
    max_drawdown_pct: float = 0.0
    ending_balance: Decimal = Decimal(0)  # open positions at their last price
    # Of all fills, open positions included.
    fees: Decimal = Decimal(0)
    slippage: Decimal = Decimal(0)
    funding: Decimal = Decimal(0)
    missing_funding: int = 0


class _Curve:
    """Equity after every step, kept per day."""

    def __init__(self, start: Decimal) -> None:
        self.peak = start
        self.days: dict[date, tuple[Decimal, float]] = {}
        self.worst = 0.0

    def add(self, at: datetime, equity: Decimal) -> None:
        self.peak = max(self.peak, equity)
        drop = min(100.0, float((self.peak - equity) / self.peak) * 100)
        self.worst = max(self.worst, drop)
        day = (at - timedelta(microseconds=1)).date()  # a bar that ends at midnight
        self.days[day] = (equity, max(drop, self.days.get(day, (equity, 0.0))[1]))


class _Lines:
    """The stop that a strategy without targets asks for, from candles closed by then."""

    def __init__(self, tape: Tape, exits: Mapping[str, Strategy], tf: Timeframe) -> None:
        self._tape, self._exits, self._tf = tape, exits, tf
        self._known: dict[tuple[str, str], tuple[Bars, FloatArray]] = {}

    def at(self, x: PaperPosition, t: datetime) -> Decimal | None:
        key = (x.strategy_id, x.symbol)
        if key not in self._known:
            bars = self._tape.bars(x.symbol, self._tf)
            assert bars is not None  # the signal came from them
            self._known[key] = bars, self._exits[x.strategy_id].exit_line(bars)
        bars, line = self._known[key]
        k = bars.closed_by(t)
        level = float(line[k - 1]) if k else math.nan
        ours = level > 0 if x.direction is Direction.LONG else level < 0
        return Decimal(str(abs(level))) if ours else None


def simulate(
    ideas: Iterable[Idea],
    tape: Tape,
    cfg: AppConfig,
    symbols: Iterable[str],
    start: datetime,
    end: datetime,
    order_type: OrderType = OrderType.MARKET,
    keep: Callable[[sqlite3.Connection], None] = lambda _: None,
    exits: Mapping[str, Strategy] = MappingProxyType({}),
) -> Simulation:
    """Signals from [start, end) on one new account. Positions that are still open at ``end``
    are followed until they close or the tape ends, so that no result is cut off. ``keep`` may
    read the account before it is thrown away. ``exits``: the strategies that move the stop
    themselves, by id."""
    out = Simulation(start, end)
    queue = sorted(
        (x for x in ideas if start <= x.signal.as_of < end),
        key=lambda x: (x.signal.as_of, x.signal.strategy_id, x.signal.symbol),
    )
    conn = connect(":memory:")
    engine = PaperEngine.open_account(conn, cfg, AccountKind.STUDY, start)
    repo = PaperRepository(conn)
    hourly: Mapping[str, Bars] = {s: b for s in symbols if (b := tape.hourly(s)) is not None}
    share = cfg.risk.max_margin_per_trade_pct / 100 * cfg.risk.max_leverage
    curve = _Curve(cfg.account.starting_balance)
    lines = _Lines(tape, exits, cfg.timeframes.regime)
    chosen: dict[str, tuple[Idea, Decimal]] = {}  # by proposal
    offered: set[tuple[str, str]] = set()
    entered: set[tuple[str, str]] = set()

    n, t = 0, start
    while True:
        active = {p.symbol for p in engine.positions} | {o.symbol for o in engine.pending}
        if not active:
            if n >= len(queue):
                break
            t = queue[n].signal.as_of
        while n < len(queue) and queue[n].signal.as_of == t:
            idea, s = queue[n], queue[n].signal
            n += 1
            assert s.setup_id is not None
            setup = (s.strategy_id, s.setup_id)
            if setup in entered:
                continue  # this setup had its chance
            first = setup not in offered
            offered.add(setup)
            instrument = tape.instrument(s.symbol, t)
            if instrument is None:
                out.refusals["too few candles to know the contract steps"] += first
                continue
            p = propose(s, instrument, t, order_type, btc=idea.btc)
            before = engine.equity
            a = engine.submit(
                p,
                Evidence(
                    instrument=instrument,
                    btc=idea.btc,
                    regime=s.regime,
                    hourly=hourly,
                    slippage_bps=tape.slippage_bps(s.symbol, t, before * share),
                ),
                t,
            )
            if a.approved:
                chosen[p.proposal_id] = (idea, before)
                entered.add(setup)
                active.add(s.symbol)
            elif first:
                out.refusals.update(_failed(a))
        for x in engine.positions:
            if not x.take_profits and (level := lines.at(x, t)) is not None:
                engine.tighten(x.symbol, level, t)
        for symbol in sorted(active):
            step = tape.step(symbol, t, engine.equity * share)
            if step is not None:
                engine.step(step, None, tape.funding(symbol))
        t += _STEP
        curve.add(t, engine.equity)
        if t >= tape.end:
            break

    out.signals = len(offered)
    fills = repo.fills()
    positions = repo.positions()
    for o in repo.orders():
        if not o.reduce_only and o.position_id is None:
            out.refusals[f"not filled: {o.reason or 'still pending'}"] += 1
    for x in positions:
        if x.closed_at is None:
            out.open_at_end += 1
            continue
        idea, before = chosen[x.proposal_id]
        stored = repo.approval(x.proposal_id)
        assert stored is not None
        mine = [f for f in fills if f.position_id == x.position_id]
        out.trades.append(_trade(x, idea, before, stored[0], mine))
    out.trades.sort(key=lambda x: (x.opened_at, x.position_id))
    out.fees = sum((x.fees_paid for x in positions), Decimal(0))
    out.slippage = sum((x.slippage_paid for x in positions), Decimal(0))
    out.funding = sum((x.funding_paid for x in positions), Decimal(0))
    out.missing_funding = sum(x.missing_funding for x in positions)
    out.max_drawdown_pct = curve.worst
    out.ending_balance = engine.equity
    out.equity = [
        EquityPoint(day=d, equity=e, drawdown_pct=w) for d, (e, w) in sorted(curve.days.items())
    ]
    keep(conn)
    conn.close()
    return out


def _failed(a: RiskApproval) -> list[str]:
    return [k for k, ok in a.checks.items() if not ok]


def _trade(
    x: PaperPosition, idea: Idea, before: Decimal, a: RiskApproval, fills: list[Fill]
) -> BacktestTrade:
    assert x.closed_at is not None
    assert idea.signal.regime is not None
    unit = abs(x.entry_price - x.initial_stop_loss) * x.initial_quantity
    return BacktestTrade(
        position_id=x.position_id,
        strategy_id=x.strategy_id,
        strategy_version=x.strategy_version,
        symbol=x.symbol,
        direction=x.direction,
        regime=idea.signal.regime,
        setup_id=x.setup_id,
        signal_at=idea.signal.as_of,
        opened_at=x.opened_at,
        closed_at=x.closed_at,
        entry_price=x.entry_price,
        initial_stop=x.initial_stop_loss,
        quantity=x.initial_quantity,
        notional=x.entry_price * x.initial_quantity,
        equity_before=before,
        risk_tier=a.risk_tier.value,
        limited_by=a.limited_by or "unknown",
        exits=tuple(f.purpose.value for f in fills if f.purpose.value != "ENTRY"),
        gross_pnl=x.net_pnl + x.fees_paid + x.slippage_paid + x.funding_paid,
        fees=x.fees_paid,
        slippage=x.slippage_paid,
        funding=x.funding_paid,
        net_pnl=x.net_pnl,
        net_r=(x.net_pnl / unit).quantize(Decimal("1e-12")),
        missing_funding=x.missing_funding,
        data_gaps=x.data_gaps,
    )
