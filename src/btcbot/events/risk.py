"""Event Risk Score, block windows and the release of critical events (spec §16).

The score says how much event risk there is, not which way the price will go.
A restriction can only stop or hinder trading. Nothing here can start a trade.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from btcbot.config.models import EventConfig
from btcbot.contracts.analysis import MarketRegime, RegimeLabel
from btcbot.contracts.events import (
    MARKET_WIDE,
    EventCategory,
    EventContribution,
    EventRelease,
    EventReport,
    EventRestriction,
    EventRiskAssessment,
    ImpactLevel,
    IncidentState,
    MarketConditions,
    SourceFetch,
    SourceHealth,
    SourceState,
    VerificationStatus,
)
from btcbot.core.time import ensure_utc
from btcbot.events.classify import EXECUTION_VENUE
from btcbot.events.dedup import Story, build_stories
from btcbot.events.normalise import SourceSpec

BTC = "BTCUSDT"
R = EventRestriction


@dataclass(frozen=True, slots=True)
class Known:
    """What the engine may look at. Records later than ``t`` are ignored, not trusted away."""

    reports: Sequence[EventReport] = ()
    fetches: Mapping[str, Sequence[SourceFetch]] | None = None
    releases: Sequence[EventRelease] = ()
    conditions: Sequence[MarketConditions] = ()


def source_health(spec: SourceSpec, fetches: Sequence[SourceFetch], t: datetime) -> SourceHealth:
    log = sorted((f for f in fetches if f.at <= t), key=lambda f: f.at)
    good = [f for f in log if f.ok]
    failures = 0
    for f in reversed(log):
        if f.ok:
            break
        failures += 1
    last = good[-1] if good else None
    if last is None:
        state = SourceState.NEVER_FETCHED
        detail = log[-1].detail if log else "no attempt yet"
    elif t - last.at > spec.stale_after:
        state = SourceState.STALE
        detail = f"last success {last.at.isoformat()}"
    elif failures:
        state = SourceState.FAILING
        detail = log[-1].detail
    else:
        state, detail = SourceState.OK, ""
    return SourceHealth(
        source_id=spec.source_id,
        state=state,
        is_calendar=spec.is_calendar,
        last_success_at=last.at if last else None,
        consecutive_failures=failures,
        coverage_from=last.coverage_from if last else None,
        coverage_until=last.coverage_until if last else None,
        detail=detail,
    )


def is_stable(
    conditions: Sequence[MarketConditions], t: datetime, cfg: EventConfig
) -> tuple[bool, str]:
    """Whether every measurement over the whole window was normal. Gaps are not normal."""
    window = timedelta(minutes=cfg.stable_window_minutes)
    gap = timedelta(seconds=cfg.stable_max_sample_gap_seconds)
    rows = sorted((c for c in conditions if t - window <= c.as_of <= t), key=lambda c: c.as_of)
    if not rows:
        return False, "market conditions are not measured"
    edges = [t - window, *(c.as_of for c in rows), t]
    if any(b - a > gap for a, b in itertools.pairwise(edges)):
        return False, "market conditions were not measured over the whole window"
    for c in rows:
        if c.volatility_ratio is None or c.spread_ratio is None or c.depth_ratio is None:
            return False, "volatility, spread or depth is not measured"
        if c.volatility_ratio > float(cfg.stable_max_volatility_ratio):
            return False, f"volatility is {c.volatility_ratio:.1f}x normal"
        if c.spread_ratio > float(cfg.stable_max_spread_ratio):
            return False, f"the spread is {c.spread_ratio:.1f}x normal"
        if c.depth_ratio < float(cfg.stable_min_depth_ratio):
            return False, f"depth is {c.depth_ratio:.2f}x normal"
    return True, f"volatility, spread and depth normal for {cfg.stable_window_minutes} min"


class EventRiskEngine:
    def __init__(self, cfg: EventConfig, specs: Sequence[SourceSpec] = ()) -> None:
        self._c = cfg
        self._specs = tuple(specs)
        self._pre = timedelta(minutes=cfg.pre_event_block_minutes)
        self._post = timedelta(minutes=cfg.post_event_block_minutes)
        self._approach = timedelta(minutes=cfg.approach_minutes)
        self._aftermath = timedelta(minutes=cfg.aftermath_minutes)
        self._relevant = timedelta(hours=cfg.news_relevance_hours)
        self._impact = {
            ImpactLevel.LOW: float(cfg.impact_low),
            ImpactLevel.MEDIUM: float(cfg.impact_medium),
            ImpactLevel.HIGH: float(cfg.impact_high),
            ImpactLevel.CRITICAL: float(cfg.impact_critical),
        }
        self._trust = {
            VerificationStatus.CONFIRMED: 1.0,
            VerificationStatus.REPORTED_UNVERIFIED: float(cfg.factor_unverified),
            VerificationStatus.SPECULATION: float(cfg.factor_speculation),
        }

    # -------------------------------------------------------------- assessment
    def assess(self, symbol: str, t: datetime, known: Known) -> EventRiskAssessment:
        return self.assess_all((symbol,), t, known)[0]

    def assess_all(
        self, symbols: Sequence[str], t: datetime, known: Known
    ) -> list[EventRiskAssessment]:
        """The same stories for every symbol, so they are built once."""
        t = ensure_utc(t)
        stories = build_stories(known.reports, t, self._c)
        return [self._assess(s, t, known, stories) for s in symbols]

    def _assess(
        self, symbol: str, t: datetime, known: Known, stories: Sequence[Story]
    ) -> EventRiskAssessment:
        contributions: list[EventContribution] = []
        reasons: list[str] = []
        venue_down = False
        upcoming: list[datetime] = []
        for s in stories:
            if self._is_major(s):
                upcoming += [a - self._pre for a, _ in s.windows() if a - self._pre > t]
                if len(s.windows()) > 1:
                    reasons.append(f"sources disagree on the time of {s.first.title!r}")
            relevance = self._relevance(s, symbol)
            if relevance == 0:
                continue
            c, down = self._contribution(s, t, relevance, known)
            venue_down |= down
            if c is not None:
                contributions.append(c)
        contributions.sort(key=lambda c: (-c.restriction.rank, -c.score, c.event_id))

        unavailable, block_unknown = self._unknown(known, t)
        score = max((c.score for c in contributions), default=0.0)
        restriction = max(
            (c.restriction for c in contributions), key=lambda r: r.rank, default=R.NONE
        )
        reasons += [c.reason for c in contributions if c.restriction is not R.NONE]
        if unavailable:
            score = max(score, float(self._c.unknown_risk_score))
            floor = R.BLOCK_NEW_ENTRIES if block_unknown else R.CAUTION
            restriction = max(restriction, floor, key=lambda r: r.rank)
            reasons.append("event risk is partly unknown: " + "; ".join(unavailable))
        return EventRiskAssessment(
            symbol=symbol,
            as_of=t,
            score=score,
            restriction=restriction,
            data_restricted=venue_down,
            execution_restricted=venue_down,
            contributions=tuple(contributions),
            next_block_at=min(upcoming, default=None),
            unavailable=tuple(unavailable),
            reasons=tuple(reasons) or ("no relevant event, and every source is up to date",),
        )

    def health(self, known: Known, t: datetime) -> list[SourceHealth]:
        logs = known.fetches or {}
        return [source_health(s, logs.get(s.source_id, ()), t) for s in self._specs]

    def _unknown(self, known: Known, t: datetime) -> tuple[list[str], bool]:
        """Missing inputs, and whether they leave the engine blind: no calendar that is
        current and complete, or no news source read recently. One failing source out of
        several is not blindness."""
        out: list[str] = []
        health = {h.source_id: h for h in self.health(known, t)}
        blind = (SourceState.STALE, SourceState.NEVER_FETCHED)
        current = {k for k, h in health.items() if h.state not in blind}
        uncovered = []
        for kind in self._c.major_macro:
            calendars = [
                health[s.source_id]
                for s in self._specs
                if kind in s.covers and s.source_id in current
            ]
            if not all(any(h.covers(at) for h in calendars) for at in (t, t + self._pre)):
                uncovered.append(kind.value)
        if uncovered:
            out.append(f"no calendar covers {', '.join(uncovered)}")
        no_news = not any(s.source_id in current for s in self._specs if not s.is_calendar)
        if no_news:
            out.append("no news source could be read recently")
        out += [
            f"source {h.source_id} is {h.state.value} ({h.detail})"
            for h in health.values()
            if h.state is not SourceState.OK
        ]
        return out, (bool(uncovered) or no_news) and self._c.block_when_events_unknown

    def _is_major(self, s: Story) -> bool:
        return s.first.category is EventCategory.MACRO_SCHEDULED and (
            s.macro_kind() in self._c.major_macro
        )

    def _relevance(self, s: Story, symbol: str) -> float:
        assets = s.assets()
        if symbol in assets or MARKET_WIDE in assets:
            return 1.0
        if BTC in assets:
            return float(self._c.factor_btc_event_on_altcoin)
        if assets:
            return 0.0
        # Not recognised is not the same as not affected.
        serious = s.impact() in (ImpactLevel.HIGH, ImpactLevel.CRITICAL)
        return 1.0 if serious or s.first.event_at is not None else 0.0

    def _contribution(
        self, s: Story, t: datetime, relevance: float, known: Known
    ) -> tuple[EventContribution | None, bool]:
        if s.first.event_at is not None:
            return self._scheduled(s, t, relevance), False
        return self._unscheduled(s, t, relevance, known)

    # --------------------------------------------------------------- scheduled
    def _scheduled(self, s: Story, t: datetime, relevance: float) -> EventContribution | None:
        best, blocked_until = 0.0, None
        major = self._is_major(s)
        for start, end in s.windows():
            opens, closes = start - self._pre, end + self._post
            if major and opens <= t < closes:
                blocked_until = max(blocked_until or closes, closes)
            if opens <= t < closes:
                f = 1.0
            elif t < opens:
                f = 1 - (opens - t) / max(self._approach - self._pre, timedelta(microseconds=1))
            else:
                f = 1 - (t - closes) / max(self._aftermath - self._post, timedelta(microseconds=1))
            best = max(best, f)
        if best <= 0:
            return None
        impact = max(self._impact[s.impact()], float(self._c.impact_high) if major else 0.0)
        status = s.verification(self._c.min_independent_origins)
        # A schedule entry blocks whoever published it: missing CPI costs more than waiting.
        trust = 1.0 if major else self._trust[status]
        score = impact * trust * relevance * best
        title = s.primary().title
        if blocked_until is not None:
            return self._make(
                s, score, R.BLOCK_NEW_ENTRIES, f"{title}: blocked until {blocked_until.isoformat()}"
            )
        return self._make(s, score, self._soft(score), f"{title}: scheduled event nearby")

    # ------------------------------------------------------------- unscheduled
    def _unscheduled(
        self, s: Story, t: datetime, relevance: float, known: Known
    ) -> tuple[EventContribution | None, bool]:
        c = self._c
        status = s.verification(c.min_independent_origins)
        age = max(t - s.published_at(), timedelta(0))
        fade = 1 - age / self._relevant
        title = s.primary().title
        if self._holds(s, status) and not self._released(s, t, known.releases):
            score = self._impact[ImpactLevel.CRITICAL] * self._trust[status] * relevance
            outage = self._venue_down(s)
            confirmed = status is VerificationStatus.CONFIRMED
            what = "confirmed" if confirmed else "reported, not verified"
            wait = "until it is resolved and" if self._ongoing(s) else "until"
            contribution = self._make(
                s,
                score,
                R.NO_TRADE if confirmed else R.BLOCK_NEW_ENTRIES,
                f"{title}: critical event ({what}), {wait} conditions are stable",
            )
            return contribution, outage and confirmed
        if fade <= 0:
            return None, False
        score = self._impact[s.impact()] * self._trust[status] * relevance * fade
        if s.social_only():
            score = min(score, float(c.social_score_cap))
        return self._make(s, score, self._soft(score), f"{title}: {status.value}"), False

    def _holds(self, s: Story, status: VerificationStatus) -> bool:
        """A critical event that was still news when this system first saw it."""
        return (
            s.first.event_at is None
            and s.impact() is ImpactLevel.CRITICAL
            and status is not VerificationStatus.SPECULATION
            and not s.social_only()
            and s.first_retrieved_at() - s.published_at() < self._relevant
        )

    def _venue_down(self, s: Story) -> bool:
        return s.category() is EventCategory.EXCHANGE_OUTAGE and EXECUTION_VENUE in s.venues()

    def _ongoing(self, s: Story) -> bool:
        return s.incident_state() is IncidentState.ONGOING

    def _released(self, s: Story, t: datetime, releases: Sequence[EventRelease]) -> bool:
        """Released after the newest evidence. New evidence arms the event again."""
        return any(
            r.event_id == s.event_id and max(s.armed_at) < r.released_at <= t for r in releases
        )

    def due_releases(self, t: datetime, known: Known) -> list[EventRelease]:
        """Critical events that may stop blocking at ``t``. The caller stores the result."""
        t = ensure_utc(t)
        stable, why = is_stable(known.conditions, t, self._c)
        if not stable:
            return []
        hold = timedelta(minutes=self._c.critical_min_hold_minutes)
        return [
            EventRelease(event_id=s.event_id, released_at=t, reason=why)
            for s in build_stories(known.reports, t, self._c)
            if self._holds(s, s.verification(self._c.min_independent_origins))
            and not self._released(s, t, known.releases)
            and not self._ongoing(s)
            and t - max(s.armed_at) >= hold
            and t > max(s.armed_at)
        ]

    # ----------------------------------------------------------------- helpers
    def _soft(self, score: float) -> EventRestriction:
        return R.CAUTION if score >= float(self._c.caution_at) else R.NONE

    def _make(
        self, s: Story, score: float, restriction: EventRestriction, reason: str
    ) -> EventContribution:
        return EventContribution(
            event_id=s.event_id,
            title=s.primary().title,
            category=s.category(),
            verification_status=s.verification(self._c.min_independent_origins),
            score=min(100.0, max(0.0, score)),
            restriction=restriction,
            reason=reason,
        )


def with_event_label(regime: MarketRegime, risk: EventRiskAssessment) -> MarketRegime:
    """Add EVENT_DRIVEN when a known event dominates. Unknown risk is not an event."""
    if risk.symbol != regime.symbol:
        raise ValueError("regime and event risk are about different symbols")
    if risk.as_of > regime.as_of:
        raise ValueError("event risk is newer than the regime: lookahead")
    top = next((c for c in risk.contributions if c.restriction is not R.NONE), None)
    if top is None or RegimeLabel.EVENT_DRIVEN in regime.secondary:
        return regime
    return MarketRegime.model_validate(
        {
            **regime.model_dump(),
            "secondary": (*regime.secondary, RegimeLabel.EVENT_DRIVEN),
            "features": {**regime.features, "event_risk_score": risk.score},
            "reasons": (*regime.reasons, f"event: {top.reason}"),
        }
    )
