"""Phase 10: monthly candles, the fast archive reader and funding."""

from __future__ import annotations

import asyncio
import gzip
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import numpy as np
import pytest

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import FundingRate
from btcbot.data import __main__ as cli
from btcbot.data.archive import ArchiveError, TradeAggregator, fetch_trades, parse_ts_ms
from btcbot.data.ingest import backfill_archive, backfill_funding, backfill_monthly
from btcbot.data.monthly import fetch_month, month_url, parse_month
from btcbot.data.resample import resample
from btcbot.quant.indicators import vwap
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository

NOW = datetime(2026, 12, 22, tzinfo=UTC)
SYM = "BTCUSDT"
M5 = timedelta(minutes=5)


def month_text(first: datetime, n: int, skip: tuple[int, ...] = ()) -> str:
    """Like the export: local time UTC+3, no turnover."""
    lines = []
    for i in range(n):
        if i not in skip:
            t = first + i * M5
            lines.append(f"{t:%Y.%m.%d %H:%M},{100 + i % 7},{110 + i % 7},90,{101 + i % 7},1.5")
    return "\n".join(lines) + "\n"


def client(files: dict[str, bytes]) -> httpx2.AsyncClient:
    def handler(r: httpx2.Request) -> httpx2.Response:
        body = files.get(str(r.url))
        return httpx2.Response(200, content=body) if body is not None else httpx2.Response(404)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def test_monthly_times_are_three_hours_ahead() -> None:
    a, b = parse_month(SYM, month_text(datetime(2024, 6, 1, tzinfo=UTC), 2), NOW)
    assert a.open_time == datetime(2024, 5, 31, 21, tzinfo=UTC)
    assert b.open_time == a.open_time + M5
    got = [float(x) for x in (a.open, a.high, a.low, a.close, a.volume)]
    assert got == [100, 110, 90, 101, 1.5]
    assert a.source == "bybit.monthly" and a.turnover is None and a.confirmed


@pytest.mark.parametrize(
    "line",
    ["2024.06.01 00:00,1,2,1", "2024-06-01 00:00,1,2,1,1,1", "2024.06.01 00:00,x,2,1,1,1",
     "2024.06.01 00:00,5,2,1,1,1", "2024.06.01 00:00,1,2,1,1,1\n2024.06.01 00:00,1,3,1,1,1"],
)  # fmt: skip
def test_an_unreadable_month_is_refused(line: str) -> None:
    with pytest.raises(ArchiveError):
        parse_month(SYM, line, NOW)


def test_monthly_download() -> None:
    url = month_url("https://public.bybit.com/", SYM, date(2024, 2, 1))
    assert url.endswith(
        "/kline_for_metatrader4/BTCUSDT/2024/BTCUSDT_5_2024-02-01_2024-02-29.csv.gz"
    )
    body = gzip.compress(month_text(datetime(2024, 2, 1, tzinfo=UTC), 3).encode())

    async def get(files: dict[str, bytes], day: int = 1, now: datetime = NOW) -> Any:
        async with client(files) as c:
            return await fetch_month(c, "https://public.bybit.com", SYM, date(2024, 2, day), now)

    assert len(asyncio.run(get({url: body}))) == 2  # the last one may be unfinished
    for files, now in (
        ({}, NOW),
        ({url: b"no gzip"}, NOW),
        ({url: body}, datetime(2024, 1, 31, 21, 2, tzinfo=UTC)),
    ):
        with pytest.raises(ArchiveError):
            asyncio.run(get(files, now=now))
    with pytest.raises(ValueError, match="day 1"):
        asyncio.run(get({url: body}, day=2))


def test_months_become_bars_of_every_length_and_gaps_stay_gaps() -> None:
    base = "https://public.bybit.com"
    jan, feb = date(2023, 1, 1), date(2023, 2, 1)
    texts = {
        jan: month_text(datetime(2023, 1, 1, tzinfo=UTC), 31 * 288),
        feb: month_text(datetime(2023, 2, 1, tzinfo=UTC), 100, (50,)),
    }
    # A file ends with the first bar of the next month, and that bar can be unfinished.
    texts[jan] += "2023.02.01 00:00,100,101,100,100.5,0.1"
    files = {month_url(base, SYM, k): gzip.compress(v.encode()) for k, v in texts.items()}
    repo = MarketRepository(connect(":memory:"))

    async def go() -> Any:
        async with client(files) as c:
            return await backfill_monthly(
                c, base, repo, SYM, [feb, jan, date(2023, 3, 1)],
                [Timeframe.M5, Timeframe.H1, Timeframe.D1], lambda: NOW,
            )  # fmt: skip

    reports = asyncio.run(go())
    assert [(r.month.month, r.status) for r in reports] == [
        (1, "ok"), (2, "incomplete"), (3, "missing")]  # fmt: skip
    assert len(repo.get_candles(SYM, Timeframe.M5)) == 31 * 288 + 98
    assert all(r.ingest.conflicts == 0 for r in reports)
    hours = {c.open_time: c for c in repo.get_candles(SYM, Timeframe.H1)}
    turn = datetime(2023, 1, 31, 21, tzinfo=UTC)  # the change of file
    assert turn - timedelta(hours=1) in hours and turn in hours
    assert turn + timedelta(hours=4) not in hours  # bar 50 is missing
    assert hours[turn].turnover is None
    # A day needs all its bars, so the day of the change of file exists as well.
    days = [c.open_time.date() for c in repo.get_candles(SYM, Timeframe.D1)]
    assert days == [date(2023, 1, d) for d in range(1, 32)]


def test_the_trade_archive_goes_before_the_monthly_file() -> None:
    repo = MarketRepository(connect(":memory:"))
    m = parse_month(SYM, month_text(datetime(2024, 6, 1, tzinfo=UTC), 2), NOW)
    better = m[0].model_copy(update={"source": "bybit.archive", "turnover": Decimal(150)})
    repo.upsert_candles(m)
    repo.upsert_candles([better])
    got = repo.get_candles(SYM, Timeframe.M5)
    assert [c.source for c in got] == ["bybit.archive", "bybit.monthly"]
    assert got[1].turnover is None


def test_unknown_turnover_is_never_a_number() -> None:
    m = parse_month(SYM, month_text(datetime(2024, 6, 1, tzinfo=UTC), 12), NOW)
    known = [c.model_copy(update={"turnover": Decimal(5)}) for c in m]
    (all_known,) = resample(known, Timeframe.H1, NOW, NOW)
    assert all_known.turnover == 60
    (one_unknown,) = resample([*known[:5], m[5], *known[6:]], Timeframe.H1, NOW, NOW)
    assert one_unknown.turnover is None
    assert np.isnan(Bars.from_candles(m).turnover).all()
    midnight = datetime(2024, 6, 1, tzinfo=UTC)
    times = tuple(midnight + k * timedelta(hours=8) for k in range(5))
    got = vwap(times, np.array([10, np.nan, 10, 10, 10.0]), np.ones(5))
    assert got[0] == 10
    assert np.isnan(got[1:3]).all()  # until the next day starts
    assert (got[3:] == 10).all()
    with pytest.raises(ValueError):
        vwap(times[:1], np.array([np.inf]), np.ones(1))


# ------------------------------------------------------------- fast trade files
HEADER = "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,homeNotional,foreignNotional"  # noqa: E501
DAY = date(2026, 12, 18)


def lines(day: date, seed: int, n: int = 3000) -> list[str]:
    rng = np.random.default_rng(seed)
    t0 = datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()
    times = np.sort(rng.uniform(1, 86399, n))
    return [
        f"{t0 + t:.4f},{SYM},Buy,{rng.integers(1, 900) / 1000},"
        f"{100 + rng.integers(-50, 50) / 10},ZeroMinusTick,x,1,1,1"
        for t in times
    ]


def test_the_fast_reader_gives_the_same_bars() -> None:
    body = [*lines(DAY, 1), "broken", lines(DAY, 2, 1)[0].replace(SYM, "XRPUSDT")]
    columns = {k: i for i, k in enumerate(HEADER.split(","))}
    slow, fast = (TradeAggregator(SYM, DAY, Decimal(100)) for _ in range(2))
    for row in body[:-2]:
        x = row.split(",")
        slow.add(parse_ts_ms(x[0]), Decimal(x[4]), Decimal(x[3]), Decimal(x[9]))
    fast.add_rows(body[:1234], columns)
    fast.add_rows(body[1234:], columns)
    assert (fast.trades, fast.rejected) == (3000, 2)
    end = datetime(2026, 12, 20, tzinfo=UTC)
    assert fast.candles(end) == slow.candles(end)
    assert len(fast.candles(end)) == 288
    assert fast.last_price == slow.last_price


def test_reading_days_at_the_same_time_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from btcbot.data import ingest

    days = [DAY + timedelta(days=k) for k in range(3)]
    base = "https://public.bybit.com"
    files = {
        f"{base}/trading/{SYM}/{SYM}{d}.csv.gz": gzip.compress(
            "\n".join([HEADER, *lines(d, i)]).encode()
        )
        for i, d in enumerate(days)
        if i != 1
    }

    def load(jobs: int) -> tuple[Any, list[Any]]:
        conn: sqlite3.Connection = connect(":memory:")
        repo = MarketRepository(conn)

        async def go() -> Any:
            async with client(files) as c:
                return await backfill_archive(
                    c, base, repo, SYM, days, [Timeframe.M5, Timeframe.H1], lambda: NOW, jobs=jobs
                )

        reports = asyncio.run(go())
        rows = [tuple(r) for r in conn.execute("SELECT * FROM candles ORDER BY 1,2,3,4")]
        return [(r.day, r.status, r.trades, r.carry_in_source) for r in reports], rows

    # The worker processes cannot see a mock, so they are replaced by direct calls.
    from concurrent.futures import ThreadPoolExecutor

    def alone(url: str, symbol: str, day: date, now: datetime) -> Any:
        async def go() -> Any:
            async with client(files) as c:
                return await fetch_trades(c, url, symbol, day, now)

        return asyncio.run(go())

    monkeypatch.setattr(
        ingest,
        "ProcessPoolExecutor",
        lambda max_workers, mp_context: ThreadPoolExecutor(max_workers),
    )
    monkeypatch.setattr(ingest, "fetch_trades_alone", alone)
    one, three = load(1), load(3)
    assert one == three
    assert [x[1] for x in one[0]] == ["ok", "missing", "ok"]


# -------------------------------------------------------------------- funding
def test_funding_backfill_stores_what_the_source_gives() -> None:
    rates = [
        FundingRate(
            symbol=SYM,
            source="bybit.rest",
            source_ts=NOW,
            ingest_ts=NOW,
            funding_rate=Decimal("0.0001") * k,
            funding_time=NOW - k * timedelta(hours=8),
        )
        for k in range(1, 4)
    ]

    class Rest:
        async def funding_history(self, symbol: str, a: datetime, b: datetime) -> list[FundingRate]:
            return [r for r in rates if a <= r.funding_time < b]

    repo = MarketRepository(connect(":memory:"))
    rest: Any = Rest()
    start = NOW - timedelta(days=30)
    assert asyncio.run(backfill_funding(rest, repo, SYM, start, NOW)) == (3, 3)
    assert asyncio.run(backfill_funding(rest, repo, SYM, start, NOW)) == (3, 0)
    assert repo.funding_rates(SYM) == {r.funding_time: r.funding_rate for r in rates}


def test_the_months_of_a_range() -> None:
    assert cli._months("2023-11", "2024-02") == [
        date(2023, 11, 1), date(2023, 12, 1), date(2024, 1, 1), date(2024, 2, 1)]  # fmt: skip
