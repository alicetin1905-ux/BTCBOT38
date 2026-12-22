"""Data-quality checks: gaps, duplicates, ordering, alignment and freshness.

Freshness fails closed: a stream that has never delivered data is stale.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    QualityIssueKind,
    QualitySeverity,
)
from btcbot.core.time import ensure_utc, to_epoch_ms


def find_gaps(
    open_times: Iterable[datetime],
    timeframe: Timeframe,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[tuple[datetime, datetime]]:
    """Missing bar ranges as inclusive (first_missing_open, last_missing_open).

    ``start``/``end`` (end exclusive) extend the check to the edges of the
    requested window; otherwise only interior gaps are reported.
    """
    step = timeframe.duration
    times = sorted(
        t for t in set(open_times) if (start is None or t >= start) and (end is None or t < end)
    )
    gaps: list[tuple[datetime, datetime]] = []
    expected = _ceil(start, step) if start is not None else (times[0] if times else None)
    if expected is None:
        return gaps
    for t in times:
        if start is not None and t < expected:
            continue
        if t > expected:
            gaps.append((expected, t - step))
        expected = t + step
    if end is not None:
        last_needed = _ceil(end, step) - step
        if expected <= last_needed:
            gaps.append((expected, last_needed))
    return gaps


def _ceil(ts: datetime, step: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=ts.tzinfo)
    q, r = divmod(ts - epoch, step)
    return epoch + (q + (1 if r else 0)) * step


def check_candle_series(candles: Sequence[Candle], detected_at: datetime) -> list[DataQualityEvent]:
    """Duplicates, out-of-order bars and interior gaps in one symbol/timeframe series."""
    if not candles:
        return []
    first = candles[0]
    if any(c.symbol != first.symbol or c.timeframe != first.timeframe for c in candles):
        raise ValueError("check_candle_series expects a single symbol and timeframe")

    def event(
        kind: QualityIssueKind,
        details: str,
        start: datetime | None = None,
        end: datetime | None = None,
        severity: QualitySeverity = QualitySeverity.WARNING,
    ) -> DataQualityEvent:
        return DataQualityEvent(
            kind=kind,
            severity=severity,
            detected_at=detected_at,
            details=details,
            symbol=first.symbol,
            timeframe=first.timeframe,
            window_start=start,
            window_end=end,
        )

    events: list[DataQualityEvent] = []
    seen: set[datetime] = set()
    previous: datetime | None = None
    for c in candles:
        if c.open_time in seen:
            events.append(event(QualityIssueKind.DUPLICATE, f"duplicate bar {c.open_time}"))
        elif previous is not None and c.open_time < previous:
            events.append(
                event(QualityIssueKind.OUT_OF_ORDER, f"bar {c.open_time} after {previous}")
            )
        seen.add(c.open_time)
        previous = c.open_time if previous is None else max(previous, c.open_time)
    for gap_start, gap_end in find_gaps(seen, first.timeframe):
        n = (gap_end - gap_start) // first.timeframe.duration + 1
        events.append(event(QualityIssueKind.GAP, f"{n} missing bar(s)", gap_start, gap_end))
    return events


class StreamOrderGuard:
    """Rejects messages older than the latest seen on the same stream."""

    def __init__(self) -> None:
        self._last: dict[str, datetime] = {}

    def accept(self, stream: str, ts: datetime) -> bool:
        last = self._last.get(stream)
        if last is not None and ts < last:
            return False
        self._last[stream] = ts
        return True

    def reset(self) -> None:
        """Forget all streams. Ordering is only meaningful within one connection:
        after a reconnect the new snapshot is the baseline, even if its exchange
        timestamp is older than the last message of the previous connection."""
        self._last.clear()


@dataclass(frozen=True)
class StaleStream:
    stream: str
    age: timedelta | None  # None = never received


class FreshnessMonitor:
    """Tracks last-update time per stream; thresholds by topic prefix."""

    def __init__(self, thresholds: dict[str, timedelta]) -> None:
        if not thresholds or any(v <= timedelta(0) for v in thresholds.values()):
            raise ValueError("freshness thresholds must be positive")
        self._thresholds = dict(thresholds)
        self._last: dict[str, datetime] = {}

    def threshold(self, stream: str) -> timedelta:
        prefix = stream.split(".", 1)[0]
        if prefix not in self._thresholds:
            raise KeyError(f"no freshness threshold for stream kind {prefix!r}")
        return self._thresholds[prefix]

    def mark(self, stream: str, received_at: datetime) -> None:
        received_at = ensure_utc(received_at)
        last = self._last.get(stream)
        if last is None or received_at > last:
            self._last[stream] = received_at

    def last_update(self, stream: str) -> datetime | None:
        return self._last.get(stream)

    def stale(self, streams: Iterable[str], now: datetime) -> list[StaleStream]:
        now = ensure_utc(now)
        out = []
        for s in streams:
            limit = self.threshold(s)  # unknown stream kinds fail fast
            last = self._last.get(s)
            if last is None:
                out.append(StaleStream(s, None))
            elif now - last > limit:
                out.append(StaleStream(s, now - last))
        return out

    def all_fresh(self, streams: Iterable[str], now: datetime) -> bool:
        return not self.stale(streams, now)

    def stale_events(self, streams: Iterable[str], now: datetime) -> list[DataQualityEvent]:
        return [
            DataQualityEvent(
                kind=QualityIssueKind.STALE,
                severity=QualitySeverity.CRITICAL,
                detected_at=now,
                stream=s.stream,
                details="never received"
                if s.age is None
                else f"no update for {s.age.total_seconds():.1f}s "
                f"(limit {self.threshold(s.stream).total_seconds():.0f}s)",
            )
            for s in self.stale(streams, now)
        ]


def is_aligned(ts: datetime, timeframe: Timeframe) -> bool:
    return to_epoch_ms(ts) % int(timeframe.duration.total_seconds() * 1000) == 0
