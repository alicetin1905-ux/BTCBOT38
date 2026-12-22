"""Archive aggregation and resampling.

Trade rows here are hand-written test inputs with known expected bars. The
convention they encode (open = previous close, high/low include it, empty
window = flat bar with volume 0) was verified against confirmed Bybit klines
on the live WebSocket; see TEST_REPORT.md.
"""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx2
import pytest

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.data.archive import (
    ArchiveDay,
    ArchiveError,
    ArchiveMissingError,
    TradeAggregator,
    aggregate_lines,
    fetch_day,
    parse_ts_ms,
    trade_file_url,
)
from btcbot.data.resample import resample

DAY = date(2026, 12, 20)
D0 = datetime(2026, 12, 20, tzinfo=UTC)
S0 = int(D0.timestamp())
HEADER = (
    "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,"
    "homeNotional,foreignNotional,RPI"
)


def row(sec_offset: str, price: str, size: str, symbol: str = "BTCUSDT") -> str:
    sec, _, frac = sec_offset.partition(".")
    quote = Decimal(price) * Decimal(size)
    ts = f"{S0 + int(sec)}.{frac or '0'}"
    return f"{ts},{symbol},Buy,{size},{price},PlusTick,id,0,{size},{quote},0"


async def lines_of(rows: list[str]) -> AsyncIterator[list[str]]:
    for r in rows:
        yield [r]


def agg(rows: list[str], carry_in: str | None = "98") -> TradeAggregator:
    carry = Decimal(carry_in) if carry_in is not None else None
    return asyncio.run(aggregate_lines("BTCUSDT", DAY, lines_of(rows), carry))


def test_parse_ts_ms_without_float() -> None:
    assert parse_ts_ms("1797724800.0922") == 1797724800092
    assert parse_ts_ms("1797724800") == 1797724800000
    assert parse_ts_ms("1797724800.5") == 1797724800500
    with pytest.raises(ValueError):
        parse_ts_ms("1.7e9")


def test_bybit_kline_convention() -> None:
    a = agg(
        [
            HEADER,
            row("10.5", "101", "1"),
            row("0.25", "100", "2"),  # earliest trade, but the open is the previous close
            row("200", "104", "0.5"),
            row("250", "99", "1"),
            row("299.999", "102", "1"),  # last in bar 0 -> close
            row("300", "103", "3"),  # only trade of bar 1
        ],
        carry_in="98",
    )
    bars = a.candles(D0 + timedelta(days=2))
    assert len(bars) == 288 and a.trades == 6 and a.rejected == 0
    b0, b1, b2 = bars[0], bars[1], bars[2]
    # open = carry-in (last price before the bar); low includes it (98 < 99)
    assert (b0.open, b0.high, b0.low, b0.close) == (
        Decimal(98),
        Decimal(104),
        Decimal(98),
        Decimal(102),
    )
    assert b0.volume == Decimal("5.5")
    assert b0.turnover == Decimal(101 + 200 + 52 + 99 + 102)
    assert b0.source == "bybit.archive" and b0.confirmed
    # bar 1 opens at bar 0's close; its high/low include that open
    assert (b1.open, b1.high, b1.low, b1.close) == (
        Decimal(102),
        Decimal(103),
        Decimal(102),
        Decimal(103),
    )
    assert b1.open_time == D0 + timedelta(minutes=5)
    # no trades afterwards: flat bars at the previous close with zero volume
    assert (b2.open, b2.high, b2.low, b2.close, b2.volume, b2.turnover) == (
        Decimal(103),
        Decimal(103),
        Decimal(103),
        Decimal(103),
        Decimal(0),
        Decimal(0),
    )
    assert bars[-1].open_time == D0 + timedelta(hours=23, minutes=55)
    assert a.last_price == Decimal(103) and a.undetermined_bars == 0


def test_timestamp_ties_follow_file_order() -> None:
    a = agg([HEADER, row("1", "100", "1"), row("1", "105", "1")], carry_in="101")
    b = a.candles(D0 + timedelta(days=2))[0]
    assert (b.open, b.high, b.low, b.close) == (
        Decimal(101),
        Decimal(105),
        Decimal(100),
        Decimal(105),
    )


def test_without_carry_in_leading_bars_are_skipped_not_guessed() -> None:
    a = agg([HEADER, row("1201", "100", "1"), row("1500", "101", "1")], carry_in=None)
    bars = a.candles(D0 + timedelta(days=2))
    # windows 00:00-00:20 have no known price, and 00:20's open is unknown too
    assert a.undetermined_bars == 5
    assert len(bars) == 288 - 5
    first = bars[0]
    assert first.open_time == D0 + timedelta(minutes=25)
    assert (first.open, first.close) == (Decimal(100), Decimal(101))
    nothing = agg([HEADER], carry_in=None)
    assert nothing.candles(D0 + timedelta(days=2)) == []
    assert nothing.undetermined_bars == 288 and nothing.last_price is None


def test_bad_rows_rejected_not_repaired() -> None:
    a = agg(
        [
            HEADER,
            row("1", "100", "1"),
            row("2", "100", "1", symbol="ETHUSDT"),
            row("90000", "100", "1"),  # next day
            row("3", "-1", "1"),
            "garbage,row",
        ]
    )
    assert a.trades == 1 and a.rejected == 4


def test_missing_columns_fail_loudly() -> None:
    with pytest.raises(ArchiveError, match="missing columns"):
        agg(["timestamp,symbol,size,price", "1,BTCUSDT,1,100"])
    with pytest.raises(ArchiveError, match="empty"):
        agg([])


def _transport(status: int = 200, body: bytes | None = None) -> httpx2.MockTransport:
    def handler(r: httpx2.Request) -> httpx2.Response:
        assert r.url.path == "/trading/BTCUSDT/BTCUSDT2026-12-20.csv.gz"
        return httpx2.Response(status, content=body or b"")

    return httpx2.MockTransport(handler)


def _fetch(transport: httpx2.MockTransport, now: datetime) -> ArchiveDay:
    async def go() -> ArchiveDay:
        async with httpx2.AsyncClient(transport=transport) as c:
            return await fetch_day(c, "https://public.bybit.com", "BTCUSDT", DAY, now)

    return asyncio.run(go())


def test_fetch_day_streams_gzip() -> None:
    body = gzip.compress("\n".join([HEADER, row("1", "100", "1"), row("400", "101", "2")]).encode())
    day = _fetch(_transport(body=body), D0 + timedelta(days=1, hours=2))
    # no carry-in: the first traded window's open is unknown -> skipped
    assert day.trades == 2 and day.undetermined_bars == 1 and len(day.candles) == 287
    assert day.candles[0].open == Decimal(100) and day.last_price == Decimal(101)
    assert day.compressed_bytes == len(body)
    assert trade_file_url("https://public.bybit.com/", "BTCUSDT", DAY).endswith(
        "/trading/BTCUSDT/BTCUSDT2026-12-20.csv.gz"
    )


def test_fetch_day_errors() -> None:
    later = D0 + timedelta(days=3)
    with pytest.raises(ArchiveMissingError):
        _fetch(_transport(404), later)
    with pytest.raises(ArchiveError, match="HTTP 500"):
        _fetch(_transport(500), later)
    with pytest.raises(ArchiveError, match="gzip"):
        _fetch(_transport(body=b"not gzip at all"), later)
    with pytest.raises(ArchiveError, match="not a completed UTC day"):
        _fetch(_transport(body=b""), D0 + timedelta(hours=23))


# ------------------------------------------------------------------ resample
def five_minute_bars(n: int) -> list[Candle]:
    """n bars; bar i trades once at 100+i, so it opens at 100+i-1 (bar 0 at 100)."""
    a = agg([HEADER] + [row(str(i * 300 + 1), str(100 + i), "1") for i in range(n)], "100")
    return a.candles(D0 + timedelta(days=2))[:n]


def test_resample_is_exact() -> None:
    bars = five_minute_bars(12)  # one hour, prices 100..111
    (h1,) = resample(bars, Timeframe.H1, D0 + timedelta(days=1), D0)
    assert h1.open_time == D0 and h1.timeframe is Timeframe.H1
    assert (h1.open, h1.high, h1.low, h1.close) == (
        Decimal(100),
        Decimal(111),
        Decimal(100),
        Decimal(111),
    )
    assert h1.volume == Decimal(12)
    assert h1.turnover == sum(Decimal(100 + i) for i in range(12))


def test_resample_drops_partially_covered_windows() -> None:
    bars = five_minute_bars(12)
    assert resample(bars, Timeframe.H1, D0 + timedelta(minutes=30), D0) == []
    assert len(resample(bars, Timeframe.M30, D0 + timedelta(minutes=30), D0)) == 1


def test_resample_skips_windows_with_missing_bars() -> None:
    bars = five_minute_bars(24)  # two hours
    holed = bars[:5] + bars[6:]  # bar at 00:25 missing
    (h1,) = resample(holed, Timeframe.H1, D0 + timedelta(days=1), D0)
    assert h1.open_time == D0 + timedelta(hours=1)  # first hour is undetermined


def test_resample_input_validation() -> None:
    bars = five_minute_bars(3)
    with pytest.raises(ValueError, match="larger"):
        resample(bars, Timeframe.M5, D0 + timedelta(days=1), D0)
    with pytest.raises(ValueError, match="duplicate"):
        resample([bars[0], bars[0]], Timeframe.H1, D0 + timedelta(days=1), D0)
    unconfirmed = bars[0].model_copy(update={"confirmed": False})
    with pytest.raises(ValueError, match="confirmed"):
        resample([unconfirmed], Timeframe.H1, D0 + timedelta(days=1), D0)
    assert resample([], Timeframe.H1, D0, D0) == []
