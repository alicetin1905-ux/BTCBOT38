"""Turn a source's raw item into an ``EventReport``, or reject it with a reason.

Nothing is repaired: a missing or impossible timestamp rejects the item.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import ValidationError

from btcbot.contracts.events import (
    MARKET_WIDE,
    EventCategory,
    EventReport,
    ImpactLevel,
    IncidentState,
    MacroKind,
    SourceTier,
)
from btcbot.core.time import ensure_utc
from btcbot.events.assets import match_assets, match_venues, mentions_market
from btcbot.events.classify import classify

MAX_TITLE = 300
MAX_SUMMARY = 2000
_TAGS = re.compile(r"<[^>]*>")
_TRACKING = re.compile(r"(?i)^(utm_.*|fbclid|gclid|mc_[ce]id|ref|cmp|source)$")
_MARKET_CATEGORIES = {EventCategory.MACRO_SCHEDULED, EventCategory.CENTRAL_BANK}


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """What is known about a source before it may be used."""

    source_id: str
    name: str
    owner: str
    tier: SourceTier
    url: str
    allowed_hosts: frozenset[str]
    terms: str  # what its terms allow, and when that was read
    is_calendar: bool = False
    covers: frozenset[MacroKind] = frozenset()  # calendars: kinds it schedules completely
    poll_interval: timedelta = timedelta(minutes=10)
    stale_after: timedelta = timedelta(hours=1)

    def __post_init__(self) -> None:
        if not self.terms.strip():
            raise ValueError(f"{self.source_id}: usage terms must be recorded")
        parts = urlsplit(self.url)
        if parts.scheme != "https" or parts.hostname not in self.allowed_hosts:
            raise ValueError(f"{self.source_id}: url must be https on an allowed host")
        if self.covers and not self.is_calendar:
            raise ValueError(f"{self.source_id}: only a calendar can cover scheduled events")
        if self.poll_interval < timedelta(minutes=1) or self.stale_after < self.poll_interval:
            raise ValueError(f"{self.source_id}: poll at most once a minute, before it goes stale")


@dataclass(frozen=True, slots=True)
class RawItem:
    """One entry as an adapter read it. Fields the source does not state stay ``None``."""

    item_id: str
    url: str
    title: str
    summary: str = ""
    published_at: datetime | None = None
    event_at: datetime | None = None
    event_end_at: datetime | None = None
    category: EventCategory | None = None
    macro_kind: MacroKind | None = None
    impact: ImpactLevel | None = None
    incident_state: IncidentState | None = None
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class Rejected:
    item_id: str
    reason: str


def clean_text(raw: str, limit: int) -> str:
    text = _TAGS.sub(" ", html.unescape(raw))
    text = unicodedata.normalize("NFKC", html.unescape(text))
    text = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in text)
    return " ".join(text.split())[:limit]


def canonical_url(raw: str) -> str:
    """Same article, same string: no tracking parameters, fragment or trailing slash."""
    p = urlsplit(raw.strip())
    if p.scheme not in {"http", "https"} or not p.hostname:
        raise ValueError("not a web address")
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query) if not _TRACKING.match(k)))
    host = p.hostname.removeprefix("www.")
    port = f":{p.port}" if p.port not in (None, 80, 443) else ""
    return urlunsplit(("https", host + port, p.path.rstrip("/"), query, ""))


def normalise(
    raw: RawItem, spec: SourceSpec, retrieved_at: datetime, symbols: Sequence[str]
) -> EventReport | Rejected:
    title = clean_text(raw.title, MAX_TITLE)
    summary = clean_text(raw.summary, MAX_SUMMARY)
    published = raw.published_at
    if published is None:
        if not spec.is_calendar:
            return Rejected(raw.item_id, "no publication time")
        published = retrieved_at  # a schedule states event times; this is when we first saw it
    try:
        text = f"{title} {summary}"
        assets, venues = match_assets(text, symbols), match_venues(text)
        market = mentions_market(text)
        c = classify(title, summary, spec.tier, assets, venues, market)
        category = raw.category or c.category
        if category in _MARKET_CATEGORIES or (market and not assets) or venues:
            assets = (*assets, MARKET_WIDE)
        attributed = c.attributed_to
        if attributed and spec.owner.casefold() in attributed.casefold():
            attributed = None
        return EventReport(
            source_id=spec.source_id,
            item_id=raw.item_id,
            source_name=spec.name,
            owner=spec.owner,
            source_tier=spec.tier,
            source_url=canonical_url(raw.url),
            title=title,
            summary=summary,
            attributed_to=attributed,
            category=category,
            macro_kind=raw.macro_kind,
            published_at=ensure_utc(published),
            retrieved_at=retrieved_at,
            event_at=raw.event_at,
            event_end_at=raw.event_end_at,
            cancelled=raw.cancelled,
            affected_assets=assets,
            affected_venues=venues,
            speculative=c.speculative,
            expected_impact=raw.impact or c.impact,
            incident_state=raw.incident_state,
        )
    except ValidationError as exc:
        return Rejected(raw.item_id, "; ".join(e["msg"] for e in exc.errors()))
    except ValueError as exc:
        return Rejected(raw.item_id, str(exc))
