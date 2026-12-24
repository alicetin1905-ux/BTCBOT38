"""The small language in which the AI writes its strategies.

A side of a condition is a number, or a word with at most one length and at most one shift:
``close``, ``ema(50)``, ``highest(20)``, ``ema(50)@5`` (five candles earlier). Code looks a word
up in a fixed list; text of the AI is never run. Every value uses only candles that had closed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from btcbot.contracts.trial import Condition, Op, Rule
from btcbot.quant import indicators as q
from btcbot.quant.series import FloatArray
from btcbot.strategies.context import Frame
from btcbot.trial import cycle
from btcbot.trial.clusters import REACH, Estimates

MAX_SHIFT = 50
Columns = tuple[FloatArray, FloatArray, FloatArray, FloatArray, FloatArray]


def _before(x: FloatArray, n: int, best: Callable[..., FloatArray]) -> FloatArray:
    """The best of the ``n`` candles before each one, itself not included."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = best(sliding_window_view(x[:-1], n), axis=1)
    return out


def _change(x: FloatArray, n: int) -> FloatArray:
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = (x[n:] / x[:-n] - 1) * 100
    return out


def _body(o: FloatArray, h: FloatArray, lo: FloatArray, c: FloatArray) -> FloatArray:
    return np.divide(c - o, h - lo, out=np.zeros(len(c)), where=h > lo)


@dataclass(frozen=True)
class Word:
    compute: Callable[[Columns, int], FloatArray]
    longest: int  # 0: a word without a length
    means: str


#: Averages that never forget end at 100 and 30: the candles before a live decision (60 days)
#: then give the same value as the longer history of the test.
WORDS: dict[str, Word] = {
    "open": Word(lambda x, _: x[0], 0, "open of the candle"),
    "high": Word(lambda x, _: x[1], 0, "high of the candle"),
    "low": Word(lambda x, _: x[2], 0, "low of the candle"),
    "close": Word(lambda x, _: x[3], 0, "close of the candle"),
    "body": Word(
        lambda x, _: _body(*x[:4]), 0, "(close - open) / (high - low), -1 to 1; 1 = strong up"
    ),
    "sma": Word(lambda x, n: q.sma(x[3], n), 200, "simple average of n closes"),
    "ema": Word(lambda x, n: q.ema(x[3], n), 100, "exponential average of n closes"),
    "rsi": Word(lambda x, n: q.rsi(x[3], n), 30, "RSI of n candles, 0 to 100"),
    "atr_pct": Word(
        lambda x, n: q.atr(x[1], x[2], x[3], n) / x[3] * 100, 30, "ATR of n candles, % of price"
    ),
    "highest": Word(
        lambda x, n: _before(x[1], n, np.max), 200, "highest high of the n candles before this one"
    ),
    "lowest": Word(
        lambda x, n: _before(x[2], n, np.min), 200, "lowest low of the n candles before this one"
    ),
    "upper_band": Word(
        lambda x, n: q.bollinger(x[3], n, 2.0)[1], 100, "upper Bollinger band, 2 deviations"
    ),
    "lower_band": Word(
        lambda x, n: q.bollinger(x[3], n, 2.0)[2], 100, "lower Bollinger band, 2 deviations"
    ),
    "change_pct": Word(
        lambda x, n: _change(x[3], n), 200, "change of the close over n candles, in %"
    ),
    "stretch": Word(
        lambda x, n: (x[3] - q.ema(x[3], n)) / q.atr(x[1], x[2], x[3], 14),
        100,
        "distance of the close from ema(n), in ATR(14); negative = below",
    ),
    "volume_ratio": Word(
        lambda x, n: q.relative_volume(x[4], n),
        100,
        "volume of the candle / average of the n before it",
    ),
}
_SHORTEST = {"upper_band": 5, "lower_band": 5, "rsi": 2, "stretch": 2, "ema": 2, "sma": 2}
_SIDE = re.compile(r"([a-z_]+)(?:\((\d{1,3})\))?(?:@(\d{1,2}))?")
_NUMBER = re.compile(r"-?\d{1,9}(?:\.\d{1,6})?")


class LanguageError(ValueError):
    """Something the language does not have, in words the AI can use to correct it."""


@dataclass(frozen=True)
class Value:
    word: str
    length: int
    shift: int

    def at(self, f: Frame, back: int = 0, e: Estimates | None = None) -> float | None:
        """At the last candle of the frame, or ``back`` candles before it."""
        w = WORDS[self.word]
        x = f.stretch(f"trial {self.word}({self.length})", lambda *c: w.compute(c, self.length))
        k = len(x) - 1 - self.shift - back
        if k < 0 or not np.isfinite(x[k]):
            return None
        return float(x[k])


@dataclass(frozen=True)
class Number:
    value: float

    def at(self, f: Frame, back: int = 0, e: Estimates | None = None) -> float | None:
        return self.value


@dataclass(frozen=True)
class CycleUp:
    """The phase of the halving cycle at the close of a candle."""

    def at(self, f: Frame, back: int = 0, e: Estimates | None = None) -> float | None:
        return float(cycle.rising(f.closed_at - back * f.timeframe.duration))


#: Of ``trial.clusters``: word, longest length, meaning.
ESTIMATES: dict[str, tuple[int, str]] = {
    "liq_above": (REACH, "shorts that would be liquidated if the price rose n %, in % of all"),
    "liq_below": (REACH, "longs that would be liquidated if the price fell n %, in % of all"),
    "cluster_above": (0, f"price of the largest cluster of them at most {REACH}% above the close"),
    "cluster_below": (0, f"price of the largest cluster of them at most {REACH}% below the close"),
}
KNOWN = "estimates_known"  # not for the AI: it keeps a comparison to the same moments


@dataclass(frozen=True)
class Estimated:
    """A value of the estimated liquidations at the close of a candle. ``e``: of this coin."""

    word: str
    length: int
    shift: int

    def at(self, f: Frame, back: int = 0, e: Estimates | None = None) -> float | None:
        k = len(f) - 1 - self.shift - back
        if e is None or k < 0:
            return None
        t, close = f.opened(k) + f.timeframe.duration, float(f.close[k])
        if self.word == KNOWN:
            return None if e.at(t) is None else 1.0
        if self.word == "liq_above":
            return e.above(t, close, self.length)
        if self.word == "liq_below":
            return e.below(t, close, self.length)
        found = e.clusters(t, close, self.word == "cluster_above")
        return found[0].price if found else None


CYCLE = "cycle_up"
Side = Value | Number | CycleUp | Estimated


def parse(text: str) -> Side:
    text = text.replace(" ", "").lower()
    if text == CYCLE:
        return CycleUp()
    if _NUMBER.fullmatch(text):
        return Number(float(text))
    m = _SIDE.fullmatch(text)
    if text == KNOWN:
        return Estimated(KNOWN, 0, 0)
    if m is None or (m[1] not in WORDS and m[1] not in ESTIMATES):
        raise LanguageError(f"{text[:40]!r} is not a number or a word of the language")
    estimate = m[1] in ESTIMATES
    longest = ESTIMATES[m[1]][0] if estimate else WORDS[m[1]].longest
    n, shift = m[2], int(m[3] or 0)
    if (longest == 0) != (n is None):
        raise LanguageError(f"{text!r}: {m[1]} takes {'no length' if n else 'a length, as (20)'}")
    if n is not None and not _SHORTEST.get(m[1], 1) <= int(n) <= longest:
        raise LanguageError(
            f"{text!r}: the length of {m[1]} is {_SHORTEST.get(m[1], 1)} to {longest}"
        )
    if shift > MAX_SHIFT:
        raise LanguageError(f"{text!r}: at most {MAX_SHIFT} candles earlier")
    return (Estimated if estimate else Value)(m[1], int(n or 0), shift)


@dataclass(frozen=True)
class Check:
    left: Side
    op: Op
    right: Side
    text: str

    @property
    def estimated(self) -> bool:
        return isinstance(self.left, Estimated) or isinstance(self.right, Estimated)

    @property
    def plain(self) -> bool:
        """Only candles: not the halving cycle, and no estimate."""
        return not (self.estimated or isinstance(self.left, CycleUp))

    def holds(self, f: Frame, e: Estimates | None = None) -> bool | None:
        """None: not enough candles, or a value that does not exist. ``e``: the estimated
        liquidations of this coin."""
        a, b = self.left.at(f, 0, e), self.right.at(f, 0, e)
        if a is None or b is None:
            return None
        if self.op is Op.ABOVE:
            return a > b
        if self.op is Op.BELOW:
            return a < b
        a0, b0 = self.left.at(f, 1, e), self.right.at(f, 1, e)
        if a0 is None or b0 is None:
            return None
        return a > b and a0 <= b0 if self.op is Op.CROSSES_ABOVE else a < b and a0 >= b0


def read(c: Condition) -> Check:
    left, right = parse(c.left), parse(c.right)
    if isinstance(left, Number) and isinstance(right, Number):
        raise LanguageError(f"{c.left} {c.op.value} {c.right}: two numbers say nothing")
    if left == right:
        raise LanguageError(f"{c.left} {c.op.value} {c.right}: both sides are the same")
    if (isinstance(left, CycleUp) or isinstance(right, CycleUp)) and (left, c.op, right) not in (
        (CycleUp(), Op.ABOVE, Number(0)),
        (CycleUp(), Op.BELOW, Number(1)),
    ):
        raise LanguageError(f"{CYCLE} is used as: {CYCLE} above 0, or {CYCLE} below 1")
    return Check(left, c.op, right, f"{c.left} {c.op.value.replace('_', ' ')} {c.right}")


def read_rule(r: Rule) -> tuple[Check, ...]:
    try:
        checks = tuple(read(c) for c in r.conditions)
        if all(isinstance(c.left, CycleUp) for c in checks):
            raise LanguageError("the halving cycle alone is no moment to enter")
        if not any(c.plain for c in checks):
            raise LanguageError(
                "estimated liquidations need a condition next to them that uses only candles:"
                " without one it cannot be tested whether the estimate helps"
            )
    except LanguageError as e:
        raise LanguageError(f"{r.name}: {e}") from e
    return checks


def without_cycle(r: Rule) -> Rule | None:
    """The same rule without the halving cycle; None if it does not use it."""
    rest = tuple(c for c in r.conditions if not isinstance(read(c).left, CycleUp))
    return None if len(rest) == len(r.conditions) else r.model_copy(update={"conditions": rest})


def without_clusters(r: Rule) -> Rule | None:
    """The same rule without the estimated liquidations; None if it does not use them. It speaks
    only at moments at which they were known, so that both are tested on the same candles."""
    rest = tuple(c for c in r.conditions if not read(c).estimated)
    if len(rest) == len(r.conditions):
        return None
    known = Condition(left=KNOWN, op=Op.ABOVE, right="0")
    return r.model_copy(update={"conditions": (*rest, known)})


def manual() -> str:
    """The language, for the prompt."""
    rows = [
        f"- {name}{f'(n), n = {_SHORTEST.get(name, 1)} to {w.longest}' if w.longest else ''}: "
        f"{w.means}"
        for name, w in WORDS.items()
    ]
    rows += [
        f"- {name}{f'(n), n = 1 to {longest}' if longest else ''}: ESTIMATED, {means}"
        for name, (longest, means) in ESTIMATES.items()
    ]
    rows.append(
        f"- {CYCLE}: 1 in the rising phase of the halving cycle of Bitcoin, 0 in the falling one."
        f" Only as {CYCLE} above 0 or {CYCLE} below 1, next to other conditions"
    )
    return "\n".join(rows)
