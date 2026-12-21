"""Analysis CLI over stored candles: ``python -m btcbot.regime <command>``.

Lives in the regime package because it combines quant (layer 5) and the
regime classifier (layer 6); a lower layer may not import a higher one.

analyse   point-in-time analysis of one symbol/timeframe (latest bar or --at)
verify    lookahead truncation check and determinism on stored candles

Read-only: it never writes market data. Output is JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime
from typing import Any

from btcbot.config import load_config
from btcbot.contracts.common import Timeframe
from btcbot.core.time import ensure_utc
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.regime.classifier import classify
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository


def _load(args: argparse.Namespace) -> Bars:
    conn = connect(args.db)
    try:
        candles = MarketRepository(conn).get_candles(args.symbol, Timeframe(args.timeframe))
    finally:
        conn.close()
    if not candles:
        raise SystemExit(f"no stored candles for {args.symbol} {args.timeframe}")
    return Bars.from_candles(candles)


def _report(a: Analysis, t: datetime) -> dict[str, Any]:
    snap = a.as_of(t)
    if snap is None:
        return {"as_of": t, "error": "no closed bar at this time"}
    cfg = load_config().config
    reg = classify(a, snap.index, cfg.regime)
    ms = a.market_structure(t)
    return {
        "as_of": t,
        "bar_open_time": snap.bar_open_time,
        "bars_since_gap": snap.in_segment_bars,
        "close": float(a.bars.close[snap.index]),
        "trend": snap.trend.value,
        "regime": (
            {
                "primary": reg.regime.primary.value,
                "secondary": [x.value for x in reg.regime.secondary],
                "reasons": list(reg.regime.reasons),
            }
            if reg.regime
            else {"unavailable": list(reg.reasons)}
        ),
        "indicators": dict(snap.indicators),
        "intraday_high": snap.intraday_high,
        "intraday_low": snap.intraday_low,
        "last_swings": [
            {"kind": s.kind.value, "price": s.price, "label": s.label, "confirmed": s.confirmed_at}
            for s in snap.swings[-6:]
        ],
        "valid_events": [
            {"type": e.type.value, "dir": e.direction.value, "level": e.level, "at": e.detected_at}
            for e in snap.events
            if e.invalidated_at is None
        ][-5:],
        "support_levels": list(ms.support_levels[:5]) if ms else [],
        "resistance_levels": list(ms.resistance_levels[:5]) if ms else [],
        "active_zones": dict(Counter(z.kind.value for z in snap.active_zones)),
        "active_liquidity": dict(Counter(z.kind.value for z in snap.active_liquidity)),
    }


def cmd_analyse(args: argparse.Namespace) -> int:
    bars = _load(args)
    a = analyse(bars, load_config().config.quant)
    t = ensure_utc(datetime.fromisoformat(args.at)) if args.at else bars.close_time(len(bars) - 1)
    out = {
        "symbol": bars.symbol,
        "timeframe": bars.timeframe.value,
        "bars": len(bars),
        "first_open": bars.open_time[0],
        "last_open": bars.open_time[-1],
        "segments": [[s.start, s.stop] for s in bars.segments],
        "totals": {
            "swings": len(a.structure.swings),
            "events": dict(Counter(e.type.value for _, e in a.structure.events)),
            "zones": dict(Counter(z.kind.value for z in a.structure.zones)),
            "liquidity": dict(Counter(z.kind.value for z in a.smc.levels)),
        },
        "snapshot": _report(a, t),
    }
    print(json.dumps(out, indent=2, default=str))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    bars = _load(args)
    qcfg, rcfg = load_config().config.quant, load_config().config.regime
    t0 = time.monotonic()
    full = analyse(bars, qcfg)
    full_secs = time.monotonic() - t0
    n = len(bars)
    step = max(1, n // args.points)
    ks = sorted({*range(1, n + 1, step), n, *(s.start + 1 for s in bars.segments)} - {0})
    mismatches: list[int] = []
    for k in ks:
        t = bars.close_time(k - 1)
        head = analyse(bars.head(k), qcfg)
        same = head.as_of(t) == full.as_of(t) and classify(head, k - 1, rcfg) == classify(
            full, k - 1, rcfg
        )
        if not same:
            mismatches.append(k)
    again = analyse(bars, qcfg)
    t_end = bars.close_time(n - 1)
    out = {
        "symbol": bars.symbol,
        "timeframe": bars.timeframe.value,
        "bars": n,
        "segments": len(bars.segments),
        "full_analysis_seconds": round(full_secs, 2),
        "truncation_points": len(ks),
        "truncation_mismatches": mismatches,
        "deterministic": again.as_of(t_end) == full.as_of(t_end),
    }
    print(json.dumps(out, indent=2, default=str))
    return 0 if not mismatches and out["deterministic"] else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.regime", description=__doc__)
    p.add_argument("--db", required=True, help="SQLite database with stored candles")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("analyse", "verify"):
        sp = sub.add_parser(name)
        sp.add_argument("--symbol", default="BTCUSDT")
        sp.add_argument("--timeframe", default="240", choices=[t.value for t in Timeframe])
        if name == "analyse":
            sp.add_argument("--at", help="ISO-8601 time with offset (default: last close)")
        else:
            sp.add_argument("--points", type=int, default=60, help="truncation points")
    args = p.parse_args(argv)
    return cmd_analyse(args) if args.cmd == "analyse" else cmd_verify(args)


if __name__ == "__main__":
    sys.exit(main())
