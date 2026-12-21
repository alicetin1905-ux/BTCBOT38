"""Synchronised observations of two series (spec §14: "Correlation must use
synchronised observations").

Bars are joined on identical ``open_time``. A return counts only if both
series have the bar *and* the bar exactly one period before it, so no
return spans a gap in either series. Windows are bounded in time: a gap
shrinks the sample instead of reaching further back.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from btcbot.quant.series import Bars, FloatArray


class SyncError(ValueError):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Synced:
    """Common bars of ``a`` and ``b`` closed in ``(t - window, t]``."""

    open_time: tuple[datetime, ...]  # bars present in both
    close_a: FloatArray
    close_b: FloatArray
    return_time: tuple[datetime, ...]  # bars whose return is defined in both
    ret_a: FloatArray  # log returns
    ret_b: FloatArray

    @property
    def samples(self) -> int:
        return len(self.return_time)


def synced(a: Bars, b: Bars, t: datetime, window: timedelta) -> Synced:
    if a.timeframe is not b.timeframe:
        raise SyncError("series must share a timeframe")
    step = a.timeframe.duration
    lo_open = t - window  # bar must close after t - window, i.e. open after t - window - step
    times: list[datetime] = []
    ca: list[float] = []
    cb: list[float] = []
    rtimes: list[datetime] = []
    ra: list[float] = []
    rb: list[float] = []
    stop = a.closed_by(t)
    start = a.closed_by(lo_open)  # bars closed by lo_open are outside the window
    for i in range(start, stop):
        ot = a.open_time[i]
        j = b.find(ot)
        if j is None or b.close_time(j) > t:
            continue
        times.append(ot)
        ca.append(float(a.close[i]))
        cb.append(float(b.close[j]))
        prev = ot - step
        if i > 0 and a.open_time[i - 1] == prev and j > 0 and b.open_time[j - 1] == prev:
            rtimes.append(ot)
            ra.append(float(np.log(a.close[i] / a.close[i - 1])))
            rb.append(float(np.log(b.close[j] / b.close[j - 1])))
    return Synced(
        open_time=tuple(times),
        close_a=np.array(ca, dtype=np.float64),
        close_b=np.array(cb, dtype=np.float64),
        return_time=tuple(rtimes),
        ret_a=np.array(ra, dtype=np.float64),
        ret_b=np.array(rb, dtype=np.float64),
    )


def common_close(a: Bars, b: Bars, open_time: datetime) -> tuple[float, float] | None:
    """Closes of the bar opening at ``open_time`` in both series, if both have it."""
    i, j = a.find(open_time), b.find(open_time)
    if i is None or j is None:
        return None
    return float(a.close[i]), float(b.close[j])
