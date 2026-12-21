"""BTC influence CLI over stored candles: ``python -m btcbot.btc_influence``.

assess   one assessment (symbol, direction, time)
scan     stance distribution over a period, both directions
shocks   BTC shock triggers in the stored 5M history
verify   lookahead truncation check of assessments on stored data

Read-only; output is JSON. The assessment is context only: it cannot
approve, size or lever a trade.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from btcbot.btc_influence.engine import BTC, ETH, REQUIRED, BtcInfluenceEngine, Key
from btcbot.btc_influence.shock import ShockDetector
from btcbot.config import load_config
from btcbot.contracts.common import Direction, Timeframe
from btcbot.core.time import ensure_utc
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository


def _load(db: str, symbols: list[str]) -> dict[Key, Analysis]:
    q = load_config().config.quant
    conn = connect(db)
    try:
        repo = MarketRepository(conn)
        want: list[Key] = [(BTC, tf) for tf in REQUIRED]
        want += [(s, Timeframe.H1) for s in symbols if s != BTC]
        out: dict[Key, Analysis] = {}
        for sym, tf in want:
            candles = repo.get_candles(sym, tf)
            if candles:
                out[(sym, tf)] = analyse(Bars.from_candles(candles), q)
        if (BTC, Timeframe.M5) not in out:
            raise SystemExit("no stored BTCUSDT 5M candles: run backfill-archive first")
        return out
    finally:
        conn.close()


def _engine(an: dict[Key, Analysis]) -> BtcInfluenceEngine:
    c = load_config().config
    return BtcInfluenceEngine(an, c.quant, c.regime, c.btc_influence)


def _last_close(an: dict[Key, Analysis]) -> datetime:
    b = an[(BTC, Timeframe.M5)].bars
    return b.close_time(len(b) - 1)


def _at(raw: str | None, an: dict[Key, Analysis]) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw)) if raw else _last_close(an)


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_assess(a: argparse.Namespace) -> int:
    an = _load(a.db, [a.symbol, ETH])
    x = _engine(an).assess(a.symbol, Direction(a.direction), _at(a.at, an))
    _dump(x.model_dump(mode="json"))
    return 0


def _times(an: dict[Key, Analysis], hours: int, step_minutes: int) -> list[datetime]:
    end = _last_close(an)
    n = hours * 60 // step_minutes
    return [end - timedelta(minutes=step_minutes * k) for k in range(n, -1, -1)]


def cmd_scan(a: argparse.Namespace) -> int:
    an = _load(a.db, [a.symbol, ETH])
    eng = _engine(an)
    stances: Counter[str] = Counter()
    for t in _times(an, a.hours, a.step_minutes):
        for d in (Direction.LONG, Direction.SHORT):
            x = eng.assess(a.symbol, d, t)
            key = f"{d.value} {x.stance.value}" + (" reject" if x.reject_recommended else "")
            stances[key] += 1
    _dump(
        {
            "symbol": a.symbol,
            "hours": a.hours,
            "step_minutes": a.step_minutes,
            "counts": dict(sorted(stances.items())),
        }
    )
    return 0


def cmd_shocks(a: argparse.Namespace) -> int:
    an = _load(a.db, [])
    c = load_config().config.btc_influence
    btc5 = an[(BTC, Timeframe.M5)]
    det = ShockDetector(btc5, an.get((BTC, Timeframe.H1)), c)
    triggers = [det.trigger_at(i) for i in range(len(btc5.bars))]
    found = [x for x in triggers if x is not None]
    _dump(
        {
            "bars": len(btc5.bars),
            "evaluable_bars": sum(det.evaluable(i) for i in range(len(btc5.bars))),
            "triggers": len(found),
            "rapid_move_triggers": sum(any("rapid" in f for f in x.factors) for x in found),
            "events": [
                {
                    "close": btc5.bars.close_time(x.index),
                    "move": round(x.move, 5),
                    "sigma": round(x.sigma_move, 1),
                    "factors": list(x.factors),
                }
                for x in found
            ][max(0, len(found) - a.limit) :],
        }
    )
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    an = _load(a.db, [a.symbol, ETH])
    full = _engine(an)
    q = load_config().config.quant
    times = _times(an, a.hours, max(5, a.hours * 60 // a.points // 5 * 5))
    mismatches: list[str] = []
    for t in times:
        head = {k: analyse(v.bars.upto(t), q) for k, v in an.items() if v.bars.closed_by(t)}
        eng = _engine(head)
        for d in (Direction.LONG, Direction.SHORT):
            if eng.assess(a.symbol, d, t) != full.assess(a.symbol, d, t):
                mismatches.append(f"{t.isoformat()} {d.value}")
    _dump(
        {
            "symbol": a.symbol,
            "points": len(times),
            "assessments": 2 * len(times),
            "mismatches": mismatches,
        }
    )
    return 1 if mismatches else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.btc_influence", description=__doc__)
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("assess")
    s.add_argument("--symbol", default="ETHUSDT")
    s.add_argument("--direction", choices=["LONG", "SHORT"], default="LONG")
    s.add_argument("--at", help="ISO-8601 time with offset (default: last BTC 5M close)")
    s = sub.add_parser("scan")
    s.add_argument("--symbol", default="ETHUSDT")
    s.add_argument("--hours", type=int, default=24 * 7)
    s.add_argument("--step-minutes", type=int, default=60)
    s = sub.add_parser("shocks")
    s.add_argument("--limit", type=int, default=20)
    s = sub.add_parser("verify")
    s.add_argument("--symbol", default="ETHUSDT")
    s.add_argument("--hours", type=int, default=24 * 14)
    s.add_argument("--points", type=int, default=20)
    a = p.parse_args(argv)
    return {"assess": cmd_assess, "scan": cmd_scan, "shocks": cmd_shocks, "verify": cmd_verify}[
        a.cmd
    ](a)


if __name__ == "__main__":
    sys.exit(main())
