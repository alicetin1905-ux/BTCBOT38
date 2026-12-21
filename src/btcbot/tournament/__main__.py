"""Strategy tournament CLI: ``python -m btcbot.tournament --db PATH <command>``.

strategies   the four strategies, where they may operate, and their status
signals      what every strategy says about one moment, with the reasons
replay       all strategies on stored history, with journals and ablation
leaderboard  the stored result of a run (default: the newest)
journal      the trades of one strategy in a run
approve      approve a version by hand, after all validation stages passed

A replay is a study of entry rules on candles, in R. It is not a backtest, it proves no
profitability and it can never approve a strategy. Nothing here places an order.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from decimal import Decimal
from typing import Any

from btcbot.btc_influence.engine import BTC, REQUIRED, BtcInfluenceEngine, Key
from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.tournament import Performance, TournamentRun
from btcbot.core.time import ensure_utc, utc_now
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.base import Module
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.context import History
from btcbot.tournament.desk import look
from btcbot.tournament.governance import GovernanceError, Registry
from btcbot.tournament.replay import Ledger, Slot, replay_symbol, summarise, variants


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _time(raw: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw))


Part = tuple[dict[Slot, Ledger], dict[str, str], dict[datetime, Decimal]]


def _replay_one(db: str, cfg: AppConfig, symbol: str, start: datetime, end: datetime) -> Part:
    """One coin, in its own process. The strategies share nothing between coins."""
    conn = connect(db)
    try:
        repo, tfs = MarketRepository(conn), cfg.timeframes
        want: list[Key] = [
            (symbol, tf) for tf in (tfs.regime, tfs.trend, tfs.setup, tfs.momentum, tfs.entry)
        ]
        want += [(BTC, tf) for tf in REQUIRED]
        found: dict[Key, Analysis] = {}
        for sym, tf in dict.fromkeys(want):
            candles = repo.get_candles(sym, tf, end=end)
            if not candles:
                raise SystemExit(f"no stored {sym} {tf.value} candles: run backfill-archive first")
            found[(sym, tf)] = analyse(Bars.from_candles(candles), cfg.quant)
        funding = repo.funding_rates(symbol)
    finally:
        conn.close()
    history = History(found, cfg)
    engine = BtcInfluenceEngine(found, cfg.quant, cfg.regime, cfg.btc_influence)
    slots = variants(STRATEGIES, cfg)
    ledgers = replay_symbol(history, symbol, slots, engine.assess, start, end, funding)
    return ledgers, history.digest(end), funding


def _replay(a: argparse.Namespace, cfg: AppConfig) -> int:
    symbols = tuple(dict.fromkeys(a.symbols))
    conn = connect(a.db)
    try:
        repo = MarketRepository(conn)
        entry = cfg.timeframes.entry
        bars = {s: repo.get_candles(s, entry) for s in symbols}
        if not all(bars.values()):
            raise SystemExit(
                "no stored 5M candles for: " + ", ".join(s for s in bars if not bars[s])
            )
        start = _time(a.start) if a.start else max(b[0].open_time for b in bars.values())
        last = min(b[-1].open_time for b in bars.values()) + entry.duration
        end = min(_time(a.end), last) if a.end else last
        if end <= start:
            raise SystemExit("the period is empty")
        with ProcessPoolExecutor(max_workers=min(a.jobs, len(symbols))) as pool:
            jobs = [pool.submit(_replay_one, a.db, cfg, s, start, end) for s in symbols]
            parts = [j.result() for j in jobs]
        slots = variants(STRATEGIES, cfg)
        ledgers = {k: Ledger() for k in slots}
        digest: dict[str, str] = {}
        for part, hashes, _ in parts:
            digest |= hashes
            for k, book in part.items():
                ledgers[k].merge(book)
        funding = {s: p[2] for s, p in zip(symbols, parts, strict=True)}
        run, journals = summarise(
            ledgers,
            slots,
            cfg,
            symbols=symbols,
            start=start,
            end=end,
            digest=digest,
            funding=funding,
        )
        store = StrategyRepository(conn)
        registry = Registry(store)
        for cls in STRATEGIES:
            registry.register(cls(cfg))
        new = store.save_run(run, journals, utc_now())
        _dump({"stored": "new" if new else "identical to the stored run", **board(run)})
        return 0
    finally:
        conn.close()


def _short(p: Performance) -> dict[str, Any]:
    body = p.model_dump(mode="json", exclude_none=True, exclude={"notes"})
    figures = {
        k: round(float(v), 4) if k not in ("trades", "sufficient") else v for k, v in body.items()
    }
    return {**figures, "notes": list(p.notes)}


def board(run: TournamentRun) -> dict[str, Any]:
    ordered = sorted(run.results, key=lambda r: (r.rank or 10**6, r.strategy_id))
    return {
        "run_id": run.run_id,
        "kind": "SIGNAL_REPLAY: not a backtest and no evidence for approval",
        "period": [run.period_start, run.period_end],
        "symbols": run.symbols,
        "without": run.without,
        "ranked": any(r.rank for r in run.results),
        "leaderboard": [
            {
                "rank": r.rank or "none: not enough trades",
                "strategy": f"{r.strategy_id} {r.strategy_version}",
                "signals": r.signals,
                "not_filled": r.not_filled,
                "open_at_end": r.open_at_end,
                "errors": r.errors,
                "overall": _short(r.overall),
                "by_regime": {k.value: _short(p) for k, p in r.by_regime.items()},
                "ablation": {x.module: f"{x.verdict.value}: {x.reason}" for x in r.ablations},
            }
            for r in ordered
        ],
        "limitations": run.limitations,
    }


def _approve(a: argparse.Namespace, registry: Registry) -> int:
    """Only for a person at a terminal: the version has to be typed again."""
    if not sys.stdin.isatty():
        raise SystemExit("approve only works for a person at a terminal")
    phrase = f"{a.strategy} {a.version}"
    typed = input(f'Type "{phrase}" to approve this version for paper trading: ')
    if typed.strip() != phrase:
        raise SystemExit("not approved")
    v = registry.approve(a.strategy, a.version, a.by)
    _dump({"strategy": phrase, "status": v.status.value, "approved_by": v.approved_by})
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.tournament", description=__doc__)
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("strategies")
    s = sub.add_parser("signals")
    s.add_argument("--symbol", default="BTCUSDT")
    s.add_argument("--at", help="ISO-8601 time with offset (default: now)")
    s.add_argument(
        "--without",
        nargs="*",
        default=[],
        choices=[m.value for m in Module],
        help="switch checks off for a study; such signals are never candidates",
    )
    s = sub.add_parser("replay")
    s.add_argument("--symbols", nargs="+", default=["BTCUSDT"])
    s.add_argument("--start", help="ISO-8601 time with offset (default: all stored data)")
    s.add_argument("--end")
    s.add_argument("--jobs", type=int, default=3, help="coins studied at the same time")
    for name in ("leaderboard", "journal"):
        s = sub.add_parser(name)
        s.add_argument("--run", help="default: the newest")
        if name == "journal":
            s.add_argument("strategy", choices=[c.id for c in STRATEGIES])
    s = sub.add_parser("approve")
    s.add_argument("strategy", choices=[c.id for c in STRATEGIES])
    s.add_argument("version")
    s.add_argument("--by", required=True, help="name of the person who approves")
    a = p.parse_args(argv)

    cfg = load_config().config
    if a.cmd == "replay":
        return _replay(a, cfg)
    conn = connect(a.db)
    try:
        store = StrategyRepository(conn)
        registry = Registry(store)
        if a.cmd == "strategies":
            _dump([describe(registry, cls(cfg)) for cls in STRATEGIES])
            return 0
        if a.cmd == "signals":
            t = _time(a.at) if a.at else utc_now()
            view = look(conn, cfg, registry, a.symbol, t, without=[Module(x) for x in a.without])
            _dump(
                {
                    "signals": [x.model_dump(mode="json") for x in view.signals],
                    "candidates": [x.strategy_id for x in view.candidates],
                    "blockers": view.snapshot.blockers,
                }
            )
            return 0
        if a.cmd == "approve":
            return _approve(a, registry)
        newest = store.run_ids(1)
        run = store.run(a.run or (newest[0][0] if newest else ""))
        if run is None:
            raise SystemExit("no such run")
        if a.cmd == "leaderboard":
            _dump(board(run))
        else:
            _dump([t.model_dump(mode="json") for t in store.journal(run.run_id, a.strategy)])
        return 0
    except GovernanceError as e:
        raise SystemExit(str(e)) from e
    finally:
        conn.close()


def describe(registry: Registry, s: Any) -> dict[str, Any]:
    v = registry.register(s)
    regimes = s.parameters()["regimes"]
    return {
        "strategy": s.id,
        "title": s.title,
        "version": s.version,
        "hypothesis": s.hypothesis,
        "permitted_regimes": regimes,
        "uses": sorted(m.value for m in s.uses),
        "status": v.status.value,
        "validation": {r.stage.value: r.passed for r in v.stage_results},
        "may_give_candidates": registry.active(s),
    }


if __name__ == "__main__":
    sys.exit(main())
