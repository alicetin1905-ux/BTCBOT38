"""What every strategy receives: the same closed data, the same moment, the same id.

``History`` holds the analyses of a whole period, including what is future for a
strategy. It hands out ``StrategyContext`` objects in which every array ends at the
last bar closed by ``as_of`` and cannot be written to.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import cast

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    EntryConfirmation,
    LiquidityKind,
    LiquidityLevel,
    LiveStress,
    MarketRegime,
    MicrostructureAssessment,
    SetupKind,
    StructureEvent,
    StructureZone,
    StructureZoneKind,
)
from btcbot.contracts.common import Bias, Direction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.core.time import ensure_utc, floor
from btcbot.events.risk import BTC, with_event_label
from btcbot.microstructure.confirmation import candle_evidence, confirm
from btcbot.quant.analysis import Analysis
from btcbot.quant.series import FloatArray
from btcbot.regime.classifier import RegimeResult, classify

Key = tuple[str, Timeframe]
BtcSource = Callable[[Direction], BTCInfluenceAssessment | None]


class Frame:
    """One timeframe as known at the close of its last bar. Index -1 is that bar.

    Bars before a data gap are not part of the frame: nothing reaches over a gap.
    """

    __slots__ = ("_a", "_i", "_series", "_start", "close", "high", "low", "open", "volume")

    def __init__(self, a: Analysis, i: int, series: _Series) -> None:
        self._a, self._i, self._series = a, i, series
        self._start = a.bars.segment_of(i).start
        b = a.bars
        self.open, self.high = self._cut(b.open), self._cut(b.high)
        self.low, self.close = self._cut(b.low), self._cut(b.close)
        self.volume = self._cut(b.volume)

    def _cut(self, x: FloatArray) -> FloatArray:
        view = x[self._start : self._i + 1]
        view.flags.writeable = False
        return view

    def __len__(self) -> int:
        return self._i + 1 - self._start

    @property
    def analysis(self) -> Analysis:
        return self._a

    @property
    def timeframe(self) -> Timeframe:
        return self._a.bars.timeframe

    @property
    def closed_at(self) -> datetime:
        return self._a.bars.close_time(self._i)

    @property
    def last_close(self) -> Decimal:
        """The exact last price."""
        return self._a.bars.close_d[self._i]

    @property
    def trend(self) -> Bias:
        return self._a.structure.trend[self._i]

    def ind(self, name: str) -> FloatArray:
        return self._cut(self._a.indicators.get(name))

    def derived(
        self, key: str, compute: Callable[[FloatArray, FloatArray, FloatArray], FloatArray]
    ) -> FloatArray:
        """A series of a strategy itself, from high, low and close of the whole stretch without
        gaps, calculated once. ``compute`` may use only earlier bars for each value."""
        return self.stretch(key, lambda _, high, low, close, __: compute(high, low, close))

    def stretch(
        self,
        key: str,
        compute: Callable[[FloatArray, FloatArray, FloatArray, FloatArray, FloatArray], FloatArray],
    ) -> FloatArray:
        """Like ``derived``, from open, high, low, close and volume."""
        known = self._series.derived.get((key, self._start))
        if known is None:
            b, end = self._a.bars, self._a.bars.segment_of(self._i).stop
            columns = (b.open, b.high, b.low, b.close, b.volume)
            known = compute(*(x[self._start : end] for x in columns))
            known.flags.writeable = False
            self._series.derived[(key, self._start)] = known
        return known[: len(self)]

    def once[T](self, key: str, compute: Callable[[], T]) -> T:
        """A result of a strategy for one moment, calculated once. ``key`` names the moment, and
        ``compute`` may use only what was closed by then."""
        known = self._series.once
        if (key, self._start) not in known:
            known[(key, self._start)] = compute()
        return cast(T, known[(key, self._start)])

    def opened(self, k: int) -> datetime:
        """Open time of bar ``k`` (0 = first bar of the frame, negative = from the end)."""
        n = len(self)
        if not -n <= k < n:
            raise IndexError(k)
        return self._a.bars.open_time[self._start + k % n]

    def since(self, t: datetime) -> int:
        """Index of the first bar that opened at or after ``t`` (``len`` if none)."""
        return bisect_left(self._a.bars.open_time, t, self._start, self._i + 1) - self._start

    # ------------------------------------------------- structures known by now
    def zones(self, *kinds: StructureZoneKind) -> list[StructureZone]:
        """Newest detection first, in the state of this moment."""
        return self._known(self._series.zones, kinds)

    def levels(self, *kinds: LiquidityKind) -> list[LiquidityLevel]:
        return self._known(self._series.levels, kinds)

    def _known[Z: (StructureZone, LiquidityLevel)](
        self, by_kind: Mapping[str, _Dated[Z]], kinds: tuple[str, ...]
    ) -> list[Z]:
        t, out = self.closed_at, []
        for kind in kinds:
            dated = by_kind.get(kind)
            if dated is not None:
                out += [s for z in dated.until(t) if (s := z.as_of(t)) is not None]
        return sorted(out, key=lambda z: z.detected_at, reverse=True)

    def events(self, since: datetime) -> list[StructureEvent]:
        """Structure events detected from ``since`` on, newest first."""
        t, out = self.closed_at, []
        for e in reversed(self._series.events.until(t)):
            if e.detected_at < since:
                break
            seen = e.as_of(t)
            if seen is not None:
                out.append(seen)
        return out


@dataclass(frozen=True, slots=True)
class _Dated[Z: (StructureZone, LiquidityLevel, StructureEvent)]:
    """Items in order of detection."""

    items: list[Z]
    times: list[datetime]

    @staticmethod
    def of(items: list[Z]) -> _Dated[Z]:
        ordered = sorted(items, key=lambda z: z.detected_at)
        return _Dated(ordered, [z.detected_at for z in ordered])

    def until(self, t: datetime) -> list[Z]:
        return self.items[: bisect_right(self.times, t)]


class _Series:
    """Lookup tables for one analysis, and a running hash of its bars."""

    def __init__(self, a: Analysis) -> None:
        self.a = a
        self.zones = {
            k.value: _Dated.of([z for z in a.structure.zones if z.kind is k])
            for k in StructureZoneKind
        }
        self.levels = {
            k.value: _Dated.of([z for z in a.smc.levels if z.kind is k]) for k in LiquidityKind
        }
        self.events = _Dated.of([e for _, e in a.structure.events])
        self.regimes: dict[int, RegimeResult] = {}
        self.derived: dict[tuple[str, int], FloatArray] = {}
        self.once: dict[tuple[str, int], object] = {}
        b, h = a.bars, hashlib.sha256(f"{a.bars.symbol} {a.bars.timeframe.value}".encode())
        self.digests: list[str] = []
        for i in range(len(b)):
            values = (b.open_d[i], b.high_d[i], b.low_d[i], b.close_d[i])
            exact = " ".join(format(v.normalize(), "f") for v in values)
            row = f"|{b.open_time[i].timestamp():.0f} {exact} {b.volume[i]!r} {b.turnover[i]!r}"
            h.update(row.encode())
            self.digests.append(h.copy().hexdigest())


def last_frame(a: Analysis) -> Frame:
    """An analysis as known at the close of its last bar."""
    return Frame(a, len(a.bars) - 1, _Series(a))


@dataclass(frozen=True)
class StrategyContext:
    symbol: str
    as_of: datetime
    snapshot_id: str
    frames: Mapping[Timeframe, Frame]
    missing: tuple[str, ...]  # required candles that are absent or stale
    regime: MarketRegime | None
    regime_reasons: tuple[str, ...]  # why there is no regime
    events: EventRiskAssessment | None
    microstructure: MicrostructureAssessment | None
    leader: Frame | None  # the trend candles of Bitcoin; None for Bitcoin itself or if stale
    _btc: BtcSource = field(repr=False, compare=False)
    _cfg: AppConfig = field(repr=False, compare=False)

    @property
    def closed_at(self) -> datetime:
        """The last 5M close. In a replay this is ``as_of``; live, a scan runs a few seconds
        after the close, so a rule about the close must not compare with ``as_of``."""
        return floor(self.as_of, Timeframe.M5.duration)

    def btc(self, direction: Direction) -> BTCInfluenceAssessment | None:
        return self._btc(direction)

    def confirmation(
        self, setup: SetupKind, direction: Direction, level: Decimal, tf: Timeframe
    ) -> EntryConfirmation | None:
        """The microstructure score of a breakout (§13.5); None without live data."""
        if self.microstructure is None:
            return None
        c = self._cfg.microstructure
        candles = candle_evidence(self.frames[tf]._a, direction, level, self.as_of, c)
        return confirm(setup, direction, level, candles, self.microstructure, c, self._cfg.pullback)


class History:
    """The analyses of a period; ``at(t)`` is what was known at ``t``."""

    def __init__(self, analyses: Mapping[Key, Analysis], cfg: AppConfig) -> None:
        self.analyses, self.cfg = dict(analyses), cfg
        self._series = {k: _Series(a) for k, a in self.analyses.items()}
        c = cfg.timeframes
        self.own = (c.regime, c.trend, c.setup, c.momentum, c.entry)

    def digest(self, t: datetime) -> dict[str, str]:
        """A hash of every bar closed by ``t``, per series."""
        out = {}
        for (sym, tf), s in sorted(self._series.items()):
            n = s.a.bars.closed_by(t)
            out[f"{sym} {tf.value}"] = s.digests[n - 1] if n else ""
        return out

    def at(
        self,
        symbol: str,
        t: datetime,
        btc: BtcSource,
        events: EventRiskAssessment | None = None,
        microstructure: MicrostructureAssessment | None = None,
        btc_live: LiveStress | None = None,
    ) -> StrategyContext:
        t = ensure_utc(t)
        for x, name in ((events, "event risk"), (microstructure, "microstructure")):
            if x is not None and (x.symbol != symbol or x.as_of != t):
                raise ValueError(f"{name} is not from {symbol} at {t.isoformat()}")
        frames, missing = {}, []
        for tf in self.own:
            s = self._series.get((symbol, tf))
            n = s.a.bars.closed_by(t) if s is not None else 0
            if s is None or n == 0:
                missing.append(f"no closed {tf.value} candles")
                continue
            closed = s.a.bars.close_time(n - 1)
            if t - closed >= tf.duration:
                missing.append(f"{tf.value} candles are stale (last close {closed.isoformat()})")
                continue
            frames[tf] = Frame(s.a, n - 1, s)
        regime: MarketRegime | None = None
        reasons: tuple[str, ...] = ("no candles",)
        if self.own[0] in frames:
            regime, reasons = self._regime(symbol, frames[self.own[0]], events)
        seen = {
            "symbol": symbol,
            "as_of": t.isoformat(),
            "candles": self.digest(t),
            "events": events.model_dump(mode="json") if events else None,
            "microstructure": microstructure.model_dump(mode="json") if microstructure else None,
            "btc_live": btc_live.model_dump(mode="json") if btc_live else None,
        }
        canonical = json.dumps(seen, sort_keys=True, separators=(",", ":"))
        return StrategyContext(
            symbol=symbol,
            as_of=t,
            snapshot_id=hashlib.sha256(canonical.encode()).hexdigest(),
            frames=frames,
            missing=tuple(missing),
            regime=regime,
            regime_reasons=reasons,
            events=events,
            microstructure=microstructure,
            leader=self._leader(symbol, t),
            _btc=btc,
            _cfg=self.cfg,
        )

    def _leader(self, symbol: str, t: datetime) -> Frame | None:
        s = self._series.get((BTC, self.own[1]))
        if symbol == BTC or s is None:
            return None
        n = s.a.bars.closed_by(t)
        if n == 0 or t - s.a.bars.close_time(n - 1) >= self.own[1].duration:
            return None
        return Frame(s.a, n - 1, s)

    def _regime(
        self, symbol: str, f: Frame, events: EventRiskAssessment | None
    ) -> tuple[MarketRegime | None, tuple[str, ...]]:
        cache = self._series[(symbol, f.timeframe)].regimes
        if f._i not in cache:
            cache[f._i] = classify(f._a, f._i, self.cfg.regime)
        found = cache[f._i]
        if found.regime is None or events is None:
            return found.regime, found.reasons
        # The regime is valid until the next bar closes; label it at the moment of the event risk.
        now = found.regime.model_copy(update={"as_of": events.as_of})
        return with_event_label(now, events), ()
