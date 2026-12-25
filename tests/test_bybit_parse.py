from __future__ import annotations

import copy
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from btcbot.contracts.common import Side, Timeframe
from btcbot.contracts.market import OrderBookSnapshot, OrderBookUpdate
from btcbot.core.time import from_epoch_ms, to_epoch_ms
from btcbot.data import bybit_parse as bp
from btcbot.data.ticker_state import TickerState
from tests.conftest import ws_pick

NOW = datetime(2026, 12, 21, 15, tzinfo=UTC)


# ----------------------------------------------------- recorded WS messages
def test_ticker_snapshot_then_deltas(ws_recorded: list[dict[str, Any]]) -> None:
    state = TickerState()
    snap = ws_pick(ws_recorded, "tickers", "snapshot")[0]
    t0 = state.apply(snap, NOW)
    assert t0.symbol == "ETHUSDT" and t0.source == "bybit.ws"
    assert t0.last_price == Decimal(snap["data"]["lastPrice"])
    assert t0.source_ts == from_epoch_ms(snap["ts"])
    for delta in ws_pick(ws_recorded, "tickers", "delta"):
        t = state.apply(delta, NOW)
        # Fields absent from the delta keep their snapshot value.
        assert t.mark_price is not None
        if "lastPrice" in delta["data"]:
            assert t.last_price == Decimal(delta["data"]["lastPrice"])


def test_ticker_delta_before_snapshot_rejected(ws_recorded: list[dict[str, Any]]) -> None:
    with pytest.raises(bp.ParseError, match="before any snapshot"):
        TickerState().apply(ws_pick(ws_recorded, "tickers", "delta")[0], NOW)


def test_ticker_reset_requires_new_snapshot(ws_recorded: list[dict[str, Any]]) -> None:
    state = TickerState()
    state.apply(ws_pick(ws_recorded, "tickers", "snapshot")[0], NOW)
    state.reset()
    with pytest.raises(bp.ParseError):
        state.apply(ws_pick(ws_recorded, "tickers", "delta")[0], NOW)


def test_ws_kline_5m(ws_recorded: list[dict[str, Any]]) -> None:
    msg = ws_pick(ws_recorded, "kline.5.")[0]
    (c,) = bp.parse_ws_kline(msg, NOW)
    d = msg["data"][0]
    assert c.timeframe is Timeframe.M5
    assert c.open_time == from_epoch_ms(d["start"])
    assert c.close_time == from_epoch_ms(d["end"] + 1)
    assert c.confirmed is d["confirm"]
    assert c.close == Decimal(d["close"])


def test_unsupported_kline_interval_rejected(ws_recorded: list[dict[str, Any]]) -> None:
    with pytest.raises(bp.ParseError, match="interval"):
        bp.parse_ws_kline(ws_pick(ws_recorded, "kline.1.")[0], NOW)


def test_orderbook_snapshot_and_delta(ws_recorded: list[dict[str, Any]]) -> None:
    snap = bp.parse_orderbook(ws_pick(ws_recorded, "orderbook", "snapshot")[0], NOW)
    assert isinstance(snap, OrderBookSnapshot)
    assert snap.depth == 50 and snap.bids[0].price < snap.asks[0].price
    delta = bp.parse_orderbook(ws_pick(ws_recorded, "orderbook", "delta")[0], NOW)
    assert isinstance(delta, OrderBookUpdate)
    assert delta.update_id > snap.update_id


def test_crossed_snapshot_rejected(ws_recorded: list[dict[str, Any]]) -> None:
    msg = copy.deepcopy(ws_pick(ws_recorded, "orderbook", "snapshot")[0])
    msg["data"]["b"][0][0] = "999999"
    with pytest.raises(bp.ParseError):
        bp.parse_orderbook(msg, NOW)


def test_public_trades(ws_recorded: list[dict[str, Any]]) -> None:
    msg = ws_pick(ws_recorded, "publicTrade")[0]
    trades = bp.parse_public_trades(msg, NOW)
    assert len(trades) == len(msg["data"])
    assert trades[0].taker_side in (Side.BUY, Side.SELL)
    assert trades[0].source_ts == from_epoch_ms(msg["data"][0]["T"])


def test_malformed_messages_raise_parse_error(ws_recorded: list[dict[str, Any]]) -> None:
    msg = copy.deepcopy(ws_pick(ws_recorded, "kline.5.")[0])
    msg["data"][0]["high"] = "not-a-number"
    with pytest.raises(bp.ParseError):
        bp.parse_ws_kline(msg, NOW)
    trade = copy.deepcopy(ws_pick(ws_recorded, "publicTrade")[0])
    trade["data"][0]["S"] = "Sideways"
    with pytest.raises(bp.ParseError):
        bp.parse_public_trades(trade, NOW)


# ---------------------------------------------------- REST doc examples
def test_rest_klines_sorted_and_confirmation_by_server_time(rest_docs: dict[str, Any]) -> None:
    rows = rest_docs["kline"]["result"]["list"]  # newest first, 1H bars
    newest_open = from_epoch_ms(int(rows[0][0]))
    server_time = newest_open + Timeframe.H1.duration / 2  # newest bar still forming
    candles = bp.parse_rest_klines("BTCUSDT", Timeframe.H1, rows, server_time, NOW)
    assert [c.open_time for c in candles] == sorted(c.open_time for c in candles)
    assert [c.confirmed for c in candles] == [True, True, False]
    assert candles[-1].source == "bybit.rest"


def test_rest_kline_short_row_rejected() -> None:
    with pytest.raises(bp.ParseError):
        bp.parse_rest_klines("BTCUSDT", Timeframe.H1, [["1670608800000", "1"]], NOW, NOW)


GOOD = ["100", "101", "99", "100", "1", "100"]
WRONG = ["100", "100.5", "99", "101", "1", "100"]  # it closed above its high


def test_a_candle_that_contradicts_itself_is_left_out_and_named() -> None:
    hour = Timeframe.H1.duration
    rows = [[str(to_epoch_ms(NOW - k * hour)), *(WRONG if k == 2 else GOOD)] for k in (1, 2, 3)]
    args = ("BTCUSDT", Timeframe.H1, rows, NOW, NOW)
    with pytest.raises(bp.ParseError):
        bp.parse_rest_klines(*args)
    bad: list[Any] = []
    assert [c.open_time for c in bp.parse_rest_klines(*args, bad)] == [NOW - 3 * hour, NOW - hour]
    ((at, why),) = bad
    assert at == NOW - 2 * hour and "100, 100.5, 99, 101" in why


def test_another_format_is_still_an_error() -> None:
    hour = Timeframe.H1.duration
    rows = [[str(to_epoch_ms(NOW - k * hour)), *WRONG] for k in range(1, 101)]
    with pytest.raises(bp.ParseError, match="none of 100"):
        bp.parse_rest_klines("BTCUSDT", Timeframe.H1, rows, NOW, NOW, [])
    with pytest.raises(bp.ParseError, match="fields"):
        bp.parse_rest_klines("BTCUSDT", Timeframe.H1, [rows[0][:3]], NOW, NOW, [])


def test_instrument_from_docs(rest_docs: dict[str, Any]) -> None:
    item = rest_docs["instruments_linear"]["result"]["list"][0]
    inst = bp.parse_instrument(item, NOW)
    assert inst is not None and inst.is_trading
    assert inst.tick_size == Decimal("0.10") and inst.qty_step == Decimal("0.001")
    assert inst.max_leverage == Decimal("100.00") and inst.funding_interval_minutes == 480
    assert inst.min_notional is None  # undocumented field absent: not invented


def test_out_of_scope_instruments_skipped(rest_docs: dict[str, Any]) -> None:
    item = dict(rest_docs["instruments_linear"]["result"]["list"][0])
    assert bp.parse_instrument({**item, "contractType": "LinearFutures"}, NOW) is None
    assert bp.parse_instrument({**item, "quoteCoin": "USDC"}, NOW) is None


def test_funding_open_interest_long_short(rest_docs: dict[str, Any]) -> None:
    f_item = rest_docs["funding_history"]["result"]["list"][0]
    with pytest.raises(bp.ParseError):  # docs example symbol ETHPERP is not a USDT perp
        bp.parse_funding(f_item, NOW, NOW)
    f = bp.parse_funding({**f_item, "symbol": "ETHUSDT"}, NOW, NOW)
    assert f.funding_rate == Decimal("0.0001")
    oi_item = rest_docs["open_interest"]["result"]["list"][0]
    oi = bp.parse_open_interest("BTCUSDT", "5min", oi_item, NOW)
    assert oi.open_interest == Decimal(oi_item["openInterest"])
    ls = bp.parse_long_short(rest_docs["long_short_ratio"]["result"]["list"][0], "1h", NOW)
    assert ls.buy_ratio + ls.sell_ratio == Decimal(1)


def test_empty_string_fields_are_missing_not_zero() -> None:
    t = bp.build_ticker(
        {"symbol": "BTCUSDT", "lastPrice": "100", "markPrice": "", "fundingRate": ""},
        "bybit.rest",
        NOW,
        NOW,
    )
    assert t.mark_price is None and t.funding_rate is None
