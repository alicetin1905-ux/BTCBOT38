"""One accounting model (RISK_SPECIFICATION.md section 10). Simulated money only.

wallet            = sum of the ledger: start, realised PnL, fees, funding
unrealised PnL    = price difference of the open part at the last price
equity            = wallet + unrealised PnL
used margin       = margin of the open part of each position, plus margin that a pending
                    entry may take
available margin  = wallet + min(0, unrealised PnL) - used margin, never below 0:
                    a paper profit cannot be used, a paper loss already counts

Slippage is part of the fill prices, so it is in the realised PnL and never booked twice.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from btcbot.contracts.common import Direction
from btcbot.contracts.paper import DailyRiskState, LedgerEntry, LedgerKind
from btcbot.contracts.trading import AccountSnapshot, PaperPosition
from btcbot.core.time import local_date

ZERO = Decimal(0)
_CENT = Decimal("1e-8")


class AccountError(RuntimeError):
    pass


def cash(x: Decimal) -> Decimal:
    """Money is booked to eight decimals."""
    return x.quantize(_CENT)


def sign(d: Direction) -> int:
    return 1 if d is Direction.LONG else -1


def unrealised(p: PaperPosition, price: Decimal) -> Decimal:
    return sign(p.direction) * (price - p.entry_price) * p.open_quantity


@dataclass
class Account:
    """Totals of the ledger and the state of the trading day."""

    timezone: str
    start: Decimal = ZERO
    pnl: Decimal = ZERO
    fees: Decimal = ZERO  # positive = paid
    funding: Decimal = ZERO  # positive = paid
    day: DailyRiskState | None = None
    entries: set[str] = field(default_factory=set)

    @staticmethod
    def load(
        timezone: str, ledger: Iterable[LedgerEntry], days: Iterable[DailyRiskState]
    ) -> Account:
        a = Account(timezone)
        for e in ledger:
            a.book(e)
        for d in days:
            a.day = d
        return a

    def book(self, e: LedgerEntry) -> None:
        if e.entry_id in self.entries:
            raise AccountError(f"{e.entry_id} is already booked")
        self.entries.add(e.entry_id)
        if e.kind is LedgerKind.START:
            self.start += e.amount
        elif e.kind is LedgerKind.PNL:
            self.pnl += e.amount
        elif e.kind is LedgerKind.FEE:
            self.fees -= e.amount
        else:
            self.funding -= e.amount

    @property
    def wallet(self) -> Decimal:
        return self.start + self.pnl - self.fees - self.funding

    # -------------------------------------------------------------- the day
    def roll(self, at: datetime, last_equity: Decimal) -> bool:
        """Start a new Brussels day if ``at`` lies in one. Never goes back, never resets.

        The day starts with the last equity valued before it. After a stop that lasted
        past midnight, losses made in between therefore count for the new day.
        """
        day = local_date(at, self.timezone)
        if self.day is not None and day <= self.day.trading_day:
            return False
        self.day = DailyRiskState(trading_day=day, start_of_day_equity=last_equity)
        return True

    @property
    def today(self) -> DailyRiskState:
        if self.day is None:
            raise AccountError("the trading day has not started")
        return self.day

    def count_trade(self) -> None:
        self.day = self.today.model_copy(update={"trades": self.today.trades + 1})

    def check_lock(self, equity: Decimal, at: datetime, max_loss_pct: Decimal) -> bool:
        """Lock the day once the loss limit is reached. Returns True if it locks now."""
        d = self.today
        loss, limit = d.start_of_day_equity - equity, d.start_of_day_equity * max_loss_pct / 100
        if d.locked or loss < limit:
            return False
        why = f"daily loss {loss:.2f} USDT reached the limit of {limit:.2f}"
        self.day = d.model_copy(update={"locked_at": at, "lock_reason": why})
        return True

    # ------------------------------------------------------------- snapshot
    def snapshot(
        self,
        at: datetime,
        positions: Iterable[PaperPosition],
        prices: Mapping[str, Decimal],
        reserved: Decimal = ZERO,
    ) -> AccountSnapshot:
        """``prices`` needs every symbol with a position; ``reserved`` is for pending entries."""
        held = list(positions)
        missing = [p.symbol for p in held if p.symbol not in prices]
        if missing:
            raise AccountError(f"no price to value {', '.join(missing)}")
        open_pnl = cash(sum((unrealised(p, prices[p.symbol]) for p in held), ZERO))
        used = sum((p.margin for p in held), ZERO) + reserved
        d = self.today
        return AccountSnapshot(
            as_of=at,
            starting_balance=self.start,
            wallet_balance=self.wallet,
            unrealised_pnl=open_pnl,
            used_margin=used,
            available_margin=max(ZERO, self.wallet + min(ZERO, open_pnl) - used),
            realised_pnl_total=self.pnl,
            fees_total=self.fees,
            funding_total=self.funding,
            start_of_day_equity=d.start_of_day_equity,
            trading_day=d.trading_day.isoformat(),
            trades_today=d.trades,
            open_positions=len(held),
            daily_loss_locked=d.locked,
        )
