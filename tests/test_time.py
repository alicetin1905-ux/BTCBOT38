from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from btcbot.core.time import (
    NaiveDatetimeError,
    ensure_utc,
    from_epoch_ms,
    local_date,
    local_day_bounds,
    to_epoch_ms,
)

BXL = "Europe/Brussels"


def test_naive_datetime_rejected() -> None:
    with pytest.raises(NaiveDatetimeError):
        ensure_utc(datetime(2026, 1, 1))  # noqa: DTZ001


def test_aware_datetime_normalised_to_utc() -> None:
    cet = timezone(timedelta(hours=1))
    assert ensure_utc(datetime(2026, 1, 1, 1, 0, tzinfo=cet)) == datetime(2026, 1, 1, tzinfo=UTC)


def test_epoch_ms_roundtrip_matches_bybit_sample() -> None:
    # Taken from a live Bybit kline message observed during the Phase 1 audit.
    dt = from_epoch_ms(1797861000000)
    assert dt.tzinfo is UTC
    assert to_epoch_ms(dt) == 1797861000000
    assert dt.minute % 5 == 0


@pytest.mark.parametrize("bad", [-1, True, 1.5])
def test_epoch_ms_rejects_bad_input(bad: object) -> None:
    with pytest.raises((ValueError, TypeError)):
        from_epoch_ms(bad)  # type: ignore[arg-type]


def test_brussels_normal_day_is_24h_and_starts_at_23utc_in_winter() -> None:
    start, end = local_day_bounds(datetime(2026, 12, 21, 12, tzinfo=UTC), BXL)
    assert start == datetime(2026, 12, 20, 23, tzinfo=UTC)
    assert end - start == timedelta(hours=24)


def test_brussels_spring_forward_day_is_23h() -> None:
    start, end = local_day_bounds(datetime(2026, 3, 29, 12, tzinfo=UTC), BXL)
    assert end - start == timedelta(hours=23)


def test_brussels_fall_back_day_is_25h() -> None:
    start, end = local_day_bounds(datetime(2026, 10, 25, 12, tzinfo=UTC), BXL)
    assert end - start == timedelta(hours=25)


def test_utc_late_evening_belongs_to_next_brussels_day() -> None:
    # 23:30 UTC on 21 Dec is 00:30 on 22 Dec in Brussels (daily counters reset).
    assert local_date(datetime(2026, 12, 21, 23, 30, tzinfo=UTC), BXL).isoformat() == "2026-12-22"
