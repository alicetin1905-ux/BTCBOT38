"""Calendar periods in the reporting timezone. A Brussels day can last 23 or 25 hours."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from btcbot.contracts.operations import PeriodKind
from btcbot.core.time import from_local, local_date, local_day_bounds


@dataclass(frozen=True)
class Period:
    """[start, end) in UTC, and the local days ``first`` up to and including ``last``."""

    kind: PeriodKind
    label: str
    first: date
    last: date
    start: datetime
    end: datetime

    def holds(self, t: datetime | None) -> bool:
        return t is not None and self.start <= t < self.end

    def has(self, day: date) -> bool:
        return self.first <= day <= self.last


def midnight(day: date, zone: str) -> datetime:
    """The first moment of a local day. Noon exists on every day, midnight does not always."""
    return local_day_bounds(from_local(day, time(12), zone), zone)[0]


def period_of(kind: PeriodKind, day: date, zone: str) -> Period:
    """The period that contains ``day``. Weeks are ISO weeks: Monday to Sunday."""
    if kind is PeriodKind.DAILY:
        first = last = day
        label = day.isoformat()
    elif kind is PeriodKind.WEEKLY:
        first = day - timedelta(days=day.weekday())
        last = first + timedelta(days=6)
        y, w, _ = day.isocalendar()
        label = f"{y}-W{w:02}"
    else:
        first = day.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        label = f"{day:%Y-%m}"
    end = midnight(last + timedelta(days=1), zone)
    return Period(kind, label, first, last, midnight(first, zone), end)


def current(kind: PeriodKind, now: datetime, zone: str) -> Period:
    return period_of(kind, local_date(now, zone), zone)


def previous(p: Period, zone: str) -> Period:
    return period_of(p.kind, p.first - timedelta(days=1), zone)
