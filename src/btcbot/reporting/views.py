"""One function per part of the dashboard. Everything comes from the database.

A view says how old it is and what is missing. It never fills a gap with a guess, and it
calculates nothing that another module already calculates.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from btcbot.account.engine import Account, unrealised
from btcbot.backtest.watch import current
from btcbot.btc_influence.engine import BTC
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import CommitteeDecision
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.operations import CoinScan
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.supervision import SupervisorReview
from btcbot.contracts.trading import (
    AccountSnapshot,
    OrderPurpose,
    PaperPosition,
    StrategySignal,
    TradeProposal,
)
from btcbot.contracts.trial import Side as TrialSide
from btcbot.contracts.trial import TrialEntry
from btcbot.contracts.watching import WatchResult
from btcbot.core.time import from_epoch_ms, local_date, to_epoch_ms
from btcbot.events.dedup import build_stories
from btcbot.events.registry import enabled_sources
from btcbot.events.risk import EventRiskEngine, Known
from btcbot.memory.report import overview
from btcbot.quant.series import Bars
from btcbot.reporting.figures import drawdown_pct, equity_curve, figures, grouped, net_r
from btcbot.risk.portfolio import Exposure, assess
from btcbot.risk.sizing import Costs
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.experiment_repo import ExperimentRepository
from btcbot.storage.live_repo import (
    AGREEMENT,
    LIQUIDATIONS,
    MICRO,
    PLAN,
    TICKER,
    VIEW,
    LiveRepository,
)
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import Registry
from btcbot.trial.account import current as current_trial
from btcbot.trial.strategist import lessons

ZERO = Decimal(0)


class ViewStatus(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # some of it is missing, see ``missing``
    STALE = "STALE"  # the last known values, too old to act on
    EMPTY = "EMPTY"  # there is nothing yet


@dataclass(frozen=True)
class View:
    status: ViewStatus
    data: dict[str, Any]
    as_of: datetime | None = None  # of the oldest value shown as current
    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class Source:
    """What every view needs: one database connection, the settings and the time."""

    conn: sqlite3.Connection
    cfg: AppConfig
    now: datetime
    symbol: str = BTC
    live: LiveRepository = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "live", LiveRepository(self.conn))

    @property
    def coins(self) -> tuple[str, ...]:
        return tuple(self.cfg.universe.symbols)

    @property
    def ticker_limit(self) -> timedelta:
        return timedelta(seconds=float(self.cfg.data.ticker_stale_after_seconds))

    @property
    def scan_limit(self) -> timedelta:
        return timedelta(minutes=self.cfg.watchdog.scan_minutes)

    def fresh(self, at: datetime | None, limit: timedelta) -> bool:
        return at is not None and abs(self.now - at) <= limit  # the future is as wrong as the past


def _status(n: int, fresh: int, missing: Sequence[str]) -> ViewStatus:
    if n == 0:
        return ViewStatus.EMPTY
    if fresh == 0:
        return ViewStatus.STALE
    return ViewStatus.PARTIAL if missing or fresh < n else ViewStatus.OK


# ----------------------------------------------------------------- market
def _change(x: Source, symbol: str, price: str) -> float | None:
    """Against the stored 5M close of 24 hours ago. None if that bar is missing."""
    close = from_epoch_ms(to_epoch_ms(x.now) // 300_000 * 300_000) - timedelta(hours=24)
    first = close - Timeframe.M5.duration
    bar = MarketRepository(x.conn).prices(symbol, Timeframe.M5, first, close).get(first)
    return None if bar is None else float(Decimal(price) / bar[3] - 1) * 100


def _btc_prices(x: Source) -> list[dict[str, Any]]:
    """BTC closes of the last 24 hours, one per 15 minutes; a missing bar stays empty."""
    step = Timeframe.M15.duration
    end = from_epoch_ms(to_epoch_ms(x.now) // 900_000 * 900_000)
    first = end - timedelta(hours=24)
    have = MarketRepository(x.conn).prices(BTC, Timeframe.M15, first, end)
    out = []
    while first < end:
        bar = have.get(first)
        out.append({"at": first + step, "price": None if bar is None else str(bar[3])})
        first += step
    return out


def market(x: Source) -> View:
    tickers, micro = x.live.latest(TICKER), x.live.latest(MICRO)
    scans = x.live.newest_scans()
    coins: list[dict[str, Any]] = []
    missing: list[str] = []
    fresh, ages = 0, []
    for s in x.coins:
        found = tickers.get(s)
        if found is None:
            missing.append(f"no price of {s} was received yet")
            coins.append({"symbol": s, "current": False})
            continue
        at, t = found
        ok = x.fresh(at, x.ticker_limit)
        fresh += ok
        ages.append(at)
        m = micro[s][1] if ok and s in micro else {}
        coins.append(
            {
                "symbol": s,
                "at": at,
                "current": ok,
                "last_price": t["last_price"],
                "change_24h_pct": _change(x, s, t["last_price"]),
                "turnover_24h": t.get("turnover_24h"),
                "funding_rate": t.get("funding_rate"),
                "next_funding_time": t.get("next_funding_time"),
                "open_interest": t.get("open_interest"),
                "spread_bps": m.get("spread_bps"),
                "microstructure": m.get("state"),
            }
        )
    changes = [c["change_24h_pct"] for c in coins if c.get("change_24h_pct") is not None]
    if tickers and len(changes) < len(x.coins):
        missing.append(f"24 h change of {len(x.coins) - len(changes)} coins")
    scan = scans.get(BTC)
    judged = scan is not None and scan.error is None and x.fresh(scan.as_of, x.scan_limit)
    if not judged:
        missing.append("no recent judgement of BTC: regime and volatility are unknown")
    long = [
        score
        for s, c in scans.items()
        if s != BTC and x.fresh(c.as_of, x.scan_limit)
        if (score := c.btc_scores.get("LONG")) is not None
    ]
    data = {
        "market_status": "LIVE" if fresh == len(x.coins) else "PARTLY LIVE" if fresh else "NO DATA",
        "btc": {
            **next((c for c in coins if c["symbol"] == BTC), {"symbol": BTC, "current": False}),
            "regime": scan.regime if judged and scan else None,
            "volatility_pct": scan.volatility_pct if judged and scan else None,
            "judged_at": scan.as_of if scan else None,
        },
        "btc_influence": {
            "average_long_score": sum(long) / len(long) if long else None,
            "coins": len(long),
            "meaning": "0 = BTC speaks against longs in the other coins, 50 = neutral, 100 = for",
        },
        "breadth": {
            "rising": sum(c > 0 for c in changes),
            "falling": sum(c < 0 for c in changes),
            "measured": len(changes),
        },
        "btc_prices": _btc_prices(x),
        "coins": coins,
    }
    return View(_status(len(x.coins) if tickers else 0, fresh, missing), data,
                min(ages, default=None), tuple(missing))  # fmt: skip


# ---------------------------------------------------------------- scanner
RANKING = (
    "approved candidate first, then more strategies that agree, then more reward to the first "
    "target after costs. It is an order for looking, not a chance of profit."
)


def _net_reward(s: StrategySignal) -> float:
    assert s.risk is not None
    return s.risk.reward_to_risk[0] - s.risk.round_trip_cost_r


def best_signal(c: CoinScan) -> tuple[StrategySignal | None, tuple[str, ...]]:
    """The signal to show, and every strategy that saw the same direction.

    Strategies that contradict each other give no signal."""
    found = [n for n in c.notes if n.signal is not None]
    wanted = [n for n in found if n.strategy_id in c.candidates] or found
    if not wanted or len({n.action for n in wanted}) > 1:
        return None, ()
    signals = [n.signal for n in wanted if n.signal is not None]
    top = max(signals, key=lambda s: (_net_reward(s), s.strategy_id))
    return top, tuple(sorted(s.strategy_id for s in signals))


def scan_row(c: CoinScan, score: float | None, current: bool) -> dict[str, Any]:
    s, agree = best_signal(c)
    extra: tuple[str, ...] = ()
    candidate = s is not None and bool(c.candidates) and not c.blockers and current
    if s is None and not c.error and any(n.signal for n in c.notes):
        extra = ("strategies contradict each other",)
    elif s is not None and not c.candidates:
        extra = ("no approved strategy: the signal is only for observation",)
    old = () if current else ("the judgement is too old",)
    out: dict[str, Any] = {
        "symbol": c.symbol,
        "at": c.as_of,
        "current": current,
        "decision": s.action if candidate and s else SignalAction.NO_TRADE,
        "signal": s.action if s else None,
        "strategies": agree,
        "setup_quality": score,
        "price": c.price,
        "regime": c.regime,
        "btc_influence": c.btc_scores.get(s.action.value if s else "LONG"),
        "btc_stance": c.btc.get(s.action.value if s else "LONG"),
        "microstructure": c.microstructure,
        "event_restriction": c.event_restriction,
        "event_score": c.event_score,
        "reasons": [*old, *([c.error] if c.error else []), *c.blockers, *extra],
        "entry": None,
        "stop_loss": None,
        "take_profits": [],
        "stop_distance_pct": None,
        "cost_r": None,
        "net_reward_r": None,
    }
    if s is not None and s.risk is not None:
        out |= {
            "entry": str(s.entry_price),
            "stop_loss": str(s.stop_loss),
            "take_profits": [str(p) for p in s.take_profits],
            "stop_distance_pct": s.risk.stop_distance_pct,
            "cost_r": s.risk.round_trip_cost_r,
            "net_reward_r": _net_reward(s),
        }
    return out


def rank(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """See ``RANKING``. Coins without a signal come last, by name."""
    return sorted(
        rows,
        key=lambda r: (
            r["decision"] is SignalAction.NO_TRADE,
            r["signal"] is None,
            -len(r["strategies"]),
            -(r["net_reward_r"] or 0.0),
            r["symbol"],
        ),
    )


def _scores(x: Source) -> dict[str, float]:
    """The newest committee score per coin, if it is recent enough to belong to the scan."""
    rows = x.conn.execute(
        "SELECT symbol, json_extract(payload, '$.final_score') FROM committee_decisions"
        " WHERE completed_at_ms >= ? ORDER BY completed_at_ms",
        (to_epoch_ms(x.now - x.scan_limit),),
    )
    return {r[0]: r[1] for r in rows if r[1] is not None}


def scanner(x: Source) -> View:
    found, scores = x.live.newest_scans(), _scores(x)
    rows, missing = [], []
    for s in x.coins:
        c = found.get(s)
        if c is None:
            missing.append(f"{s} was not judged yet")
            continue
        rows.append(scan_row(c, scores.get(s), x.fresh(c.as_of, x.scan_limit)))
        if c.error:
            missing.append(f"{s}: {c.error}")
    rows = rank(rows)
    fresh = sum(r["current"] for r in rows)
    count = Counter(str(r["decision"]) for r in rows)
    data = {
        "ranking": RANKING,
        "counts": {a.value: count[a.value] for a in SignalAction},
        "signals": sum(r["signal"] is not None for r in rows),
        "rows": rows,
        "candidates": [
            {
                "at": c.finished_at.isoformat(),
                "symbol": c.symbol,
                "strategies": list(c.strategies),
                "stage": c.stage.value,
                "reasons": list(c.reasons),
            }
            for c in x.live.candidates(20)
        ],
    }
    if rows and fresh and missing:
        status = ViewStatus.PARTIAL
    else:
        status = _status(len(rows), fresh, missing)
    return View(status, data, min((r["at"] for r in rows), default=None), tuple(missing))


# -------------------------------------------------------------- committee
def _decision(repo: CommitteeRepository, decision_id: str) -> dict[str, Any] | None:
    found = repo.decision(decision_id)
    if found is None:
        return None
    d, _ = found
    snap = repo.snapshot(d.snapshot_id)
    calls = repo.calls(decision_id)
    body = d.model_dump(mode="json", exclude={"initial_assessments", "revised_assessments"})
    for name, group in (("initial", d.initial_assessments), ("revised", d.revised_assessments)):
        body[name] = [
            a.model_dump(mode="json", exclude={"raw_response"})
            for a in sorted(group, key=lambda a: a.agent_role.value)
        ]
    return body | {
        "symbol": snap.symbol if snap else None,
        "high_quality": d.high_quality,
        "calls": [
            {
                "stage": c.stage,
                "role": c.role,
                "status": c.status,
                "model": c.model_id,
                "seconds": (c.finished_at - c.started_at).total_seconds()
                if c.finished_at
                else None,
            }
            for c in calls
        ],
    }


def committee_detail(x: Source, decision_id: str) -> dict[str, Any] | None:
    return _decision(CommitteeRepository(x.conn), decision_id)


def committee(x: Source) -> View:
    repo = CommitteeRepository(x.conn)
    ids = repo.decision_ids(50)
    if not ids:
        return View(ViewStatus.EMPTY, {"decisions": [], "latest": None}, None,
                    ("the committee has not decided anything yet",))  # fmt: skip
    rows: list[dict[str, Any]] = []
    for i in ids:
        found = repo.decision(i)
        assert found is not None
        d: CommitteeDecision = found[0]
        snap = repo.snapshot(d.snapshot_id)
        rows.append(
            {
                "decision_id": i,
                "symbol": snap.symbol if snap else None,
                "as_of": d.as_of,
                "outcome": d.outcome,
                "final_action": d.final_action,
                "final_score": d.final_score,
                "risk_veto": d.risk_veto,
                "disagreements": len(d.disagreements),
                "research": d.research,
            }
        )
    note = {"score_meaning": "analytical quality, not a chance of profit"}
    return View(ViewStatus.OK, note | {"decisions": rows, "latest": _decision(repo, ids[0])},
                rows[0]["as_of"])  # fmt: skip


# ------------------------------------------------------------- strategies
def _standing(r: dict[str, Any]) -> tuple[bool, bool, float]:
    """Two lucky trades are no first place: enough trades come before a high average."""
    s = r["study"]
    if s is None:
        return True, True, 0.0
    enough = any(v["stage"] == "SAMPLE_SIZE" and v["outcome"] == "PASS" for v in s["verdicts"])
    e = s["expectancy_r"]
    return False, not enough, 99.0 if e is None else -e


def _played(r: WatchResult, cfg: AppConfig) -> dict[str, Any]:
    """Figures, trades and open positions of an account that was calculated."""
    figures_ = r.result.model_dump(
        mode="json",
        include={
            "net_pnl", "win_rate", "profit_factor", "expectancy_r", "expectancy_low",
            "expectancy_high", "max_drawdown_pct", "missing_funding",
        },
    )  # fmt: skip
    return {
        "result": {
            **figures_,
            "trades": r.result.total_trades,
            "average_without_best_5": r.average_without_best_5,
            "enough": r.result.total_trades >= cfg.tournament.min_trades,
            "refusals": r.result.refusals,
        },
        "trades": [
            t.model_dump(
                mode="json",
                include={
                    "position_id", "strategy_id", "symbol", "direction", "opened_at", "closed_at",
                    "entry_price", "exits", "net_pnl", "net_r", "data_gaps",
                },
            )
            for t in reversed(r.trades[-50:])
        ],
        "open": [
            p.model_dump(
                mode="json",
                include={
                    "position_id", "strategy_id", "symbol", "direction", "opened_at",
                    "entry_price", "current_stop_loss",
                },
            )
            for p in r.open_positions
        ],
    }  # fmt: skip


def watching(x: Source) -> View:
    """What is followed without trades; never part of any other figure."""
    repo, out = WatchRepository(x.conn), []
    titles = {s.id: s.title for s in STRATEGIES}
    for w in current(repo, x.cfg, x.now).values():
        r, totals = repo.result(w.watch_id), repo.totals(w.watch_id)
        row: dict[str, Any] = {
            "strategy_id": w.strategy_id,
            "version": w.strategy_version,
            "title": titles[w.strategy_id],
            "started_at": w.started_at,
            "until": r.until if r else None,
            "coins": len(w.symbols),
            "needed_trades": x.cfg.tournament.min_trades,
            "missing_bars": totals["missing_bars"],
            "errors": totals["errors"],
            "result": None,
            "trades": [],
            "open": [],
        }
        if r is not None:
            row |= _played(r, x.cfg)
        out.append(row)
    data = {
        "note": "hypothetical: no order was placed, also not on the paper account. Watching cannot "
        "approve a strategy: RESEARCH_LOG.md has the verdict of its validation",
        "watched": out,
    }
    if not out:
        return View(ViewStatus.EMPTY, data, None, ("no strategy is watched yet",))
    return View(ViewStatus.OK, data)


PLAN_AGE = timedelta(minutes=15)  # an older one says nothing about now


def ai_trial(x: Source) -> View:
    """The strategies the AI wrote, what it decided, and its accounts. Never part of any other
    figure."""
    repo, practice = TrialRepository(x.conn), TrialRepository(x.conn, practice=True)
    data: dict[str, Any] = {
        "enabled": x.cfg.trial.enabled,
        "note": "an experiment with paper money on accounts of its own. The AI trades without an "
        "approved strategy here; nothing in it can approve one, and the risk limits are the same",
        "needed_trades": x.cfg.tournament.min_trades,
        "doing": None,
        "problem": None,
        "trial": None,
        "playbook": None,
        "accounts": [],
        "counts": {},
        "decisions": [],
        "practice": {"enabled": x.cfg.trial.practice, "counts": {}, "decisions": []},
        "plan": None,
        "liquidations": x.live.latest(LIQUIDATIONS).get("", (None, None))[1],
        "liquidations_check": x.live.latest(AGREEMENT).get("", (None, None))[1],
    }
    if beat := x.live.beats().get("ai trial"):
        data |= {k: beat.details.get(k) for k in ("doing", "problem")}
    trial = current_trial(repo, x.cfg, x.now)
    if trial is None:
        return View(ViewStatus.EMPTY, data, None, ("the AI trial has not started yet",))
    data["trial"] = trial.model_dump(mode="json", include={"trial_id", "started_at", "symbols"})
    data["counts"] = repo.counts(trial.trial_id)
    made = repo.playbook(trial.trial_id)
    missing = () if made else ("the AI has not written its strategies yet",)
    if made is not None:
        data["playbook"] = made.model_dump(
            mode="json", exclude={"trial_id", "coins", "tried", "full_at"}
        ) | {
            "all_written": made.all_written,
            "without": made.without,
            "tried_in_total": lessons(repo.playbooks(trial.trial_id))[1],
        }
        at, plan = x.live.latest(PLAN).get("", (None, None))
        if at and plan and x.now - at <= PLAN_AGE and plan["playbook_id"] == made.playbook_id:
            data["plan"] = plan
    for side in TrialSide:
        r, since = repo.result(trial.trial_id, side), trial.started_at
        if side is TrialSide.PRACTICE:
            first = practice.first_asked(trial.trial_id)
            if first is None:  # switched off, or its first moment has not come
                continue
            since = first
        data["accounts"].append(
            {
                "side": side.value,
                "since": since,
                "start": x.cfg.account.starting_balance,
                "balance": r.result.ending_balance if r else None,
                "until": r.until if r else None,
                "result": None,
                "trades": [],
                "open": [],
                **(_played(r, x.cfg) if r else {}),
            }
        )
    data["decisions"] = _choices(repo, trial.trial_id)
    data["practice"] |= {
        "counts": practice.counts(trial.trial_id),
        "decisions": _choices(practice, trial.trial_id),
    }
    return View(ViewStatus.PARTIAL if missing else ViewStatus.OK, data, None, missing)


def _choices(repo: TrialRepository, trial_id: str) -> list[dict[str, Any]]:
    """The last moments at which the AI was asked, with what became of every trade."""
    entries = {(e.decision_id, e.signal.symbol): e for e in repo.entries(trial_id)}
    out = []
    for d in repo.decisions(trial_id, 40):
        row = d.model_dump(
            mode="json",
            include={"decision_id", "as_of", "answered_at", "because", "coins", "outcome", "view",
                     "problems"},
        )  # fmt: skip
        row["signals"] = [
            f"{s.signal.symbol} {s.signal.action.value} {s.signal.strategy_id}" for s in d.offered
        ]
        row["picks"] = [
            p.model_dump(mode="json", exclude={"price", "stop_distance"})
            | {"check": _check_of(entries.get((d.decision_id, p.symbol)), p.rejected)}
            for p in d.picks
        ]
        out.append(row)
    return out


def _check_of(e: TrialEntry | None, rejected: str | None) -> str:
    if rejected is not None:
        return "refused by the second reader"
    if e is None:
        return "waiting for the first close after the answer"
    if e.passed:
        return "went to the Risk Engine"
    return "not entered: " + "; ".join(e.signal.evidence)


def strategies(x: Source) -> View:
    """Status per version, the newest study, and the results on paper. Kept apart."""
    repo, tests = StrategyRepository(x.conn), BacktestRepository(x.conn)
    registry = Registry(repo)
    ids = tests.run_ids(20)
    run = None
    for i, _ in ids:  # the newest study of all strategies; an experiment has only one
        found = tests.run(i)
        if found is not None and (run is None or len(found.strategies) > len(run.strategies)):
            run = found
    studied = {(s.strategy_id, s.strategy_version): s for s in run.strategies} if run else {}
    closed = [p for p in PaperRepository(x.conn).positions() if p.closed_at is not None]
    rows = []
    for cls in STRATEGIES:
        s = cls(x.cfg)
        v, study = registry.get(s.id, s.version), studied.get((s.id, s.version))
        mine = [p for p in closed if (p.strategy_id, p.strategy_version) == (s.id, s.version)]
        row: dict[str, Any] = {
            "strategy_id": s.id,
            "version": s.version,
            "title": s.title,
            "permitted_regimes": s.parameters()["regimes"],
            "status": v.status if v else None,
            "may_give_candidates": registry.active(s),
            "stages": {r.stage.value: r.passed for r in v.stage_results} if v else {},
            "paper": figures(mine, x.cfg),
            "study": None,
        }
        if study is not None:
            r = study.standard
            row["study"] = {
                "trades": r.total_trades,
                "net_pnl": r.net_pnl,
                "win_rate": r.win_rate,
                "profit_factor": r.profit_factor,
                "expectancy_r": r.expectancy_r,
                "expectancy_low": r.expectancy_low,
                "expectancy_high": r.expectancy_high,
                "max_drawdown_pct": r.max_drawdown_pct,
                "regimes": {k: v.model_dump(mode="json") for k, v in study.regimes.items()},
                "verdicts": [v.model_dump(mode="json") for v in study.verdicts],
            }
        rows.append(row)
    rows.sort(key=_standing)
    data = {
        "note": "a study on stored history is a simulation and proves no future profit",
        "study": {
            "run_id": run.run_id,
            "period_start": run.period_start,
            "period_end": run.period_end,
            "symbols": run.symbols,
            "limitations": run.limitations,
        }
        if run
        else None,
        "strategies": rows,
    }
    missing = () if run else ("no backtest is stored in this database",)
    return View(ViewStatus.OK if run else ViewStatus.PARTIAL, data, None, missing)


# -------------------------------------------------- the simulated account
@dataclass(frozen=True)
class Desk:
    """The account as stored, with everything open and waiting."""

    kind: AccountKind
    at: datetime
    book: Account
    snapshot: AccountSnapshot
    positions: list[PaperPosition]
    marks: dict[str, tuple[Decimal, datetime]]
    pending: list[tuple[TradeProposal, Exposure, Any]]
    days: list[Any]
    last_equity: Decimal


def load_account(conn: sqlite3.Connection, cfg: AppConfig) -> Desk | None:
    repo = PaperRepository(conn)
    found = repo.account()
    if found is None:
        return None
    kind, _, last, at = found
    days = repo.days()
    book = Account.load(cfg.reporting.timezone, repo.ledger(), days)
    if book.day is None:
        book.roll(at, book.wallet)
    marks, positions = repo.marks(), repo.positions()
    pending = []
    for o in repo.orders(live_only=True):
        if o.purpose is OrderPurpose.ENTRY:
            p, a = repo.proposal(o.proposal_id), repo.approval(o.proposal_id)
            assert p is not None
            assert a is not None
            e = Exposure(p.symbol, p.direction, a[0].quantity, p.entry_price, p.stop_loss,
                         a[0].required_margin)  # fmt: skip
            pending.append((p, e, o))
    snap = book.snapshot(
        at,
        [p for p in positions if p.closed_at is None],
        {k: v[0] for k, v in marks.items()},
        sum((e.margin for _, e, _ in pending), ZERO),
    )
    return Desk(kind, at, book, snap, positions, marks, pending, days, last)


_NO_ACCOUNT = "there is no paper account yet (python -m btcbot.execution open)"


def _position(p: PaperPosition, d: Desk, costs: Costs) -> dict[str, Any]:
    body = p.model_dump(mode="json") | {"net_pnl": str(p.net_pnl), "net_r": net_r(p)}
    if p.closed_at is None:
        price, at = d.marks[p.symbol]
        e = Exposure(p.symbol, p.direction, p.open_quantity, price, p.current_stop_loss, p.margin)
        body |= {
            "last_price": str(price),
            "last_price_at": at,
            "unrealised_pnl": str(unrealised(p, price)),
            "remaining_risk": str(e.at_risk(costs)),
        }
    return body


def trading(x: Source, closed: int = 200) -> View:
    d = load_account(x.conn, x.cfg)
    empty: dict[str, Any] = {
        "kind": None,
        "open": [],
        "pending": [],
        "closed": [],
        "closed_total": 0,
    }
    if d is None:
        return View(ViewStatus.EMPTY, empty, None, (_NO_ACCOUNT,))
    costs = Costs.of(x.cfg)
    held = [_position(p, d, costs) for p in d.positions if p.closed_at is None]
    done = sorted((p for p in d.positions if p.closed_at), key=lambda p: p.closed_at or p.opened_at)
    late = [p["symbol"] for p in held if not x.fresh(p["last_price_at"], x.scan_limit)]
    data = {
        "kind": d.kind,
        "open": held,
        "pending": [
            o.model_dump(mode="json")
            | {
                "direction": p.direction,
                "strategy_id": p.strategy_id,
                "stop_loss": str(p.stop_loss),
                "take_profits": [str(t) for t in p.take_profits],
                "risk": str(e.at_risk(costs)),
            }
            for p, e, o in d.pending
        ],
        "closed": [_position(p, d, costs) for p in reversed(done[-closed:])],
        "closed_total": len(done),
        "results": figures(done, x.cfg),
    }
    if late:
        return View(ViewStatus.STALE, data, d.at, (f"the price of {', '.join(late)} is old",))
    return View(ViewStatus.OK, data, d.at)


def position_detail(x: Source, position_id: str) -> dict[str, Any] | None:
    """Everything stored about one position, open or closed, however old."""
    d, repo = load_account(x.conn, x.cfg), PaperRepository(x.conn)
    p = next((p for p in d.positions if p.position_id == position_id), None) if d else None
    if d is None or p is None:
        return None
    approval, proposal = repo.approval(p.proposal_id), repo.proposal(p.proposal_id)
    return {
        "position": _position(p, d, Costs.of(x.cfg)),
        "proposal": proposal.model_dump(mode="json") if proposal else None,
        "approval": approval[0].model_dump(mode="json") if approval else None,
        "states": [t.model_dump(mode="json") for t in repo.transitions(p.proposal_id)],
        "fills": [f.model_dump(mode="json") for f in repo.fills(position_id)],
        "ledger": [
            e.model_dump(mode="json") for e in repo.ledger() if e.position_id == position_id
        ],
    }


def risk(x: Source) -> View:
    limits = x.cfg.risk.model_dump(mode="json")
    d = load_account(x.conn, x.cfg)
    if d is None:
        return View(ViewStatus.EMPTY, {"account": None, "limits": limits}, None, (_NO_ACCOUNT,))
    held = [
        Exposure(p.symbol, p.direction, p.open_quantity, d.marks[p.symbol][0],
                 p.current_stop_loss, p.margin)
        for p in d.positions if p.closed_at is None
    ] + [e for _, e, _ in d.pending]  # fmt: skip
    hourly, repo = {}, MarketRepository(x.conn)
    if held:
        first = d.at - timedelta(hours=x.cfg.portfolio.correlation_hours + 1)
        for s in {BTC, *(e.symbol for e in held)}:
            bars = repo.get_candles(s, Timeframe.H1, first, d.at)
            if bars:
                hourly[s] = Bars.from_candles(bars)
    snap, day = d.snapshot, d.book.today
    p = assess(held, snap, hourly, d.at, x.cfg)
    limit = day.start_of_day_equity * x.cfg.risk.max_daily_loss_pct / 100
    curve = equity_curve(d.days or [day], d.last_equity)
    today = local_date(x.now, x.cfg.reporting.timezone)
    missing = []
    if held and (p.stress_up is None or p.stress_down is None):
        missing.append("no stress result: the relation of a coin with BTC is unknown")
    if day.trading_day != today:
        missing.append(f"the account was last valued on {day.trading_day}")
    data = {
        "kind": d.kind,
        "account": snap.model_dump(mode="json"),
        "limits": limits,
        "day": {
            "trading_day": day.trading_day,
            "start_of_day_equity": str(day.start_of_day_equity),
            "pnl": str(snap.daily_pnl),
            "loss_limit": str(limit),
            "loss_used": str(max(ZERO, -snap.daily_pnl)),
            "loss_left": str(p.loss_budget_left),
            "trades": day.trades,
            "trades_left": max(0, x.cfg.risk.max_new_trades_per_day - day.trades),
            "locked": day.locked,
            "lock_reason": day.lock_reason,
        },
        "portfolio": p.model_dump(mode="json") | {"net_notional": str(p.net_notional)},
        "equity_curve": [{"day": a, "equity": str(b)} for a, b in curve],
        "max_drawdown_pct": drawdown_pct(snap.starting_balance, curve),
        "drawdown_note": "between the values at the end of each day",
    }
    old = held and not x.fresh(d.at, x.scan_limit)
    status = ViewStatus.STALE if old or day.trading_day != today else ViewStatus.OK
    return View(ViewStatus.PARTIAL if status is ViewStatus.OK and missing else status, data,
                d.at, tuple(missing))  # fmt: skip


# --------------------------------------------------------- one coin, close up
def _coin(x: Source) -> tuple[datetime, dict[str, Any]] | None:
    return x.live.latest(VIEW).get(x.symbol)


def _close_up(x: Source, pick: Callable[[dict[str, Any]], dict[str, Any]]) -> View:
    found = _coin(x)
    if found is None:
        return View(ViewStatus.EMPTY, {"symbol": x.symbol}, None,
                    (f"{x.symbol} was not analysed yet",))  # fmt: skip
    at, v = found
    gone = v["view"].get("missing", {})
    every = [str(m) for m in (gone.values() if isinstance(gone, dict) else gone)]
    # What the committee misses besides (BTC dominance, sectors, exposure) is no gap in the
    # candles; the BTC section names it where it matters.
    missing = tuple(m for m in every if m.startswith("timeframe"))
    data = {"symbol": x.symbol} | pick(v)
    return View(_status(1, int(x.fresh(at, x.scan_limit)), missing), data, at, missing)


def structure(x: Source) -> View:
    keys = ("last_bar_closed_at", "close", "trend", "regime", "indicators", "intraday_high",
            "intraday_low", "swings_oldest_first", "valid_structure_events_oldest_first",
            "nearest_zones")  # fmt: skip
    return _close_up(
        x,
        lambda v: {
            "timeframes": {
                tf: {k: f.get(k) for k in keys} for tf, f in v["view"]["timeframes"].items()
            }
        },
    )


def _live_micro(x: Source) -> tuple[bool, dict[str, Any] | None, datetime | None]:
    found = x.live.latest(MICRO).get(x.symbol)
    if found is None:
        return False, None, None
    limit = timedelta(seconds=x.cfg.watchdog.heartbeat_seconds)
    return x.fresh(found[0], limit), found[1], found[0]


def liquidity(x: Source) -> View:
    base = _close_up(
        x,
        lambda v: {
            "levels": {
                tf: {"close": f.get("close"), "nearest": f.get("nearest_liquidity")}
                for tf, f in v["view"]["timeframes"].items()
            }
        },
    )
    ok, m, _ = _live_micro(x)
    keys = ("mid_price", "spread_bps", "bid_depth_usdt", "ask_depth_usdt", "walls", "execution")
    book = {k: m.get(k) for k in (*keys, "notional_usdt")} if ok and m else None
    missing = base.missing if book else (*base.missing, "no live order book")
    status = base.status
    if status is ViewStatus.OK and missing:
        status = ViewStatus.PARTIAL
    if status is ViewStatus.EMPTY and book:
        status = ViewStatus.PARTIAL
    return View(status, base.data | {"book": book}, base.as_of, missing)


def order_flow(x: Source) -> View:
    ok, m, at = _live_micro(x)
    if m is None:
        return View(ViewStatus.EMPTY, {"symbol": x.symbol}, None,
                    ("no live order book and trade flow",))  # fmt: skip
    end = from_epoch_ms(to_epoch_ms(x.now) // 60_000 * 60_000) + timedelta(minutes=1)
    history = x.live.samples(end - timedelta(hours=6), end, x.symbol)
    data = {
        "symbol": x.symbol,
        "current": m,
        "history": [
            {
                "at": s.at,
                "imbalance": s.imbalance,
                "spread_bps": s.spread_bps,
                "quality_score": s.quality_score,
                "state": s.state,
                "open_interest": None if s.open_interest is None else str(s.open_interest),
            }
            for s in history
        ],
    }
    missing = tuple(m.get("unavailable_inputs", ()))
    return View(_status(1, int(ok), missing), data, at, missing)


def btc_influence(x: Source) -> View:
    """Per coin and direction, plus the details of the chosen coin."""
    scans = x.live.newest_scans()
    rows: list[dict[str, Any]] = [
        {
            "symbol": s,
            "at": scans[s].as_of,
            "current": x.fresh(scans[s].as_of, x.scan_limit),
            "stance": scans[s].btc,
            "score": scans[s].btc_scores,
        }
        for s in x.coins
        if s in scans and s != BTC and scans[s].error is None
    ]
    found = _coin(x)
    data = {
        "symbol": x.symbol,
        "coins": rows,
        "detail": found[1]["view"]["btc_influence"] if found else None,
        "meaning": "50 = neutral; BTC gives context and never approves a trade",
    }
    missing = [f"{s} was not judged" for s in x.coins if s != BTC and s not in scans]
    status = _status(len(rows), sum(r["current"] for r in rows), missing)
    return View(status, data, min((r["at"] for r in rows), default=None), tuple(missing))


# ----------------------------------------------------------------- events
def events(x: Source, days: int = 7) -> View:
    repo, cfg = EventRepository(x.conn), x.cfg.events
    specs = [s.spec for s in enabled_sources(cfg)]
    known = Known(
        reports=repo.reports(x.now),
        fetches={s.source_id: repo.fetches(x.now, s.source_id) for s in specs},
        releases=repo.releases(x.now),
    )
    engine = EventRiskEngine(cfg, specs)
    health = engine.health(known, x.now)
    names = {s.source_id: s.name for s in specs}
    agenda: list[dict[str, Any]] = []
    news: list[dict[str, Any]] = []
    for s in build_stories(known.reports, x.now, cfg):
        row = {
            "title": s.primary().title,
            "source": s.primary().source_name,
            "url": s.primary().source_url,
            "category": s.category(),
            "verification": s.verification(cfg.min_independent_origins),
        }
        for start, end in s.windows():
            if x.now <= end and start <= x.now + timedelta(days=days):
                agenda.append(row | {"start": start, "end": end, "macro_kind": s.macro_kind()})
        if not s.windows() and x.now - s.published_at() <= timedelta(days=days):
            news.append(
                row | {"published_at": s.published_at(), "known_at": s.first_retrieved_at()}
            )
    failing = [h for h in health if h.state.value != "OK"]
    data = {
        "assessments": [
            a.model_dump(mode="json") | {"entries_allowed": a.entries_allowed}
            for a in engine.assess_all(x.coins, x.now, known)
        ],
        "agenda": sorted(agenda, key=lambda e: e["start"]),
        "news": sorted(news, key=lambda e: e["published_at"], reverse=True)[:50],
        "sources": [
            h.model_dump(mode="json") | {"name": names.get(h.source_id, h.source_id)}
            for h in health
        ],
        "note": "titles come from the publishers and are shown as they were published",
    }
    missing = tuple(f"{h.source_id}: {h.state.value}, {h.detail}" for h in failing)
    seen = [h.last_success_at for h in health if h.last_success_at]
    if not seen:
        return View(ViewStatus.EMPTY, data, None, missing)
    return View(ViewStatus.PARTIAL if failing else ViewStatus.OK, data, min(seen), missing)


# ------------------------------------------------------ memory, supervisor
def memory(x: Source) -> View:
    repo = MemoryRepository(x.conn)
    tries = ExperimentRepository(x.conn)
    data = overview(repo, x.cfg, x.now)
    data["experiments"] = [
        {
            "experiment_id": e.experiment_id,
            "strategy_id": e.strategy_id,
            "candidate_version": e.candidate_version,
            "started_at": e.started_at,
            "conclusion": r.conclusion if r else None,
            "trades": r.trades if r else None,
            "average_r": r.average_r if r else None,
        }
        for e, r in reversed(tries.experiments())
    ]
    data["proposals"] = [p.model_dump(mode="json") for p in reversed(tries.proposals())]
    data["note"] = "STUDY = simulated history, PAPER = this account. Neither is a real trade."
    if not data["decisions"]:
        return View(ViewStatus.EMPTY, data, None, ("no decision is remembered yet",))
    return View(ViewStatus.OK, data, x.now)


def reviews(x: Source, start: datetime | None = None) -> list[SupervisorReview]:
    rows = x.conn.execute(
        "SELECT payload FROM supervisor_reviews WHERE completed_at_ms >= ?"
        " ORDER BY completed_at_ms DESC LIMIT 200",
        (to_epoch_ms(start) if start else 0,),
    )
    return [SupervisorReview.model_validate_json(r[0]) for r in rows]


def supervisor(x: Source) -> View:
    found = reviews(x)[:50]
    if not found:
        return View(ViewStatus.EMPTY, {"reviews": []}, None,
                    ("the supervisor has not reviewed a proposal yet",))  # fmt: skip
    return View(ViewStatus.OK, {"reviews": [r.model_dump(mode="json") for r in found]},
                found[0].completed_at)  # fmt: skip


def results_by(
    closed: Sequence[PaperPosition], cfg: AppConfig, regimes: Mapping[str, str]
) -> dict[str, dict[str, dict[str, Any]]]:
    """The four ways in which results are split, in one place."""
    return {
        "strategy": grouped(closed, lambda p: f"{p.strategy_id} {p.strategy_version}", cfg),
        "coin": grouped(closed, lambda p: p.symbol, cfg),
        "direction": grouped(closed, lambda p: p.direction.value, cfg),
        "regime": grouped(closed, lambda p: regimes.get(p.proposal_id, "UNKNOWN"), cfg),
    }


def regimes_of(conn: sqlite3.Connection, closed: Sequence[PaperPosition]) -> dict[str, str]:
    """The regime at the decision, as remembered."""
    repo, out = MemoryRepository(conn), {}
    for p in closed:
        r = repo.about("PAPER", p.proposal_id)
        if r is not None and r.features.regime is not None:
            out[p.proposal_id] = r.features.regime.value
    return out


#: Section name -> view. ``system`` and ``reports`` are added by the API.
SECTIONS: dict[str, Callable[[Source], View]] = {
    "market": market,
    "scanner": scanner,
    "committee": committee,
    "strategies": strategies,
    "watching": watching,
    "ai-trial": ai_trial,
    "trading": trading,
    "risk": risk,
    "structure": structure,
    "liquidity": liquidity,
    "orderflow": order_flow,
    "btc": btc_influence,
    "events": events,
    "memory": memory,
    "supervisor": supervisor,
}


def as_json(v: Any) -> Any:
    """Plain JSON values: decimals as text, times in UTC with offset."""
    return json.loads(json.dumps(v, default=_plain))


def _plain(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, set | frozenset | tuple):
        return list(v)
    return str(v)
