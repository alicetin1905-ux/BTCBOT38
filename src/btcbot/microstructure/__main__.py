"""Microstructure CLI: ``python -m btcbot.microstructure <command>``.

live     follow the public streams for N seconds; optionally record them, then
         check that a replay reproduces every live assessment
replay   assessments from a recording (nothing else provides historical books)

Public market data only. Output is JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.core.time import ensure_utc, utc_now
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.microstructure.recording import Recorder, Replay, replay_at
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository

Result = tuple[MicrostructureAssessment, LiveStress]


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def largest_notional(cfg: AppConfig) -> Decimal:
    """The largest position the configured risk limits could ever allow."""
    r = cfg.risk
    return cfg.account.starting_balance * r.max_margin_per_trade_pct / 100 * r.max_leverage


def _ask(symbols: Sequence[str], notional: Decimal) -> Any:
    def ask(engine: MicrostructureEngine, t: datetime) -> list[Result]:
        return [(engine.assess(s, t, notional), engine.stress(s, t)) for s in symbols]

    return ask


def _summary(results: Sequence[list[Result]], symbols: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for i, s in enumerate(symbols):
        rows = [r[i][0] for r in results]
        out[s] = {
            "states": dict(Counter(a.state.value for a in rows)),
            "reject_recommended": sum(a.reject_recommended for a in rows),
            "last": rows[-1].model_dump(mode="json") if rows else None,
            "last_stress": results[-1][i][1].model_dump(mode="json") if rows else None,
        }
    return out


async def cmd_live(cfg: AppConfig, a: argparse.Namespace) -> int:
    symbols = a.symbols.split(",")
    micro = cfg.microstructure
    topics = build_topics(symbols, [], micro.orderbook_depth, liquidations=True)
    engine = MicrostructureEngine(micro, cfg.data, symbols)
    path = Path(a.record) if a.record else None
    recorder = Recorder(path, topics) if path else None
    ask, times, results = _ask(symbols, a.notional), [], []
    top = Counter[str]()
    conn = connect(a.db)
    try:
        repo = MarketRepository(conn)
        live = LiveMarketData(cfg.data, repo, topics, observer=engine, tap=recorder)
        stop = asyncio.Event()
        task = asyncio.create_task(live.run(stop))
        start, forced = utc_now(), False
        while (elapsed := (utc_now() - start).total_seconds()) < a.seconds:
            await asyncio.sleep(1)
            if live.ws.stats.subscribe_failures:
                # Which topic failed is in the quality events; treat none as available.
                engine.liquidation_symbols = frozenset()
            if a.force_reconnect_after and not forced and elapsed >= a.force_reconnect_after:
                live.ws.force_reconnect()
                forced = True
            now = utc_now()
            times.append(now)
            results.append(ask(engine, now))
            _compare_top(live, engine, symbols, now, top)
        stop.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 10)
    finally:
        conn.close()
        if recorder:
            recorder.close()
    report = {
        "seconds": a.seconds,
        "messages": dict(live.stats.by_kind),
        "parse_errors": live.stats.parse_errors,
        "out_of_order": live.stats.out_of_order,
        "book_desyncs": live.stats.book_desyncs,
        "ws": vars(live.ws.stats),
        "best_price_vs_ticker_stream": dict(top),
        "symbols": _summary(results, symbols),
    }
    if path and recorder:
        again = replay_at(path, micro, cfg.data, times, ask)
        report["recording"] = {
            "file": str(path),
            "bytes": path.stat().st_size,
            "messages": recorder.messages,
            "assessments": len(times) * len(symbols),
            "replay_mismatches": sum(
                x != y
                for r, q in zip(results, again, strict=True)
                for x, y in zip(r, q, strict=True)
            ),
        }
    _dump(report)
    return 0


def _compare_top(
    live: LiveMarketData,
    engine: MicrostructureEngine,
    symbols: Sequence[str],
    now: datetime,
    top: Counter[str],
) -> None:
    """The ticker stream is an independent source of the best prices. The two are
    not stamped alike, so a short lead or lag shows up as 'differs'."""
    for s in symbols:
        book, ticker = engine.book(s, now)[0], live.latest_ticker.get(s)
        if book is None or ticker is None or ticker.bid1_price is None:
            top["not comparable"] += 1
            continue
        same = book.bids[0][0] == ticker.bid1_price and book.asks[0][0] == ticker.ask1_price
        top["equal" if same else "differs"] += 1


def cmd_replay(cfg: AppConfig, a: argparse.Namespace) -> int:
    symbols = a.symbols.split(",")
    path = Path(a.file)
    ask = _ask(symbols, a.notional)
    if a.at:
        t = ensure_utc(datetime.fromisoformat(a.at))
        rows = replay_at(path, cfg.microstructure, cfg.data, [t], ask)
        _dump(_summary(rows, symbols))
        return 0
    with contextlib.closing(Replay(path, cfg.microstructure, cfg.data)) as rp:
        begin = rp.step()
        if begin is None:
            raise SystemExit("the recording contains no messages")
        t, results = begin, []
        step = timedelta(seconds=a.step)
        while rp.advance(t):
            results.append(ask(rp.engine, t))
            t += step
        _dump({"from": begin, "to": rp.now, **_summary(results, symbols)})
    return 0


def main(argv: list[str] | None = None) -> int:
    cfg = load_config().config
    p = argparse.ArgumentParser(prog="python -m btcbot.microstructure", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    live = sub.add_parser("live")
    live.add_argument("--seconds", type=int, default=90)
    live.add_argument("--db", default=":memory:", help="where data-quality events are stored")
    live.add_argument("--record", help="new file for the raw messages (.jsonl.gz)")
    live.add_argument("--force-reconnect-after", type=int, default=0)
    rep = sub.add_parser("replay")
    rep.add_argument("--file", required=True)
    rep.add_argument("--at", help="ISO time with offset; default: the whole recording")
    rep.add_argument("--step", type=float, default=1.0, help="seconds between assessments")
    for q in (live, rep):
        q.add_argument("--symbols", default="BTCUSDT")
        q.add_argument("--notional", type=Decimal, default=largest_notional(cfg))
    a = p.parse_args(argv)
    if a.cmd == "live":
        return asyncio.run(cmd_live(cfg, a))
    return cmd_replay(cfg, a)


if __name__ == "__main__":
    sys.exit(main())
