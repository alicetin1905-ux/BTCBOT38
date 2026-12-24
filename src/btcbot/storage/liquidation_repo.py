"""Real liquidations, and when the stream was heard. What was not heard is unknown, not zero."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from btcbot.contracts.common import Direction, Side
from btcbot.contracts.market import LiquidationEvent
from btcbot.core.time import from_epoch_ms, to_epoch_ms

Heard = tuple[str, datetime, datetime]


@dataclass(frozen=True)
class Liquidated:
    """One liquidated position. Valued at its bankruptcy price: Bybit gives no fill price."""

    at: datetime
    side: Direction  # of the position
    price: float
    usdt: float


class LiquidationRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    def add(self, events: Sequence[LiquidationEvent], heard: Sequence[Heard]) -> None:
        """Together or not at all: a time counts as heard only with what was heard in it."""
        self._c.execute("BEGIN IMMEDIATE")
        try:
            self._c.executemany(
                "INSERT INTO liquidations VALUES (?,?,?,?,?)",
                [
                    (
                        e.symbol,
                        to_epoch_ms(e.source_ts),
                        ("LONG" if e.liquidated_side is Side.BUY else "SHORT"),
                        str(e.size),
                        str(e.bankruptcy_price),
                    )
                    for e in events
                ],
            )
            self._c.executemany(
                "INSERT INTO liquidations_heard VALUES (?,?,?) ON CONFLICT (symbol, start_ms)"
                " DO UPDATE SET end_ms=MAX(end_ms, excluded.end_ms)",
                [(s, to_epoch_ms(a), to_epoch_ms(b)) for s, a, b in heard],
            )
        except BaseException:
            self._c.execute("ROLLBACK")
            raise
        self._c.execute("COMMIT")

    def between(self, symbol: str, start: datetime, end: datetime) -> list[Liquidated]:
        """In [start, end), oldest first."""
        rows = self._c.execute(
            "SELECT at_ms, side, size, price FROM liquidations"
            " WHERE symbol=? AND at_ms>=? AND at_ms<? ORDER BY at_ms",
            (symbol, to_epoch_ms(start), to_epoch_ms(end)),
        )
        return [
            Liquidated(from_epoch_ms(t), Direction(side), float(price), float(size) * float(price))
            for t, side, size, price in rows
        ]

    def heard(self, symbol: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """The parts of [start, end) in which the stream was heard, joined where they touch."""
        a, b = to_epoch_ms(start), to_epoch_ms(end)
        rows = self._c.execute(
            "SELECT start_ms, end_ms FROM liquidations_heard"
            " WHERE symbol=? AND end_ms>? AND start_ms<? ORDER BY start_ms",
            (symbol, a, b),
        )
        out: list[list[int]] = []
        for x, y in rows:
            x, y = max(x, a), min(y, b)
            if out and x <= out[-1][1]:
                out[-1][1] = max(out[-1][1], y)
            else:
                out.append([x, y])
        return [(from_epoch_ms(x), from_epoch_ms(y)) for x, y in out]

    def heard_share(self, symbol: str, start: datetime, end: datetime) -> float:
        parts = self.heard(symbol, start, end)
        return sum((b - a).total_seconds() for a, b in parts) / (end - start).total_seconds()
