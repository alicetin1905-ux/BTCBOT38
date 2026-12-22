"""Backtests from the command line. Only simulated accounts exist here.

audit     stored history per coin: period, gaps and sources
run       complete study: signals, accounts, validation; stores the run and writes the report
leakage   recalculate moments and trades without later candles: nothing may change
holdout   the final test of one strategy: once per version, after all other stages passed
record    hand the verdicts of a run to the strategy register (a failed stage rejects)
report    write the report of a stored run again
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from btcbot.backtest.recording import record
from btcbot.backtest.report import html, write_csv
from btcbot.backtest.study import PORTFOLIO, StudyError, coverage, final_test, leakage, run_study
from btcbot.config.loader import load_config
from btcbot.contracts.research import BacktestRun
from btcbot.core.time import ensure_utc, utc_now
from btcbot.storage.backtest_repo import BacktestRepository, HoldoutUsedError
from btcbot.storage.db import connect
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _time(raw: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw))


def _stored(repo: BacktestRepository, run_id: str | None) -> BacktestRun:
    newest = repo.run_ids(1)
    run = repo.run(run_id or (newest[0][0] if newest else ""))
    if run is None:
        raise SystemExit("no such run")
    return run


def write(repo: BacktestRepository, run: BacktestRun, folder: Path) -> list[Path]:
    accounts = [*(s.strategy_id for s in run.strategies), PORTFOLIO]
    curves = {k: repo.curve(run.run_id, k) for k in accounts}
    uses = [
        u
        for s in run.strategies
        if (u := repo.holdout(s.strategy_id, s.strategy_version, s.parameter_hash)) is not None
        and u.run_id == run.run_id
    ]
    files = write_csv(
        folder, run.run_id, {k: repo.journal(run.run_id, k) for k in accounts}, curves
    )
    page = folder / f"{run.run_id}.html"
    page.write_text(html(run, curves, uses), encoding="utf-8")
    return [page, *files]


def summary(run: BacktestRun) -> dict[str, Any]:
    def short(r: Any) -> dict[str, Any]:
        return {
            "trades": r.total_trades,
            "average_r": r.expectancy_r,
            "interval": [r.expectancy_low, r.expectancy_high],
            "net_usdt": round(r.net_pnl, 2),
            "max_drawdown_pct": round(r.max_drawdown_pct, 1),
            "profit_factor": r.profit_factor,
        }

    return {
        "run_id": run.run_id,
        "period": [run.period_start, run.period_end],
        "final_test_period": [run.period_end, run.data_end],
        "errors": run.errors,
        "strategies": {
            s.strategy_id: {
                **short(s.standard),
                "verdicts": {v.stage.value: f"{v.outcome.value}: {v.reason}" for v in s.verdicts},
            }
            for s in run.strategies
        },
        "portfolio": short(run.portfolio),
        "limitations": run.limitations,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m btcbot.backtest",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", required=True)
    p.add_argument("--jobs", type=int, default=3, help="processes at the same time")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("audit", "run", "leakage"):
        s = sub.add_parser(name)
        s.add_argument("--symbols", nargs="+", required=True)
        s.add_argument("--start", required=True, help="ISO-8601 time of the first decision")
        s.add_argument("--end", required=True, help="ISO-8601 time; the final test ends here")
        if name == "run":
            s.add_argument("--cache", type=Path, help="keep signals here, to continue later")
        if name == "leakage":
            s.add_argument("--moments", type=int, default=12)
    s = sub.add_parser("holdout")
    s.add_argument("strategy", choices=[c.id for c in STRATEGIES])
    for name in ("record", "report"):
        sub.add_parser(name)
    for name in ("holdout", "record", "report"):
        sub.choices[name].add_argument("--run", help="default: the newest")
    for name in ("run", "report", "holdout"):
        sub.choices[name].add_argument("--out", type=Path, default=Path("data/reports"))
    a = p.parse_args(argv)
    if not 1 <= a.jobs <= 64:
        raise SystemExit("--jobs must be 1-64")

    cfg = load_config().config
    conn = connect(a.db)
    try:
        repo = BacktestRepository(conn)
        if a.cmd == "audit":
            start, end = _time(a.start), _time(a.end)
            _dump({s: coverage(conn, s, start, end).model_dump(mode="json") for s in a.symbols})
            return 0
        if a.cmd == "leakage":
            found = leakage(a.db, cfg, a.symbols, _time(a.start), _time(a.end), a.moments, a.jobs)
            _dump(found)
            return 0 if found["passed"] else 1
        if a.cmd == "run":
            run, journals, curves = run_study(
                a.db,
                cfg,
                a.symbols,
                _time(a.start),
                _time(a.end),
                cache=a.cache,
                jobs=a.jobs,
                say=_say,
            )
            new = repo.save_run(run, journals, curves, utc_now())
            files = write(repo, run, a.out)
            state = "new" if new else "identical to the stored run"
            _dump({"stored": state, "files": files, **summary(run)})
            return 0
        run = _stored(repo, a.run)
        if a.cmd == "holdout":
            use, _ = final_test(a.db, cfg, run, a.strategy, utc_now(), a.jobs, _say)
            _dump({"files": write(repo, run, a.out), **use.model_dump(mode="json")})
        elif a.cmd == "record":
            _dump(record(repo, StrategyRepository(conn), run, cfg))
        else:
            _dump({"files": write(repo, run, a.out)})
        return 0
    except (StudyError, HoldoutUsedError) as e:
        raise SystemExit(str(e)) from e
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
