"""Market data CLI: ``python -m btcbot.data <command>``.

probe              check REST / WebSocket / archive reachability
discover           fetch Bybit linear instruments (REST) and store them
backfill-archive   build candles from public trade archives
backfill-monthly   candles from the monthly kline export (2020 to 2025-01)
backfill-rest      fetch klines via REST
backfill-funding   fetch funding rates via REST
live               run the live WebSocket service for N seconds
quality            show recent data-quality events
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from datetime import date, timedelta
from typing import Any

import httpx2

from btcbot.config import load_config
from btcbot.config.models import DataConfig
from btcbot.contracts.common import Timeframe
from btcbot.core.time import utc_now
from btcbot.data.ingest import (
    backfill_archive,
    backfill_funding,
    backfill_monthly,
    backfill_rest,
    discover_instruments,
    rest_failure_event,
)
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.data.rest_client import BybitRestClient, RestError
from btcbot.data.ws_client import default_connector
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _rest(cfg: DataConfig) -> BybitRestClient:
    return BybitRestClient(
        cfg.rest_base_url,
        rate_per_second=float(cfg.rest_max_requests_per_second),
        timeout_seconds=float(cfg.rest_timeout_seconds),
        max_retries=int(cfg.rest_max_retries),
    )


def _tfs(raw: str) -> list[Timeframe]:
    return [Timeframe(x.strip()) for x in raw.split(",") if x.strip()]


async def cmd_probe(cfg: DataConfig, _: argparse.Namespace) -> int:
    out: dict[str, Any] = {}
    async with _rest(cfg) as rest:
        try:
            t = await rest.server_time()
            out["rest"] = {"ok": True, "server_time": t, "skew_s": (utc_now() - t).total_seconds()}
        except RestError as exc:
            out["rest"] = {"ok": False, "error": str(exc)[:200]}
    try:
        conn = await default_connector(cfg.ws_public_url)
        await conn.send(json.dumps({"op": "subscribe", "args": ["tickers.BTCUSDT"]}))
        first = await asyncio.wait_for(conn.recv(), 15)
        await conn.close()
        out["ws"] = {"ok": True, "first_message": str(first)[:120]}
    except Exception as exc:  # report any failure verbatim
        out["ws"] = {"ok": False, "error": repr(exc)[:200]}
    async with httpx2.AsyncClient(timeout=20) as http:
        r = await http.get(f"{cfg.archive_base_url}/trading/BTCUSDT/")
        out["archive"] = {"ok": r.status_code == 200, "status": r.status_code}
    _print(out)
    return 0 if out["ws"]["ok"] else 1


async def cmd_discover(cfg: DataConfig, repo: MarketRepository, _: argparse.Namespace) -> int:
    async with _rest(cfg) as rest:
        try:
            rep = await discover_instruments(rest, repo)
        except RestError as exc:
            repo.record_quality_events([rest_failure_event(exc, "discover")])
            _print({"ok": False, "error": str(exc)[:300], "recorded": "quality event"})
            return 2
    _print(
        {
            "ok": True,
            "total": rep.total,
            "trading": len(rep.trading),
            "unreadable": rep.unreadable,
            "new": rep.new_symbols[:50],
            "metadata_changes": [e.details for e in rep.changed],
        }
    )
    return 0


async def cmd_backfill_archive(
    cfg: DataConfig, repo: MarketRepository, a: argparse.Namespace
) -> int:
    end = date.fromisoformat(a.end) if a.end else (utc_now() - timedelta(days=1)).date()
    days = [end - timedelta(days=i) for i in range(a.days)][::-1]

    def progress(r: Any) -> None:
        print(
            f"{r.day} {r.status} trades={r.trades} carry_in={r.carry_in_source} "
            f"skipped={r.undetermined_bars} inserted={r.ingest.inserted} "
            f"dup={r.ingest.duplicates} conflicts={r.ingest.conflicts} {r.error or ''}",
            file=sys.stderr,
        )

    async with httpx2.AsyncClient(timeout=120) as http:
        reports = await backfill_archive(
            http,
            cfg.archive_base_url,
            repo,
            a.symbol,
            days,
            _tfs(a.timeframes),
            on_day=progress,
            jobs=a.jobs,
        )
    _print(
        {
            "days": len(reports),
            "ok": sum(r.status == "ok" for r in reports),
            "inserted": sum(r.ingest.inserted for r in reports),
            "duplicates": sum(r.ingest.duplicates for r in reports),
            "conflicts": sum(r.ingest.conflicts for r in reports),
            "undetermined_bars_skipped": sum(r.undetermined_bars for r in reports),
            "quality_events": sum(len(r.ingest.events) for r in reports),
        }
    )
    return 0 if all(r.status == "ok" for r in reports) else 1


def _months(first: str, last: str) -> list[date]:
    a, b = date.fromisoformat(f"{first}-01"), date.fromisoformat(f"{last}-01")
    n = (b.year - a.year) * 12 + b.month - a.month
    count = [a.month - 1 + i for i in range(n + 1)]
    return [date(a.year + m // 12, m % 12 + 1, 1) for m in count]


async def cmd_backfill_monthly(
    cfg: DataConfig, repo: MarketRepository, a: argparse.Namespace
) -> int:
    async with httpx2.AsyncClient(timeout=120) as http:
        reports = await backfill_monthly(
            http, cfg.archive_base_url, repo, a.symbol, _months(a.start, a.end), _tfs(a.timeframes)
        )
    _print(
        {
            "months": len(reports),
            "ok": sum(r.status == "ok" for r in reports),
            "bars": sum(r.bars for r in reports),
            "conflicts": sum(r.ingest.conflicts for r in reports),
            "not_ok": {
                f"{r.month:%Y-%m}": r.error or f"{r.bars} bars" for r in reports if r.status != "ok"
            },
            "note": "fill incomplete months with backfill-archive",
        }
    )
    return 0 if all(r.status == "ok" for r in reports) else 1


async def cmd_backfill_funding(
    cfg: DataConfig, repo: MarketRepository, a: argparse.Namespace
) -> int:
    end = utc_now()
    async with _rest(cfg) as rest:
        try:
            got, new = await backfill_funding(
                rest, repo, a.symbol, end - timedelta(days=a.days), end
            )
        except RestError as exc:
            repo.record_quality_events(
                [rest_failure_event(exc, "backfill-funding", symbol=a.symbol)]
            )
            _print({"ok": False, "error": str(exc)[:300], "recorded": "quality event"})
            return 2
    _print({"ok": True, "rates": got, "new": new})
    return 0


async def cmd_backfill_rest(cfg: DataConfig, repo: MarketRepository, a: argparse.Namespace) -> int:
    end = utc_now()
    async with _rest(cfg) as rest:
        try:
            rep = await backfill_rest(
                rest, repo, a.symbol, Timeframe(a.timeframe), end - timedelta(days=a.days), end
            )
        except RestError as exc:
            event = rest_failure_event(exc, "backfill-rest", symbol=a.symbol)
            repo.record_quality_events([event])
            _print({"ok": False, "error": str(exc)[:300], "recorded": "quality event"})
            return 2
    _print({"ok": True, "inserted": rep.inserted, "duplicates": rep.duplicates})
    return 0


async def cmd_live(cfg: DataConfig, repo: MarketRepository, a: argparse.Namespace) -> int:
    topics = build_topics(a.symbols.split(","), _tfs(a.timeframes), a.depth or None)
    live = LiveMarketData(cfg, repo, topics)
    stop = asyncio.Event()
    task = asyncio.create_task(live.run(stop))
    started = utc_now()
    timeline = []
    forced = False
    while (utc_now() - started).total_seconds() < a.seconds:
        await asyncio.sleep(1)
        elapsed = (utc_now() - started).total_seconds()
        if a.force_reconnect_after and not forced and elapsed >= a.force_reconnect_after:
            live.ws.force_reconnect()
            forced = True
            timeline.append({"t": round(elapsed), "action": "forced disconnect"})
        ok, stale = live.entries_allowed()
        if int(elapsed) % 5 == 0:
            timeline.append({"t": round(elapsed), "entries_allowed": ok, "stale": stale[:4]})
    stop.set()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(task, 10)
    _print(
        {
            "topics": len(topics),
            "messages": dict(live.stats.by_kind),
            "parse_errors": live.stats.parse_errors,
            "out_of_order": live.stats.out_of_order,
            "confirmed_bars_stored": live.stats.confirmed_bars_stored,
            "resyncs_requested": live.stats.resyncs_requested,
            "ws": vars(live.ws.stats),
            "tickers": {
                s: {"last_price": str(t.last_price), "source_ts": t.source_ts.isoformat()}
                for s, t in live.latest_ticker.items()
            },
            # Last snapshot, not the current book (btcbot.microstructure keeps that
            # one). Shown with its age so the two are never confused.
            "last_book_snapshot": {
                s: {
                    "best_bid": str(b.bids[0].price),
                    "best_ask": str(b.asks[0].price),
                    "source_ts": b.source_ts.isoformat(),
                    "age_seconds": round((utc_now() - b.source_ts).total_seconds(), 1),
                }
                for s, b in live.last_book_snapshot.items()
            },
            "timeline": timeline,
        }
    )
    return 0


async def cmd_quality(repo: MarketRepository, a: argparse.Namespace) -> int:
    _print([e.model_dump(mode="json", exclude_none=True) for e in repo.quality_events(a.limit)])
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.data")
    p.add_argument("--db", help="override data.db_path (e.g. :memory:)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe")
    sub.add_parser("discover")
    ba = sub.add_parser("backfill-archive")
    ba.add_argument("--symbol", default="BTCUSDT")
    ba.add_argument("--days", type=int, default=1)
    ba.add_argument("--end", help="last UTC day (default: yesterday)")
    ba.add_argument("--timeframes", default="5,15,30,60,240,D")
    ba.add_argument("--jobs", type=int, default=1, help="days read at the same time")
    bm = sub.add_parser("backfill-monthly")
    bm.add_argument("--symbol", default="BTCUSDT")
    bm.add_argument("--start", required=True, help="first month, for example 2022-01")
    bm.add_argument("--end", required=True, help="last month; the export ends in 2025-01")
    bm.add_argument("--timeframes", default="5,15,30,60,240,D")
    bf = sub.add_parser("backfill-funding")
    bf.add_argument("--symbol", default="BTCUSDT")
    bf.add_argument("--days", type=int, default=30)
    br = sub.add_parser("backfill-rest")
    br.add_argument("--symbol", default="BTCUSDT")
    br.add_argument("--timeframe", default="5")
    br.add_argument("--days", type=int, default=1)
    lv = sub.add_parser("live")
    lv.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    lv.add_argument("--timeframes", default="5")
    lv.add_argument("--depth", type=int, default=50)
    lv.add_argument("--seconds", type=int, default=60)
    lv.add_argument("--force-reconnect-after", type=int, default=0)
    q = sub.add_parser("quality")
    q.add_argument("--limit", type=int, default=20)
    a = p.parse_args(argv)

    cfg = load_config().config.data
    if a.cmd == "probe":
        return asyncio.run(cmd_probe(cfg, a))
    repo = MarketRepository(connect(a.db or cfg.db_path))
    handlers = {
        "discover": cmd_discover,
        "backfill-archive": cmd_backfill_archive,
        "backfill-monthly": cmd_backfill_monthly,
        "backfill-rest": cmd_backfill_rest,
        "backfill-funding": cmd_backfill_funding,
        "live": cmd_live,
    }
    if a.cmd == "quality":
        return asyncio.run(cmd_quality(repo, a))
    return asyncio.run(handlers[a.cmd](cfg, repo, a))


if __name__ == "__main__":
    sys.exit(main())
