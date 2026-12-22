"""Does the committee score say how often a trade wins? Until that is measured on enough
trades, a score is a score and never a probability."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import NormalDist

from btcbot.config.models import AppConfig
from btcbot.contracts.memory import (
    Calibration,
    CalibrationBin,
    CalibrationStatus,
    DecisionRecord,
    Outcome,
)
from btcbot.memory.alternatives import one_per_setup

_WIDTH = 0.1
_EDGE = 0.001  # a score of 0 or 100 would make the log loss infinite


@dataclass(frozen=True)
class Scored:
    score: float  # 0-1
    won: bool


def scored(
    records: Sequence[DecisionRecord], outcomes: Mapping[str, Outcome], as_of: datetime
) -> list[Scored]:
    """Every scored trade that would have filled, also those the committee rejected."""
    known = [
        r
        for r in records
        if r.committee_score is not None
        and (o := outcomes.get(r.record_id)) is not None
        and o.filled
        and o.known_at <= as_of
    ]
    return [
        Scored((r.committee_score or 0) / 100, outcomes[r.record_id].net_r > 0)
        for r in one_per_setup(known)
    ]


def wilson(wins: int, n: int, confidence_pct: float) -> tuple[float, float]:
    """Interval of a share of wins; also sensible for few trades and for 0% or 100%."""
    z = NormalDist().inv_cdf(0.5 + confidence_pct / 200)
    p = wins / n
    middle = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    return max(0.0, (middle - spread) / scale), min(1.0, (middle + spread) / scale)


def _groups(x: Sequence[Scored], smallest: int) -> list[list[Scored]]:
    """Steps of 10 points. A step with too few trades joins the one below it."""
    steps: dict[int, list[Scored]] = {}
    for s in x:
        steps.setdefault(min(int(s.score / _WIDTH + 1e-9), 9), []).append(s)
    out: list[list[Scored]] = []
    for k in sorted(steps):
        if out and (len(steps[k]) < smallest or len(out[-1]) < smallest):
            out[-1].extend(steps[k])
        else:
            out.append(list(steps[k]))
    return out


def calibrate(x: Sequence[Scored], as_of: datetime, cfg: AppConfig) -> Calibration:
    m, confidence = cfg.memory, float(cfg.validation.confidence_pct)
    n = len(x)
    if n < m.min_calibration_trades:
        why = f"{n} scored results, at least {m.min_calibration_trades} needed"
        return Calibration(
            as_of=as_of, status=CalibrationStatus.INSUFFICIENT_SAMPLE, trades=n, reasons=(why,)
        )
    bins = []
    for g in _groups(x, m.min_bin_trades):
        wins = sum(s.won for s in g)
        low, high = wilson(wins, len(g), confidence)
        bins.append(
            CalibrationBin(
                trades=len(g),
                average_score=sum(s.score for s in g) / len(g),
                win_rate=wins / len(g),
                low=low,
                high=high,
            )
        )
    base = sum(s.won for s in x) / n
    brier = sum((s.score - s.won) ** 2 for s in x) / n
    clipped = [(min(max(s.score, _EDGE), 1 - _EDGE), s.won) for s in x]
    log_loss = -sum(math.log(p if won else 1 - p) for p, won in clipped) / n
    error = sum(b.trades * abs(b.average_score - b.win_rate) for b in bins) / n
    reasons = []
    if len(bins) < 2:
        reasons.append("all scores are close together: nothing to compare")
    if error > float(m.max_calibration_error):
        reasons.append(f"scores and win rates differ by {error:.0%} on average")
    if brier >= base * (1 - base):
        reasons.append("the score predicts no better than the average win rate")
    if any(not b.low <= b.average_score <= b.high for b in bins):
        reasons.append("in some groups the difference is more than chance")
    good = not reasons
    return Calibration(
        as_of=as_of,
        status=CalibrationStatus.CALIBRATED if good else CalibrationStatus.NOT_CALIBRATED,
        trades=n,
        bins=tuple(bins),
        brier=brier,
        brier_of_base_rate=base * (1 - base),
        log_loss=log_loss,
        calibration_error=error,
        reasons=tuple(reasons) or ("scores and win rates agree within the limits",),
    )
