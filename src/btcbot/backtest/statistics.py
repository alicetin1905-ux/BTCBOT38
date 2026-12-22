"""Statistics on trades. Every random draw has a fixed seed, so results are reproducible."""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import numpy.typing as npt

Floats = npt.NDArray[np.float64]
_N = NormalDist()
_EULER = 0.5772156649015329


def _draws(groups: Sequence[Hashable], n: int, seed: int) -> tuple[list[Floats], Floats]:
    """Row numbers per group, and ``n`` random choices of as many groups as there are."""
    order: dict[Hashable, list[int]] = {}
    for i, g in enumerate(groups):
        order.setdefault(g, []).append(i)
    parts = [np.array(v) for v in order.values()]
    picks = np.random.default_rng(seed).integers(0, len(parts), size=(n, len(parts)))
    return parts, picks  # type: ignore[return-value]


def mean_interval(
    r: Sequence[float], groups: Sequence[Hashable], samples: int, confidence: float, seed: int = 1
) -> tuple[float, float] | None:
    """Two-sided interval of the average, by drawing whole groups (weeks) with replacement.

    Trades of one week often share one market move. Drawing them together keeps the interval
    as wide as that dependence makes it. None with fewer than 8 groups.
    """
    if len(set(groups)) < 8:
        return None
    x = np.asarray(r, dtype=np.float64)
    parts, picks = _draws(groups, samples, seed)
    total = np.array([x[p.astype(int)].sum() for p in parts])
    count = np.array([len(p) for p in parts], dtype=np.float64)
    chosen = picks.astype(int)
    means = total[chosen].sum(axis=1) / count[chosen].sum(axis=1)
    tail = (100 - confidence) / 2
    low, high = np.percentile(means, [tail, 100 - tail])
    return float(low), float(high)


@dataclass(frozen=True)
class MonteCarlo:
    runs: int
    median_drawdown_pct: float
    drawdown_95_pct: float
    ruin_probability: float
    loss_probability: float  # of ending below the start
    end_low: float  # final balance as a multiple of the start: 5th percentile
    end_median: float
    end_high: float


def monte_carlo(
    returns: Sequence[float],
    costs: Sequence[float],
    groups: Sequence[Hashable],
    runs: int,
    ruin_pct: float,
    seed: int = 1,
) -> MonteCarlo:
    """Other histories the same trades could have given.

    ``returns`` and ``costs`` are fractions of the balance before each trade. A run draws whole
    weeks with replacement, shuffles their order, and makes the costs of the run 0-100%
    higher than modelled. Balances compound.
    """
    x, c = np.asarray(returns, dtype=np.float64), np.asarray(costs, dtype=np.float64)
    parts, picks = _draws(groups, runs, seed)
    dearer = np.random.default_rng(seed + 1).uniform(0, 1, size=runs)
    ends, drops = np.empty(runs), np.empty(runs)
    for k in range(runs):
        rows = np.concatenate([parts[int(j)] for j in picks[k]]).astype(int)
        path = np.cumprod(np.maximum(0.0, 1 + x[rows] - dearer[k] * c[rows]))
        path = np.concatenate(([1.0], path))
        peak = np.maximum.accumulate(path)
        drops[k], ends[k] = float(np.max(1 - path / peak)), path[-1]
        if path.min() <= 1 - ruin_pct / 100:
            ends[k] = min(ends[k], float(path.min()))  # a ruined account stops
    low, mid, high = np.percentile(ends, [5, 50, 95])
    return MonteCarlo(
        runs=runs,
        median_drawdown_pct=float(np.median(drops)) * 100,
        drawdown_95_pct=float(np.percentile(drops, 95)) * 100,
        ruin_probability=float(np.mean(ends <= 1 - ruin_pct / 100)),
        loss_probability=float(np.mean(ends < 1)),
        end_low=float(low),
        end_median=float(mid),
        end_high=float(high),
    )


def overfit_probability(table: Floats, blocks: int) -> float | None:
    """Probability of backtest overfitting (Bailey et al., combinatorial symmetric validation).

    ``table`` has a row per period and a column per parameter set. The periods are cut into
    blocks; in every way to take half of them the best set of that half is looked up in the
    other half. The result is how often it ends below the middle there. None if the sets
    cannot be told apart.
    """
    periods, sets = table.shape
    if sets < 2 or periods < 2 * blocks or np.allclose(table, table[:, :1]):
        return None
    sums = np.array([part.sum(axis=0) for part in np.array_split(table, blocks)])
    whole = sums.sum(axis=0)
    below = []
    for chosen in itertools.combinations(range(blocks), blocks // 2):
        inside = sums[list(chosen)].sum(axis=0)
        outside = whole - inside
        best = int(np.argmax(inside))
        worse = np.sum(outside < outside[best]) + 0.5 * (np.sum(outside == outside[best]) - 1)
        below.append(worse / (sets - 1) < 0.5)
    return float(np.mean(below))


def deflated_sharpe(r: Sequence[float], other_sharpes: Sequence[float]) -> float | None:
    """Probability that the Sharpe ratio per trade is above what the best of so many tried
    parameter sets shows by luck alone (Bailey and Lopez de Prado). Corrects for skew and
    fat tails, not for trades that overlap."""
    x, n, tried = np.asarray(r, dtype=np.float64), len(r), len(other_sharpes)
    if n < 10 or tried < 2:
        return None
    sd = float(np.std(x, ddof=1))
    if sd == 0:
        return None
    sharpe = float(np.mean(x)) / sd
    z = (x - np.mean(x)) / float(np.std(x))
    skew, kurtosis = float(np.mean(z**3)), float(np.mean(z**4))
    spread = float(np.std(np.asarray(other_sharpes), ddof=1))
    luck = spread * (
        (1 - _EULER) * _N.inv_cdf(1 - 1 / tried) + _EULER * _N.inv_cdf(1 - 1 / (tried * math.e))
    )
    variance = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
    if variance <= 0:
        return None
    return _N.cdf((sharpe - luck) * math.sqrt(n - 1) / math.sqrt(variance))


def by_group[T](items: Sequence[T], key: Callable[[T], str]) -> dict[str, list[T]]:
    out: dict[str, list[T]] = {}
    for x in items:
        out.setdefault(key(x), []).append(x)
    return dict(sorted(out.items()))
