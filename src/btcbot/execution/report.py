"""Read-only view of the simulated account, for the CLI and the API."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import Any

from btcbot.account.engine import Account, unrealised
from btcbot.config.models import AppConfig
from btcbot.contracts.trading import OrderPurpose
from btcbot.storage.paper_repo import PaperRepository

NOTE = "paper trading only: simulated money, no real orders"


def _exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE name='paper_account'").fetchone()
    return row is not None


def account(conn: sqlite3.Connection, cfg: AppConfig) -> dict[str, Any]:
    out: dict[str, Any] = {"execution_mode": "paper", "note": NOTE, "kind": None, "account": None}
    found = PaperRepository(conn).account() if _exists(conn) else None
    if found is None:
        return out
    repo = PaperRepository(conn)
    kind, _, _, at = found
    book = Account.load(cfg.reporting.timezone, repo.ledger(), repo.days())
    if book.day is None:
        book.roll(at, book.wallet)
    prices = {k: v[0] for k, v in repo.marks().items()}
    reserved = Decimal(0)
    for o in repo.orders(live_only=True):
        if o.purpose is OrderPurpose.ENTRY:
            stored = repo.approval(o.proposal_id)
            assert stored is not None
            reserved += stored[0].required_margin
    snap = book.snapshot(at, repo.positions(open_only=True), prices, reserved)
    return out | {
        "kind": kind.value,
        "account": snap.model_dump(mode="json"),
        "day": book.today.model_dump(mode="json"),
    }


def positions(conn: sqlite3.Connection) -> dict[str, Any]:
    """Open positions at their last known price, pending entries, and closed trades."""
    out: dict[str, Any] = {
        "execution_mode": "paper",
        "note": NOTE,
        "open": [],
        "pending": [],
        "closed": [],
    }
    if not _exists(conn):
        return out
    repo = PaperRepository(conn)
    marks = repo.marks()
    for p in repo.positions():
        body = p.model_dump(mode="json") | {"net_pnl": str(p.net_pnl)}
        if p.closed_at is not None:
            out["closed"].append(body)
            continue
        price, at = marks[p.symbol]
        body |= {
            "last_price": str(price),
            "last_price_at": at.isoformat(),
            "unrealised_pnl": str(unrealised(p, price)),
        }
        out["open"].append(body)
    out["pending"] = [
        o.model_dump(mode="json")
        for o in repo.orders(live_only=True)
        if o.purpose is OrderPurpose.ENTRY
    ]
    return out
