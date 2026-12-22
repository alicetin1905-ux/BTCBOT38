"""Synthetic order-flow messages for the Phase 5 tests (clearly synthetic, test-only)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from btcbot.config.loader import load_config
from btcbot.config.models import DataConfig, MicrostructureConfig
from btcbot.contracts.common import Side
from btcbot.contracts.market import (
    LiquidationEvent,
    OrderBookLevel,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
)
from btcbot.microstructure.book import BookView
from btcbot.microstructure.engine import MicrostructureEngine
from tests.conftest import T0

SYM = "BTCUSDT"
Rows = Sequence[tuple[str | int, str | int]]
SIZE = Decimal(2000)


def micro_cfg(**over: object) -> MicrostructureConfig:
    base = load_config().config.microstructure
    return MicrostructureConfig.model_validate({**base.model_dump(), **over})


def data_cfg() -> DataConfig:
    return load_config().config.data


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _levels(rows: Rows) -> tuple[OrderBookLevel, ...]:
    return tuple(OrderBookLevel(price=Decimal(str(p)), size=Decimal(str(q))) for p, q in rows)


def _meta(t: float, symbol: str, delay: float) -> dict[str, object]:
    return {
        "symbol": symbol,
        "source": "bybit.ws",
        "source_ts": at(t - delay),
        "ingest_ts": at(t),
    }


def snap(
    bids: Rows, asks: Rows, u: int = 10, t: float = 0, symbol: str = SYM, delay: float = 0.07
) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        depth=200, update_id=u, sequence=u * 10, bids=_levels(bids), asks=_levels(asks),
        **_meta(t, symbol, delay),
    )  # fmt: skip


def delta(
    bids: Rows = (), asks: Rows = (), u: int = 11, t: float = 0, seq: int | None = None,
    symbol: str = SYM, delay: float = 0.07,
) -> OrderBookUpdate:  # fmt: skip
    return OrderBookUpdate(
        update_id=u, sequence=u * 10 if seq is None else seq,
        bids=_levels(bids), asks=_levels(asks), **_meta(t, symbol, delay),
    )  # fmt: skip


def trade(
    side: str, price: str | float, size: str | float, t: float, tid: str | None = None,
    block: bool = False, symbol: str = SYM,
) -> PublicTrade:  # fmt: skip
    return PublicTrade(
        trade_id=tid or f"{side}-{price}-{size}-{t}", price=Decimal(str(price)),
        size=Decimal(str(size)), taker_side=Side(side), is_block_trade=block,
        **_meta(t, symbol, 0.07),
    )  # fmt: skip


def liquidation(side: str, price: str, size: str, t: float, symbol: str = SYM) -> LiquidationEvent:
    return LiquidationEvent(
        liquidated_side=Side(side), size=Decimal(size), bankruptcy_price=Decimal(price),
        **_meta(t, symbol, 0.07),
    )  # fmt: skip


def view(bids: Rows, asks: Rows, t: float = 0) -> BookView:
    s = snap(bids, asks, t=t)
    return BookView(
        s.symbol, s.source_ts, s.ingest_ts, s.update_id, s.sequence,
        tuple((x.price, x.size) for x in s.bids), tuple((x.price, x.size) for x in s.asks),
    )  # fmt: skip


def ladder(mid: int = 10_000, n: int = 30, size: str = "10") -> tuple[Rows, Rows]:
    """``n`` levels per side, 1 USDT (1 bps) apart, equal size."""
    return (
        [(mid - 1 - i, size) for i in range(n)],
        [(mid + 1 + i, size) for i in range(n)],
    )


class Feed:
    """Drives an engine with a steady book and a chosen trade mix."""

    def __init__(self, engine: MicrostructureEngine, symbol: str = SYM) -> None:
        self.e, self.symbol, self.u = engine, symbol, 10

    def start(self, t: float = 0) -> None:
        b, a = ladder()
        assert self.e.on_book(snap(b, a, u=self.u, t=t, symbol=self.symbol))

    def book(self, t: float, bids: Rows = (), asks: Rows = ()) -> bool:
        self.u += 1
        return self.e.on_book(delta(bids, asks, u=self.u, t=t, symbol=self.symbol))

    def calm(self, t0: int, t1: int, buys: int = 1, sells: int = 1, price: str = "10000") -> None:
        """Every second: a book update without a change, and trades of 0.1 BTC."""
        for t in range(t0, t1):
            self.book(t)
            mix = ["BUY"] * buys + ["SELL"] * sells
            self.e.on_trades(
                [
                    trade(s, price, "0.1", t + 0.5, f"{t}-{i}", symbol=self.symbol)
                    for i, s in enumerate(mix)
                ]
            )


def engine(liquidations: Sequence[str] = (SYM,), **over: object) -> MicrostructureEngine:
    return MicrostructureEngine(micro_cfg(**over), data_cfg(), liquidations)
