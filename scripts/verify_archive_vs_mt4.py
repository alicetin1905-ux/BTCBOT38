"""Cross-check archive-built candles against Bybit's own MetaTrader-4 kline export.

Runs the production path (``backfill_archive`` into an in-memory database:
previous day + target day, so the first bar's open is carried in), resamples
to 1h and compares every field with ``public.bybit.com/kline_for_metatrader4``.

Facts about the MT4 export, established empirically (DECISION_LOG D-019):
timestamps are UTC+3, and it follows Bybit's kline convention (open = previous
close). It ends in 2024-11, so only days up to then can be checked.

Usage: uv run python scripts/verify_archive_vs_mt4.py [--symbol BTCUSDT] [--day 2024-11-01]
Exit code 0 only if every hour matches exactly on open, high, low, close and volume.
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import gzip
import json
import sys
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import httpx2

from btcbot.contracts.common import Timeframe
from btcbot.data.ingest import backfill_archive
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository

BASE = "https://public.bybit.com"
MT4_OFFSET = timedelta(hours=3)


def mt4_url(symbol: str, day: date) -> str:
    last = calendar.monthrange(day.year, day.month)[1]
    first, end = day.replace(day=1), day.replace(day=last)
    return (
        f"{BASE}/kline_for_metatrader4/{symbol}/{day.year}/"
        f"{symbol}_60_{first.isoformat()}_{end.isoformat()}.csv.gz"
    )


async def main(symbol: str, day: date) -> int:
    repo = MarketRepository(connect(":memory:"))
    async with httpx2.AsyncClient(timeout=180) as http:
        reports = await backfill_archive(
            http, BASE, repo, symbol, [day - timedelta(days=1), day], [Timeframe.H1]
        )
        mt4 = await http.get(mt4_url(symbol, day))
    if mt4.status_code != 200:
        print(f"MT4 file unavailable: HTTP {mt4.status_code}", file=sys.stderr)
        return 2
    ref: dict[datetime, tuple[Decimal, ...]] = {}
    for line in gzip.decompress(mt4.content).decode().splitlines():
        ts, o, h, lo, cl, v = line.split(",")
        local = datetime.strptime(ts, "%Y.%m.%d %H:%M").replace(tzinfo=UTC)
        ref[local - MT4_OFFSET] = tuple(Decimal(x) for x in (o, h, lo, cl, v))

    start = datetime.combine(day, time(0), tzinfo=UTC)
    ours = repo.get_candles(symbol, Timeframe.H1, start, start + timedelta(days=1))
    fields = ("open", "high", "low", "close", "volume")
    exact = {f: 0 for f in fields}
    mismatches: list[dict[str, object]] = []
    for c in ours:
        r = ref.get(c.open_time)
        if r is None:
            mismatches.append({"hour": c.open_time.isoformat(), "error": "not in MT4 file"})
            continue
        mine = (c.open, c.high, c.low, c.close, c.volume)
        for f, a, b in zip(fields, mine, r, strict=True):
            if a == b:
                exact[f] += 1
            else:
                mismatches.append({"hour": c.open_time.isoformat(), f: [str(a), str(b)]})
    out = {
        "symbol": symbol,
        "day": day.isoformat(),
        "trades": sum(r.trades for r in reports),
        "carry_in_source": reports[-1].carry_in_source,
        "hours_compared": len(ours),
        "exact_matches_by_field": exact,
        "mismatches": mismatches[:20],
    }
    print(json.dumps(out, indent=2))
    return 0 if len(ours) == 24 and not mismatches else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--day", default="2024-11-01")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.symbol, date.fromisoformat(a.day))))
