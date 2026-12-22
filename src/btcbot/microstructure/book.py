"""Local order book: snapshot + incremental updates with integrity checks.

Bybit rules (v5 docs): a snapshot replaces the book; in a delta, size 0
deletes a level and any other size inserts or replaces it.

A book is SYNCED only while every check holds. On the first violation it is
cleared and stays DESYNCED until a new snapshot arrives; deltas are ignored in
between. Checks per delta:

* ``update_id`` is exactly the previous one + 1. The docs do not promise this;
  it held for every one of the messages recorded for TEST_REPORT.md. If Bybit
  ever changes it, the effect is a resubscription, never a wrong book;
* ``sequence`` increases;
* a deleted level exists, and no side grows beyond the subscribed depth
  (either would prove that an earlier message was missed);
* the book is neither crossed nor empty on a side.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from btcbot.contracts.market import OrderBookLevel, OrderBookSnapshot, OrderBookUpdate

Level = tuple[Decimal, Decimal]  # price, size


class BookStatus(StrEnum):
    EMPTY = "EMPTY"  # no snapshot yet on this connection
    SYNCED = "SYNCED"
    DESYNCED = "DESYNCED"


@dataclass(frozen=True, slots=True)
class BookView:
    """Immutable copy of a synchronised book, best level first."""

    symbol: str
    source_ts: datetime
    received_at: datetime
    update_id: int
    sequence: int
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]

    @property
    def mid(self) -> Decimal:
        return (self.bids[0][0] + self.asks[0][0]) / 2


class LocalBook:
    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.status = BookStatus.EMPTY
        self.reason = "no order-book snapshot received"
        self.depth = 0
        self.update_id = -1
        self.sequence = -1
        self.source_ts: datetime | None = None
        self.received_at: datetime | None = None
        self._bids: dict[Decimal, Decimal] = {}
        self._asks: dict[Decimal, Decimal] = {}

    @property
    def synced(self) -> bool:
        return self.status is BookStatus.SYNCED

    def reset(self, reason: str) -> None:
        """New connection: back to EMPTY."""
        self._drop(BookStatus.EMPTY, reason)

    def invalidate(self, reason: str) -> None:
        self._drop(BookStatus.DESYNCED, reason)

    def _drop(self, status: BookStatus, reason: str) -> None:
        self.status, self.reason = status, reason
        self._bids.clear()
        self._asks.clear()

    def apply(self, msg: OrderBookSnapshot | OrderBookUpdate) -> bool:
        """Apply one message; returns whether the book is synchronised after it."""
        if msg.symbol != self.symbol:
            raise ValueError(f"{msg.symbol} message for the {self.symbol} book")
        if isinstance(msg, OrderBookSnapshot):
            return self._snapshot(msg)
        if not self.synced:
            return False  # a delta says nothing without its snapshot
        problem = self._delta(msg)
        if problem is not None:
            self.invalidate(problem)
            return False
        self._stamp(msg)
        return True

    def _snapshot(self, s: OrderBookSnapshot) -> bool:
        self._bids = {lv.price: lv.size for lv in s.bids}
        self._asks = {lv.price: lv.size for lv in s.asks}
        self.depth = s.depth
        if not self._bids or not self._asks:
            self.invalidate("snapshot has an empty side")
            return False
        self.status, self.reason = BookStatus.SYNCED, "synchronised"
        self._stamp(s)
        return True

    def _stamp(self, m: OrderBookSnapshot | OrderBookUpdate) -> None:
        self.update_id, self.sequence = m.update_id, m.sequence
        self.source_ts, self.received_at = m.source_ts, m.ingest_ts

    def _delta(self, d: OrderBookUpdate) -> str | None:
        if d.update_id != self.update_id + 1:
            return f"update id {d.update_id} after {self.update_id}: message(s) missed"
        if d.sequence <= self.sequence:
            return f"sequence {d.sequence} not after {self.sequence}"
        for side, levels, name in ((self._bids, d.bids, "bid"), (self._asks, d.asks, "ask")):
            bad = self._merge(side, levels, name)
            if bad is not None:
                return bad
            if not side:
                return f"{name} side became empty"
            if len(side) > self.depth:
                return f"{len(side)} {name} levels in a depth-{self.depth} book"
        if max(self._bids) >= min(self._asks):
            return f"crossed book: bid {max(self._bids)} >= ask {min(self._asks)}"
        return None

    @staticmethod
    def _merge(
        side: dict[Decimal, Decimal], levels: tuple[OrderBookLevel, ...], name: str
    ) -> str | None:
        for lv in levels:
            if lv.size == 0:
                if side.pop(lv.price, None) is None:
                    return f"delete of unknown {name} level {lv.price}"
            else:
                side[lv.price] = lv.size
        return None

    def view(self) -> BookView | None:
        """The current book, or None when it is not synchronised."""
        if not self.synced or self.source_ts is None or self.received_at is None:
            return None
        return BookView(
            symbol=self.symbol,
            source_ts=self.source_ts,
            received_at=self.received_at,
            update_id=self.update_id,
            sequence=self.sequence,
            bids=tuple(sorted(self._bids.items(), reverse=True)),
            asks=tuple(sorted(self._asks.items())),
        )
