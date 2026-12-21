"""Market data contracts (Bybit USDT perpetual, public data only).

Every record carries ``source`` (where it came from), ``source_ts`` (exchange
timestamp) and ``ingest_ts`` (when this system received it), both UTC.
"""

from __future__ import annotations

import itertools
from datetime import datetime
from typing import Literal, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Side,
    Symbol,
    Timeframe,
    UtcDatetime,
)
from btcbot.core.time import to_epoch_ms

#: Where a record originated. ``bybit.archive`` = public.bybit.com /
#: quote-saver historical dumps. There is deliberately no "synthetic" source.
DataSource = Literal["bybit.rest", "bybit.ws", "bybit.archive"]


class MarketRecord(Contract):
    symbol: Symbol
    source: DataSource
    source_ts: UtcDatetime
    ingest_ts: UtcDatetime


class Candle(MarketRecord):
    timeframe: Timeframe
    open_time: UtcDatetime
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal
    volume: NonNegativeDecimal  # base-asset quantity
    turnover: NonNegativeDecimal  # quote (USDT) value
    confirmed: bool  # True only once the bar has closed

    @property
    def close_time(self) -> datetime:
        return self.open_time + self.timeframe.duration

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("OHLC inconsistent: high/low must bound open and close")
        if self.high < self.low:
            raise ValueError("high < low")
        period_ms = int(self.timeframe.duration.total_seconds() * 1000)
        if to_epoch_ms(self.open_time) % period_ms != 0:
            raise ValueError(f"open_time {self.open_time} not aligned to {self.timeframe} grid")
        return self


class Ticker(MarketRecord):
    last_price: PositiveDecimal
    mark_price: PositiveDecimal | None = None
    index_price: PositiveDecimal | None = None
    bid1_price: PositiveDecimal | None = None
    bid1_size: NonNegativeDecimal | None = None
    ask1_price: PositiveDecimal | None = None
    ask1_size: NonNegativeDecimal | None = None
    volume_24h: NonNegativeDecimal | None = None
    turnover_24h: NonNegativeDecimal | None = None
    high_24h: PositiveDecimal | None = None
    low_24h: PositiveDecimal | None = None
    funding_rate: FinDecimal | None = None
    next_funding_time: UtcDatetime | None = None
    open_interest: NonNegativeDecimal | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (
            self.bid1_price is not None
            and self.ask1_price is not None
            and self.bid1_price >= self.ask1_price
        ):
            raise ValueError("crossed or locked top of book: bid1 >= ask1")
        return self


class Instrument(Contract):
    symbol: Symbol
    base_coin: NonEmptyStr
    quote_coin: Literal["USDT"]
    contract_type: Literal["LinearPerpetual"]
    status: NonEmptyStr  # e.g. "Trading"; anything else is not tradable
    tick_size: PositiveDecimal
    qty_step: PositiveDecimal
    min_order_qty: PositiveDecimal
    max_order_qty: PositiveDecimal
    min_notional: NonNegativeDecimal
    max_leverage: PositiveDecimal
    funding_interval_minutes: int = Field(gt=0)
    retrieved_at: UtcDatetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_order_qty > self.max_order_qty:
            raise ValueError("min_order_qty > max_order_qty")
        return self

    @property
    def is_trading(self) -> bool:
        return self.status == "Trading"


class OrderBookLevel(Contract):
    price: PositiveDecimal
    size: NonNegativeDecimal  # 0 in an update means "delete level"


class OrderBookSnapshot(MarketRecord):
    depth: int = Field(gt=0)
    update_id: int = Field(ge=0)  # Bybit "u"
    sequence: int = Field(ge=0)  # Bybit "seq"
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        bp = [lvl.price for lvl in self.bids]
        ap = [lvl.price for lvl in self.asks]
        if any(a <= b for a, b in itertools.pairwise(bp)):
            raise ValueError("bids must be strictly descending by price")
        if any(a >= b for a, b in itertools.pairwise(ap)):
            raise ValueError("asks must be strictly ascending by price")
        if any(lvl.size == 0 for lvl in (*self.bids, *self.asks)):
            raise ValueError("snapshot levels must have size > 0")
        if bp and ap and bp[0] >= ap[0]:
            raise ValueError("crossed order book: best bid >= best ask")
        return self


class OrderBookUpdate(MarketRecord):
    update_id: int = Field(ge=0)
    sequence: int = Field(ge=0)
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]


class PublicTrade(MarketRecord):
    trade_id: NonEmptyStr
    price: PositiveDecimal
    size: PositiveDecimal
    taker_side: Side  # aggressor side
    is_block_trade: bool = False


class FundingRate(MarketRecord):
    funding_rate: FinDecimal  # may be negative
    funding_time: UtcDatetime


class OpenInterest(MarketRecord):
    open_interest: NonNegativeDecimal
    interval: Literal["5min", "15min", "30min", "1h", "4h", "1d"]
