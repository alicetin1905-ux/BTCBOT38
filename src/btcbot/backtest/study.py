"""A complete study: signals, simulations, judgement. Work is spread over processes; the
result does not depend on how many.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import btcbot
from btcbot.backtest.identity import code_digest, data_digest, sha
from btcbot.backtest.market import Tape
from btcbot.backtest.metrics import result
from btcbot.backtest.signals import Found, Idea, analyses, part, scan, slots, windows
from btcbot.backtest.simulate import Simulation, simulate
from btcbot.backtest.validation import judge_holdout, ready_for_holdout, study
from btcbot.btc_influence.engine import BTC
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.research import (
    BacktestResult,
    BacktestRun,
    BacktestSegment,
    BacktestTrade,
    Coverage,
    EquityPoint,
    HoldoutUse,
    StrategyStudy,
)
from btcbot.contracts.trading import OrderType
from btcbot.core.time import from_epoch_ms, to_epoch_ms
from btcbot.data.quality import find_gaps
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.strategies.base import Strategy
from btcbot.strategies.catalog import STRATEGIES

PORTFOLIO = "portfolio"
Say = Callable[[str], None]
M5 = Timeframe.M5


class StudyError(RuntimeError):
    pass


@dataclass(frozen=True)
class Job:
    """One simulated account."""

    ideas: tuple[Idea, ...]
    cfg: AppConfig
    symbols: tuple[str, ...]
    start: datetime
    end: datetime
    order_type: OrderType = OrderType.MARKET
    exits: Mapping[str, Strategy] = field(default_factory=dict)  # that move the stop themselves


_tapes: dict[str, Tape] = {}  # per process: the same bars serve many accounts


def account(db: str, job: Job) -> Simulation:
    # The backtest settings decide the slippage, so they are part of the key.
    key = sha([db, fingerprint(job.cfg), job.end])
    if key not in _tapes:
        _tapes.clear()
        _tapes[key] = Tape(MarketRepository(connect(db)), job.cfg, job.end)
    return simulate(
        job.ideas, _tapes[key], job.cfg, job.symbols, job.start, job.end, job.order_type,
        exits=job.exits,
    )  # fmt: skip


def dearer(cfg: AppConfig, by: Decimal) -> AppConfig:
    """The same settings with every trading cost multiplied. A rebate is left as it is."""
    raw = cfg.model_dump()
    for section, names in (
        ("costs", ("taker_fee_pct", "maker_fee_pct", "base_slippage_bps")),
        ("backtest", ("spread_bps", "impact_coefficient")),
    ):
        for name in names:
            raw[section][name] = max(raw[section][name], raw[section][name] * by)
    return AppConfig.model_validate(raw)


# ----------------------------------------------------------------------- data
def coverage(conn: sqlite3.Connection, symbol: str, start: datetime, end: datetime) -> Coverage:
    where = (symbol, M5.value, to_epoch_ms(start), to_epoch_ms(end))
    times = [
        from_epoch_ms(r[0])
        for r in conn.execute(
            "SELECT DISTINCT open_time_ms FROM candles WHERE symbol=? AND timeframe=?"
            " AND open_time_ms>=? AND open_time_ms<? ORDER BY 1",
            where,
        )
    ]
    if not times:
        raise StudyError(f"no stored {symbol} 5M candles in this period")
    lost = [(b - a) // M5.duration + 1 for a, b in find_gaps(times, M5, start, end)]
    sources = conn.execute(
        "SELECT source, COUNT(*) FROM candles WHERE symbol=? AND timeframe=?"
        " AND open_time_ms>=? AND open_time_ms<? GROUP BY source ORDER BY source",
        where,
    ).fetchall()
    rates = conn.execute(
        "SELECT COUNT(*) FROM funding_rates WHERE symbol=? AND funding_time_ms>=?"
        " AND funding_time_ms<?",
        (symbol, *where[2:]),
    ).fetchone()[0]
    return Coverage(
        first=times[0],
        last=times[-1],
        bars=len(times),
        missing_bars=sum(lost),
        longest_gap_minutes=max(lost, default=0) * 5,
        sources={r[0]: r[1] for r in sources},
        funding_rates=rates,
    )


def limitations(covered: Mapping[str, Coverage], cfg: AppConfig) -> tuple[str, ...]:
    out = [
        "strategy signals without the AI committee: its answers cannot be reproduced for the past",
        "no historical order book and trade flow: those checks were off",
        "no historical events: those checks were off",
        "contract steps read from the candles; leverage limit and minimum value are assumptions",
        "spread and market impact are assumptions, calculated from earlier candles",
        "the coins are large today: coins that failed since then are not in the test",
    ]
    if not all(c.funding_rates for c in covered.values()):
        out.append("funding rates are not stored for every coin: missing payments are counted")
    if any(c.missing_bars for c in covered.values()):
        out.append("some candles are missing: see the coverage per coin")
    days = min((c.last - c.first).days for c in covered.values())
    if days < cfg.backtest.min_history_days:
        out.append(f"only {days} days of history, at least {cfg.backtest.min_history_days} needed")
    return tuple(out)


# ---------------------------------------------------------------------- study
def find_signals(
    db: str,
    cfg: AppConfig,
    symbols: tuple[str, ...],
    start: datetime,
    end: datetime,
    *,
    neighbours: bool,
    cache: Path | None,
    jobs: int,
    say: Say,
    only: str | None = None,
) -> Found:
    parts = windows(start, end, cfg.backtest.part_days)
    out = Found({k: [] for k in slots(cfg, neighbours, only)})
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        waiting = [
            pool.submit(part, db, cfg, symbols, a, b, neighbours, cache, only) for a, b in parts
        ]
        for n, w in enumerate(waiting, 1):
            out.add(w.result())
            say(f"signals {n}/{len(parts)}: {sum(len(v) for v in out.ideas.values())} found")
    return out


def _simulate_all(db: str, wanted: Mapping[str, Job], jobs: int, say: Say) -> dict[str, Simulation]:
    out: dict[str, Simulation] = {}
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        waiting = {k: pool.submit(account, db, j) for k, j in wanted.items()}
        for k, w in waiting.items():
            out[k] = w.result()
            say(f"account {len(out)}/{len(wanted)}: {k}, {len(out[k].trades)} trades")
    return out


Outcome = tuple[BacktestRun, dict[str, list[BacktestTrade]], dict[str, list[EquityPoint]]]


def run_study(
    db: str,
    cfg: AppConfig,
    symbols: Sequence[str],
    start: datetime,
    data_end: datetime,
    *,
    neighbours: bool = True,
    cache: Path | None = None,
    jobs: int = 1,
    say: Say = lambda _: None,
    only: str | None = None,
) -> Outcome:
    """``only``: one strategy. ``start``: first decision. The last ``holdout_days`` before
    ``data_end`` stay closed: no candle of them is read here."""
    b, names = cfg.backtest, tuple(sorted(set(symbols)))
    end = data_end - timedelta(days=b.holdout_days)
    if end - start < timedelta(days=b.training_days + b.validation_days + b.out_of_sample_days):
        raise StudyError("too short for one walk-forward step before the final test period")
    first = start - timedelta(days=max(b.context_days, b.instrument_days))
    tfs = cfg.timeframes
    frames = [x.value for x in (tfs.regime, tfs.trend, tfs.setup, tfs.momentum, tfs.entry)]
    conn = connect(db)
    try:
        covered = {s: coverage(conn, s, first, end) for s in names}
        data_id = data_digest(conn, (*names, BTC), frames, first, end)
    finally:
        conn.close()
    notes, code = limitations(covered, cfg), f"{btcbot.__version__} {code_digest()[:16]}"
    what = [code, data_id, fingerprint(cfg), names, start, data_end, neighbours]
    run_id = "bt-" + sha([*what, only] if only else what)[:20]

    found = find_signals(
        db, cfg, names, start, end,
        neighbours=neighbours, cache=cache, jobs=jobs, say=say, only=only,
    )  # fmt: skip
    say(f"{found.evaluations} moments evaluated")
    kinds = {cls.id: cls(cfg) for cls in STRATEGIES if only in (None, cls.id)}
    dear = {f"costs x{m}": dearer(cfg, m) for m in cfg.validation.cost_multipliers}

    movers = {k: s for k, s in slots(cfg, neighbours, only).items() if s.trails}

    def job(
        ideas: Sequence[Idea],
        c: AppConfig = cfg,
        o: OrderType = OrderType.MARKET,
        slot: str | None = None,
    ) -> Job:
        # A neighbour follows its own line; the other accounts that of the standard version.
        moves = [movers[slot]] if slot in movers else [s for k, s in movers.items() if k in kinds]
        return Job(tuple(ideas), c, names, start, end, o, {s.id: s for s in moves})

    wanted = {k: job(v, slot=k) for k, v in found.ideas.items()}
    wanted[PORTFOLIO] = job([x for k in kinds for x in found.ideas[k]])
    wanted |= {f"{k} limit": job(found.ideas[k], o=OrderType.LIMIT) for k in kinds}
    wanted |= {f"{k} {name}": job(found.ideas[k], c) for name, c in dear.items() for k in kinds}
    sims = _simulate_all(db, wanted, jobs, say)

    def figures(key: str, strategy: tuple[str, str], c: AppConfig = cfg) -> BacktestResult:
        return result(
            sims[key],
            c,
            run_id=run_id,
            strategy=strategy,
            data_id=data_id,
            code=code,
            segment=BacktestSegment.FULL,
            limitations=notes,
        )

    studies: list[StrategyStudy] = []
    for k, s in kinds.items():
        own = (k, s.version)
        studies.append(
            study(
                identity=(k, s.version, s.parameter_hash()),
                signals=sims[k].signals,
                trades={x: sims[x].trades for x in found.ideas if x.split()[0] == k},
                slot=k,
                standard=figures(k, own),
                costs={name: figures(f"{k} {name}", own, c) for name, c in dear.items()},
                limit_entry=figures(f"{k} limit", own),
                cfg=cfg,
            )
        )
    run = BacktestRun(
        run_id=run_id,
        symbols=names,
        period_start=start,
        period_end=end,
        data_end=data_end,
        evaluations=found.evaluations,
        errors=dict(sorted(found.errors.items())),
        coverage=covered,
        strategies=tuple(studies),
        portfolio=figures(PORTFOLIO, (PORTFOLIO, btcbot.__version__)),
        limitations=notes,
    )
    keep = (*kinds, PORTFOLIO)
    return run, {k: sims[k].trades for k in keep}, {k: sims[k].equity for k in keep}


# -------------------------------------------------------------------- holdout
def final_test(
    db: str,
    cfg: AppConfig,
    run: BacktestRun,
    strategy_id: str,
    at: datetime,
    jobs: int = 1,
    say: Say = lambda _: None,
) -> tuple[HoldoutUse, list[BacktestTrade]]:
    """The final test period, once per version and only after every other stage passed."""
    done = next((s for s in run.strategies if s.strategy_id == strategy_id), None)
    if done is None:
        raise StudyError(f"{strategy_id} is not in this run")
    closed = ready_for_holdout(done)
    if closed:
        raise StudyError("the final test period stays closed: " + "; ".join(closed))
    strategy = next(cls(cfg) for cls in STRATEGIES if cls.id == strategy_id)
    key = (strategy_id, strategy.version, strategy.parameter_hash())
    if key != (done.strategy_id, done.strategy_version, done.parameter_hash):
        raise StudyError("the settings have changed since this run")
    start, end = run.period_end, run.data_end
    conn = connect(db)
    try:
        repo = BacktestRepository(conn)
        earlier = repo.start_holdout(run.run_id, key, start, end, at)
        found = find_signals(
            db, cfg, run.symbols, start, end,
            neighbours=False, cache=None, jobs=jobs, say=say, only=strategy_id,
        )  # fmt: skip
        exits = {strategy_id: strategy} if strategy.trails else {}
        ideas = tuple(found.ideas[strategy_id])
        sim = account(db, Job(ideas, cfg, run.symbols, start, end, exits=exits))
        r = result(
            sim,
            cfg,
            run_id=run.run_id,
            strategy=key[:2],
            data_id=run.portfolio.data_snapshot_id,
            code=f"{btcbot.__version__} {code_digest()[:16]}",
            segment=BacktestSegment.OUT_OF_SAMPLE,
            limitations=run.limitations,
        )
        use = HoldoutUse(
            run_id=run.run_id,
            strategy_id=key[0],
            strategy_version=key[1],
            parameter_hash=key[2],
            period_start=start,
            period_end=end,
            earlier_uses=earlier,
            result=r,
            verdict=judge_holdout(r, cfg.validation),
        )
        repo.finish_holdout(use)
    finally:
        conn.close()
    return use, sim.trades


# -------------------------------------------------------------------- leakage
def _alone(
    db: str, cfg: AppConfig, symbols: tuple[str, ...], first: datetime, t: datetime
) -> dict[str, list[str]]:
    """The signals at ``t`` if the world ended at ``t``."""
    conn = connect(db)
    try:
        found = analyses(MarketRepository(conn), cfg, symbols, first, t)
    finally:
        conn.close()
    return _spoken(scan(found, cfg, slots(cfg, False), symbols, t - M5.duration, t), t)


def _spoken(f: Found, t: datetime) -> dict[str, list[str]]:
    return {
        k: sorted(
            x.signal.model_dump_json() + (x.btc.model_dump_json() if x.btc else "")
            for x in v
            if x.signal.as_of == t
        )
        for k, v in f.ideas.items()
    }


def leakage(
    db: str,
    cfg: AppConfig,
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
    moments: int,
    jobs: int = 1,
) -> dict[str, object]:
    """Does any decision change when later candles do not exist? It must not.

    A part is calculated as in a study. For a number of its moments, half of them with a
    signal, everything is calculated again from candles that had closed by then. Then the
    same for the account: it is simulated again with bars up to the middle, and everything
    that closed before the middle must be the same.
    """
    names = tuple(sorted(set(symbols)))
    end = min(end, start + timedelta(days=cfg.backtest.part_days))
    found = part(db, cfg, names, start, end, False, None)
    said = sorted({x.signal.as_of for v in found.ideas.values() for x in v})
    every = [start + k * (end - start) / (moments + 1) for k in range(1, moments + 1)]
    quiet = [from_epoch_ms(to_epoch_ms(t) // 300_000 * 300_000) for t in every][: moments // 2]
    step = max(1, len(said) // max(1, moments - len(quiet)))
    checked = sorted({*said[::step][: moments - len(quiet)], *quiet})
    first = start - timedelta(days=cfg.backtest.context_days)
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        again = list(pool.map(_alone, *zip(*[(db, cfg, names, first, t) for t in checked])))  # noqa: B905
    changed = [t for t, x in zip(checked, again, strict=True) if x != _spoken(found, t)]

    middle = start + (end - start) / 2
    ideas = tuple(x for v in found.ideas.values() for x in v)
    exits = {k: s for k, s in slots(cfg, False).items() if s.trails}
    whole = account(db, Job(ideas, cfg, names, start, end, exits=exits))
    half = account(db, Job(ideas, cfg, names, start, middle, exits=exits))
    before = [t for t in whole.trades if t.closed_at <= middle]
    return {
        "period": [start, end],
        "moments_checked": len(checked),
        "with_a_signal": sum(t in set(said) for t in checked),
        "decisions_changed": changed,
        "errors": dict(found.errors),
        "trades_checked": len(before),
        "trades_changed": before != half.trades,
        "passed": not changed and before == half.trades and bool(said) and not found.errors,
    }
