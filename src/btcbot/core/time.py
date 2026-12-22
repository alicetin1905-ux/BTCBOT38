"""Timestamp primitives.

Rules (ARCHITECTURE.md §Time):
* Every stored timestamp is timezone-aware UTC.
* Naive datetimes are rejected, never silently assumed to be UTC.
* Calendar rules (daily trade count, daily loss lock, reports) use the
  configured reporting timezone (Europe/Brussels), including DST days of
  23 and 25 hours.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


class NaiveDatetimeError(ValueError):
    """Raised when a timezone-naive datetime reaches a UTC-only boundary."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` converted to UTC; reject naive datetimes."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError("timestamp must be timezone-aware; naive datetimes are rejected")
    return value.astimezone(UTC)


def from_epoch_ms(ms: int) -> datetime:
    """Convert an exchange millisecond epoch (Bybit convention) to UTC."""
    if isinstance(ms, bool) or not isinstance(ms, int):
        raise TypeError("epoch milliseconds must be an int")
    if ms < 0:
        raise ValueError("epoch milliseconds must be non-negative")
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=ms)


def to_epoch_ms(value: datetime) -> int:
    delta = ensure_utc(value) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400_000) + (delta.seconds * 1000) + (delta.microseconds // 1000)


def to_local(value: datetime, tz_name: str) -> datetime:
    return ensure_utc(value).astimezone(ZoneInfo(tz_name))


def local_date(value: datetime, tz_name: str) -> date:
    """Calendar date of ``value`` in ``tz_name`` (e.g. the Brussels trading day)."""
    return to_local(value, tz_name).date()


def local_day_bounds(value: datetime, tz_name: str) -> tuple[datetime, datetime]:
    """UTC ``[start, end)`` of the calendar day containing ``value`` in ``tz_name``.

    Correct across DST transitions (a Brussels day may last 23 or 25 hours).
    """
    tz = ZoneInfo(tz_name)
    day = to_local(value, tz_name).date()
    start_local = datetime.combine(day, time(0, 0), tzinfo=tz)
    end_local = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


class InvalidLocalTimeError(ValueError):
    """A wall-clock time that does not exist, or occurs twice, in its timezone."""


def from_local(day: date, at: time, tz_name: str) -> datetime:
    """UTC instant of wall-clock ``at`` on ``day`` in ``tz_name``.

    Times skipped or repeated by a DST change are rejected instead of guessed.
    """
    if at.tzinfo is not None:
        raise ValueError("wall-clock time must be naive; the zone is given separately")
    tz = ZoneInfo(tz_name)
    first = datetime.combine(day, at, tzinfo=tz)
    if first.utcoffset() != first.replace(fold=1).utcoffset():
        raise InvalidLocalTimeError(f"{day} {at} is skipped or repeated in {tz_name}")
    return first.astimezone(UTC)


def floor(t: datetime, step: timedelta) -> datetime:
    """The last whole multiple of ``step`` at or before ``t``, counted from 1970 in UTC."""
    ms = int(step.total_seconds() * 1000)
    return from_epoch_ms(to_epoch_ms(t) // ms * ms)
