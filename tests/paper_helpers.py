"""A simulated account for the Phase 9 tests. All prices and contracts are made up."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any

import numpy as np

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.market import Instrument
from btcbot.contracts.operations import SystemHealth
from btcbot.contracts.paper import AccountKind, LedgerKind, MarketStep
from btcbot.contracts.trading import RiskApproval, TradeProposal, TradeState
from btcbot.execution.engine import PaperEngine
from btcbot.quant.series import Bars
from btcbot.risk.engine import Evidence
from btcbot.storage.db import connect
from btcbot.storage.paper_repo import PaperRepository
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

T = datetime(2026, 12, 21, 12, tzinfo=UTC)  # 13:00 in Brussels
M5 = timedelta(minutes=5)
ETH, SOL, BTC = "ETHUSDT", "SOLUSDT", "BTCUSDT"
FREE = cfg(
    costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0},
    paper={"funding_reserve_pct": 0},
)
D = Decimal


def instrument(symbol: str = ETH, **over: Any) -> Instrument:
    """NOT real contract specifications: these are invented for tests."""
    base: dict[str, Any] = {
        "symbol": symbol,
        "base_coin": symbol[:-4],
        "quote_coin": "USDT",
        "contract_type": "LinearPerpetual",
        "status": "Trading",
        "tick_size": "0.01",
        "qty_step": "0.01",
        "min_order_qty": "0.01",
        "max_order_qty": "100000",
        "max_leverage": "50",
        "funding_interval_minutes": 480,
        "retrieved_at": T - timedelta(hours=1),
    }
    return Instrument.model_validate({**base, **over})


def healthy(at: datetime, state: str = "OK", required: bool = True) -> SystemHealth:
    """The answer of a watchdog with one check."""
    check = {"name": "synthetic", "state": state, "detail": "synthetic", "required": required}
    return SystemHealth.model_validate({"as_of": at, "checks": (check,)})


def proposal(side: str = "LONG", stop: str | None = None, **over: Any) -> TradeProposal:
    """Entry 100, stop 98 (or 102), targets at 1.5, 2.5 and 3.5 R."""
    s = 1 if side == "LONG" else -1
    level = D(stop) if stop else D(100) - s * 2
    r = abs(D(100) - level)
    base: dict[str, Any] = {
        "proposal_id": "p1",
        "symbol": ETH,
        "direction": side,
        "strategy_id": "pullback",
        "strategy_version": "0.1.0",
        "setup_id": over.get("proposal_id", "p1"),
        "snapshot_id": "snap",
        "created_at": T,
        "order_type": "MARKET",
        "entry_price": D(100),
        "stop_loss": level,
        "take_profits": tuple(D(100) + s * r * D(x) for x in ("1.5", "2.5", "3.5")),
        "microstructure_state": "DATA_UNAVAILABLE",
        "evidence": ("synthetic",),
    }
    return TradeProposal.model_validate({**base, **over})


@lru_cache
def hourly(rho: str = "low") -> Mapping[str, Bars]:
    """200 closed 1H bars per coin up to T. Returns are independent, or the same ("high")."""
    rng = np.random.default_rng(7)
    out = {}
    shared = rng.normal(0, 0.004, 200)
    for sym in (ETH, SOL, BTC):
        noise = rng.normal(0, 0.004, 200)
        path = 100 * np.exp(np.cumsum(shared if rho == "high" else noise))
        start = T - timedelta(hours=200)
        rows = []
        prev = 100.0
        for i, c in enumerate(path):
            o, c = round(prev, 4), round(float(c), 4)
            rows.append(
                candle(i, o, max(o, c), min(o, c), c, tf=Timeframe.H1, start=start).model_copy(
                    update={"symbol": sym}
                )
            )
            prev = c
        out[sym] = Bars.from_candles(rows)
    return out


class Desk:
    """An engine with a clock. After every step the stored state must equal the memory."""

    def __init__(
        self,
        c: AppConfig = FREE,
        kind: AccountKind = AccountKind.STUDY,
        path: str = ":memory:",
        at: datetime = T,
    ) -> None:
        self.cfg, self.kind, self.now = c, kind, at
        self.conn: sqlite3.Connection = connect(path)
        self.engine = PaperEngine.open_account(self.conn, c, kind, at)
        self.repo = PaperRepository(self.conn)

    def submit(self, p: TradeProposal | None = None, **evidence: Any) -> RiskApproval:
        q = p or proposal(created_at=self.now)
        base: dict[str, Any] = {"instrument": instrument(q.symbol), "hourly": hourly()}
        return self.engine.submit(q, Evidence(**{**base, **evidence}), self.now)

    def bar(
        self,
        o: Decimal | float | str,
        h: Decimal | float | str,
        lo: Decimal | float | str,
        c: Decimal | float | str,
        v: Decimal | float | str = 10**9,
        symbol: str = ETH,
        rule: EventRestriction | None = None,
        funding: Mapping[datetime, Decimal] | None = None,
        tick: bool = True,
        **over: Any,
    ) -> None:
        a, b, w, z, vol = (D(str(x)) for x in (o, h, lo, c, v))
        m = MarketStep(
            symbol=symbol,
            start=self.now,
            end=self.now + M5,
            open=a,
            high=b,
            low=w,
            close=z,
            volume=vol,
            **over,
        )
        self.engine.step(m, rule, funding)
        if tick:
            self.now += M5
        self.audit()

    def restart(self) -> None:
        """What a new process would do: nothing is kept except the database."""
        self.engine = PaperEngine(self.conn, self.cfg, self.kind)

    def audit(self) -> None:
        """Rules that must hold after every step, whatever happened."""
        mem, disk = self.engine._b, self.engine._load()
        assert mem == disk
        ledger = self.repo.ledger()
        snap = self.engine.snapshot(self.now)
        assert snap.wallet_balance == sum((e.amount for e in ledger), D(0))
        assert snap.equity == mem.equity
        fills = self.repo.fills()
        for p in self.repo.positions():
            of = [e for e in ledger if e.position_id == p.position_id]
            assert p.net_pnl == sum((e.amount for e in of), D(0))
            assert p.fees_paid == -sum((e.amount for e in of if e.kind is LedgerKind.FEE), D(0))
            out = sum((f.quantity for f in fills if f.position_id == p.position_id
                       and f.purpose.value != "ENTRY"), D(0))  # fmt: skip
            assert p.open_quantity == p.initial_quantity - out
            assert self.repo.state(p.position_id) is p.state
        for o in self.repo.orders():
            total = sum((f.quantity for f in fills if f.order_id == o.order_id), D(0))
            assert total == o.filled_qty

    # ------------------------------------------------------------ short cuts
    def position(self, pid: str = "p1") -> Any:
        return next(p for p in self.repo.positions() if p.position_id == pid)

    def state(self, pid: str = "p1") -> TradeState | None:
        return self.repo.state(pid)

    @property
    def equity(self) -> Decimal:
        return self.engine.snapshot(self.now).equity
