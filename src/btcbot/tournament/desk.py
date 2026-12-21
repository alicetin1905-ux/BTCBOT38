"""From market data to strategy signals to the committee's snapshot.

Only an approved strategy version may give the committee a candidate. As long as none is
approved, every snapshot carries the blocker "no strategy candidate" and the outcome is
NO TRADE (spec §12: "If no validated strategy fits the current regime, return NO TRADE").
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from btcbot.committee.gather import gather_inputs
from btcbot.committee.snapshot import build_snapshot
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.committee import MarketSnapshot
from btcbot.contracts.common import SignalAction
from btcbot.contracts.trading import StrategySignal
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.context import History
from btcbot.tournament.governance import Registry


@dataclass(frozen=True)
class DeskView:
    signals: tuple[StrategySignal, ...]  # of every strategy, for the record
    candidates: tuple[StrategySignal, ...]  # what the committee may consider
    snapshot: MarketSnapshot


def candidates(
    signals: Sequence[StrategySignal], strategies: Sequence[Strategy], registry: Registry
) -> tuple[StrategySignal, ...]:
    active = {(s.id, s.version) for s in strategies if registry.active(s)}
    return tuple(
        x
        for x in signals
        if x.action is not SignalAction.NO_TRADE
        and not x.without
        and (x.strategy_id, x.strategy_version) in active
    )


def look(
    conn: sqlite3.Connection,
    cfg: AppConfig,
    registry: Registry,
    symbol: str,
    t: datetime,
    microstructure: MicrostructureAssessment | None = None,
    btc_live: LiveStress | None = None,
    without: Iterable[Module] = (),
) -> DeskView:
    """All strategies on one moment. ``without`` is for study and leaves no candidates."""
    inputs, analyses = gather_inputs(conn, cfg, symbol, t, microstructure, btc_live)
    off = frozenset(without)
    strategies = [cls(cfg, off - cls.core) for cls in STRATEGIES]
    ctx = History(analyses, cfg).at(
        symbol, t, inputs.btc.get, inputs.events, microstructure, btc_live
    )
    signals = tuple(s.evaluate(ctx) for s in strategies)
    chosen = candidates(signals, strategies, registry)
    return DeskView(signals, chosen, build_snapshot(replace(inputs, candidates=chosen), cfg))
