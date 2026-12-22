"""The risk rules of the specification, checked again on what really happened.

Every rule is recalculated here from the stored orders, fills and ledger. Nothing of the
Risk Engine or the paper engine is used, so a mistake there does not hide itself.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction
from btcbot.contracts.paper import Fill
from btcbot.contracts.trading import OrderPurpose, PaperPosition
from btcbot.core.time import local_date
from btcbot.storage.paper_repo import PaperRepository

ZERO = Decimal(0)
#: Amounts are stored in 1e-8 USDT, so a recalculation may differ by that much.
CENT = Decimal("0.000001")


@dataclass(frozen=True)
class Finding:
    rule: str
    checked: int  # how many cases were looked at; 0 = nothing to check yet
    broken: tuple[str, ...]

    @property
    def state(self) -> str:
        return "BROKEN" if self.broken else "OK" if self.checked else "NOTHING TO CHECK"


def audit(conn: sqlite3.Connection, cfg: AppConfig) -> list[Finding]:
    repo, r, zone = PaperRepository(conn), cfg.risk, cfg.reporting.timezone
    positions = {p.position_id: p for p in repo.positions()}
    fills: dict[str, list[Fill]] = defaultdict(list)
    for f in repo.fills():
        fills[f.position_id].append(f)
    ledger, out = repo.ledger(), []

    def rule(name: str, cases: int, broken: list[str]) -> None:
        out.append(Finding(name, cases, tuple(broken)))

    def each(name: str, wrong: Callable[[PaperPosition], str]) -> None:
        said = [(p, wrong(p)) for p in positions.values()]
        rule(name, len(said), [f"{p.position_id}: {why}" for p, why in said if why])

    days = Counter(local_date(p.opened_at, zone) for p in positions.values())
    rule(
        f"at most {r.max_new_trades_per_day} new trades per day",
        len(days),
        [f"{d}: {n}" for d, n in days.items() if n > r.max_new_trades_per_day],
    )

    # A position that closes in the same moment as another opens is not open with it.
    moments = [(p.opened_at, 1, p) for p in positions.values()]
    moments += [(p.closed_at, 0, p) for p in positions.values() if p.closed_at]
    held: set[str] = set()
    coins: Counter[str] = Counter()
    many, twice = [], []
    for at, opens, p in sorted(moments, key=lambda x: (x[0], x[1])):
        if not opens:
            if p.position_id in held:
                held.discard(p.position_id)
                coins[p.symbol] -= 1
            continue
        if p.closed_at == at:  # opened and closed within one step
            continue
        held.add(p.position_id)
        coins[p.symbol] += 1
        if len(held) > r.max_simultaneous_positions:
            many.append(f"{at.isoformat()}: {len(held)}")
        if coins[p.symbol] > 1:
            twice.append(f"{at.isoformat()}: {p.symbol}")
    rule(f"at most {r.max_simultaneous_positions} positions at the same time", len(days), many)

    def leveraged(p: PaperPosition) -> str:
        real = p.entry_price * p.open_quantity / p.margin if p.margin else p.leverage
        return "" if max(real - CENT, p.leverage) <= r.max_leverage else f"{real:.3f}x"

    each(f"leverage of at most {r.max_leverage:g}x", leveraged)

    approvals = {k: repo.approval(k) for k in positions}

    def sized(p: PaperPosition) -> tuple[str, str]:
        stored = approvals[p.position_id]
        if stored is None or not stored[0].approved:
            return ("no approval",) * 2
        a, context = stored
        equity = Decimal(str(context["account"]["equity"]))
        margin = equity * r.max_margin_per_trade_pct / 100
        used = p.entry_price * p.initial_quantity / p.leverage  # at the entry
        first = "" if used <= margin + CENT else f"{used} of {margin}"
        budget = equity * min(a.risk_pct_applied, r.risk_per_trade_pct) / 100
        distance = abs(p.entry_price - p.initial_stop_loss) * p.initial_quantity
        ok = a.risk_budget <= budget + CENT and max(distance, p.risk_at_entry) <= budget + CENT
        return first, "" if ok else f"{p.risk_at_entry} of {budget}"

    each(f"margin of at most {r.max_margin_per_trade_pct:g}% of the equity", lambda p: sized(p)[0])
    each(
        f"risk of at most {r.risk_per_trade_pct:g}% of the equity of that moment (no martingale)",
        lambda p: sized(p)[1],
    )

    locks: dict[str, datetime] = {}
    late, missed = [], []
    for d in repo.days():
        spent = sum((e.amount for e in ledger if e.trading_day == d.trading_day), ZERO)
        limit = d.start_of_day_equity * r.max_daily_loss_pct / 100
        # Closed results alone reached the limit; open losses can lock a day earlier.
        if -spent >= limit and not d.locked and not _open_result(positions, d.trading_day, zone):
            missed.append(f"{d.trading_day}: lost {-spent} of {limit} without a lock")
        if d.locked_at is not None:
            locks[d.trading_day.isoformat()] = d.locked_at
    for p in positions.values():
        lock = locks.get(local_date(p.opened_at, zone).isoformat())
        if lock is not None and p.opened_at >= lock:
            late.append(f"{p.position_id} opened after the lock of {lock.isoformat()}")
    rule(
        f"no new trade after a daily loss of {r.max_daily_loss_pct:g}%",
        len(repo.days()),
        missed + late,
    )

    each("no averaging down: one entry, and then only smaller", lambda p: _grown(p, fills))
    rule("one position per coin", len(positions), twice)
    planned = {x.proposal_id: x.stop_loss for x in repo.proposals()}
    each(
        "the stop is never wider than in the proposal",
        lambda p: _widened(p, planned[p.position_id]),
    )
    booked = sum((e.amount for e in ledger), ZERO)
    account = repo.account()
    flat = account is not None and not repo.positions(open_only=True)
    off = [] if not flat or account is None or booked == account[2] else [f"{booked}"]
    rule("the ledger explains the balance", int(flat), off)
    return out


def _open_result(positions: dict[str, PaperPosition], day: object, zone: str) -> bool:
    """Whether a position was open at the end of that day: its open profit counts too."""
    return any(
        local_date(p.opened_at, zone) <= day  # type: ignore[operator]
        and (p.closed_at is None or local_date(p.closed_at, zone) > day)  # type: ignore[operator]
        for p in positions.values()
    )


def _grown(p: PaperPosition, fills: dict[str, list[Fill]]) -> str:
    mine = fills[p.position_id]
    entries = [f for f in mine if f.purpose is OrderPurpose.ENTRY]
    out = sum((f.quantity for f in mine if f.purpose is not OrderPurpose.ENTRY), ZERO)
    if len(entries) != 1 or mine[0] is not entries[0]:
        return f"{len(entries)} entries"
    left = p.initial_quantity - out
    if entries[0].quantity != p.initial_quantity or left != p.open_quantity:
        return f"{entries[0].quantity} in, {out} out, {p.open_quantity} left"
    return ""


def _widened(p: PaperPosition, planned: Decimal) -> str:
    s = 1 if p.direction is Direction.LONG else -1
    wider = s * (min(s * p.initial_stop_loss, s * p.current_stop_loss) * s - planned) < 0
    return f"{planned} became {p.initial_stop_loss}, now {p.current_stop_loss}" if wider else ""
