"""Keeps every liquidation the stream brings, and notes when the stream was heard."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from btcbot.contracts.market import (
    LiquidationEvent,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
)
from btcbot.data.live import MarketObserver
from btcbot.storage.liquidation_repo import Heard, LiquidationRepository

#: Order books come many times a second. A longer silence means that nothing was heard, such as
#: while the computer slept, also when the connection does not say so.
SILENCE = timedelta(seconds=60)


class LiquidationLog:
    """Stands before another observer and passes everything on.

    Nobody being liquidated and not hearing it look the same on this stream. So any message on
    the same connection counts as proof that it was heard, and a broken connection or a dropped
    message ends the time that was heard."""

    def __init__(
        self, then: MarketObserver, repo: LiquidationRepository, symbols: Sequence[str]
    ) -> None:
        self._then, self._repo, self._symbols = then, repo, tuple(symbols)
        self._new: list[LiquidationEvent] = []
        self._done: list[Heard] = []
        self._since: dict[str, datetime] = {}
        self._last: datetime | None = None

    # ------------------------------------------------------------ observer
    def on_book(self, book: OrderBookSnapshot | OrderBookUpdate) -> bool:
        self._hear(book.ingest_ts)
        return self._then.on_book(book)

    def on_trades(self, trades: Sequence[PublicTrade]) -> None:
        if trades:
            self._hear(trades[-1].ingest_ts)
        self._then.on_trades(trades)

    def on_liquidations(self, events: Sequence[LiquidationEvent]) -> None:
        if events:
            self._hear(events[-1].ingest_ts)
        self._new += events
        self._then.on_liquidations(events)

    def on_lost(self, kind: str, symbol: str, at: datetime) -> None:
        if kind == "allLiquidation":
            self._end(symbol)
        self._then.on_lost(kind, symbol, at)

    def on_disconnect(self) -> None:
        for s in self._symbols:
            self._end(s)
        self._last = None
        self._then.on_disconnect()

    # ---------------------------------------------------------------- time
    def _hear(self, at: datetime) -> None:
        if self._last is not None and at - self._last > SILENCE:
            for s in self._symbols:
                self._end(s)
        self._last = at
        for s in self._symbols:
            self._since.setdefault(s, at)

    def _end(self, symbol: str) -> None:
        since = self._since.pop(symbol, None)
        if since is not None and self._last is not None and self._last > since:
            self._done.append((symbol, since, self._last))

    def store(self, subscribed: bool = True) -> None:
        """``subscribed``: False if Bybit refused a subscription; then silence proves nothing."""
        now = [
            (s, since, self._last)
            for s, since in self._since.items()
            if self._last is not None and self._last > since
        ]
        heard = [*self._done, *now] if subscribed else []
        if self._new or heard:
            self._repo.add(self._new, heard)
        self._new, self._done = [], []
