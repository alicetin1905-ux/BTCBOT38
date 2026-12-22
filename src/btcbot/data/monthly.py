"""5M candles from Bybit's monthly kline export (public.bybit.com/kline_for_metatrader4).

One small file per symbol and month, from 2020 until January 2025. Facts established by
comparison with the trade archive (DECISION_LOG D-020, D-094):

* timestamps are UTC+3, so a file starts and ends three hours before the UTC month;
* values follow Bybit's kline convention and equal the archive exactly, except that the
  last bar of a file can be unfinished. It is always left out: a complete file ends with
  the first bar of the next month, which the next file has as well;
* some files stop halfway. What is missing is a gap, to be filled from the trade archive;
* there is no turnover: it stays unknown.
"""

from __future__ import annotations

import gzip
import zlib
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx2

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.data.archive import ArchiveError, ArchiveMissingError

OFFSET = timedelta(hours=3)
_STEP = Timeframe.M5.duration


def month_url(base_url: str, symbol: str, first: date) -> str:
    last = first.replace(day=monthrange(first.year, first.month)[1])
    return (
        f"{base_url.rstrip('/')}/kline_for_metatrader4/{symbol}/{first.year}/"
        f"{symbol}_5_{first.isoformat()}_{last.isoformat()}.csv.gz"
    )


def parse_month(symbol: str, text: str, ingest_ts: datetime) -> list[Candle]:
    """Every line must be readable: a changed format fails instead of being misread."""
    out: dict[datetime, Candle] = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            stamp, o, h, lo, c, v = line.split(",")
            local = datetime.strptime(stamp, "%Y.%m.%d %H:%M").replace(tzinfo=UTC)
            t = local - OFFSET
            bar = Candle(
                symbol=symbol,
                source="bybit.monthly",
                source_ts=t + _STEP,
                ingest_ts=ingest_ts,
                timeframe=Timeframe.M5,
                open_time=t,
                open=Decimal(o),
                high=Decimal(h),
                low=Decimal(lo),
                close=Decimal(c),
                volume=Decimal(v),
                turnover=None,
                confirmed=True,
            )
        except (ValueError, InvalidOperation) as exc:
            raise ArchiveError(f"monthly file: line {n} cannot be read: {exc}") from exc
        if t in out and out[t] != bar:
            raise ArchiveError(f"monthly file: two different bars at {t.isoformat()}")
        out[t] = bar
    return [out[t] for t in sorted(out)]


async def fetch_month(
    client: httpx2.AsyncClient, base_url: str, symbol: str, first: date, now: datetime
) -> list[Candle]:
    """The bars of a file, without its last one."""
    if first.day != 1:
        raise ValueError("a month starts at day 1")
    url = month_url(base_url, symbol, first)
    resp = await client.get(url)
    if resp.status_code == 404:
        raise ArchiveMissingError(f"no monthly file for {symbol} {first:%Y-%m}")
    if resp.status_code != 200:
        raise ArchiveError(f"{url}: HTTP {resp.status_code}")
    try:
        text = gzip.decompress(resp.content).decode("utf-8")
    except (OSError, EOFError, zlib.error, UnicodeDecodeError) as exc:
        raise ArchiveError(f"{url}: corrupt file: {exc}") from exc
    bars = parse_month(symbol, text, now)
    if any(b.source_ts > now for b in bars):
        raise ArchiveError(f"{url}: contains bars that have not closed yet")
    return bars[:-1]
