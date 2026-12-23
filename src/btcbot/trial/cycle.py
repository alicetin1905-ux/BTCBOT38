"""The four-year cycle of Bitcoin as the owner describes it: the price rises from 500 days before
a halving until 500 days after it, and falls in between.

A hypothesis, not a fact: it was seen three times. Its two numbers are fixed here and are not a
setting, because a number that may be tuned on three cycles can be made to fit all of them.

Nothing is taken from the future. The date of the next halving is not the one it got later, but
what everybody could calculate: 210,000 blocks of ten minutes after the last one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise

HALVINGS = (
    datetime(2012, 11, 28, 15, 24, tzinfo=UTC),
    datetime(2016, 7, 9, 16, 46, tzinfo=UTC),
    datetime(2020, 5, 11, 19, 23, tzinfo=UTC),
    datetime(2024, 4, 20, 0, 9, tzinfo=UTC),
)
EXPECTED = timedelta(minutes=10 * 210_000)  # 1458 days and 8 hours
AROUND = timedelta(days=500)


@dataclass(frozen=True)
class Phase:
    rising: bool
    start: datetime
    end: datetime  # as expected at its start


def last_halving(t: datetime) -> datetime:
    """The last one at ``t``. One that is not in the list yet counts from its expected day."""
    known = [h for h in HALVINGS if h <= t]
    if not known:
        raise ValueError("before the first halving")
    last = known[-1]
    if last == HALVINGS[-1]:
        while last + EXPECTED <= t:
            last += EXPECTED
    return last


def phase(t: datetime) -> Phase:
    last = last_halving(t)
    top, bottom = last + AROUND, last + EXPECTED - AROUND
    if t < top:
        before = [h for h in HALVINGS if h < last]
        start = before[-1] + EXPECTED - AROUND if before else last - AROUND
        return Phase(True, min(start, last), top)
    if t < bottom:
        return Phase(False, top, bottom)
    return Phase(True, bottom, last + EXPECTED + AROUND)


def rising(t: datetime) -> bool:
    return phase(t).rising


def phases(start: datetime, end: datetime) -> list[Phase]:
    """The parts of [start, end), cut off at both sides."""
    turns, h = [], last_halving(start)
    while h < end:
        turns += [h + AROUND, h + EXPECTED - AROUND]
        later = [x for x in HALVINGS if x > h]
        h = later[0] if later else h + EXPECTED
    cuts = [start, *(t for t in turns if start < t < end), end]
    return [Phase(rising(a), a, b) for a, b in pairwise(cuts)]


def name(rising_: bool) -> str:
    return "RISING" if rising_ else "FALLING"


def now_text(t: datetime) -> str:
    last, here = last_halving(t), phase(t)
    return (
        f"The last halving was {(t - last).days} days ago ({last:%Y-%m-%d}), the next one is"
        f" expected in {(last + EXPECTED - t).days} days. Phase: {name(here.rising)}, since"
        f" {here.start:%Y-%m-%d}, expected until {here.end:%Y-%m-%d}."
    )


def history_text(start: datetime, end: datetime, close: Callable[[datetime], float | None]) -> str:
    """What the price did in every phase. ``close``: the last close at a moment, None if there
    was no candle yet."""
    rows = []
    for p in phases(start, end):
        a, b = close(p.start), close(p.end)
        if a is None or b is None:
            continue
        rows.append(
            f"{name(p.rising)} {p.start:%Y-%m-%d} to {p.end:%Y-%m-%d}: {a:g} to {b:g},"
            f" {(b / a - 1) * 100:+.0f}%"
        )
    return "\n".join(rows)
