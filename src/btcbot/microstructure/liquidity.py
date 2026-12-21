"""Liquidity over time (spec 13.1, 13.3): stability, additions and removals,
walls and their fate. Fed with book samples at a fixed interval.

What public data can and cannot show: a level that shrinks was either traded
or cancelled. Removal is attributed to trades only as far as public trades at
that price explain it. Patterns such as repeated rapid cancellation are
reported as *suspicious*; they do not prove spoofing, because intent and
order ownership are not visible.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from statistics import fmean, median

from btcbot.config.models import MicrostructureConfig
from btcbot.contracts.analysis import LiquidityWall, WallStatus
from btcbot.contracts.common import Side
from btcbot.microstructure import metrics as m
from btcbot.microstructure.book import BookView, Level

SIDES = (Side.BUY, Side.SELL)
Traded = Mapping[tuple[Side, Decimal], Decimal]  # (resting side, price) -> USDT


class WallEventKind(StrEnum):
    APPEARED = "APPEARED"
    CONSUMED = "CONSUMED"  # public trades explain at least half of the loss
    CANCELLED = "CANCELLED"
    RAPIDLY_CANCELLED = "RAPIDLY_CANCELLED"
    REPLENISHED = "REPLENISHED"  # same price refilled shortly after
    MIGRATED = "MIGRATED"  # similar size reappeared at another price after a cancel


@dataclass(frozen=True, slots=True)
class WallEvent:
    at: datetime
    kind: WallEventKind
    side: Side
    price: Decimal
    notional: Decimal
    age_seconds: float
    moved_from: Decimal | None = None


@dataclass(slots=True)
class _Wall:
    side: Side
    price: Decimal
    first_seen: datetime
    peak: Decimal
    traded: Decimal = Decimal(0)  # since the peak
    gone_at: datetime | None = None
    left: Decimal = Decimal(0)  # size remaining when it was gone
    fate: WallEventKind | None = None
    linked: bool = False  # already explained by a refill or a migration


_CANCELS = (WallEventKind.CANCELLED, WallEventKind.RAPIDLY_CANCELLED)


@dataclass(frozen=True, slots=True)
class Sample:
    at: datetime
    spread: float
    imbalance: float
    band: dict[Side, float]
    added: dict[Side, float]  # USDT since the previous sample
    removed: dict[Side, float]
    traded: dict[Side, float]


@dataclass(frozen=True, slots=True)
class Stability:
    history_seconds: float
    ready: bool
    spread_ratio: float | None = None  # now / median
    band_ratio: dict[Side, float] = field(default_factory=dict)
    unstable_since: datetime | None = None
    reasons: tuple[str, ...] = ()

    @property
    def unstable(self) -> bool:
        return bool(self.reasons)

    @property
    def score(self) -> float:
        """1 = as liquid as usual, 0 = gone."""
        if self.spread_ratio is None or self.unstable:
            return 0.0
        return max(0.0, min(1.0, *self.band_ratio.values(), 1.0 / max(self.spread_ratio, 1.0)))


def _levels(book: BookView, side: Side) -> tuple[Level, ...]:
    return book.bids if side is Side.BUY else book.asks


def _visible(book: BookView, side: Side, price: Decimal) -> bool:
    """Whether the price lies within the book's visible range. A level beyond the
    last visible one has not been cancelled; it is merely out of sight."""
    worst = _levels(book, side)[-1][0]
    return price >= worst if side is Side.BUY else price <= worst


def changes(prev: BookView, cur: BookView, side: Side) -> tuple[float, float]:
    """USDT added and removed at prices visible in both books."""
    a, b = dict(_levels(prev, side)), dict(_levels(cur, side))
    added = removed = Decimal(0)
    for price in a.keys() | b.keys():
        if not (_visible(prev, side, price) and _visible(cur, side, price)):
            continue
        diff = (b.get(price, Decimal(0)) - a.get(price, Decimal(0))) * price
        if diff > 0:
            added += diff
        else:
            removed -= diff
    return float(added), float(removed)


class LiquidityTracker:
    def __init__(self, cfg: MicrostructureConfig) -> None:
        self.cfg = cfg
        self.samples: deque[Sample] = deque()
        self.events: deque[WallEvent] = deque()
        self._walls: dict[tuple[Side, Decimal], _Wall] = {}
        self._gone: list[_Wall] = []
        self._withdrawn: deque[tuple[datetime, Side]] = deque()  # rapid, and did not return
        self._prev: BookView | None = None
        self._started: datetime | None = None
        self._unstable: tuple[datetime, datetime, tuple[str, ...]] | None = None  # since, last

    def reset(self) -> None:
        self.__init__(self.cfg)  # type: ignore[misc]

    def due(self, at: datetime) -> bool:
        gap = timedelta(milliseconds=self.cfg.sample_interval_ms)
        return not self.samples or at - self.samples[-1].at >= gap

    # ------------------------------------------------------------- sampling
    def sample(self, at: datetime, book: BookView, traded: Traded) -> None:
        """Record one book sample. ``traded``: USDT per resting price since the last one."""
        cfg = self.cfg
        if self._started is None:
            self._started = at
        diff = {s: changes(self._prev, book, s) if self._prev else (0.0, 0.0) for s in SIDES}
        now = Sample(
            at=at,
            spread=m.spread_bps(book),
            imbalance=m.imbalance(book, cfg.imbalance_levels),
            band={
                s: m.band_depth(_levels(book, s), book.mid, cfg.stability_band_bps) for s in SIDES
            },
            added={s: diff[s][0] for s in SIDES},
            removed={s: diff[s][1] for s in SIDES},
            traded={s: float(sum(v for (x, _), v in traded.items() if x is s)) for s in SIDES},
        )
        cut = at - timedelta(seconds=cfg.history_seconds)
        while self.samples and self.samples[0].at < cut:
            self.samples.popleft()
        while self.events and self.events[0].at < cut:
            self.events.popleft()
        while self._withdrawn and self._withdrawn[0][0] < cut:
            self._withdrawn.popleft()
        self._judge(now)
        self.samples.append(now)
        self._track_walls(at, book, traded)
        self._prev = book

    def _ready(self, at: datetime) -> bool:
        need = timedelta(seconds=self.cfg.min_history_seconds)
        return self._started is not None and at - self._started >= need

    def _judge(self, s: Sample) -> None:
        """Compare a sample with the median of the history *before* it."""
        if not self._ready(s.at) or not self.samples:
            return
        cfg, reasons = self.cfg, []
        spread = median(x.spread for x in self.samples)
        if s.spread >= float(cfg.unstable_spread_min_bps) and s.spread >= spread * float(
            cfg.unstable_spread_ratio
        ):
            reasons.append(f"spread {s.spread:.2f} bps vs median {spread:.2f}")
        for side, name in ((Side.BUY, "bid"), (Side.SELL, "ask")):
            usual = median(x.band[side] for x in self.samples)
            if usual > 0 and s.band[side] < usual * float(cfg.unstable_depth_ratio):
                reasons.append(
                    f"{name} depth near the price {s.band[side]:.0f} USDT, "
                    f"{s.band[side] / usual:.0%} of its median"
                )
        if reasons:
            since = s.at if self._unstable is None or not self._held(s.at) else self._unstable[0]
            self._unstable = (since, s.at, tuple(reasons))

    def _held(self, now: datetime) -> bool:
        hold = timedelta(seconds=self.cfg.unstable_hold_seconds)
        return self._unstable is not None and now - self._unstable[1] <= hold

    def stability(self, now: datetime) -> Stability:
        if self._started is None or not self.samples:
            return Stability(0.0, False)
        age = (now - self._started).total_seconds()
        if not self._ready(self.samples[-1].at):
            return Stability(age, False)
        cur = self.samples[-1]
        spread = median(x.spread for x in self.samples)
        ratios = {}
        for s in SIDES:
            usual = median(x.band[s] for x in self.samples)
            ratios[s] = cur.band[s] / usual if usual > 0 else 0.0
        held = self._unstable if self._held(now) else None
        return Stability(
            history_seconds=age,
            ready=True,
            spread_ratio=cur.spread / spread if spread > 0 else 1.0,
            band_ratio=ratios,
            unstable_since=held[0] if held else None,
            reasons=held[2] if held else (),
        )

    def mean_imbalance(self, now: datetime) -> float | None:
        cut = now - timedelta(seconds=self.cfg.imbalance_window_seconds)
        recent = [s.imbalance for s in self.samples if s.at > cut]
        # Without a change there are no messages: the last sample still holds.
        return fmean(recent) if recent else (self.samples[-1].imbalance if self.samples else None)

    def turnover(self) -> dict[str, float]:
        """Liquidity added / removed / traded over the kept history, per side."""
        out = {}
        for s, name in ((Side.BUY, "bid"), (Side.SELL, "ask")):
            added = sum(x.added[s] for x in self.samples)
            removed = sum(x.removed[s] for x in self.samples)
            traded = sum(x.traded[s] for x in self.samples)
            out[f"{name}_added_usdt"], out[f"{name}_removed_usdt"] = added, removed
            if removed > 0:
                out[f"{name}_replenishment"] = added / removed
                out[f"{name}_cancelled_share"] = max(0.0, 1.0 - traded / removed)
        return out

    # ---------------------------------------------------------------- walls
    def _track_walls(self, at: datetime, book: BookView, traded: Traded) -> None:
        self._settle(at, traded)
        for key, w in list(self._walls.items()):
            if not _visible(book, w.side, w.price):
                del self._walls[key]
                continue
            size = dict(_levels(book, w.side)).get(w.price, Decimal(0))
            now = size * w.price
            w.traded += traded.get(key, Decimal(0))
            if now > w.peak:
                w.peak, w.traded = now, Decimal(0)
            elif now <= w.peak * (1 - self.cfg.wall_drop_fraction):
                # Its trades may arrive just after the book update: decide next sample.
                w.gone_at, w.left = at, now
                self._gone.append(w)
                del self._walls[key]
        for side in SIDES:
            self._find(at, book, side)
        self._migrations(at)

    def _settle(self, at: datetime, traded: Traded) -> None:
        cfg, keep = self.cfg, []
        for w in self._gone:
            assert w.gone_at is not None
            if w.fate is None:
                w.traded += traded.get((w.side, w.price), Decimal(0))
                age = (w.gone_at - w.first_seen).total_seconds()
                if w.traded * 2 >= w.peak - w.left:
                    w.fate = WallEventKind.CONSUMED
                elif age <= cfg.wall_rapid_cancel_seconds:
                    w.fate = WallEventKind.RAPIDLY_CANCELLED
                else:
                    w.fate = WallEventKind.CANCELLED
                self.events.append(WallEvent(at, w.fate, w.side, w.price, w.peak, age))
            if at - w.gone_at <= timedelta(seconds=cfg.wall_link_seconds):
                keep.append(w)
            elif w.fate is WallEventKind.RAPIDLY_CANCELLED and not w.linked:
                self._withdrawn.append((at, w.side))
        self._gone = keep

    def _threshold(self, levels: tuple[Level, ...]) -> tuple[Decimal, Decimal]:
        usual = m.median_level(levels)
        floor = m.depth_usdt(levels, len(levels)) * self.cfg.wall_min_share
        return usual, max(usual * self.cfg.wall_multiple, floor)

    def _find(self, at: datetime, book: BookView, side: Side) -> None:
        levels = _levels(book, side)
        _, need = self._threshold(levels)
        reach = book.mid * self.cfg.wall_max_distance_bps / m.BPS
        for price, size in levels:
            value, key = price * size, (side, price)
            if abs(price - book.mid) > reach:
                break
            if value < need or key in self._walls:
                continue
            self._walls[key] = _Wall(side, price, at, value)
            back = next((w for w in self._gone if (w.side, w.price) == key), None)
            tol = 1 - self.cfg.wall_size_tolerance
            refilled = back is not None and value >= back.peak * tol
            kind = WallEventKind.REPLENISHED if refilled else WallEventKind.APPEARED
            if back is not None and refilled:
                back.linked = True
            self.events.append(WallEvent(at, kind, side, price, value, 0.0))

    def _migrations(self, at: datetime) -> None:
        """Pair a cancelled wall with a similar one that appeared at another price
        in the same sample or within the link window after it."""
        tol = self.cfg.wall_size_tolerance
        for old in self._gone:
            if old.linked or old.fate not in _CANCELS or old.gone_at is None:
                continue
            for new in self._walls.values():
                similar = abs(new.peak - old.peak) <= old.peak * tol
                if new.side is old.side and not new.linked and similar:
                    if new.price == old.price or new.first_seen < old.gone_at:
                        continue
                    old.linked = new.linked = True
                    self.events.append(
                        WallEvent(
                            at,
                            WallEventKind.MIGRATED,
                            new.side,
                            new.price,
                            new.peak,
                            0.0,
                            moved_from=old.price,
                        )
                    )
                    break

    def walls(self, now: datetime, book: BookView) -> tuple[LiquidityWall, ...]:
        """Walls that currently qualify, nearest first."""
        out = []
        for side in SIDES:
            levels = _levels(book, side)
            usual, need = self._threshold(levels)
            sizes = dict(levels)
            for w in self._walls.values():
                value = sizes.get(w.price, Decimal(0)) * w.price
                if w.side is not side or value < need:
                    continue
                age = (now - w.first_seen).total_seconds()
                old = age >= self.cfg.wall_persist_seconds
                out.append(
                    LiquidityWall(
                        side=side,
                        price=w.price,
                        notional_usdt=value,
                        multiple_of_median=float(value / usual),
                        distance_bps=float(abs(w.price - book.mid) / book.mid * m.BPS),
                        age_seconds=age,
                        status=WallStatus.PERSISTENT if old else WallStatus.NEW,
                    )
                )
        return tuple(sorted(out, key=lambda x: x.distance_bps))

    def wall_counts(self) -> Counter[tuple[Side, WallEventKind]]:
        return Counter((e.side, e.kind) for e in self.events)

    def withdrawn(self) -> dict[Side, int]:
        """Walls cancelled rapidly that neither refilled nor moved (within the link
        window). Re-quoting at another price is ordinary market making."""
        counts = Counter(side for _, side in self._withdrawn)
        return {s: counts[s] for s in SIDES}

    def suspicious(self) -> dict[Side, int]:
        """Sides where that happened repeatedly in the kept history."""
        return {s: n for s, n in self.withdrawn().items() if n >= self.cfg.suspicious_cancels}
