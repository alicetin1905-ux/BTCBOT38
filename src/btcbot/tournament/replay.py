"""All strategies on the same moments of the same data, each with its own ledger.

History holds no order books and no collected events, so those checks are switched off
for every strategy and named in the result. It is a study of the entry rules, not a
backtest: no account, no position limits, no committee, no Risk Engine (Phases 9 and 10).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

import btcbot
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import BTCInfluenceAssessment, RegimeLabel
from btcbot.contracts.common import Direction, SignalAction
from btcbot.contracts.tournament import (
    Ablation,
    AblationVerdict,
    SignalTrade,
    StrategyResult,
    TournamentRun,
)
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.context import History
from btcbot.tournament.fills import follow
from btcbot.tournament.performance import compare, performance, ranking

#: What stored history does not contain.
NOT_IN_HISTORY = frozenset({Module.MICROSTRUCTURE, Module.EVENT_RISK})
#: The modules of §15, in its order.
ABLATIONS = (
    Module.VOLUME,
    Module.MICROSTRUCTURE,
    Module.BTC_INFLUENCE,
    Module.PULLBACK,
    Module.SMC,
    Module.AI_COMMITTEE,
)
LIMITATIONS = (
    "replay of entry signals in R: no account, position limits, committee or Risk Engine",
    "no order-flow check: history has no recorded order books",
    "no event check: events of the past were not collected at the time",
    "all settings are unvalidated starting values",
    "trades of different coins at the same time are correlated: real uncertainty is larger",
)

Assess = Callable[[str, Direction, datetime], BTCInfluenceAssessment | None]


@dataclass
class Ledger:
    """The journal of one strategy (or one variant of it) on one symbol."""

    trades: list[SignalTrade] = field(default_factory=list)
    setups: dict[str, str] = field(default_factory=dict)  # setup -> what became of it
    refusals: Counter[str] = field(default_factory=Counter)
    evaluations: int = 0
    errors: int = 0

    def merge(self, other: Ledger) -> None:
        self.trades = sorted(
            [*self.trades, *other.trades], key=lambda t: (t.opened_at, t.symbol, t.setup_id)
        )
        self.setups |= other.setups
        self.refusals += other.refusals
        self.evaluations += other.evaluations
        self.errors += other.errors


Slot = tuple[str, Module | None]  # strategy id, and the module that is switched off


def variants(strategies: Sequence[type[Strategy]], cfg: AppConfig) -> dict[Slot, Strategy]:
    """Each strategy as it is in history, and once without each module it uses."""
    out: dict[Slot, Strategy] = {}
    for cls in strategies:
        out[(cls.id, None)] = cls(cfg, NOT_IN_HISTORY)
        for m in ABLATIONS:
            if m in cls.uses - cls.core - NOT_IN_HISTORY:
                out[(cls.id, m)] = cls(cfg, NOT_IN_HISTORY | {m})
    return out


def _category(reason: str) -> str:
    """A refusal without its numbers, for counting."""
    return " ".join("#" if any(ch.isdigit() for ch in w) else w for w in reason.split())[:120]


def replay_symbol(
    history: History,
    symbol: str,
    slots: Mapping[Slot, Strategy],
    assess: Assess,
    start: datetime,
    end: datetime,
    funding: Mapping[datetime, Decimal],
) -> dict[Slot, Ledger]:
    """Evaluate every strategy at every 5M close in (start, end]."""
    cfg = history.cfg
    bars = history.analyses[(symbol, cfg.timeframes.entry)].bars
    ledgers = {k: Ledger() for k in slots}
    busy: dict[Slot, datetime | None] = {}  # end of the open trade; None = until the data ends
    for i in range(bars.closed_by(start), bars.closed_by(end)):
        t = bars.close_time(i)
        if t <= start:
            continue
        memo: dict[Direction, BTCInfluenceAssessment | None] = {}

        def btc(
            d: Direction,
            at: datetime = t,
            memo: dict[Direction, BTCInfluenceAssessment | None] = memo,
        ) -> BTCInfluenceAssessment | None:
            if d not in memo:
                memo[d] = assess(symbol, d, at)
            return memo[d]

        ctx = history.at(symbol, t, btc)
        for slot, strategy in slots.items():
            book = ledgers[slot]
            book.evaluations += 1
            try:
                s = strategy.evaluate(ctx)
            except Exception as e:  # one broken strategy must not touch the others
                book.errors += 1
                book.refusals[f"error: {type(e).__name__}"] += 1
                continue
            if s.action is SignalAction.NO_TRADE:
                book.refusals.update(_category(w) for w in s.evidence)
                continue
            assert s.setup_id is not None
            if book.setups.get(s.setup_id, "position open") != "position open":
                continue  # this setup had its chance
            if slot in busy:
                until = busy[slot]
                if until is None or t < until:
                    book.setups[s.setup_id] = "position open"  # never add to a position
                    continue
            r = follow(s, bars, end, cfg, funding)
            if isinstance(r, str):
                book.setups[s.setup_id] = r
                continue
            book.setups[s.setup_id] = "trade"
            book.trades.append(r)
            busy[slot] = r.closed_at
    return ledgers


def run_id(
    history_digest: Mapping[str, str],
    slots: Mapping[Slot, Strategy],
    cfg: AppConfig,
    symbols: Iterable[str],
    start: datetime,
    end: datetime,
    funding: Mapping[str, Mapping[datetime, Decimal]],
) -> str:
    """Hash of everything that determines the result."""
    inputs = {
        "code": btcbot.__version__,
        "config": fingerprint(cfg),
        "data": dict(history_digest),
        "funding": {
            s: [f"{t.isoformat()} {r}" for t, r in sorted(f.items()) if start < t <= end]
            for s, f in funding.items()
        },
        "strategies": [
            [k[0], k[1].value if k[1] else "", s.version, s.parameter_hash()]
            for k, s in slots.items()
        ],
        "symbols": list(symbols),
        "period": [start.isoformat(), end.isoformat()],
    }
    text = json.dumps(inputs, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def summarise(
    ledgers: Mapping[Slot, Ledger],
    slots: Mapping[Slot, Strategy],
    cfg: AppConfig,
    *,
    symbols: tuple[str, ...],
    start: datetime,
    end: datetime,
    digest: Mapping[str, str],
    funding: Mapping[str, Mapping[datetime, Decimal]],
) -> tuple[TournamentRun, dict[str, list[SignalTrade]]]:
    c = cfg.tournament
    base = {k[0]: s for k, s in slots.items() if k[1] is None}
    overall = {k: performance(ledgers[(k, None)].trades, c, start, end, c.min_trades) for k in base}
    ranks = ranking(overall)
    results = []
    for k, s in base.items():
        book = ledgers[(k, None)]
        regimes = sorted({t.regime for t in book.trades if t.closed_at})
        # A part cannot be conclusive while the whole is not.
        need = c.min_trades_per_regime if overall[k].sufficient else c.min_trades
        results.append(
            StrategyResult(
                strategy_id=k,
                strategy_version=s.version,
                parameter_hash=s.parameter_hash(),
                rank=ranks.get(k),
                evaluations=book.evaluations,
                signals=len(book.setups),
                not_filled=dict(Counter(v for v in book.setups.values() if v != "trade")),
                errors=book.errors,
                refusals=dict(book.refusals.most_common(25)),
                overall=overall[k],
                by_regime={
                    RegimeLabel(g): performance(
                        [t for t in book.trades if t.regime is g],
                        c,
                        start,
                        end,
                        need,
                    )
                    for g in regimes
                },
                open_at_end=sum(t.closed_at is None for t in book.trades),
                ablations=tuple(_ablation(m, s, ledgers, start, end) for m in ABLATIONS),
            )
        )
    run = TournamentRun(
        run_id=run_id(digest, slots, cfg, symbols, start, end, funding),
        code_version=btcbot.__version__,
        config_fingerprint=fingerprint(cfg),
        symbols=symbols,
        period_start=start,
        period_end=end,
        data_digest=dict(digest),
        without=tuple(sorted(m.value for m in NOT_IN_HISTORY)),
        costs={k: str(v) for k, v in cfg.costs.model_dump(mode="json").items()},
        results=tuple(results),
        limitations=LIMITATIONS,
    )
    return run, {k: ledgers[(k, None)].trades for k in base}


def _ablation(
    m: Module,
    s: Strategy,
    ledgers: Mapping[Slot, Ledger],
    start: datetime,
    end: datetime,
) -> Ablation:
    v = AblationVerdict
    if m is Module.AI_COMMITTEE:
        why = "the committee has not judged signals of this strategy"
        return Ablation(module=m.value, verdict=v.NOT_MEASURABLE, reason=why)
    if m in s.core:
        why = "it is the strategy itself: nothing is left without it"
        return Ablation(module=m.value, verdict=v.NOT_APPLICABLE, reason=why)
    if m not in s.uses:
        return Ablation(
            module=m.value, verdict=v.NOT_APPLICABLE, reason="not used by this strategy"
        )
    if m in NOT_IN_HISTORY:
        why = "no recorded order books for this period"
        return Ablation(module=m.value, verdict=v.NOT_MEASURABLE, reason=why)
    return compare(
        m.value,
        ledgers[(s.id, None)].trades,
        ledgers[(s.id, m)].trades,
        s.cfg.tournament,
        start,
        end,
    )
