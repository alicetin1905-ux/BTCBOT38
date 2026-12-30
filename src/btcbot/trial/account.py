"""The accounts of the trial, calculated from what was decided. Each starts with the balance
of the settings and has the limits, costs, stops and targets of the paper account.

``AI``: the trades the AI chose. ``RULES``: every signal of its own strategies at the moments the AI
was asked, without its judgement. Moments without an answer count on neither.
``PRACTICE``: the trades it had to choose (D-180), from its first question on.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from btcbot.backtest.identity import sha
from btcbot.backtest.watch import RULES, complete, play
from btcbot.btc_influence.engine import BTC
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import canonical_json
from btcbot.contracts.common import Timeframe
from btcbot.contracts.trial import (
    Playbook,
    Side,
    Trial,
    TrialDecision,
    TrialEntry,
    TrialOutcome,
)
from btcbot.contracts.watching import WatchedSignal, WatchResult
from btcbot.core.time import floor, local_day_bounds
from btcbot.storage.db import connect_read_only
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.trial_repo import TrialRepository

M5 = Timeframe.M5.duration
LIMITATIONS = (
    "an experiment: no order was placed, also not on the paper account",
    "nobody approved or validated these strategies; the AI wrote them",
    "contract steps are read from the candles; leverage and minimum value are assumptions",
    "the AI may remember old prices, so its test on stored candles proves little",
)
#: Enough closed trades to compare the accounts at all.
NEEDED = 100


def wanted(cfg: AppConfig, now: datetime) -> Trial:
    """What the settings ask to try, as a trial that would start now."""
    raw, start = cfg.model_dump(mode="json"), floor(now, M5)
    symbols = tuple(cfg.universe.symbols)
    rules = sha({"symbols": sorted(symbols), **{k: raw[k] for k in RULES}})
    return Trial(
        trial_id=f"trial-{sha([rules, start])[:20]}",
        rules_hash=rules,
        symbols=symbols,
        started_at=start,
    )


def current(repo: TrialRepository, cfg: AppConfig, now: datetime) -> Trial | None:
    """The trial that goes on, if no limit, cost or coin has changed since its start."""
    last = repo.newest()
    return last if last and last.rules_hash == wanted(cfg, now).rules_hash else None


def register(repo: TrialRepository, cfg: AppConfig, now: datetime) -> Trial:
    found = current(repo, cfg, now)
    if found is None:
        found = wanted(cfg, now)
        repo.start(found)
    return found


def said(
    side: Side, decisions: Sequence[TrialDecision], entries: Sequence[TrialEntry]
) -> list[WatchedSignal]:
    if side is not Side.RULES:
        return [WatchedSignal(signal=e.signal, btc=e.btc) for e in entries if e.passed]
    out = [x for d in decisions if d.outcome is not TrialOutcome.UNAVAILABLE for x in d.offered]
    return sorted(out, key=lambda x: (x.signal.as_of, x.signal.symbol))


def measure(db: str, cfg: AppConfig, now: datetime) -> dict[Side, WatchResult]:
    """The accounts until the newest close of which every candle is there. Reads only."""
    with closing(connect_read_only(db)) as conn:
        repo, market = TrialRepository(conn), MarketRepository(conn)
        trial = current(repo, cfg, now)
        if trial is None:
            return {}
        close = floor(now, M5)
        since = max(trial.started_at, close - timedelta(hours=cfg.watch.wait_hours))
        if close <= since:
            return {}
        until, _ = complete(market, cfg, trial.symbols, since, close, now)
        if until <= trial.started_at:
            return {}
        decisions, entries = repo.decisions(trial.trial_id), repo.entries(trial.trial_id)
        practice = TrialRepository(conn, practice=True)
        began = practice.first_asked(trial.trial_id)
        chosen = {
            Side.AI: (trial.started_at, said(Side.AI, decisions, entries)),
            Side.RULES: (trial.started_at, said(Side.RULES, decisions, entries)),
        }
        if began is not None and began < until:
            chosen[Side.PRACTICE] = (
                began,
                said(Side.PRACTICE, [], practice.entries(trial.trial_id)),
            )
        return {
            side: play(
                market,
                cfg,
                f"{trial.trial_id} {side.value}",
                (f"ai-trial {side.value}", "1"),
                tuple(dict.fromkeys((*trial.symbols, BTC))),
                signals,
                start,
                until,
                now,
                LIMITATIONS,
            )
            for side, (start, signals) in chosen.items()
        }


# ---------------------------------------------------------------- for the AI
def full(cfg: AppConfig, r: WatchResult | None, waiting: int, now: datetime) -> str:
    """Why an account of the AI cannot open anything now; empty if it can. The Risk Engine
    judges every trade again; this only saves questions."""
    if r is None:
        return ""
    if len(r.open_positions) + waiting >= cfg.risk.max_simultaneous_positions:
        return "the most positions at the same time are open"
    day, _ = local_day_bounds(now, cfg.reporting.timezone)
    opened = [t.opened_at for t in r.trades] + [p.opened_at for p in r.open_positions]
    if sum(x >= day for x in opened) + waiting >= cfg.risk.max_new_trades_per_day:
        return "the most new trades of a day are made"
    return ""


def practice_text(r: WatchResult | None, decisions: Sequence[TrialDecision]) -> str:
    """The practice account and the last choices for it. Nothing of the strict account."""
    return f"YOUR PRACTICE ACCOUNT (JSON)\n{_account(r)}\n\n{_last(decisions)}"


def account_text(
    r: WatchResult | None, playbook: Playbook, decisions: Sequence[TrialDecision]
) -> str:
    """The strategies, the account and the last own decisions."""
    rules = [
        {
            **x.rule.model_dump(mode="json"),
            "test": x.design.model_dump(mode="json", include=_SHOW),
            "newest_weeks": x.unseen.model_dump(mode="json", include=_SHOW) if x.unseen else None,
        }
        for x in playbook.rules
        if x.kept
    ]
    return "\n\n".join(
        [
            f"YOUR STRATEGIES (JSON)\n{canonical_json(rules)}"
            if rules
            else "YOUR STRATEGIES\nNone of them earned anything in its test. Only your own"
            " judgement is left, so be careful.",
            f"YOUR ACCOUNT (JSON)\n{_account(r)}",
            _last(decisions),
        ]
    )


def _account(r: WatchResult | None) -> str:
    account: dict[str, Any] = {"open": [], "last_closed": []}
    if r is not None:
        account = {
            "balance_usdt": round(float(r.result.ending_balance), 2),
            "closed_trades": r.result.total_trades,
            "average_r": r.result.expectancy_r,
            "open": [
                {
                    "symbol": p.symbol,
                    "direction": p.direction.value,
                    "strategy": p.strategy_id,
                    "entry": float(p.entry_price),
                    "stop": float(p.current_stop_loss),
                    "since": p.opened_at.isoformat(),
                }
                for p in r.open_positions
            ],
            "last_closed": [
                {
                    "symbol": t.symbol,
                    "direction": t.direction.value,
                    "strategy": t.strategy_id,
                    "closed": t.closed_at.isoformat(),
                    "result_r": round(float(t.net_r), 2),
                    "ended_by": t.exits,
                }
                for t in r.trades[-8:]
            ],
        }
    return canonical_json(account)


def _last(decisions: Sequence[TrialDecision]) -> str:
    views = [
        {
            "at": d.as_of.isoformat(),
            "view": d.view,
            "wanted": [f"{p.symbol} {p.direction.value}: {p.reason}" for p in d.wanted],
        }
        for d in decisions
        if d.view
    ][:3]
    return f"YOUR LAST DECISIONS, newest first (JSON)\n{canonical_json(views)}"


_SHOW = {"trades", "win_rate", "average_r", "profit_factor"}
