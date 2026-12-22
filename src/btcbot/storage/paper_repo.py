"""Persistence of the simulated account. One transaction per change, or nothing at all."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from btcbot.contracts.paper import AccountKind, DailyRiskState, Fill, LedgerEntry, LedgerKind
from btcbot.contracts.trading import (
    OrderStatus,
    PaperOrder,
    PaperPosition,
    RiskApproval,
    StateTransition,
    TradeProposal,
    TradeState,
)
from btcbot.core.time import from_epoch_ms, to_epoch_ms

_LIVE_ORDERS = (OrderStatus.PENDING.value, OrderStatus.PARTIALLY_FILLED.value)


class StaleStateError(RuntimeError):
    """Another process changed the account. Load it again before doing anything."""


class PaperRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    # -------------------------------------------------------------- account
    def account(self) -> tuple[AccountKind, int, Decimal, datetime] | None:
        """(kind, version, last valued equity, its time)."""
        r = self._c.execute("SELECT * FROM paper_account").fetchone()
        if r is None:
            return None
        at = from_epoch_ms(r["last_at_ms"])
        return AccountKind(r["kind"]), r["version"], Decimal(r["last_equity"]), at

    def create(self, kind: AccountKind, start: LedgerEntry) -> None:
        with self._transaction():
            ms = to_epoch_ms(start.at)
            self._c.execute(
                "INSERT INTO paper_account VALUES (1,?,?,0,?,?)",
                (kind.value, ms, str(start.amount), ms),
            )
            self.add_ledger(start)

    def set_equity(self, equity: Decimal) -> None:
        self._c.execute("UPDATE paper_account SET last_equity=? WHERE id=1", (str(equity),))

    @contextmanager
    def change(self, version: int, equity: Decimal, at: datetime) -> Iterator[None]:
        """Everything written inside belongs to one step and is stored together."""
        with self._transaction():
            done = self._c.execute(
                "UPDATE paper_account SET version=version+1, last_equity=?, last_at_ms=?"
                " WHERE id=1 AND version=?",
                (str(equity), to_epoch_ms(at), version),
            )
            if done.rowcount != 1:
                raise StaleStateError("the account was changed by another process")
            yield

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._c.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._c.execute("COMMIT")
        except BaseException:
            self._c.execute("ROLLBACK")
            raise

    # ------------------------------------------------- proposals and states
    def add_proposal(self, p: TradeProposal) -> None:
        self._c.execute(
            "INSERT INTO trade_proposals VALUES (?,?,?,?,?,?)",
            (
                p.proposal_id,
                p.strategy_id,
                p.setup_id,
                p.symbol,
                to_epoch_ms(p.created_at),
                p.model_dump_json(exclude={"risk_per_unit", "stop_distance_pct"}),
            ),
        )

    def proposal(self, proposal_id: str) -> TradeProposal | None:
        r = self._c.execute(
            "SELECT payload FROM trade_proposals WHERE proposal_id=?", (proposal_id,)
        ).fetchone()
        return TradeProposal.model_validate_json(r[0]) if r else None

    def proposals(self) -> list[TradeProposal]:
        """Oldest first."""
        rows = self._c.execute("SELECT payload FROM trade_proposals ORDER BY rowid").fetchall()
        return [TradeProposal.model_validate_json(r[0]) for r in rows]

    def setup_entered(self, strategy_id: str, setup_id: str) -> bool:
        r = self._c.execute(
            "SELECT 1 FROM trade_states WHERE strategy_id=? AND setup_id=? AND entered=1",
            (strategy_id, setup_id),
        ).fetchone()
        return r is not None

    def add_approval(self, a: RiskApproval, context: Any) -> None:
        body = {"approval": a.model_dump(mode="json"), "context": context}
        self._c.execute(
            "INSERT INTO risk_approvals VALUES (?,?,?,?)",
            (a.proposal_id, int(a.approved), to_epoch_ms(a.decided_at), json.dumps(body)),
        )

    def approval(self, proposal_id: str) -> tuple[RiskApproval, Any] | None:
        r = self._c.execute(
            "SELECT payload FROM risk_approvals WHERE proposal_id=?", (proposal_id,)
        ).fetchone()
        if r is None:
            return None
        body = json.loads(r[0])
        # JSON has no exact decimals: numbers were stored as strings.
        return RiskApproval.model_validate_json(json.dumps(body["approval"])), body["context"]

    def state(self, entity_id: str) -> TradeState | None:
        r = self._c.execute(
            "SELECT state FROM trade_states WHERE entity_id=?", (entity_id,)
        ).fetchone()
        return TradeState(r[0]) if r else None

    def begin_state(
        self, entity_id: str, symbol: str, strategy_id: str, setup_id: str, at: datetime
    ) -> None:
        self._c.execute(
            "INSERT INTO trade_states (entity_id, state, symbol, strategy_id, setup_id, changed_ms)"
            " VALUES (?,?,?,?,?,?)",
            (entity_id, TradeState.SCANNING.value, symbol, strategy_id, setup_id, to_epoch_ms(at)),
        )

    def move_state(self, t: StateTransition) -> None:
        ms = to_epoch_ms(t.at)
        done = self._c.execute(
            "UPDATE trade_states SET state=?, changed_ms=?, entered=MAX(entered, ?)"
            " WHERE entity_id=? AND state=? AND changed_ms<=?",
            (
                t.to_state.value,
                ms,
                int(t.to_state is TradeState.ENTRY_PENDING),
                t.entity_id,
                t.from_state.value,
                ms,
            ),
        )
        if done.rowcount != 1:
            raise StaleStateError(f"{t.entity_id} is not in {t.from_state.value} any more")
        self._c.execute(
            "INSERT INTO state_transitions (entity_id, from_state, to_state, at_ms, actor, reason)"
            " VALUES (?,?,?,?,?,?)",
            (t.entity_id, t.from_state.value, t.to_state.value, ms, t.actor, t.reason),
        )

    def transitions(self, entity_id: str) -> list[StateTransition]:
        rows = self._c.execute(
            "SELECT * FROM state_transitions WHERE entity_id=? ORDER BY seq", (entity_id,)
        )
        return [
            StateTransition(
                entity_id=r["entity_id"],
                from_state=r["from_state"],
                to_state=r["to_state"],
                at=from_epoch_ms(r["at_ms"]),
                actor=r["actor"],
                reason=r["reason"],
            )
            for r in rows
        ]

    # --------------------------------------------------- orders and positions
    def save_order(self, o: PaperOrder) -> None:
        self._c.execute(
            "INSERT INTO paper_orders VALUES (?,?,?,?) ON CONFLICT (order_id) DO UPDATE"
            " SET status=excluded.status, payload=excluded.payload",
            (o.order_id, o.proposal_id, o.status.value, o.model_dump_json()),
        )

    def orders(self, live_only: bool = False) -> list[PaperOrder]:
        where = "WHERE status IN (?,?)" if live_only else ""
        rows = self._c.execute(
            f"SELECT payload FROM paper_orders {where} ORDER BY rowid",  # noqa: S608
            _LIVE_ORDERS if live_only else (),
        )
        return [PaperOrder.model_validate_json(r[0]) for r in rows]

    def save_position(self, p: PaperPosition) -> None:
        self._c.execute(
            "INSERT INTO paper_positions VALUES (?,?,?,?) ON CONFLICT (position_id) DO UPDATE"
            " SET state=excluded.state, payload=excluded.payload",
            (p.position_id, p.symbol, p.state.value, p.model_dump_json()),
        )

    def positions(self, open_only: bool = False) -> list[PaperPosition]:
        where = "WHERE state <> 'CLOSED'" if open_only else ""
        rows = self._c.execute(
            f"SELECT payload FROM paper_positions {where} ORDER BY rowid"  # noqa: S608
        )
        return [PaperPosition.model_validate_json(r[0]) for r in rows]

    def add_fill(self, f: Fill) -> None:
        self._c.execute(
            "INSERT INTO paper_fills (fill_id, position_id, at_ms, payload) VALUES (?,?,?,?)",
            (f.fill_id, f.position_id, to_epoch_ms(f.at), f.model_dump_json()),
        )

    def fills(self, position_id: str | None = None) -> list[Fill]:
        rows = self._c.execute(
            "SELECT payload FROM paper_fills WHERE ? IS NULL OR position_id=? ORDER BY seq",
            (position_id, position_id),
        )
        return [Fill.model_validate_json(r[0]) for r in rows]

    # ----------------------------------------------------------------- money
    def add_ledger(self, e: LedgerEntry) -> None:
        self._c.execute(
            "INSERT INTO account_ledger (entry_id, at_ms, trading_day, kind, amount, position_id)"
            " VALUES (?,?,?,?,?,?)",
            (
                e.entry_id,
                to_epoch_ms(e.at),
                e.trading_day.isoformat(),
                e.kind.value,
                str(e.amount),
                e.position_id,
            ),
        )

    def ledger(self) -> list[LedgerEntry]:
        return [
            LedgerEntry(
                entry_id=r["entry_id"],
                at=from_epoch_ms(r["at_ms"]),
                trading_day=date.fromisoformat(r["trading_day"]),
                kind=LedgerKind(r["kind"]),
                amount=Decimal(r["amount"]),
                position_id=r["position_id"],
            )
            for r in self._c.execute("SELECT * FROM account_ledger ORDER BY seq")
        ]

    # ------------------------------------------------------------------- day
    def save_day(self, d: DailyRiskState) -> None:
        self._c.execute(
            "INSERT INTO daily_risk_state VALUES (?,?,?,?,?) ON CONFLICT (trading_day) DO UPDATE"
            " SET start_of_day_equity=excluded.start_of_day_equity, trades=excluded.trades,"
            " locked_at_ms=excluded.locked_at_ms, lock_reason=excluded.lock_reason",
            (
                d.trading_day.isoformat(),
                str(d.start_of_day_equity),
                d.trades,
                to_epoch_ms(d.locked_at) if d.locked_at else None,
                d.lock_reason,
            ),
        )

    def days(self) -> list[DailyRiskState]:
        """Oldest first."""
        return [
            DailyRiskState(
                trading_day=date.fromisoformat(r["trading_day"]),
                start_of_day_equity=Decimal(r["start_of_day_equity"]),
                trades=r["trades"],
                locked_at=None if r["locked_at_ms"] is None else from_epoch_ms(r["locked_at_ms"]),
                lock_reason=r["lock_reason"],
            )
            for r in self._c.execute("SELECT * FROM daily_risk_state ORDER BY trading_day")
        ]

    # ----------------------------------------------------------------- marks
    def save_mark(self, symbol: str, price: Decimal, at: datetime) -> None:
        self._c.execute(
            "INSERT INTO paper_marks VALUES (?,?,?) ON CONFLICT (symbol) DO UPDATE"
            " SET price=excluded.price, at_ms=excluded.at_ms",
            (symbol, str(price), to_epoch_ms(at)),
        )

    def marks(self) -> dict[str, tuple[Decimal, datetime]]:
        return {
            r["symbol"]: (Decimal(r["price"]), from_epoch_ms(r["at_ms"]))
            for r in self._c.execute("SELECT * FROM paper_marks")
        }
