"""Earlier setups that looked like this one, with only results that were known by then."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime

import numpy as np

from btcbot.backtest.metrics import week
from btcbot.backtest.statistics import mean_interval
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.common import Direction
from btcbot.contracts.memory import NUMERIC, Analogues, DecisionRecord, Outcome, SetupFeatures
from btcbot.memory.alternatives import one_per_setup

#: With fewer known features in common, two setups cannot be called comparable.
MIN_SHARED = 4
ALWAYS = (
    "the results are simulated: one fixed exit plan, estimated costs, no order size",
    "comparable setups can fall in the same market move, so they count for less than their number",
    "what happened before is not a prediction",
)


def similar(
    now: SetupFeatures,
    regime: RegimeLabel,
    strategy: tuple[str, str],
    direction: Direction,
    as_of: datetime,
    records: Sequence[DecisionRecord],
    outcomes: Mapping[str, Outcome],
    cfg: AppConfig,
) -> Analogues:
    """``outcomes``: of the trades as signalled, by record id. Anything that was not known at
    ``as_of`` is left out here again, whatever the caller passes."""
    m, v = cfg.memory, cfg.validation
    usable = [
        r
        for r in records
        if r.as_of < as_of
        and (r.strategy_id, r.strategy_version) == strategy
        and r.direction is direction
        and r.features.regime is regime
        and r.record_id in outcomes
        and outcomes[r.record_id].known_at <= as_of
        and outcomes[r.record_id].filled
    ]
    past = one_per_setup(usable)
    asked = [n for n in NUMERIC if getattr(now, n) is not None]
    spread: dict[str, float] = {}
    for n in asked:
        known = [getattr(r.features, n) for r in past if getattr(r.features, n) is not None]
        if len(known) >= 2 and (sd := float(np.std(known, ddof=1))) > 0:
            spread[n] = sd

    near: list[tuple[float, str, DecisionRecord]] = []
    used: set[str] = set()
    for r in past:
        shared = [n for n in spread if getattr(r.features, n) is not None]
        if len(shared) < MIN_SHARED:
            continue
        gaps = [abs(getattr(now, n) - getattr(r.features, n)) / spread[n] for n in shared]
        distance = float(np.mean(gaps))
        # Structure: a setup against the 4H trend is not the same as one with it.
        if now.trend_4h is not r.features.trend_4h:
            continue
        if distance <= float(m.max_distance):
            near.append((distance, r.record_id, r))
            used |= set(shared)
    near.sort(key=lambda x: x[:2])
    chosen = [r for _, _, r in near[: m.max_analogues]]

    limits = list(ALWAYS)
    absent = [n for n in NUMERIC if n not in used]
    if absent:
        limits.append(f"not compared: {', '.join(absent)}")
    if any(r.source.startswith("STUDY") for r in chosen):
        limits.append("part of it is history without order book, events and committee")
    r_values = [float(outcomes[r.record_id].net_r) for r in chosen]
    interval = None
    if len(chosen) >= m.min_analogues:
        weeks = [week(r.as_of) for r in chosen]
        interval = mean_interval(r_values, weeks, v.bootstrap_samples, float(v.confidence_pct))
    if interval is None:
        limits.append(f"fewer than {m.min_analogues} results, or from fewer than 8 weeks")
    low, high = interval or (None, None)
    return Analogues(
        as_of=as_of,
        strategy_id=strategy[0],
        strategy_version=strategy[1],
        direction=direction,
        regime=regime,
        found=len(chosen),
        candidates=len(past),
        sufficient=interval is not None,
        average_r=float(np.mean(r_values)) if interval else None,
        low=low,
        high=high,
        win_rate=float(np.mean([x > 0 for x in r_values])) if interval else None,
        compared_on=tuple(n for n in NUMERIC if n in used),
        sources=dict(Counter(r.source for r in chosen)),
        nearest=tuple(r.record_id for r in chosen[:10]),
        limitations=tuple(limits),
    )
