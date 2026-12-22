"""Historical candles from Bybit's public trade archive (public.bybit.com).

Each UTC day of trades for a symbol is one gzip CSV (BTCUSDT about 70-90 MB).
Files are streamed, decompressed and aggregated on the fly; raw trades are
never stored. Only completed UTC days are accepted.

Bars follow **Bybit's own kline convention**, verified exactly against
confirmed Bybit klines on the live WebSocket (65/65 bars, 10 symbols, all
fields; DECISION_LOG D-019):

- open  = the last traded price *before* the bar (the previous close);
- high / low include that open as well as the bar's trades;
- close = the bar's last trade, volume/turnover = sums over its trades;
- a window without trades is a flat bar at the previous close, volume 0.

The first bar of a day therefore needs the last trade price before midnight
(``carry_in``). Without it, bars up to and including the first traded window
cannot be determined; they are **skipped and counted**, never guessed.

Columns are located by header name, so an unexpected format change fails
loudly instead of being misread.
"""

from __future__ import annotations

import asyncio
import zlib
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

import httpx2

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.core.time import from_epoch_ms

REQUIRED_COLUMNS = ("timestamp", "symbol", "size", "price", "foreignNotional")
_BAR_MS = int(Timeframe.M5.duration.total_seconds() * 1000)


class ArchiveError(RuntimeError):
    pass


class ArchiveMissingError(ArchiveError):
    """No archive file exists for that symbol/day."""


def trade_file_url(base_url: str, symbol: str, day: date) -> str:
    return f"{base_url.rstrip('/')}/trading/{symbol}/{symbol}{day.isoformat()}.csv.gz"


def parse_ts_ms(raw: str) -> int:
    """'1797724800.0922' (seconds, decimal string) → 1797724800092 ms, no float."""
    sec, _, frac = raw.strip().partition(".")
    if not sec.isdigit() or (frac and not frac.isdigit()):
        raise ValueError(f"bad timestamp {raw!r}")
    return int(sec) * 1000 + int((frac + "000")[:3])


_BARS_PER_DAY = 86_400_000 // _BAR_MS


@dataclass
class _Bar:
    """Aggregate of the trades inside one window (the open is not known here)."""

    high: Decimal
    low: Decimal
    close: Decimal
    close_key: tuple[int, int]
    volume: Decimal
    turnover: Decimal


@dataclass
class TradeAggregator:
    symbol: str
    day: date
    carry_in: Decimal | None = None  # last trade price before the day, if known
    bars: dict[int, _Bar] = field(default_factory=dict)
    trades: int = 0
    rejected: int = 0
    _seq: int = 0

    @property
    def day_start_ms(self) -> int:
        return int(datetime.combine(self.day, time(0), tzinfo=UTC).timestamp() * 1000)

    def add(self, ts_ms: int, price: Decimal, size: Decimal, quote: Decimal) -> bool:
        self._seq += 1
        if not (self.day_start_ms <= ts_ms < self.day_start_ms + 86_400_000):
            self.rejected += 1
            return False
        if price <= 0 or size <= 0 or quote < 0:
            self.rejected += 1
            return False
        key = (ts_ms, self._seq)  # file order breaks timestamp ties
        bucket = ts_ms - ts_ms % _BAR_MS
        bar = self.bars.get(bucket)
        if bar is None:
            self.bars[bucket] = _Bar(price, price, price, key, size, quote)
        else:
            if key >= bar.close_key:  # file order breaks timestamp ties
                bar.close, bar.close_key = price, key
            bar.high = max(bar.high, price)
            bar.low = min(bar.low, price)
            bar.volume += size
            bar.turnover += quote
        self.trades += 1
        return True

    def add_rows(self, rows: Iterable[str], columns: Mapping[str, int]) -> None:
        """The same as ``add`` for every CSV row; a row that cannot be read is rejected.

        Archives hold millions of rows a day, so this loop avoids repeated conversions.
        """
        sym_at, ts_at = columns["symbol"], columns["timestamp"]
        size_at, price_at = columns["size"], columns["price"]
        quote_at, symbol = columns["foreignNotional"], self.symbol
        zero = Decimal(0)
        price_text, price = "", zero
        bucket_end, bar = -1, None  # the current window; -1 = none yet
        for row in rows:
            if not row:
                continue
            cols = row.split(",")
            try:
                if cols[sym_at] != symbol:
                    self.rejected += 1
                    continue
                ts_ms = parse_ts_ms(cols[ts_at])
                if cols[price_at] != price_text:
                    price, price_text = Decimal(cols[price_at]), cols[price_at]
                size, quote = Decimal(cols[size_at]), Decimal(cols[quote_at])
            except (IndexError, ValueError, InvalidOperation):
                self.rejected += 1
                price_text = ""
                continue
            if bar is None or not (
                bucket_end - _BAR_MS <= ts_ms < bucket_end
                and price > zero
                and size > zero
                and quote >= zero
            ):
                if self.add(ts_ms, price, size, quote):
                    bucket_end = ts_ms - ts_ms % _BAR_MS + _BAR_MS
                    bar = self.bars[bucket_end - _BAR_MS]
                continue
            self._seq += 1
            key = (ts_ms, self._seq)
            if key >= bar.close_key:
                bar.close, bar.close_key = price, key
            if price > bar.high:
                bar.high = price
            elif price < bar.low:
                bar.low = price
            bar.volume += size
            bar.turnover += quote
            self.trades += 1

    @property
    def last_price(self) -> Decimal | None:
        """Last trade price of the day (or the carry-in if there were no trades)."""
        if not self.bars:
            return self.carry_in
        return self.bars[max(self.bars)].close

    @property
    def undetermined_bars(self) -> int:
        """Windows whose open cannot be known because no earlier price is known."""
        if self.carry_in is not None:
            return 0
        if not self.bars:
            return _BARS_PER_DAY
        return (min(self.bars) - self.day_start_ms) // _BAR_MS + 1

    def candles(self, ingest_ts: datetime) -> list[Candle]:
        """All determinable 5M bars of the day, in Bybit's kline convention."""
        out = []
        prev = self.carry_in
        for i in range(_BARS_PER_DAY):
            bucket = self.day_start_ms + i * _BAR_MS
            b = self.bars.get(bucket)
            if prev is None:  # open unknown: skip, never guess
                if b is not None:
                    prev = b.close
                continue
            if b is None:
                o = h = lo = c = prev
                volume = turnover = Decimal(0)
            else:
                o, h, lo, c = prev, max(prev, b.high), min(prev, b.low), b.close
                volume, turnover = b.volume, b.turnover
            open_time = from_epoch_ms(bucket)
            out.append(
                Candle(
                    symbol=self.symbol,
                    source="bybit.archive",
                    source_ts=open_time + Timeframe.M5.duration,
                    ingest_ts=ingest_ts,
                    timeframe=Timeframe.M5,
                    open_time=open_time,
                    open=o,
                    high=h,
                    low=lo,
                    close=c,
                    volume=volume,
                    turnover=turnover,
                    confirmed=True,
                )
            )
            prev = c
        return out


@dataclass(frozen=True)
class ArchiveDay:
    symbol: str
    day: date
    candles: list[Candle]  # 5M bars
    trades: int
    rejected_rows: int
    compressed_bytes: int
    last_price: Decimal | None  # carry-in for the next day
    undetermined_bars: int  # leading windows skipped for lack of a carry-in


async def _lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[Sequence[str]]:
    """Complete lines, in the portions in which they arrive."""
    inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    pending = b""
    async for chunk in chunks:
        head, newline, tail = inflater.decompress(chunk).rpartition(b"\n")
        if not newline:
            pending += tail
            continue
        text = (pending + head).decode("utf-8").replace("\r", "")
        pending = tail
        yield text.split("\n")
    pending += inflater.flush()
    if pending.strip():
        yield pending.decode("utf-8").replace("\r", "").split("\n")


async def aggregate_lines(
    symbol: str,
    day: date,
    portions: AsyncIterator[Sequence[str]],
    carry_in: Decimal | None = None,
) -> TradeAggregator:
    agg = TradeAggregator(symbol, day, carry_in)
    header: dict[str, int] | None = None
    async for lines in portions:
        rows = iter(lines)
        if header is None:
            first = next((x for x in rows if x), None)
            if first is None:
                continue
            header = {name: i for i, name in enumerate(first.split(","))}
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                raise ArchiveError(f"archive format changed; missing columns {missing}")
        agg.add_rows(rows, header)
    if header is None:
        raise ArchiveError("archive file is empty")
    return agg


async def fetch_trades(
    client: httpx2.AsyncClient, base_url: str, symbol: str, day: date, now: datetime
) -> tuple[TradeAggregator, int]:
    """Download and aggregate one completed UTC day. Also returns the compressed size."""
    day_end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=UTC)
    if day_end > now:
        raise ArchiveError(f"{day} is not a completed UTC day yet")
    url = trade_file_url(base_url, symbol, day)
    size = 0
    async with client.stream("GET", url) as resp:
        if resp.status_code == 404:
            raise ArchiveMissingError(f"no archive file for {symbol} {day}")
        if resp.status_code != 200:
            raise ArchiveError(f"{url}: HTTP {resp.status_code}")

        async def counted() -> AsyncIterator[bytes]:
            nonlocal size
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                yield chunk

        try:
            agg = await aggregate_lines(symbol, day, _lines(counted()))
        except zlib.error as exc:
            raise ArchiveError(f"{url}: corrupt gzip stream: {exc}") from exc
    return agg, size


def fetch_trades_alone(
    base_url: str, symbol: str, day: date, now: datetime
) -> tuple[TradeAggregator, int]:
    """``fetch_trades`` for a worker process, with its own connection."""

    async def run() -> tuple[TradeAggregator, int]:
        async with httpx2.AsyncClient(timeout=120) as client:
            return await fetch_trades(client, base_url, symbol, day, now)

    return asyncio.run(run())


async def fetch_day(
    client: httpx2.AsyncClient,
    base_url: str,
    symbol: str,
    day: date,
    now: datetime,
    carry_in: Decimal | None = None,
) -> ArchiveDay:
    """One completed UTC day as 5M candles.

    ``carry_in`` is the last trade price before the day (see module docstring).
    """
    return finish_day(await fetch_trades(client, base_url, symbol, day, now), now, carry_in)


def finish_day(
    fetched: tuple[TradeAggregator, int], now: datetime, carry_in: Decimal | None
) -> ArchiveDay:
    agg, size = fetched
    agg.carry_in = carry_in
    return ArchiveDay(
        agg.symbol,
        agg.day,
        agg.candles(now),
        agg.trades,
        agg.rejected,
        size,
        agg.last_price,
        agg.undetermined_bars,
    )
