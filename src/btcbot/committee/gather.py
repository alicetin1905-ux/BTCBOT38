"""Collect the quantitative inputs for a snapshot from stored data."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from btcbot.btc_influence.engine import BTC, ETH, REQUIRED, BtcInfluenceEngine, Key
from btcbot.committee.snapshot import SnapshotInputs, build_snapshot
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.committee import MarketSnapshot
from btcbot.contracts.common import Direction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.trading import StrategySignal
from btcbot.events.registry import enabled_sources
from btcbot.events.risk import EventRiskEngine, Known
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.market_repo import MarketRepository


def event_risk(
    conn: sqlite3.Connection, cfg: AppConfig, symbol: str, t: datetime
) -> EventRiskAssessment:
    """What news and calendars, as known at ``t``, mean for this coin."""
    events = EventRepository(conn)
    specs = [s.spec for s in enabled_sources(cfg.events)]
    known = Known(
        reports=events.reports(t),
        fetches={s.source_id: events.fetches(t, s.source_id) for s in specs},
        releases=events.releases(t),
    )
    return EventRiskEngine(cfg.events, specs).assess(symbol, t, known)


def gather_inputs(
    conn: sqlite3.Connection,
    cfg: AppConfig,
    symbol: str,
    t: datetime,
    microstructure: MicrostructureAssessment | None = None,
    btc_live: LiveStress | None = None,
) -> tuple[SnapshotInputs, dict[Key, Analysis]]:
    """What is known about ``symbol`` at ``t``, and all analyses used, BTC included.

    Candles after ``t`` are not read, and as far back as the backtest does. Strategies and
    committee both start from this."""
    repo, tfs = MarketRepository(conn), cfg.timeframes
    own = (tfs.regime, tfs.trend, tfs.setup, tfs.momentum, tfs.entry)
    want: list[Key] = [(symbol, tf) for tf in own]
    want += [(BTC, tf) for tf in REQUIRED]
    want += [(s, Timeframe.H1) for s in (symbol, ETH)]
    first = t - timedelta(days=cfg.backtest.context_days)
    found: dict[Key, Analysis] = {}
    for sym, tf in dict.fromkeys(want):
        # A bar that is still open at ``t`` is ignored by the analysis itself.
        candles = repo.get_candles(sym, tf, first, t)
        if candles:
            found[(sym, tf)] = analyse(Bars.from_candles(candles), cfg.quant)

    engine = BtcInfluenceEngine(found, cfg.quant, cfg.regime, cfg.btc_influence)
    inputs = SnapshotInputs(
        symbol=symbol,
        as_of=t,
        analyses={tf: found[(symbol, tf)] for tf in own if (symbol, tf) in found},
        btc={d: engine.assess(symbol, d, t, btc_live) for d in Direction},
        events=event_risk(conn, cfg, symbol, t),
        microstructure=microstructure,
    )
    return inputs, found


def gather(
    conn: sqlite3.Connection,
    cfg: AppConfig,
    symbol: str,
    t: datetime,
    microstructure: MicrostructureAssessment | None = None,
    btc_live: LiveStress | None = None,
    candidates: Sequence[StrategySignal] = (),
) -> MarketSnapshot:
    inputs, _ = gather_inputs(conn, cfg, symbol, t, microstructure, btc_live)
    return build_snapshot(replace(inputs, candidates=candidates), cfg)
