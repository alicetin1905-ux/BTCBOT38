"""The daily, weekly and monthly reports (spec §25).

Every section says on what it is based: the paper account, observed data, a simulation on
stored history, or trades that were never made. Results of different kinds are never added
up. What was not measured is reported as missing.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import cached_property
from statistics import median
from typing import Any

import btcbot
from btcbot.btc_influence.engine import BTC
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import CommitteeDecision
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.memory import Alternative, DecisionKind, digest
from btcbot.contracts.operations import (
    Basis,
    CoinScan,
    MarketSample,
    PeriodKind,
    PeriodReport,
    ReportSection,
    SectionState,
)
from btcbot.contracts.paper import AccountKind, Fill, LedgerEntry, LedgerKind
from btcbot.contracts.trading import OrderPurpose, PaperPosition
from btcbot.core.time import to_epoch_ms
from btcbot.events.dedup import build_stories
from btcbot.memory.alternatives import one_per_setup
from btcbot.reporting.figures import (
    Curve,
    drawdown_pct,
    equity_curve,
    figures,
    grouped,
    net_r,
    risk_adjusted,
)
from btcbot.reporting.periods import Period
from btcbot.reporting.views import (
    Desk,
    Source,
    as_json,
    load_account,
    rank,
    regimes_of,
    results_by,
    scan_row,
    strategies,
)
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.experiment_repo import ExperimentRepository
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository

ZERO = Decimal(0)
C, P, N, M = SectionState.COMPLETE, SectionState.PARTIAL, SectionState.NOTHING, SectionState.MISSING
PAPER, OBSERVED, HYPOTHETICAL, SIMULATION = (
    Basis.PAPER,
    Basis.OBSERVED,
    Basis.HYPOTHETICAL,
    Basis.SIMULATION,
)
#: State, note, content.
Part = tuple[SectionState, str, dict[str, Any]]
NO_ACCOUNT: Part = (M, "there is no paper account yet", {})
_MINUTE = timedelta(minutes=1)
_SCAN = Timeframe.M5.duration


def _sum(xs: Sequence[Decimal]) -> str:
    return str(sum(xs, ZERO))


@dataclass(frozen=True)
class Facts:
    """Everything stored about one period, read once. Nothing after ``until`` is used."""

    conn: sqlite3.Connection
    cfg: AppConfig
    period: Period
    now: datetime

    @property
    def until(self) -> datetime:
        return min(self.now, self.period.end)

    @cached_property
    def scans(self) -> list[CoinScan]:
        return LiveRepository(self.conn).scans(self.period.start, self.until)

    @cached_property
    def samples(self) -> list[MarketSample]:
        return LiveRepository(self.conn).samples(self.period.start, self.until)

    @cached_property
    def account(self) -> Desk | None:
        found = load_account(self.conn, self.cfg)
        return found if found is not None and found.kind is AccountKind.PAPER else None

    @cached_property
    def closed(self) -> list[PaperPosition]:
        if self.account is None:
            return []
        return [p for p in self.account.positions if self.period.holds(p.closed_at)]

    @cached_property
    def opened(self) -> list[PaperPosition]:
        if self.account is None:
            return []
        return [p for p in self.account.positions if self.period.holds(p.opened_at)]

    @cached_property
    def ledger(self) -> list[LedgerEntry]:
        found = PaperRepository(self.conn).ledger() if self.account else []
        return [e for e in found if self.period.holds(e.at)]

    @cached_property
    def curve(self) -> tuple[Decimal, Curve] | None:
        """Equity at the start of the period and at the end of its recorded days."""
        if self.account is None:
            return None
        days = self.account.days
        whole = equity_curve(days, self.account.last_equity)
        mine = [(d, e) for d, e in whole if self.period.has(d)]
        if not mine:
            return None
        first = next(d for d in days if self.period.has(d.trading_day))
        return first.start_of_day_equity, mine

    @cached_property
    def decisions(self) -> list[tuple[str, CommitteeDecision]]:
        rows = self.conn.execute(
            "SELECT symbol, payload FROM committee_decisions"
            " WHERE completed_at_ms>=? AND completed_at_ms<? ORDER BY completed_at_ms",
            (to_epoch_ms(self.period.start), to_epoch_ms(self.until)),
        )
        return [(r[0], CommitteeDecision.model_validate_json(r[1])) for r in rows]

    @cached_property
    def coverage(self) -> tuple[float, float]:
        """Share of the minutes with a measurement, and of the 5M closes with a judgement."""
        coins = len(self.cfg.universe.symbols)
        span = self.until - self.period.start
        minutes, closes = span // _MINUTE * coins, span // _SCAN * coins
        good = sum(s.error is None for s in self.scans)
        return (
            min(1.0, len(self.samples) / minutes) if minutes else 0.0,
            min(1.0, good / closes) if closes else 0.0,
        )

    def observed(self, share: float, what: str) -> tuple[SectionState, str]:
        """COMPLETE only when nearly everything was measured."""
        if share == 0:
            return M, f"no {what} is stored for this period"
        if share < 0.99:
            return P, f"{share:.0%} of the {what}s of this period are stored"
        return C, ""


# ----------------------------------------------------------- observed market
def _day_bars(f: Facts, symbol: str) -> dict[str, Any]:
    p, step = f.period, Timeframe.M5.duration
    bars = MarketRepository(f.conn).prices(symbol, Timeframe.M5, p.start, f.until)
    want = (f.until - p.start) // step
    out: dict[str, Any] = {"symbol": symbol, "bars": len(bars), "missing_bars": want - len(bars)}
    if not bars:
        return out | dict.fromkeys(("open", "close", "high", "low", "change_pct", "range_pct"))
    x = list(bars.values())
    first, last = x[0][0], x[-1][3]
    high, low = max(b[1] for b in x), min(b[2] for b in x)
    return out | {
        "open": first,
        "close": last,
        "high": high,
        "low": low,
        "change_pct": float(last / first - 1) * 100,
        "range_pct": float((high - low) / first) * 100,
    }


def market_conditions(f: Facts) -> Part:
    rows = [_day_bars(f, s) for s in f.cfg.universe.symbols]
    known = [r for r in rows if r["change_pct"] is not None]
    if not known:
        return M, "no candle is stored for this period", {}
    regimes = Counter(s.regime.value for s in f.scans if s.regime is not None)
    gaps = sum(r["missing_bars"] for r in rows)
    data = {
        "coins": rows,
        "rising": sum(r["change_pct"] > 0 for r in known),
        "falling": sum(r["change_pct"] < 0 for r in known),
        "regime_judgements": dict(regimes),
    }
    return (P, f"{gaps} candles of 5 minutes are missing", data) if gaps else (C, "", data)


def btc_market(f: Facts) -> Part:
    row = _day_bars(f, BTC)
    if not row["bars"]:
        return M, "no BTC candle is stored for this period", {}
    mine = [s for s in f.scans if s.symbol == BTC and s.regime is not None]
    vol = [s.volatility_pct for s in mine if s.volatility_pct is not None]
    changes = [
        {"at": s.as_of, "regime": s.regime}
        for i, s in enumerate(mine)
        if i == 0 or mine[i - 1].regime is not s.regime
    ]
    data = row | {"regimes": changes, "median_volatility_pct": median(vol) if vol else None}
    notes = []
    if row["missing_bars"]:
        notes.append(f"{row['missing_bars']} candles are missing")
    if not mine:
        notes.append("the regime was not judged")
    return P if notes else C, "; ".join(notes), data


def btc_influence(f: Facts) -> Part:
    state, note = f.observed(f.coverage[1], "judgement")
    rows = []
    for s in f.cfg.universe.symbols:
        mine = [x for x in f.scans if x.symbol == s and x.error is None]
        if s == BTC or not mine:
            continue
        row: dict[str, Any] = {"symbol": s, "judgements": len(mine)}
        for d in Direction:
            scores = [v for x in mine if (v := x.btc_scores.get(d.value)) is not None]
            row[d.value] = {
                "average_score": sum(scores) / len(scores) if scores else None,
                "stances": dict(Counter(x.btc[d.value].value for x in mine if d.value in x.btc)),
            }
        rows.append(row)
    return state, note, {"coins": rows} if rows else {}


# ------------------------------------------------------ candidates, refusals
def _candidates(f: Facts, d: Direction) -> Part:
    """One row per setup, the newest judgement of it, in the order of the scanner."""
    state, note = f.observed(f.coverage[1], "judgement")
    if state is M:
        return state, note, {}
    found: dict[str, dict[str, Any]] = {}
    for scan in f.scans:
        row = scan_row(scan, None, current=True)
        if row["signal"] != d.value:
            continue
        key = next(
            str(n.signal.setup_id) for n in scan.notes if n.signal and n.strategy_id in
            row["strategies"]
        )  # fmt: skip
        first = found.get(key, row)["at"]
        found[key] = row | {"setup_id": key, "first_seen": first}
    if not found:
        return (state if state is P else N), note, {"setups": 0, "strongest": []}
    rows = rank(list(found.values()))
    return state, note, {"setups": len(rows), "strongest": rows[:10]}


def long_candidates(f: Facts) -> Part:
    return _candidates(f, Direction.LONG)


def short_candidates(f: Facts) -> Part:
    return _candidates(f, Direction.SHORT)


def no_trade(f: Facts) -> Part:
    state, note = f.observed(f.coverage[1], "judgement")
    quiet = [s for s in f.scans if not s.candidates or s.blockers]
    blockers = Counter(b.split(": last closed")[0] for s in quiet for b in s.blockers)
    refused = [(s, d) for s, d in f.decisions if d.final_action is SignalAction.NO_TRADE]
    if state is M and not refused:
        return state, note, {}
    return (
        state,
        note,
        {
            "judgements": len(f.scans),
            "without_a_permitted_trade": len(quiet),
            "reasons": dict(blockers.most_common(10)),
            "committee": [
                {"symbol": s, "at": d.as_of, "outcome": d.outcome, "reason": d.rationale}
                for s, d in refused
            ],
        },
    )


def _trade(p: PaperPosition, until: datetime) -> dict[str, Any]:
    """As it was at ``until``: a later close belongs to a later report."""
    done = p.closed_at is not None and p.closed_at < until
    return {
        "position_id": p.position_id,
        "symbol": p.symbol,
        "direction": p.direction,
        "strategy": f"{p.strategy_id} {p.strategy_version}",
        "state": "CLOSED" if done else "OPEN",
        "opened_at": p.opened_at,
        "closed_at": p.closed_at if done else None,
        "entry_price": p.entry_price,
        "first_stop_loss": p.initial_stop_loss,
        "net_pnl": p.net_pnl if done else None,
        "net_r": net_r(p) if done else None,
    }


def executed(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    data = {
        "opened": [_trade(p, f.until) for p in f.opened],
        "closed": [_trade(p, f.until) for p in f.closed],
    }
    return (C if f.opened or f.closed else N), "", data


def rejected(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    rows = f.conn.execute(
        "SELECT p.symbol, p.strategy_id, json_extract(p.payload, '$.direction'), a.decided_at_ms,"
        " json_extract(a.payload, '$.approval.rejection_reasons')"
        " FROM risk_approvals a JOIN trade_proposals p ON p.proposal_id=a.proposal_id"
        " WHERE a.approved=0 AND a.decided_at_ms>=? AND a.decided_at_ms<? ORDER BY a.decided_at_ms",
        (to_epoch_ms(f.period.start), to_epoch_ms(f.until)),
    ).fetchall()
    found = [
        {"symbol": r[0], "strategy": r[1], "direction": r[2], "reasons": json.loads(r[4])}
        for r in rows
    ]
    return (C if found else N), "", {"refused_by_the_risk_engine": found}


def disagreements(f: Facts) -> Part:
    if not f.decisions:
        return N, "the committee took no decision in this period", {}
    rows = [
        {"symbol": s, "at": d.as_of, "outcome": d.outcome, "veto": d.risk_veto,
         "disagreements": d.disagreements}
        for s, d in f.decisions if d.disagreements
    ]  # fmt: skip
    return (C if rows else N), "", {"decisions": len(f.decisions), "with_disagreement": rows}


def strategy_selection(f: Facts) -> Part:
    state, note = f.observed(f.coverage[1], "judgement")
    if state is M:
        return state, note, {}
    rows: dict[str, dict[str, Any]] = {}
    setups: defaultdict[str, set[str]] = defaultdict(set)
    for scan in f.scans:
        for n in scan.notes:
            key = f"{n.strategy_id} {n.strategy_version}"
            row = rows.setdefault(key, {"judgements": 0, "signals": 0, "approved": n.approved})
            row["judgements"] += 1
            row["signals"] += n.signal is not None
            row["approved"] = n.approved
            if n.signal is not None and n.signal.setup_id:
                setups[key].add(f"{scan.symbol} {n.signal.setup_id}")
    for key, row in rows.items():
        row["setups"] = len(setups[key])
    if not any(r["approved"] for r in rows.values()):
        note = "; ".join(x for x in (note, "no strategy is approved, so none may trade") if x)
    return state, note, {"strategies": rows}


def microstructure(f: Facts) -> Part:
    state, note = f.observed(f.coverage[0], "measurement")
    if state is M:
        return state, note, {}
    rows = []
    for s in f.cfg.universe.symbols:
        mine = [x for x in f.samples if x.symbol == s]
        spread = sorted(x.spread_bps for x in mine if x.spread_bps is not None)
        slip = [x.est_slippage_bps for x in mine if x.est_slippage_bps is not None]
        rows.append(
            {
                "symbol": s,
                "minutes": len(mine),
                "states": dict(Counter(x.state.value for x in mine)),
                "median_spread_bps": median(spread) if spread else None,
                "wide_spread_bps": spread[int(0.95 * (len(spread) - 1))] if spread else None,
                "median_slippage_bps": median(slip) if slip else None,
                "advised_against": sum(x.reject_recommended for x in mine),
            }
        )
    return state, note, {"coins": rows, "wide": "95 of 100 minutes had this spread or less"}


def event_risks(f: Facts) -> Part:
    repo, p = EventRepository(f.conn), f.period
    log = f.conn.execute(
        "SELECT source_id, SUM(ok), COUNT(*) FROM event_fetches WHERE at_ms>=? AND at_ms<?"
        " GROUP BY source_id",
        (to_epoch_ms(p.start), to_epoch_ms(f.until)),
    ).fetchall()
    if not log:
        return M, "no source was read in this period", {}
    planned, news = [], []
    for s in build_stories(repo.reports(f.until), f.until, f.cfg.events):
        row = {"title": s.primary().title, "source": s.primary().source_name}
        planned += [
            row | {"start": a, "end": b} for a, b in s.windows() if a < p.end and b > p.start
        ]
        if not s.windows() and p.holds(s.first_retrieved_at()):
            news.append(row | {"published_at": s.published_at()})
    counts = Counter(s.event_restriction.value for s in f.scans if s.event_restriction is not None)
    failed = [f"{r[0]} failed {r[2] - r[1]} of {r[2]} times" for r in log if r[1] < r[2]]
    data = {
        "planned_events": sorted(planned, key=lambda e: str(e["start"])),
        "publications": news[:50],
        "restrictions_by_judgement": dict(counts),
        "blocked_judgements": sum(
            v
            for k, v in counts.items()
            if EventRestriction(k).rank >= EventRestriction.BLOCK_NEW_ENTRIES.rank
        ),
    }
    return (P, "; ".join(failed), data) if failed else (C, "", data)


# ------------------------------------------------------------------ money
def pnl(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    booked = [e.amount for e in f.ledger if e.kind is not LedgerKind.START]
    if f.curve is None:
        return N, "the account was not valued in this period", {"booked": _sum(booked)}
    start, curve = f.curve
    end = curve[-1][1]
    return C, "", {
        "starting_equity": start,
        "ending_equity": end,
        "pnl": end - start,
        "return_pct": float(end / start - 1) * 100 if start else None,
        "booked": _sum(booked),
        "change_in_unrealised": end - start - sum(booked, ZERO),
        "closed_trades": figures(f.closed, f.cfg),
    }  # fmt: skip


def costs(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    fees = [-e.amount for e in f.ledger if e.kind is LedgerKind.FEE]
    funding = [-e.amount for e in f.ledger if e.kind is LedgerKind.FUNDING]
    unknown = sum(
        p.missing_funding for p in {p.position_id: p for p in f.opened + f.closed}.values()
    )
    data = {"fees_paid": _sum(fees), "funding_paid": _sum(funding), "unknown_funding": unknown}
    if unknown:
        return P, f"funding was unknown at {unknown} moments and is not included", data
    return (C if fees or funding else N), "", data


def drawdown(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    if f.curve is None:
        return N, "the account was not valued in this period", {}
    whole = equity_curve(f.account.days, f.account.last_equity)
    before = [(d, e) for d, e in whole if d <= f.period.last]
    data = {
        "in_this_period_pct": drawdown_pct(*f.curve),
        "since_the_start_pct": drawdown_pct(f.account.book.start, before),
        "measured": "between the values at the end of each day",
    }
    return C, "", data


def limits(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    r = f.cfg.risk
    rows = [
        {
            "trading_day": d.trading_day,
            "trades": d.trades,
            "trades_allowed": r.max_new_trades_per_day,
            "loss_limit": d.start_of_day_equity * r.max_daily_loss_pct / 100,
            "locked": d.locked,
            "lock_reason": d.lock_reason,
        }
        for d in f.account.days
        if f.period.has(d.trading_day)
    ]
    data = {"days": rows, "limits": r.model_dump(mode="json")}
    return (C if rows else N), "", data


# ------------------------------------------------------ system and learning
def system_health(f: Facts) -> Part:
    live = LiveRepository(f.conn)
    changes = live.health_changes(f.period.start, f.until)
    kinds = f.conn.execute(
        "SELECT kind, severity, COUNT(*) FROM data_quality_events"
        " WHERE detected_at_ms>=? AND detected_at_ms<? GROUP BY 1, 2 ORDER BY 1, 2",
        (to_epoch_ms(f.period.start), to_epoch_ms(f.until)),
    )
    minutes, closes = f.coverage
    data = {
        "minutes_measured": minutes,
        "closes_judged": closes,
        "failed_judgements": sum(s.error is not None for s in f.scans),
        "changes": [c for c in changes if c["state"] != "OK"][-50:],
        "data_problems": [{"kind": r[0], "severity": r[1], "times": r[2]} for r in kinds],
    }
    state, note = f.observed(minutes, "measurement")
    return state, note, data


def learning(f: Facts) -> Part:
    p, memory, tries = f.period, MemoryRepository(f.conn), ExperimentRepository(f.conn)
    records = [r for r in memory.records(f.until) if p.holds(r.as_of)]
    ran = [
        {"experiment": e.experiment_id, "strategy": f"{e.strategy_id} {e.candidate_version}",
         "conclusion": r.conclusion if r else None}
        for e, r in tries.experiments() if p.holds(e.started_at)
    ]  # fmt: skip
    ideas = [
        {"proposal": x.proposal_id, "strategy": x.strategy_id, "hypothesis": x.hypothesis}
        for x in tries.proposals()
        if p.holds(x.created_at)
    ]
    data = {
        "remembered": dict(Counter(f"{r.source.split()[0]} {r.kind.value}" for r in records)),
        "experiments": ran,
        "ideas": ideas,
    }
    return (C if records or ran or ideas else N), "", data


# ----------------------------------------------------------- week and month
def _results(name: str) -> Callable[[Facts], Part]:
    def section(f: Facts) -> Part:
        if f.account is None:
            return NO_ACCOUNT
        found = results_by(f.closed, f.cfg, regimes_of(f.conn, f.closed))[name]
        unknown = found.get("UNKNOWN", {}).get("trades", 0) if name == "regime" else 0
        if unknown:
            return P, f"the regime of {unknown} trades was not remembered", {"groups": found}
        return (C if found else N), "", {"groups": found}

    return section


def overall(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    return (C if f.closed else N), "", figures(f.closed, f.cfg)


def execution_quality(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    fills: list[Fill] = [x for x in PaperRepository(f.conn).fills() if f.period.holds(x.at)]
    if not fills:
        return N, "", {}
    value = sum((x.price * x.quantity for x in fills), ZERO)
    orders = [o for o in PaperRepository(f.conn).orders()
              if o.purpose is OrderPurpose.ENTRY and f.period.holds(o.created_at)]  # fmt: skip
    return C, "simulated fills: real ones can be worse", {
        "fills": len(fills),
        "slippage_bps": float(sum((x.slippage for x in fills), ZERO) / value) * 10_000,
        "fees_bps": float(sum((x.fee for x in fills), ZERO) / value) * 10_000,
        "maker_share": sum(x.maker for x in fills) / len(fills),
        "entry_orders": dict(Counter(o.status.value for o in orders)),
    }  # fmt: skip


def missed(f: Facts) -> Part:
    """Refused trades of this period that would have won. They were never made."""
    memory = MemoryRepository(f.conn)
    refused = one_per_setup(
        [r for r in memory.records(f.until)
         if r.source == "PAPER" and r.kind is DecisionKind.REJECTED and f.period.holds(r.as_of)]
    )  # fmt: skip
    if not refused:
        return N, "", {}
    after = memory.outcomes(f.now, Alternative.AS_SIGNALLED)
    known = [(r, after[r.record_id]) for r in refused if r.record_id in after]
    won = [(r, o) for r, o in known if o.net_r > 0]
    data = {
        "refused": len(refused),
        "followed": len(known),
        "would_have_won": len(won),
        "sum_r": _sum([o.net_r for _, o in known]),
        "best": [
            {"symbol": r.symbol, "at": r.as_of, "strategy": r.strategy_id, "net_r": o.net_r,
             "stopped_by": r.stopped_by, "reasons": r.reasons}
            for r, o in sorted(won, key=lambda x: -x[1].net_r)[:10]
        ],
    }  # fmt: skip
    note = "never made and not part of any result; a refusal can be right and still miss a profit"
    return (C if len(known) == len(refused) else P), note, data


def false_signals(f: Facts) -> Part:
    """Closed trades that lost without reaching the first target."""
    if f.account is None:
        return NO_ACCOUNT
    repo, rows = PaperRepository(f.conn), []
    for p in f.closed:
        reached = {x.purpose for x in repo.fills(p.position_id)}
        if p.net_pnl < 0 and OrderPurpose.TP1 not in reached:
            rows.append(_trade(p, f.until))
    return (C if rows else N), "", {"trades": len(f.closed), "false": rows}


def weaknesses(f: Facts) -> Part:
    """Groups of closed paper trades that lost, only with enough trades to say so."""
    if f.account is None:
        return NO_ACCOUNT
    need, found = f.cfg.tournament.min_trades_per_regime, []
    done = [p for p in f.account.positions if p.closed_at and p.closed_at < f.until]
    for name, groups in results_by(done, f.cfg, regimes_of(f.conn, done)).items():
        for key, x in groups.items():
            high = x["average_r_high"]
            if x["trades"] >= need and high is not None and high < 0:
                found.append({"group": name, "name": key, "average_r": x["average_r"],
                              "trades": x["trades"]})  # fmt: skip
    note = f"over all {len(done)} trades so far; a group needs {need} trades"
    return (C if found else N), note, {"weaknesses": found}


def hypotheses(f: Facts) -> Part:
    tries = ExperimentRepository(f.conn)
    tested = {e.proposal_id for e, _ in tries.experiments()}
    rows = [
        {"proposal": x.proposal_id, "strategy": x.strategy_id, "hypothesis": x.hypothesis,
         "made_at": x.created_at}
        for x in tries.proposals() if x.proposal_id not in tested and x.created_at < f.until
    ]  # fmt: skip
    return (C if rows else N), "ideas to test, not advice to change anything", {"open": rows}


def equity(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    if f.curve is None:
        return N, "the account was not valued in this period", {}
    start, curve = f.curve
    return C, "", {"start": start, "days": [{"day": d, "equity": e} for d, e in curve]}


def adjusted(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    if f.curve is None:
        return N, "the account was not valued in this period", {}
    whole = equity_curve(f.account.days, f.account.last_equity)
    data = risk_adjusted(f.account.book.start, [(d, e) for d, e in whole if d <= f.period.last])
    note = "since the start of the account, because one month is too short"
    return (C if data["sharpe"] is not None else P), note, data


def confidence(f: Facts) -> Part:
    if f.account is None:
        return NO_ACCOUNT
    done = [p for p in f.account.positions if p.closed_at and p.closed_at < f.until]
    if not done:
        return N, "no closed trade yet", {}
    groups = grouped(done, lambda p: f"{p.strategy_id} {p.strategy_version}", f.cfg)
    keep = ("trades", "average_r", "average_r_low", "average_r_high", "sufficient", "note")
    data = {k: {a: v[a] for a in keep} for k, v in groups.items()}
    enough = all(v["sufficient"] for v in data.values())
    return (C if enough else P), "" if enough else "too few trades for a conclusion", data


def stability(f: Facts) -> Part:
    """Result per ISO week and strategy: one good week says little."""
    if f.account is None:
        return NO_ACCOUNT
    out: dict[str, dict[str, Any]] = {}
    for p in f.closed:
        assert p.closed_at is not None
        y, w, _ = p.closed_at.isocalendar()
        row = out.setdefault(f"{p.strategy_id} {p.strategy_version}", {})
        week = row.setdefault(f"{y}-W{w:02}", {"trades": 0, "net_pnl": ZERO})
        week["trades"] += 1
        week["net_pnl"] += p.net_pnl
    return (C if out else N), "", {"weeks": out}


def validation(f: Facts) -> Part:
    """Where every strategy version stands today, with its study on stored history."""
    v = strategies(Source(f.conn, f.cfg, f.now))
    rows = [
        {k: r[k] for k in ("strategy_id", "version", "status", "may_give_candidates", "study")}
        for r in v.data["strategies"]
    ]
    note = "at the moment of this report; a simulation, not a result of the paper account"
    if v.data["study"] is None:
        return P, f"no backtest is stored; {note}", {"strategies": rows}
    return C, note, {"strategies": rows, "study": v.data["study"]}


# ------------------------------------------------------------------ layout
Sections = tuple[tuple[str, str, Basis, Callable[[Facts], Part]], ...]
DAILY: Sections = (
    ("market", "Market conditions", OBSERVED, market_conditions),
    ("btc", "BTC market analysis", OBSERVED, btc_market),
    ("btc_influence", "BTC influence on altcoins", OBSERVED, btc_influence),
    ("long", "Strongest LONG candidates", OBSERVED, long_candidates),
    ("short", "Strongest SHORT candidates", OBSERVED, short_candidates),
    ("no_trade", "NO TRADE decisions", OBSERVED, no_trade),
    ("executed", "Executed paper trades", PAPER, executed),
    ("rejected", "Rejected setups", PAPER, rejected),
    ("disagreements", "Committee disagreements", OBSERVED, disagreements),
    ("strategies", "Strategy selection", OBSERVED, strategy_selection),
    ("microstructure", "Microstructure conditions", OBSERVED, microstructure),
    ("events", "News and event risks", OBSERVED, event_risks),
    ("pnl", "Daily profit and loss", PAPER, pnl),
    ("costs", "Fees and funding", PAPER, costs),
    ("drawdown", "Drawdown", PAPER, drawdown),
    ("limits", "Risk limit status", PAPER, limits),
    ("system", "System health", OBSERVED, system_health),
    ("learning", "Learning observations", OBSERVED, learning),
)
WEEKLY: Sections = (
    ("result", "Result of the week", PAPER, pnl),
    ("overall", "Win rate, profit factor and expectancy", PAPER, overall),
    ("by_strategy", "Strategy performance", PAPER, _results("strategy")),
    ("by_coin", "Coin performance", PAPER, _results("coin")),
    ("by_direction", "Long and short performance", PAPER, _results("direction")),
    ("by_regime", "Regime performance", PAPER, _results("regime")),
    ("drawdown", "Drawdown", PAPER, drawdown),
    ("execution", "Execution quality", PAPER, execution_quality),
    ("missed", "Missed opportunities", HYPOTHETICAL, missed),
    ("false_signals", "False signals", PAPER, false_signals),
    ("weaknesses", "Strategy weaknesses", PAPER, weaknesses),
    ("hypotheses", "Recommended research hypotheses", SIMULATION, hypotheses),
)
MONTHLY: Sections = (
    ("equity", "Equity curve", PAPER, equity),
    ("result", "Monthly return", PAPER, pnl),
    ("drawdown", "Maximum drawdown", PAPER, drawdown),
    ("by_strategy", "Strategy comparison", PAPER, _results("strategy")),
    ("adjusted", "Risk-adjusted figures", PAPER, adjusted),
    ("by_regime", "Regime analysis", PAPER, _results("regime")),
    ("confidence", "Statistical confidence", PAPER, confidence),
    ("stability", "Strategy stability", PAPER, stability),
    ("validation", "Validation status", SIMULATION, validation),
)
LAYOUT: Mapping[PeriodKind, Sections] = {
    PeriodKind.DAILY: DAILY,
    PeriodKind.WEEKLY: WEEKLY,
    PeriodKind.MONTHLY: MONTHLY,
}


def build(conn: sqlite3.Connection, cfg: AppConfig, period: Period, now: datetime) -> PeriodReport:
    """The report as it can be made at ``now``. Final only after the period has ended."""
    if now < period.start:
        raise ValueError(f"{period.label} has not started")
    f, sections = Facts(conn, cfg, period, now), []
    for key, title, basis, make in LAYOUT[period.kind]:
        try:
            state, note, data = make(f)
        except Exception as e:  # one broken section must not hide the others
            state, note, data = M, f"could not be made: {type(e).__name__}: {e}"[:300], {}
        sections.append(ReportSection(key=key, title=title, state=state, basis=basis, note=note,
                                      data=as_json(data)))  # fmt: skip
    content = {
        "kind": period.kind,
        "label": period.label,
        "timezone": cfg.reporting.timezone,
        "period_start": period.start,
        "period_end": period.end,
        "generated_at": now,
        "final": now >= period.end,
        "code_version": btcbot.__version__,
        "config_fingerprint": fingerprint(cfg),
    }
    body = as_json(content) | {"sections": [s.model_dump(mode="json") for s in sections]}
    return PeriodReport(report_id=digest(body)[:32], sections=tuple(sections), **content)
