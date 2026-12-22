"""The Strategy Challenger from the command line. It proposes and tests; a person decides.

ideas     weaknesses in a stored backtest and proposals to test
propose   store a proposal of a person, from a JSON file
test      test a proposal as a new version: complete validation, counted as an attempt
final     the final test of a candidate, once, after all other stages passed
list      every proposal and experiment, also the failed and the stopped ones

A candidate becomes active only if a person puts its settings and version in the
configuration, it passes paper trading, and that person approves it in the register.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from btcbot.backtest.recording import record
from btcbot.backtest.study import StudyError, final_test
from btcbot.challenger.experiment import ExperimentError, rebuild, run_experiment
from btcbot.challenger.weakness import AUTHOR, ideas, make_proposal
from btcbot.config.loader import load_config
from btcbot.contracts.experiments import ProposalKind
from btcbot.contracts.memory import Alternative, Lesson
from btcbot.contracts.research import BacktestRun
from btcbot.core.time import utc_now
from btcbot.memory.alternatives import lessons
from btcbot.storage.backtest_repo import BacktestRepository, HoldoutUsedError
from btcbot.storage.db import connect
from btcbot.storage.experiment_repo import ExperimentRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _base(repo: BacktestRepository, run_id: str | None) -> BacktestRun:
    """The newest run of all strategies, or the one that was asked for."""
    wanted = [run_id] if run_id else [r for r, _ in repo.run_ids(1000)]
    for r in wanted:
        run = repo.run(r)
        if run is not None and (run_id or len(run.strategies) == len(STRATEGIES)):
            return run
    raise SystemExit("no such run")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m btcbot.challenger",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ideas")
    s.add_argument("--run", help="default: the newest complete run")
    s = sub.add_parser("propose")
    s.add_argument("file", type=Path)
    s = sub.add_parser("test")
    s.add_argument("proposal")
    s.add_argument("--run", help="the run of the active version; default: the newest")
    s.add_argument("--cache", type=Path)
    s = sub.add_parser("final")
    s.add_argument("experiment")
    for name in ("test", "final"):
        sub.choices[name].add_argument("--jobs", type=int, default=3)
    sub.add_parser("list")
    a = p.parse_args(argv)

    cfg = load_config().config
    conn = connect(a.db)
    runs, store = BacktestRepository(conn), ExperimentRepository(conn)
    try:
        if a.cmd == "ideas":
            run, now = _base(runs, a.run), utc_now()
            memory = MemoryRepository(conn)
            learned: dict[str, list[Lesson]] = {}
            outcomes = {x: memory.outcomes(now, x) for x in Alternative}
            for x in run.strategies:
                records = [
                    r
                    for r in memory.records(now, x.strategy_id)
                    if r.strategy_version == x.strategy_version
                ]
                learned[x.strategy_id] = lessons(records, outcomes, cfg)
            journals = {
                x.strategy_id: runs.journal(run.run_id, x.strategy_id) for x in run.strategies
            }
            weak, found = ideas(run, journals, learned, cfg, now)
            for proposal in found:
                store.add_proposal(proposal)
            _dump(
                {
                    "run": run.run_id,
                    "weaknesses": [w.model_dump(mode="json") for w in weak],
                    "proposals": [
                        {**x.model_dump(mode="json"), "testable": x.testable} for x in found
                    ],
                }
            )
        elif a.cmd == "propose":
            raw = json.loads(a.file.read_text(encoding="utf-8"))
            if str(raw.get("author", "")).strip().casefold() in ("", AUTHOR):
                raise SystemExit("give the name of the person who proposes this as author")
            try:
                proposal = make_proposal(
                    at=utc_now(), kind=ProposalKind(raw.pop("kind")), **raw
                )  # fmt: skip
            except (TypeError, ValueError, KeyError) as e:
                raise SystemExit(f"not a valid proposal: {e}") from e
            new = store.add_proposal(proposal)
            _dump({"stored": new, **proposal.model_dump(mode="json")})
        elif a.cmd == "test":
            wanted = store.proposal(a.proposal)
            if wanted is None:
                raise SystemExit("no such proposal")
            tested, result, _ = run_experiment(
                a.db, cfg, wanted, _base(runs, a.run), cache=a.cache, jobs=a.jobs, say=_say
            )
            _dump(
                {
                    "experiment": tested.model_dump(mode="json"),
                    "result": result.model_dump(mode="json"),
                }
            )
        elif a.cmd == "final":
            changed, run = rebuild(a.db, cfg, a.experiment)
            use, _ = final_test(
                a.db, changed, run, run.strategies[0].strategy_id, utc_now(), a.jobs, _say
            )
            _dump(
                {
                    "final_test": use.model_dump(mode="json"),
                    "register": record(runs, StrategyRepository(conn), run, changed),
                }
            )
        else:
            _dump(
                {
                    "proposals": [
                        {**x.model_dump(mode="json"), "testable": x.testable}
                        for x in store.proposals()
                    ],
                    "experiments": [
                        {
                            **e.model_dump(mode="json"),
                            "result": r.model_dump(mode="json") if r else "started, no result",
                        }
                        for e, r in store.experiments()
                    ],
                }
            )
        return 0
    except (ExperimentError, StudyError, HoldoutUsedError) as e:
        raise SystemExit(str(e)) from e
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
