from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from btcbot.contracts.market import Candle, Instrument, OrderBookSnapshot, Ticker

T = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def candle(**over: Any) -> Candle:
    base: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "source": "bybit.ws",
        "source_ts": T,
        "ingest_ts": T + timedelta(milliseconds=40),
        "timeframe": "5",
        "open_time": T,
        "open": "45088.1",
        "high": "45111",
        "low": "45063.6",
        "close": "45063.6",
        "volume": "78.768",
        "turnover": "3551450.0913",
        "confirmed": False,
    }
    return Candle.model_validate({**base, **over})


def test_valid_candle_parses_bybit_strings_exactly() -> None:
    c = candle()
    assert c.open == Decimal("45088.1")
    assert c.close_time == T + timedelta(minutes=5)


@pytest.mark.parametrize(
    "over",
    [
        {"high": "45000"},  # high below open
        {"low": "45100"},  # low above close
        {"volume": "-1"},
        {"open": "0"},
        {"open": "NaN"},
        {"open_time": T + timedelta(minutes=1)},  # misaligned to 5m grid
        {"source_ts": datetime(2026, 12, 21, 12)},  # noqa: DTZ001  naive
        {"source_ts": 1797861000000},  # epoch int must be converted explicitly
        {"source": "synthetic"},  # no fabricated data source exists
        {"symbol": "BTC-USD"},
        {"extra_field": 1},
    ],
)
def test_invalid_candles_rejected(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        candle(**over)


def test_float_prices_rejected() -> None:
    with pytest.raises(ValidationError, match="float"):
        candle(open=45088.1)


def test_contracts_are_immutable() -> None:
    c = candle()
    with pytest.raises(ValidationError):
        c.close = Decimal(1)  # type: ignore[misc]


def test_4h_alignment_to_utc_midnight_grid() -> None:
    candle(timeframe="240", open_time=datetime(2026, 12, 21, 8, tzinfo=UTC))
    with pytest.raises(ValidationError):
        candle(timeframe="240", open_time=datetime(2026, 12, 21, 9, tzinfo=UTC))


def test_json_roundtrip_preserves_values() -> None:
    c = candle()
    assert Candle.model_validate_json(c.model_dump_json()) == c


def _book(bids: list[tuple[str, str]], asks: list[tuple[str, str]]) -> OrderBookSnapshot:
    return OrderBookSnapshot.model_validate(
        {
            "symbol": "BTCUSDT",
            "source": "bybit.ws",
            "source_ts": T,
            "ingest_ts": T,
            "depth": 50,
            "update_id": 1,
            "sequence": 10,
            "bids": [{"price": p, "size": s} for p, s in bids],
            "asks": [{"price": p, "size": s} for p, s in asks],
        }
    )


def test_valid_order_book() -> None:
    b = _book([("100.0", "1"), ("99.9", "2")], [("100.1", "1"), ("100.2", "3")])
    assert b.bids[0].price < b.asks[0].price


@pytest.mark.parametrize(
    ("bids", "asks"),
    [
        ([("99.9", "1"), ("100.0", "1")], [("100.1", "1")]),  # bids ascending
        ([("100.0", "1")], [("100.2", "1"), ("100.1", "1")]),  # asks descending
        ([("100.1", "1")], [("100.1", "1")]),  # locked
        ([("100.2", "1")], [("100.1", "1")]),  # crossed
        ([("100.0", "0")], [("100.1", "1")]),  # zero size in snapshot
    ],
)
def test_invalid_order_books_rejected(
    bids: list[tuple[str, str]], asks: list[tuple[str, str]]
) -> None:
    with pytest.raises(ValidationError):
        _book(bids, asks)


def test_ticker_crossed_top_rejected() -> None:
    with pytest.raises(ValidationError):
        Ticker.model_validate(
            {
                "symbol": "BTCUSDT",
                "source": "bybit.ws",
                "source_ts": T,
                "ingest_ts": T,
                "last_price": "100",
                "bid1_price": "101",
                "ask1_price": "100",
            }
        )


def test_instrument_min_max_qty() -> None:
    base = {
        "symbol": "BTCUSDT",
        "base_coin": "BTC",
        "quote_coin": "USDT",
        "contract_type": "LinearPerpetual",
        "status": "Trading",
        "tick_size": "0.10",
        "qty_step": "0.001",
        "min_order_qty": "0.001",
        "max_order_qty": "1190",
        "min_notional": "5",
        "max_leverage": "100",
        "funding_interval_minutes": 480,
        "retrieved_at": T,
    }
    assert Instrument.model_validate(base).is_trading
    with pytest.raises(ValidationError):
        Instrument.model_validate({**base, "min_order_qty": "2000"})
