"""Builders for the Phase 6 tests. Every report here is synthetic and says so in its URL."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from btcbot.config.loader import load_config
from btcbot.contracts.events import (
    EventReport,
    EventRiskAssessment,
    MacroKind,
    MarketConditions,
    SourceFetch,
    SourceTier,
)
from btcbot.events.normalise import RawItem, Rejected, SourceSpec, normalise
from btcbot.events.risk import EventRiskEngine, Known

NOW = datetime(2027, 1, 13, 10, 0, tzinfo=UTC)
CFG = load_config().config.events
SYMBOLS = load_config().config.universe.symbols
ALL_KINDS = frozenset(CFG.major_macro)
MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)


def spec(source_id: str = "wire-a", tier: int = 5, owner: str = "", **kw: Any) -> SourceSpec:
    return SourceSpec(
        source_id=source_id,
        name=source_id,
        owner=owner or source_id,
        tier=SourceTier(tier),
        url=f"https://{source_id}.example/feed",
        allowed_hosts=frozenset({f"{source_id}.example"}),
        terms="synthetic test source",
        **kw,
    )


CALENDAR = spec("calendar", 1, is_calendar=True, covers=ALL_KINDS, stale_after=timedelta(days=7))
WIRE = spec("wire-a", 5)
SPECS = (CALENDAR, WIRE)


def report(
    title: str,
    source: SourceSpec = WIRE,
    at: datetime = NOW,
    published: datetime | None = None,
    item: str = "",
    summary: str = "",
    **raw: Any,
) -> EventReport:
    item = item or title
    slug = "".join(c if c.isalnum() else "-" for c in item)
    r = normalise(
        RawItem(
            item_id=item,
            url=raw.pop("url", f"https://{source.source_id}.example/synthetic/{slug}"),
            title=title,
            summary=summary,
            published_at=published or at,
            **raw,
        ),
        source,
        at,
        SYMBOLS,
    )
    assert not isinstance(r, Rejected), r
    return r


def macro(
    at: datetime,
    kind: MacroKind = MacroKind.CPI,
    seen: datetime = NOW - 24 * HOUR,
    source: SourceSpec = CALENDAR,
    **kw: Any,
) -> EventReport:
    kw.setdefault("item", f"{kind.value}-{at:%Y-%m}")
    return report(
        kw.pop("title", f"{kind.value} release"),
        source,
        seen,
        category="MACRO_SCHEDULED",
        macro_kind=kind,
        impact="HIGH",
        event_at=at,
        **kw,
    )


def healthy(t: datetime, specs: Sequence[SourceSpec] = SPECS) -> dict[str, list[SourceFetch]]:
    return {
        s.source_id: [
            SourceFetch(
                source_id=s.source_id,
                at=t - MIN,
                ok=True,
                items=1,
                coverage_from=t - timedelta(days=300) if s.is_calendar else None,
                coverage_until=t + timedelta(days=300) if s.is_calendar else None,
            )
        ]
        for s in specs
    }


def calm(t: datetime, minutes: int = 15, **kw: Any) -> list[MarketConditions]:
    base = {"volatility_ratio": 1.0, "spread_ratio": 1.0, "depth_ratio": 1.0, **kw}
    return [MarketConditions(as_of=t - k * MIN, **base) for k in range(minutes, -1, -1)]


def assess(
    reports: Sequence[EventReport], t: datetime = NOW, symbol: str = "ETHUSDT", **known: Any
) -> EventRiskAssessment:
    known.setdefault("fetches", healthy(t))
    return EventRiskEngine(CFG, SPECS).assess(symbol, t, Known(reports=reports, **known))
