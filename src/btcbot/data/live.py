"""Live market data service over the Bybit public WebSocket.

Routes each message: parse (single normalisation point) → ordering guard →
freshness mark → state update → persistence of **confirmed** bars only.
Malformed and out-of-order messages are dropped and recorded, never repaired.

Order-book deltas, trades and liquidations are parsed here and handed to an
optional ``MarketObserver`` (the microstructure engine, a layer above). The
observer keeps the local book. When it reports that the book lost
synchronisation, this service resubscribes to obtain a fresh snapshot. Every
dropped message is reported to it, so it never works on a silent hole.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from btcbot.config.models import DataConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    LiquidationEvent,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
    QualityIssueKind,
    QualitySeverity,
    Ticker,
)
from btcbot.core.time import from_epoch_ms, utc_now
from btcbot.data import bybit_parse as bp
from btcbot.data.ingest import CandleIngestor
from btcbot.data.quality import FreshnessMonitor, StreamOrderGuard
from btcbot.data.ticker_state import MissingSnapshotError, TickerState
from btcbot.data.ws_client import BybitPublicWs, Connector, default_connector
from btcbot.storage.market_repo import MarketRepository

#: Receives every raw message with its arrival time, before parsing; ``None``
#: instead of a message marks a new connection. Used to record market data.
Tap = Callable[[dict[str, Any] | None, datetime], None]


class MarketObserver(Protocol):
    """Receives normalised order-flow events in arrival order."""

    def on_book(self, book: OrderBookSnapshot | OrderBookUpdate) -> bool:
        """Apply one book message. False = not synchronised, a new snapshot is needed."""
        ...

    def on_trades(self, trades: Sequence[PublicTrade]) -> None: ...

    def on_liquidations(self, events: Sequence[LiquidationEvent]) -> None: ...

    def on_lost(self, kind: str, symbol: str, at: datetime) -> None:
        """A message of this stream was dropped: its data has a hole."""
        ...

    def on_disconnect(self) -> None:
        """All streams restarted: nothing from before may be continued."""
        ...


def build_topics(
    symbols: Sequence[str],
    timeframes: Sequence[Timeframe],
    orderbook_depth: int | None = 50,
    trades: bool = True,
    liquidations: bool = False,
) -> list[str]:
    topics = []
    for s in symbols:
        topics.append(f"tickers.{s}")
        topics += [f"kline.{tf.value}.{s}" for tf in timeframes]
        if orderbook_depth:
            topics.append(f"orderbook.{orderbook_depth}.{s}")
        if trades:
            topics.append(f"publicTrade.{s}")
        if liquidations:
            topics.append(f"allLiquidation.{s}")
    return topics


def freshness_from_config(cfg: DataConfig) -> FreshnessMonitor:
    return FreshnessMonitor(
        {
            "tickers": timedelta(seconds=float(cfg.ticker_stale_after_seconds)),
            "kline": timedelta(seconds=float(cfg.kline_stale_after_seconds)),
            "orderbook": timedelta(seconds=float(cfg.orderbook_stale_after_seconds)),
            "publicTrade": timedelta(seconds=float(cfg.trade_stale_after_seconds)),
        }
    )


@dataclass
class LiveStats:
    by_kind: Counter[str] = field(default_factory=Counter)
    parse_errors: int = 0
    out_of_order: int = 0
    confirmed_bars_stored: int = 0
    orderbook_resets: int = 0
    resyncs_requested: int = 0
    book_desyncs: int = 0


class LiveMarketData:
    def __init__(
        self,
        cfg: DataConfig,
        repo: MarketRepository,
        topics: Sequence[str],
        *,
        freshness: FreshnessMonitor | None = None,
        connector: Connector = default_connector,
        clock: Callable[[], datetime] = utc_now,
        observer: MarketObserver | None = None,
        tap: Tap | None = None,
    ) -> None:
        self.topics = list(topics)
        books = Counter(t.rsplit(".", 1)[-1] for t in self.topics if t.startswith("orderbook."))
        if observer is not None and any(n > 1 for n in books.values()):
            raise ValueError("an observer needs exactly one order-book depth per symbol")
        self._observer = observer
        self._tap = tap
        self._timed_topics = [t for t in self.topics if not t.startswith("allLiquidation.")]
        self._repo = repo
        self._clock = clock
        self._ingestor = CandleIngestor(repo, clock)
        self._tickers = TickerState()
        self._guard = StreamOrderGuard()
        self.freshness = freshness or freshness_from_config(cfg)
        self.latest_ticker: dict[str, Ticker] = {}
        self.forming: dict[tuple[str, Timeframe], Candle] = {}
        # The most recent order-book SNAPSHOT per symbol, NOT the current book:
        # Bybit sends one snapshot per subscription, so it can be minutes old.
        # The current book is kept by the observer (microstructure engine).
        self.last_book_snapshot: dict[str, OrderBookSnapshot] = {}
        self.stats = LiveStats()
        self._resync_requested_for = -1
        self.ws = BybitPublicWs(
            cfg.ws_public_url,
            self.topics,
            self.handle,
            on_event=self._record,
            on_reconnect=self._on_reconnect,
            ping_interval=float(cfg.ws_ping_interval_seconds),
            receive_timeout=float(cfg.ws_receive_timeout_seconds),
            max_backoff=float(cfg.ws_max_backoff_seconds),
            connector=connector,
            clock=clock,
        )

    def observe(self, observer: MarketObserver) -> None:
        """Set the observer before the first message."""
        self._observer = observer

    async def run(self, stop: asyncio.Event) -> None:
        await self.ws.run(stop)

    def entries_allowed(self, now: datetime | None = None) -> tuple[bool, list[str]]:
        """New entries require every subscribed stream to be fresh (fail closed).

        Liquidation streams are exempt: they are silent whenever nobody is
        liquidated, so silence says nothing about their health.
        """
        stale = self.freshness.stale(self._timed_topics, now or self._clock())
        return (not stale, [s.stream for s in stale])

    def record_staleness(self, now: datetime | None = None) -> list[DataQualityEvent]:
        events = self.freshness.stale_events(self._timed_topics, now or self._clock())
        self._repo.record_quality_events(events)
        return events

    # ------------------------------------------------------------ routing
    def handle(self, msg: dict[str, Any], received_at: datetime) -> None:
        if self._tap is not None:
            self._tap(msg, received_at)
        topic = str(msg.get("topic", ""))
        kind = topic.split(".", 1)[0]
        self.stats.by_kind[kind] += 1
        try:
            if kind == "tickers":
                self._on_ticker(topic, msg, received_at)
            elif kind == "kline":
                self._on_kline(topic, msg, received_at)
            elif kind == "orderbook":
                self._on_orderbook(topic, msg, received_at)
            elif kind == "publicTrade":
                self._on_trades(topic, msg, received_at)
            elif kind == "allLiquidation":
                events = bp.parse_liquidations(msg, received_at)
                if self._observer is not None:
                    self._observer.on_liquidations(events)
            else:
                return
        except (bp.ParseError, KeyError, TypeError, ValueError) as exc:
            self.stats.parse_errors += 1
            self._record(
                DataQualityEvent(
                    kind=QualityIssueKind.INVALID_RECORD,
                    severity=QualitySeverity.WARNING,
                    detected_at=received_at,
                    stream=topic or None,
                    details=f"dropped message: {exc}"[:500],
                )
            )
            self._lost(kind, topic, received_at)

    def _lost(self, kind: str, topic: str, received_at: datetime) -> None:
        """Tell the observer about a hole; a book with a hole needs a new snapshot."""
        if self._observer is None or kind not in ("orderbook", "publicTrade", "allLiquidation"):
            return
        self._observer.on_lost(kind, topic.rsplit(".", 1)[-1], received_at)
        if kind == "orderbook":
            self.stats.book_desyncs += 1
            self._request_resync()

    def _ordered(self, topic: str, ts: datetime, received_at: datetime) -> bool:
        if self._guard.accept(topic, ts):
            return True
        self.stats.out_of_order += 1
        self._record(
            DataQualityEvent(
                kind=QualityIssueKind.OUT_OF_ORDER,
                severity=QualitySeverity.WARNING,
                detected_at=received_at,
                stream=topic,
                details=f"message ts {ts.isoformat()} older than last accepted; dropped",
            )
        )
        return False

    def _on_ticker(self, topic: str, msg: dict[str, Any], received_at: datetime) -> None:
        ts = from_epoch_ms(int(msg["ts"]))
        if not self._ordered(topic, ts, received_at):
            return
        try:
            ticker = self._tickers.apply(msg, received_at)
        except MissingSnapshotError:
            self._request_resync()
            raise
        self.latest_ticker[ticker.symbol] = ticker
        self.freshness.mark(topic, received_at)

    def _on_kline(self, topic: str, msg: dict[str, Any], received_at: datetime) -> None:
        candles = bp.parse_ws_kline(msg, received_at)
        if not self._ordered(topic, candles[0].source_ts, received_at):
            return
        self.freshness.mark(topic, received_at)
        done = []
        for c in candles:
            if c.confirmed:
                done.append(c)
                self.forming.pop((c.symbol, c.timeframe), None)
            else:
                self.forming[(c.symbol, c.timeframe)] = c
        if done:
            self.stats.confirmed_bars_stored += self._ingestor.ingest(done).inserted

    def _on_orderbook(self, topic: str, msg: dict[str, Any], received_at: datetime) -> None:
        book = bp.parse_orderbook(msg, received_at)
        if not self._ordered(topic, book.source_ts, received_at):
            self._lost("orderbook", topic, received_at)
            return
        self.freshness.mark(topic, received_at)
        if isinstance(book, OrderBookSnapshot):
            if book.update_id == 1 and book.symbol in self.last_book_snapshot:
                self.stats.orderbook_resets += 1  # Bybit service restart: book replaced
            self.last_book_snapshot[book.symbol] = book
        if self._observer is not None and not self._observer.on_book(book):
            self.stats.book_desyncs += 1
            self._request_resync()

    def _on_trades(self, topic: str, msg: dict[str, Any], received_at: datetime) -> None:
        trades = bp.parse_public_trades(msg, received_at)
        if not trades:
            return
        if not self._ordered(topic, trades[0].source_ts, received_at):
            self._lost("publicTrade", topic, received_at)
            return
        self.freshness.mark(topic, received_at)
        if self._observer is not None:
            self._observer.on_trades(trades)

    def reset_connection_state(self) -> None:
        """Forget everything that is only valid within one connection."""
        self._on_reconnect()

    def _on_reconnect(self) -> None:
        if self._tap is not None:
            self._tap(None, self._clock())
        # Ticker deltas, books and message ordering are only valid relative to
        # the snapshot on the same connection; a reconnect delivers fresh ones.
        self._tickers.reset()
        self._guard.reset()
        self.last_book_snapshot.clear()
        if self._observer is not None:
            self._observer.on_disconnect()

    def _request_resync(self) -> None:
        """Reconnect (and so resubscribe) once per connection when a stream lost
        its snapshot: otherwise it would stay broken until an unrelated drop."""
        if self._resync_requested_for == self.ws.stats.connects:
            return
        self._resync_requested_for = self.ws.stats.connects
        self.stats.resyncs_requested += 1
        self.ws.force_reconnect()

    def _record(self, event: DataQualityEvent) -> None:
        self._repo.record_quality_events([event])
