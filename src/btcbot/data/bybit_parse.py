"""Bybit v5 payload → contract normalisation (the single parsing point).

Formats follow the official v5 docs (github.com/bybit-exchange/docs, docs/v5).
Any malformed payload raises ``ParseError``; callers record it as an
INVALID_RECORD quality event and never "repair" values.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from btcbot.contracts.common import Side, Timeframe
from btcbot.contracts.market import (
    Candle,
    FundingRate,
    Instrument,
    LiquidationEvent,
    LongShortRatio,
    OpenInterest,
    OrderBookLevel,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
    Ticker,
)
from btcbot.core.time import from_epoch_ms

JSON = Mapping[str, Any]
MANY = 100  # this many candles of which none is right: not a bad candle but another format


class ParseError(ValueError):
    """A Bybit payload could not be converted into a valid contract."""


def _ms(value: Any) -> datetime:
    try:
        return from_epoch_ms(int(value))
    except (TypeError, ValueError) as exc:
        raise ParseError(f"invalid ms timestamp {value!r}") from exc


def _opt(value: Any) -> str | None:
    """Bybit sends "" for absent values; treat it as missing, never as zero."""
    return None if value in (None, "") else str(value)


def _wrap(kind: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except (ValidationError, ValueError, KeyError, TypeError, InvalidOperation) as exc:
        raise ParseError(f"invalid {kind}: {exc}") from exc


def topic_parts(topic: str) -> list[str]:
    parts = topic.split(".")
    if len(parts) < 2:
        raise ParseError(f"unexpected topic {topic!r}")
    return parts


# ------------------------------------------------------------------ candles
def parse_rest_klines(
    symbol: str,
    timeframe: Timeframe,
    rows: Sequence[Sequence[str]],
    server_time: datetime,
    ingest_ts: datetime,
    bad: list[tuple[datetime, str]] | None = None,
) -> list[Candle]:
    """REST kline rows (newest first). A bar is confirmed only if it closed
    at or before the server time of the response.

    With ``bad``, a candle that contradicts itself, such as a high below its close, is left out
    and named there: one of them must not cost all others. It is never repaired."""

    def build(row: Sequence[str]) -> Candle:
        open_time = _ms(row[0])
        return Candle(
            symbol=symbol,
            source="bybit.rest",
            source_ts=server_time,
            ingest_ts=ingest_ts,
            timeframe=timeframe,
            open_time=open_time,
            open=row[1],
            high=row[2],
            low=row[3],
            close=row[4],
            volume=row[5],
            turnover=row[6],
            confirmed=open_time + timeframe.duration <= server_time,
        )

    candles: list[Candle] = []
    for r in rows:
        if len(r) < 7:
            raise ParseError(f"invalid kline: {len(r)} fields, expected 7")
        try:
            candles.append(_wrap("kline", build, r))
        except ParseError as e:
            if bad is None or not isinstance(e.__cause__, ValidationError):
                raise
            why = e.__cause__.errors(include_url=False)[0]["msg"]
            bad.append((_ms(r[0]), f"{why}: open, high, low, close {', '.join(map(str, r[1:5]))}"))
    if not candles and len(rows) >= MANY:
        raise ParseError(f"invalid kline: none of {len(rows)} candles is right")
    return sorted(candles, key=lambda c: c.open_time)


def parse_ws_kline(message: JSON, ingest_ts: datetime) -> list[Candle]:
    _, interval, symbol = topic_parts(message["topic"])
    timeframe = _wrap("interval", Timeframe, interval)
    source_ts = _ms(message["ts"])
    return [
        _wrap(
            "ws kline",
            Candle,
            symbol=symbol,
            source="bybit.ws",
            source_ts=source_ts,
            ingest_ts=ingest_ts,
            timeframe=timeframe,
            open_time=_ms(d["start"]),
            open=d["open"],
            high=d["high"],
            low=d["low"],
            close=d["close"],
            volume=d["volume"],
            turnover=d["turnover"],
            confirmed=bool(d["confirm"]),
        )
        for d in message["data"]
    ]


# -------------------------------------------------------------- instruments
def parse_instrument(item: JSON, retrieved_at: datetime) -> Instrument | None:
    """Return None for contracts outside scope (non-USDT, non-perpetual)."""
    if item.get("contractType") != "LinearPerpetual" or item.get("quoteCoin") != "USDT":
        return None
    lot = item["lotSizeFilter"]
    result: Instrument = _wrap(
        "instrument",
        Instrument,
        symbol=item["symbol"],
        base_coin=item["baseCoin"],
        quote_coin=item["quoteCoin"],
        contract_type=item["contractType"],
        status=item["status"],
        tick_size=item["priceFilter"]["tickSize"],
        qty_step=lot["qtyStep"],
        min_order_qty=lot["minOrderQty"],
        max_order_qty=lot["maxOrderQty"],
        min_notional=_opt(lot.get("minNotionalValue")),
        max_leverage=item["leverageFilter"]["maxLeverage"],
        funding_interval_minutes=int(item["fundingInterval"]),
        retrieved_at=retrieved_at,
    )
    return result


# ------------------------------------------------------ funding / OI / LSR
def parse_funding(item: JSON, server_time: datetime, ingest_ts: datetime) -> FundingRate:
    result: FundingRate = _wrap(
        "funding",
        FundingRate,
        symbol=item["symbol"],
        source="bybit.rest",
        source_ts=server_time,
        ingest_ts=ingest_ts,
        funding_rate=item["fundingRate"],
        funding_time=_ms(item["fundingRateTimestamp"]),
    )
    return result


def parse_open_interest(
    symbol: str, interval: str, item: JSON, ingest_ts: datetime
) -> OpenInterest:
    result: OpenInterest = _wrap(
        "open interest",
        OpenInterest,
        symbol=symbol,
        source="bybit.rest",
        source_ts=_ms(item["timestamp"]),
        ingest_ts=ingest_ts,
        open_interest=item["openInterest"],
        interval=interval,
    )
    return result


def parse_long_short(item: JSON, period: str, ingest_ts: datetime) -> LongShortRatio:
    result: LongShortRatio = _wrap(
        "long/short ratio",
        LongShortRatio,
        symbol=item["symbol"],
        source="bybit.rest",
        source_ts=_ms(item["timestamp"]),
        ingest_ts=ingest_ts,
        period=period,
        buy_ratio=item["buyRatio"],
        sell_ratio=item["sellRatio"],
    )
    return result


# ------------------------------------------------------------------ tickers
_TICKER_FIELDS = {
    "lastPrice": "last_price",
    "markPrice": "mark_price",
    "indexPrice": "index_price",
    "bid1Price": "bid1_price",
    "bid1Size": "bid1_size",
    "ask1Price": "ask1_price",
    "ask1Size": "ask1_size",
    "volume24h": "volume_24h",
    "turnover24h": "turnover_24h",
    "highPrice24h": "high_24h",
    "lowPrice24h": "low_24h",
    "fundingRate": "funding_rate",
    "openInterest": "open_interest",
}


def build_ticker(fields: JSON, source: str, source_ts: datetime, ingest_ts: datetime) -> Ticker:
    """Build a Ticker from Bybit ticker fields (REST item or merged WS state)."""
    kwargs: dict[str, Any] = {
        ours: _opt(fields.get(theirs)) for theirs, ours in _TICKER_FIELDS.items()
    }
    nft = _opt(fields.get("nextFundingTime"))
    kwargs["next_funding_time"] = _ms(nft) if nft and nft != "0" else None
    result: Ticker = _wrap(
        "ticker",
        Ticker,
        symbol=fields["symbol"],
        source=source,
        source_ts=source_ts,
        ingest_ts=ingest_ts,
        **kwargs,
    )
    return result


# --------------------------------------------------------------- order book
def _levels(rows: Sequence[Sequence[str]]) -> tuple[OrderBookLevel, ...]:
    return tuple(OrderBookLevel(price=Decimal(p), size=Decimal(s)) for p, s in rows)


def parse_orderbook(message: JSON, ingest_ts: datetime) -> OrderBookSnapshot | OrderBookUpdate:
    parts = topic_parts(message["topic"])
    if parts[0] != "orderbook" or len(parts) != 3:
        raise ParseError(f"not an orderbook topic: {message['topic']!r}")
    data = message["data"]
    common: dict[str, Any] = {
        "symbol": data["s"],
        "source": "bybit.ws",
        "source_ts": _ms(message["ts"]),
        "ingest_ts": ingest_ts,
        "update_id": data["u"],
        "sequence": data["seq"],
    }
    if message["type"] == "snapshot":
        bids = _wrap("orderbook bids", _levels, data["b"])
        asks = _wrap("orderbook asks", _levels, data["a"])
        snap: OrderBookSnapshot = _wrap(
            "orderbook snapshot",
            OrderBookSnapshot,
            depth=int(parts[1]),
            bids=bids,
            asks=asks,
            **common,
        )
        return snap
    if message["type"] == "delta":
        upd: OrderBookUpdate = _wrap(
            "orderbook delta",
            OrderBookUpdate,
            bids=_wrap("orderbook bids", _levels, data["b"]),
            asks=_wrap("orderbook asks", _levels, data["a"]),
            **common,
        )
        return upd
    raise ParseError(f"unknown orderbook message type {message['type']!r}")


# ------------------------------------------------------------ public trades
_SIDES = {"Buy": Side.BUY, "Sell": Side.SELL}


def parse_public_trades(message: JSON, ingest_ts: datetime) -> list[PublicTrade]:
    out = []
    for d in message["data"]:
        if d["S"] not in _SIDES:
            raise ParseError(f"unknown taker side {d['S']!r}")
        out.append(
            _wrap(
                "public trade",
                PublicTrade,
                symbol=d["s"],
                source="bybit.ws",
                source_ts=_ms(d["T"]),
                ingest_ts=ingest_ts,
                trade_id=d["i"],
                price=d["p"],
                size=d["v"],
                taker_side=_SIDES[d["S"]],
                is_block_trade=bool(d.get("BT", False)),
            )
        )
    return out


def parse_liquidations(message: JSON, ingest_ts: datetime) -> list[LiquidationEvent]:
    """``S`` is the liquidated POSITION side (Buy = a long was liquidated);
    ``p`` is the bankruptcy price, not a fill price (Bybit v5 docs)."""
    out = []
    for d in message["data"]:
        if d["S"] not in _SIDES:
            raise ParseError(f"unknown liquidation side {d['S']!r}")
        out.append(
            _wrap(
                "liquidation",
                LiquidationEvent,
                symbol=d["s"],
                source="bybit.ws",
                source_ts=_ms(d["T"]),
                ingest_ts=ingest_ts,
                liquidated_side=_SIDES[d["S"]],
                size=d["v"],
                bankruptcy_price=d["p"],
            )
        )
    return out


def bar_close(candle: Candle) -> datetime:
    return candle.open_time + candle.timeframe.duration


def floor_time(ts: datetime, step: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=ts.tzinfo)
    return epoch + ((ts - epoch) // step) * step
