"""One coin at one moment, for the scanner: what every strategy says and what stands in the way.

It gives the snapshot for the committee if there is a candidate. It creates no proposal.
"""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment, RegimeLabel
from btcbot.contracts.committee import MarketSnapshot
from btcbot.contracts.common import SignalAction
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.operations import CoinScan, StrategyNote
from btcbot.core.time import utc_now
from btcbot.storage.db import connect_read_only
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.desk import DeskView, look
from btcbot.tournament.governance import Registry

View = dict[str, Any]


def summarise(
    view: DeskView, cfg: AppConfig, registry: Registry, symbol: str, t: datetime
) -> tuple[CoinScan, View]:
    """The part that is kept for ever, and the complete view that the next scan replaces."""
    body = json.loads(view.snapshot.payload)
    active = {(x.id, x.version) for x in (c(cfg) for c in STRATEGIES) if registry.active(x)}
    notes = tuple(
        StrategyNote(
            strategy_id=s.strategy_id,
            strategy_version=s.strategy_version,
            action=s.action,
            reason="; ".join(s.evidence)[:400],
            approved=(s.strategy_id, s.strategy_version) in active,
            signal=None if s.action is SignalAction.NO_TRADE else s,
        )
        for s in view.signals
    )
    frames, events, micro = body["timeframes"], body["event_risk"], body["microstructure"]
    regime = frames.get(cfg.timeframes.regime.value, {}).get("regime", {}).get("primary")
    entry = frames.get(cfg.timeframes.entry.value, {})
    trend = frames.get(cfg.timeframes.trend.value, {})
    atr = trend.get("indicators", {}).get("atr_pct")
    scan = CoinScan(
        symbol=symbol,
        as_of=t,
        finished_at=utc_now(),
        snapshot_id=view.snapshot.snapshot_id,
        price=entry.get("close"),
        regime=RegimeLabel(regime) if regime else None,
        volatility_pct=None if atr is None else round(100 * atr, 4),
        btc={d: b["stance"] for d, b in body["btc_influence"].items()},
        btc_scores={d: b["score"] for d, b in body["btc_influence"].items()},
        event_restriction=EventRestriction(events["restriction"]) if events else None,
        event_score=events["score"] if events else None,
        microstructure=micro["state"] if micro else None,
        notes=notes,
        candidates=tuple(c.strategy_id for c in view.snapshot.candidates),
        blockers=view.snapshot.blockers,
    )
    full = {
        "snapshot_id": view.snapshot.snapshot_id,
        "blockers": list(view.snapshot.blockers),
        "permitted": [d.value for d in view.snapshot.permitted],
        "signals": [s.model_dump(mode="json") for s in view.signals],
        "view": body,
    }
    return scan, full


def scan_coin(
    db: str,
    cfg: AppConfig,
    symbol: str,
    t: datetime,
    microstructure: MicrostructureAssessment | None = None,
    btc_live: LiveStress | None = None,
) -> tuple[CoinScan, View | None, MarketSnapshot | None]:
    """For a separate process. A coin that fails gives an answer that says so. The snapshot
    comes along only with a candidate: without one there is nothing to decide."""
    try:
        with closing(connect_read_only(db)) as conn:
            registry = Registry(StrategyRepository(conn))
            view = look(conn, cfg, registry, symbol, t, microstructure, btc_live)
            scan, full = summarise(view, cfg, registry, symbol, t)
            return scan, full, view.snapshot if view.snapshot.candidates else None
    except Exception as e:  # one broken coin must not stop the others
        failed = CoinScan(
            symbol=symbol,
            as_of=t,
            finished_at=utc_now(),
            snapshot_id=None,
            blockers=("the scan of this coin failed",),
            error=f"{type(e).__name__}: {e}"[:500],
        )
        return failed, None, None
