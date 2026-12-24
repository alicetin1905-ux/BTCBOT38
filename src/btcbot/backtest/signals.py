"""Step 1: what every strategy would have said at every 5M close.

A strategy sees only market data, never the account, so its signals can be calculated
once and before the simulation. Each decision gets the candles closed by then, and at
least ``context_days`` of history before it, like a program started that long ago.
History has no order books and no collected events: those checks are switched off and
every signal names them.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from btcbot.backtest.identity import SIGNAL_CODE, code_digest, data_digest, sha
from btcbot.btc_influence.engine import BTC, REQUIRED, BtcInfluenceEngine, Key
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import BTCInfluenceAssessment
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.trading import StrategySignal
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.context import History

NOT_IN_HISTORY = frozenset({Module.MICROSTRUCTURE, Module.EVENT_RISK})
#: The standard value of a parameter with one below and one above. A study changes one
#: parameter at a time to the values it does not have. Fixed before the first result.
SHARED_CHANGES: dict[str, tuple[Any, ...]] = {
    "stop_buffer_atr": (0.15, 0.25, 0.40),
    "confirm_min_body": (0.4, 0.5, 0.6),
    "min_room_r": (1.0, 1.5, 2.0),
}
OWN_CHANGES: dict[str, dict[str, tuple[Any, ...]]] = {
    "breakout": {"min_relative_volume": (1.25, 1.5, 1.75), "min_body_atr": (0.4, 0.5, 0.6)},
    "trend": {
        "touch_bars": (3, 4, 5),
        "rsi_min": (40.0, 45.0, 50.0),
        "rsi_max": (70.0, 75.0, 80.0),
    },
    "sweep": {"min_rejection": (0.4, 0.5, 0.6), "max_extension_atr": (1.0, 1.5, 2.0)},
    "momentum": {
        "min_relative_volume": (1.25, 1.5, 1.75),
        "max_extension_atr": (0.75, 1.0, 1.25),
    },
    "drift": {"lookback_bars": (120, 168, 240), "stop_atr": (1.75, 2.25, 2.75)},
    "superflip": {"factor": (2.0, 3.0, 4.0), "stop_atr": (2.25, 2.75, 3.25)},
    "chandelier": {
        "atr_bars": (14, 18, 22),
        "factor": (3.0, 4.0, 5.0),
        "zlsma_bars": (28, 38, 50),
    },
    "atlas": {"min_score": (25, 35, 45), "stop_atr": (1.25, 1.5, 2.0)},
    "follow": {"min_btc_atr": (1.5, 2.0, 3.0), "stop_atr": (1.25, 1.75, 2.25)},
}


@dataclass(frozen=True)
class Idea:
    """A LONG or SHORT signal with the BTC assessment it was based on."""

    signal: StrategySignal
    btc: BTCInfluenceAssessment | None


@dataclass
class Found:
    """Everything the strategies said in a period. Keys are slots: ``trend`` is the standard
    version, ``trend min_room_r=2.0`` a neighbour of it."""

    ideas: dict[str, list[Idea]] = field(default_factory=dict)
    evaluations: int = 0
    errors: Counter[str] = field(default_factory=Counter)

    def add(self, other: Found) -> None:
        for k, v in other.ideas.items():
            self.ideas.setdefault(k, []).extend(v)
        self.evaluations += other.evaluations
        self.errors += other.errors


def slots(cfg: AppConfig, neighbours: bool = True, only: str | None = None) -> dict[str, Strategy]:
    """``only``: one strategy instead of all."""
    out: dict[str, Strategy] = {}
    for cls in STRATEGIES:
        if only not in (None, cls.id):
            continue
        out[cls.id] = cls(cfg, NOT_IN_HISTORY)
        if not neighbours:
            continue
        for section, changes in (("common", SHARED_CHANGES), (cls.id, OWN_CHANGES[cls.id])):
            for name, values in changes.items():
                # A setting that changes nothing would count as a stable neighbour.
                if name == "min_room_r" and not cls.needs_room:
                    continue
                if name == "stop_buffer_atr" and cls.exact_stop:
                    continue
                for v in values:
                    raw = cfg.model_dump()
                    if float(raw["strategies"][section][name]) == v:
                        continue
                    raw["strategies"][section][name] = v
                    changed = AppConfig.model_validate(raw)
                    out[f"{cls.id} {name}={v}"] = cls(changed, NOT_IN_HISTORY)
    return out


def windows(start: datetime, end: datetime, days: int) -> list[tuple[datetime, datetime]]:
    out, a = [], start
    while a < end:
        b = min(a + timedelta(days=days), end)
        out.append((a, b))
        a = b
    return out


def analyses(
    repo: MarketRepository,
    cfg: AppConfig,
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
    have: Mapping[Key, Analysis] = MappingProxyType({}),
    smc: bool = True,
    plain: Collection[Timeframe] = (),
) -> dict[Key, Analysis]:
    """The candles that open in [start, end) and close by ``end``. A coin without any is absent.
    ``have``: analyses of the same period, to use again. ``smc``: see ``analyse``. ``plain``:
    timeframes of which only candles and indicators are read (no ``structure``)."""
    tfs = cfg.timeframes
    own = (tfs.regime, tfs.trend, tfs.setup, tfs.momentum, tfs.entry)
    want: list[Key] = [(BTC, tf) for tf in REQUIRED] + [(s, tf) for s in symbols for tf in own]
    out: dict[Key, Analysis] = {k: have[k] for k in want if k in have}
    for sym, tf in dict.fromkeys(want):
        if (sym, tf) in out:
            continue
        candles = repo.get_candles(sym, tf, start, end - tf.duration + timedelta(milliseconds=1))
        if candles:
            bars = Bars.from_candles(candles)
            out[(sym, tf)] = analyse(bars, cfg.quant, smc=smc, structure=tf not in plain)
    return out


def scan(
    found: Mapping[Key, Analysis],
    cfg: AppConfig,
    strategies: Mapping[str, Strategy],
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
) -> Found:
    """Every strategy at every 5M close in (start, end]."""
    history = History(found, cfg)
    engine = BtcInfluenceEngine(found, cfg.quant, cfg.regime, cfg.btc_influence)
    out = Found({k: [] for k in strategies})
    for symbol in symbols:
        a = found.get((symbol, cfg.timeframes.entry))
        if a is None:
            continue
        for i in range(a.bars.closed_by(start), a.bars.closed_by(end)):
            t = a.bars.close_time(i)
            memo: dict[Direction, BTCInfluenceAssessment | None] = {}

            def btc(
                d: Direction,
                symbol: str = symbol,
                t: datetime = t,
                memo: dict[Direction, BTCInfluenceAssessment | None] = memo,
            ) -> BTCInfluenceAssessment | None:
                if d not in memo:
                    memo[d] = engine.assess(symbol, d, t)
                return memo[d]

            ctx = history.at(symbol, t, btc)
            out.evaluations += 1
            for slot, strategy in strategies.items():
                try:
                    s = strategy.evaluate(ctx)
                except Exception as e:  # one broken strategy must not touch the others
                    out.errors[f"{slot}: {type(e).__name__}"] += 1
                    continue
                if s.action is not SignalAction.NO_TRADE:
                    out.ideas[slot].append(Idea(s, btc(Direction(s.action.value))))
    return out


# --------------------------------------------------------------- one part, with a file cache
def part(
    db: str,
    cfg: AppConfig,
    symbols: tuple[str, ...],
    start: datetime,
    end: datetime,
    neighbours: bool,
    cache: Path | None,
    only: str | None = None,
) -> Found:
    strategies = slots(cfg, neighbours, only)
    first = start - timedelta(days=cfg.backtest.context_days)
    conn = connect(db)
    try:
        tfs = cfg.timeframes
        names = [x.value for x in (tfs.regime, tfs.trend, tfs.setup, tfs.momentum, tfs.entry)]
        key = sha(
            {
                "code": code_digest(SIGNAL_CODE),
                "data": data_digest(conn, (*symbols, BTC), names, first, end),
                # The parameters of a slot hold every setting that can change its signals.
                "slots": {k: s.parameter_hash() for k, s in strategies.items()},
                "symbols": symbols,
                "period": (first, start, end),
            }
        )
        file = cache / f"signals-{key}.json.gz" if cache else None
        if file is not None and file.exists():
            return _read(file)
        found = analyses(MarketRepository(conn), cfg, symbols, first, end)
    finally:
        conn.close()
    out = scan(found, cfg, strategies, symbols, start, end)
    if file is not None:
        file.parent.mkdir(parents=True, exist_ok=True)
        _write(file, out)
    return out


def _write(file: Path, f: Found) -> None:
    body = {
        "evaluations": f.evaluations,
        "errors": f.errors,
        "ideas": {
            k: [
                (
                    x.signal.model_dump_json(),
                    x.btc.model_dump_json() if x.btc is not None else None,
                )
                for x in v
            ]
            for k, v in f.ideas.items()
        },
    }
    temporary = file.with_suffix(".tmp")
    temporary.write_bytes(gzip.compress(json.dumps(body).encode()))
    temporary.replace(file)


def _read(file: Path) -> Found:
    body = json.loads(gzip.decompress(file.read_bytes()))
    ideas = {
        k: [
            Idea(
                StrategySignal.model_validate_json(s),
                BTCInfluenceAssessment.model_validate_json(b) if b else None,
            )
            for s, b in v
        ]
        for k, v in body["ideas"].items()
    }
    return Found(ideas, body["evaluations"], Counter(body["errors"]))
