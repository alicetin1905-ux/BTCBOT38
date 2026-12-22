"""Where does a strategy lose more than chance explains, and what could be tried about it?

Looking at many slices finds bad ones by luck. Each interval is therefore stricter as more
slices are looked at (Bonferroni), and a slice needs enough trades.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal

import numpy as np

from btcbot.backtest.metrics import week
from btcbot.backtest.statistics import by_group, mean_interval
from btcbot.config.models import AppConfig
from btcbot.contracts.experiments import ChangeProposal, ProposalKind, Weakness
from btcbot.contracts.memory import Alternative, Lesson, digest
from btcbot.contracts.research import BacktestRun, BacktestTrade, Sample

AUTHOR = "challenger"
Trades = Sequence[BacktestTrade]


def _slices(trades: Trades) -> dict[tuple[str, str], list[BacktestTrade]]:
    out: dict[tuple[str, str], list[BacktestTrade]] = {("all", "all trades"): list(trades)}
    for kind, name in (
        ("symbol", lambda t: t.symbol),
        ("regime", lambda t: t.regime.value),
        ("direction", lambda t: t.direction.value),
        ("regime and direction", lambda t: f"{t.regime.value} {t.direction.value}"),
    ):
        for k, v in by_group(trades, name).items():
            if v not in out.values():  # the same trades under another name say nothing new
                out[(kind, k)] = v
    return out


def weaknesses(strategy_id: str, trades: Trades, cfg: AppConfig) -> list[Weakness]:
    v = cfg.validation
    enough = {
        k: x for k, x in _slices(trades).items() if len(x) >= cfg.tournament.min_trades_per_regime
    }
    if not enough:
        return []
    confidence = 100 - (100 - float(v.confidence_pct)) / len(enough)
    out = []
    for (kind, key), x in enough.items():
        r = [float(t.net_r) for t in x]
        interval = mean_interval(r, [week(t.opened_at) for t in x], v.bootstrap_samples, confidence)
        if interval is None or interval[1] >= 0:
            continue
        average = float(np.mean(r))
        text = f"{len(x)} trades, {average:+.2f} R on average: a loss that is not chance"
        s = Sample(trades=len(x), average_r=average, low=interval[0], high=interval[1])
        out.append(Weakness(strategy_id=strategy_id, kind=kind, key=key, sample=s, statement=text))
    before, after = (
        sum((t.gross_pnl for t in trades), Decimal(0)),
        sum((t.net_pnl for t in trades), Decimal(0)),
    )
    if len(trades) >= cfg.tournament.min_trades and before > 0 > after:
        out.append(
            Weakness(
                strategy_id=strategy_id,
                kind="costs",
                key="fees, slippage and funding",
                sample=Sample(
                    trades=len(trades), average_r=float(np.mean([float(t.net_r) for t in trades]))
                ),
                statement=f"{before:+.0f} USDT before costs, {after:+.0f} USDT after costs",
            )
        )  # fmt: skip
    return out


def make_proposal(
    *,
    at: datetime,
    author: str,
    strategy_id: str,
    base_version: str,
    kind: ProposalKind,
    hypothesis: str,
    evidence: Sequence[str],
    changes: Mapping[str, object] | None = None,
    exclude: Sequence[str] = (),
) -> ChangeProposal:
    """The id is the content: the same idea twice is one proposal."""
    idea = [strategy_id, base_version, kind.value, hypothesis, dict(changes or {}), sorted(exclude)]
    return ChangeProposal(
        proposal_id="cp-" + digest(idea)[:16],
        created_at=at,
        author=author,
        strategy_id=strategy_id,
        base_version=base_version,
        kind=kind,
        hypothesis=hypothesis,
        changes=dict(changes or {}),
        exclude_symbols=tuple(sorted(exclude)),
        evidence=tuple(evidence),
    )


def ideas(
    run: BacktestRun,
    journals: Mapping[str, Trades],
    lessons: Mapping[str, Sequence[Lesson]],
    cfg: AppConfig,
    at: datetime,
) -> tuple[list[Weakness], list[ChangeProposal]]:
    """Weaknesses of every strategy in the run and what they suggest. Fixed rules, no model.

    ``lessons``: per strategy, from the trade memory. Every proposal is a hypothesis: it was
    found in the same history on which it would be tested, which is why each test needs more
    proof than the one before.
    """
    weak: list[Weakness] = []
    out: list[ChangeProposal] = []
    for s in run.strategies:
        k = s.strategy_id
        found = weaknesses(k, journals[k], cfg)
        weak += found
        groups = by_group(journals[k], lambda t: t.symbol)

        def propose(
            kind: ProposalKind,
            hypothesis: str,
            evidence: Sequence[str],
            changes: Mapping[str, object] | None = None,
            exclude: Sequence[str] = (),
            k: str = k,
            version: str = s.strategy_version,
        ) -> None:
            out.append(
                make_proposal(
                    at=at, author=AUTHOR, strategy_id=k, base_version=version, kind=kind,
                    hypothesis=hypothesis, evidence=[f"run {run.run_id}", *evidence],
                    changes=changes, exclude=exclude,
                )
            )  # fmt: skip

        coins = [w for w in found if w.kind == "symbol"]
        if coins and len(coins) < len(groups):
            names = [w.key for w in coins]
            propose(
                ProposalKind.UNIVERSE,
                f"{k} does not suit {', '.join(names)}; without them the other coins remain.",
                [f"{w.key}: {w.statement}" for w in coins],
                exclude=names,
            )
        for w in found:
            if w.kind == "costs":
                now = cfg.strategies.common.max_cost_r
                propose(
                    ProposalKind.PARAMETER,
                    "Trades with a stop close to the entry pay too much in costs for their risk;"
                    " refusing them leaves the trades that can carry their costs.",
                    [w.statement],
                    changes={"common.max_cost_r": str(Decimal(str(now)) / 2)},
                )
            elif w.kind in ("regime", "regime and direction"):
                propose(
                    ProposalKind.FILTER,
                    f"The idea behind {k} does not hold in {w.key}; no entry in those conditions.",
                    [f"{w.key}: {w.statement}"],
                )
        limit, market = s.limit_entry.expectancy_r, s.standard.expectancy_r
        if (
            limit is not None
            and market is not None
            and limit > market
            and s.limit_entry.total_trades >= cfg.tournament.min_trades
        ):
            propose(
                ProposalKind.ENTRY,
                f"{k} pays too much for immediate entry; a limit order at the signal price loses"
                " the trades that run away and saves on the others.",
                [
                    f"limit orders {limit:+.3f} R over {s.limit_entry.total_trades} trades",
                    f"market orders {market:+.3f} R over {s.standard.total_trades} trades",
                ],
            )
        for x in lessons.get(k, ()):
            if x.verdict != "HELPS" or x.alternative is Alternative.NO_TRADE:
                continue
            reverse = x.alternative is Alternative.OPPOSITE
            propose(
                ProposalKind.NEW_STRATEGY if reverse else ProposalKind.ENTRY,
                f"{x.alternative.value} does better than the trade as {k} signals it.",
                [f"{x.difference_r:+.3f} R per trade in {x.trades} trades, at least {x.low:+.3f}"],
            )
    return weak, out
