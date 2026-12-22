"""The trade memory from the command line.

collect   remember the decisions of the paper account, and what became of them
study     remember the decisions of a stored backtest (the final test period stays closed)
report    good decisions and good results, refused trades, alternatives, calibration
similar   earlier setups that looked like a remembered decision, as known at that moment
show      one remembered decision with everything it was based on
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from btcbot.backtest.market import Tape
from btcbot.backtest.study import StudyError, find_signals
from btcbot.config.loader import load_config
from btcbot.contracts.memory import Alternative, DecisionKind
from btcbot.core.time import ensure_utc, utc_now
from btcbot.memory.alternatives import measure
from btcbot.memory.collect import PAPER, collect, results
from btcbot.memory.history import remember_study
from btcbot.memory.report import overview
from btcbot.memory.similar import similar
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m btcbot.memory",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect")
    s = sub.add_parser("study")
    s.add_argument("--run", help="default: the newest")
    s.add_argument("--cache", type=Path)
    s.add_argument("--jobs", type=int, default=3)
    s = sub.add_parser("report")
    s.add_argument("--strategy")
    s.add_argument("--version")
    s.add_argument("--at", help="ISO-8601 time; default: now")
    for name in ("similar", "show"):
        sub.add_parser(name).add_argument("record")
    a = p.parse_args(argv)

    cfg = load_config().config
    conn = connect(a.db)
    memory = MemoryRepository(conn)
    try:
        if a.cmd == "collect":
            now = utc_now()
            new = {"decisions": collect(conn, memory, cfg), "results": results(conn, memory)}
            mine = [r for r in memory.records(now) if r.source == PAPER]
            more = measure(mine, memory.has, Tape(MarketRepository(conn), cfg, now), cfg)
            _dump({**new, "alternatives": sum(memory.add_outcome(o) for o in more)})
        elif a.cmd == "study":
            runs = BacktestRepository(conn)
            newest = runs.run_ids(1)
            run = runs.run(a.run or (newest[0][0] if newest else ""))
            if run is None:
                raise SystemExit("no such run")
            found = find_signals(
                a.db, cfg, run.symbols, run.period_start, run.period_end,
                neighbours=False, cache=a.cache, jobs=a.jobs, say=_say,
            )  # fmt: skip
            _dump(remember_study(conn, cfg, run, found.ideas, _say))
        elif a.cmd == "report":
            at = ensure_utc(datetime.fromisoformat(a.at)) if a.at else utc_now()
            _dump(overview(memory, cfg, at, a.strategy, a.version))
        else:
            r = memory.record(a.record)
            if r is None:
                raise SystemExit("no such decision")
            if a.cmd == "show":
                _dump(
                    {
                        **r.model_dump(mode="json", exclude={"facts"}),
                        "facts": {f.name: {"as_of": f.as_of, "value": f.value()} for f in r.facts},
                        "what_followed": sorted(memory.has(r.record_id)),
                    }
                )
                return 0
            if r.kind is DecisionKind.NO_TRADE or r.features.regime is None:
                raise SystemExit("only a concrete trade in a known regime can be compared")
            assert r.strategy_id is not None
            assert r.strategy_version is not None
            assert r.direction is not None
            found_ = similar(
                r.features,
                r.features.regime,
                (r.strategy_id, r.strategy_version),
                r.direction,
                r.as_of,
                memory.records(r.as_of, r.strategy_id),
                memory.outcomes(r.as_of, Alternative.AS_SIGNALLED),
                cfg,
            )
            _dump(found_.model_dump(mode="json"))
        return 0
    except StudyError as e:
        raise SystemExit(str(e)) from e
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
