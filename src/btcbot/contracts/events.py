"""News and event contracts.

No contract here has a direction field: news may restrict or block trading
through the Event Risk Score but can never trigger LONG/SHORT.

``EventReport`` is one immutable publication as retrieved. ``NewsEvent`` is
the deduplicated story derived from reports, as known at one moment.
"""

from __future__ import annotations

from datetime import timedelta
from enum import IntEnum, StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import Contract, NonEmptyStr, Score, Symbol, UtcDatetime

#: Clock difference tolerated between a publisher and this system.
MAX_CLOCK_AHEAD = timedelta(minutes=5)
#: Marker in ``affected_assets`` for events that concern the whole market.
MARKET_WIDE = "MARKET"
Ratio = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class SourceTier(IntEnum):
    """Source hierarchy (lower = more authoritative)."""

    OFFICIAL_GOVERNMENT = 1
    CENTRAL_BANK_OR_REGULATOR = 2
    OFFICIAL_EXCHANGE = 3
    OFFICIAL_PROJECT = 4
    ESTABLISHED_FINANCIAL_NEWS = 5
    REPUTABLE_CRYPTO_NEWS = 6
    SOCIAL_MEDIA = 9


class EventCategory(StrEnum):
    MACRO_SCHEDULED = "MACRO_SCHEDULED"
    CENTRAL_BANK = "CENTRAL_BANK"
    REGULATORY = "REGULATORY"
    EXCHANGE_OUTAGE = "EXCHANGE_OUTAGE"
    EXCHANGE_ANNOUNCEMENT = "EXCHANGE_ANNOUNCEMENT"
    TOKEN_UNLOCK = "TOKEN_UNLOCK"  # noqa: S105 (enum label, not a secret)
    PROTOCOL_UPGRADE = "PROTOCOL_UPGRADE"
    SECURITY_INCIDENT = "SECURITY_INCIDENT"
    ETF = "ETF"
    INSTITUTIONAL = "INSTITUTIONAL"
    OTHER = "OTHER"


class VerificationStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    REPORTED_UNVERIFIED = "REPORTED_UNVERIFIED"
    SPECULATION = "SPECULATION"


class ImpactLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class MacroKind(StrEnum):
    CPI = "CPI"
    PPI = "PPI"
    EMPLOYMENT = "EMPLOYMENT"
    GDP = "GDP"
    PCE = "PCE"
    FOMC_DECISION = "FOMC_DECISION"
    FOMC_PRESS_CONFERENCE = "FOMC_PRESS_CONFERENCE"
    FOMC_MINUTES = "FOMC_MINUTES"
    OTHER_CENTRAL_BANK_DECISION = "OTHER_CENTRAL_BANK_DECISION"
    TREASURY = "TREASURY"
    OTHER = "OTHER"


class IncidentState(StrEnum):
    ONGOING = "ONGOING"
    RESOLVED = "RESOLVED"


class EventReport(Contract):
    """One publication exactly as retrieved. An edit is a new ``revision``."""

    source_id: NonEmptyStr
    item_id: NonEmptyStr  # the publisher's own identifier (guid, UID, URL)
    revision: int = Field(default=1, ge=1)
    source_name: NonEmptyStr
    owner: NonEmptyStr  # publishing organisation: the unit of independence
    source_tier: SourceTier
    source_url: NonEmptyStr
    title: NonEmptyStr
    summary: str = ""
    attributed_to: str | None = None  # organisation this item says it got the story from
    category: EventCategory
    macro_kind: MacroKind | None = None
    published_at: UtcDatetime
    retrieved_at: UtcDatetime  # when this system first knew it
    event_at: UtcDatetime | None = None  # start of a scheduled event
    event_end_at: UtcDatetime | None = None  # end, or end of day when only a date is known
    cancelled: bool = False  # the publisher withdrew a scheduled event
    affected_assets: tuple[NonEmptyStr, ...] = ()
    affected_venues: tuple[NonEmptyStr, ...] = ()
    speculative: bool = False
    expected_impact: ImpactLevel
    incident_state: IncidentState | None = None

    @property
    def key(self) -> str:
        return f"{self.source_id}:{self.item_id}"

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.published_at > self.retrieved_at + MAX_CLOCK_AHEAD:
            raise ValueError("published_at lies after retrieval: inconsistent timestamps")
        if self.event_end_at is not None and (
            self.event_at is None or self.event_end_at < self.event_at
        ):
            raise ValueError("event_end_at needs an event_at at or before it")
        if self.category is EventCategory.MACRO_SCHEDULED and (
            self.event_at is None or self.macro_kind is None
        ):
            raise ValueError("a scheduled macro event needs event_at and macro_kind")
        return self


class NewsEvent(Contract):
    event_id: NonEmptyStr
    dedup_key: NonEmptyStr  # identical for re-publications of one original report
    original_report_id: str | None = None  # set when this item repeats another report
    source_name: NonEmptyStr
    source_url: NonEmptyStr
    source_tier: SourceTier
    title: NonEmptyStr
    category: EventCategory
    published_at: UtcDatetime
    event_at: UtcDatetime | None = None  # scheduled time for calendar events
    retrieved_at: UtcDatetime
    affected_assets: tuple[str, ...] = ()
    verification_status: VerificationStatus
    corroborating_event_ids: tuple[str, ...] = ()  # independent sources only
    reliability: Score
    expected_impact: ImpactLevel
    actual_reaction_notes: str | None = Field(default=None)
    macro_kind: MacroKind | None = None
    event_end_at: UtcDatetime | None = None
    incident_state: IncidentState | None = None
    affected_venues: tuple[str, ...] = ()
    report_keys: tuple[str, ...] = ()  # every publication of this story
    independent_origins: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.published_at > self.retrieved_at + MAX_CLOCK_AHEAD:
            raise ValueError("published_at lies after retrieval: inconsistent timestamps")
        if (
            self.source_tier is SourceTier.SOCIAL_MEDIA
            and self.verification_status is VerificationStatus.CONFIRMED
            and not self.corroborating_event_ids
        ):
            raise ValueError("social media cannot be CONFIRMED without independent corroboration")
        if self.original_report_id is not None and self.original_report_id in (
            self.corroborating_event_ids
        ):
            raise ValueError("a repetition cannot corroborate its own original report")
        return self


class SourceFetch(Contract):
    """One attempt to read a source; the log is the evidence for its health."""

    source_id: NonEmptyStr
    at: UtcDatetime
    ok: bool
    items: int = Field(default=0, ge=0)
    rejected: int = Field(default=0, ge=0)
    coverage_from: UtcDatetime | None = None
    coverage_until: UtcDatetime | None = None
    retry_at: UtcDatetime | None = None  # not before this time (rate limit or refusal)
    detail: str = ""


class EventRelease(Contract):
    """The moment a critical event stopped blocking, because conditions were stable."""

    event_id: NonEmptyStr
    released_at: UtcDatetime
    reason: NonEmptyStr


class SourceState(StrEnum):
    OK = "OK"
    STALE = "STALE"
    FAILING = "FAILING"
    NEVER_FETCHED = "NEVER_FETCHED"


class SourceHealth(Contract):
    source_id: NonEmptyStr
    state: SourceState
    is_calendar: bool
    last_success_at: UtcDatetime | None = None
    consecutive_failures: int = Field(default=0, ge=0)
    coverage_from: UtcDatetime | None = None  # calendars: the period the schedule covers
    coverage_until: UtcDatetime | None = None
    detail: str = ""

    def covers(self, t: UtcDatetime) -> bool:
        """Whether the schedule is complete at ``t``. An unstated start covers nothing."""
        return (
            self.coverage_from is not None
            and self.coverage_until is not None
            and self.coverage_from <= t <= self.coverage_until
        )


class EventRestriction(StrEnum):
    """Ordered by strictness. Open positions stay managed in every state."""

    NONE = "NONE"
    CAUTION = "CAUTION"  # elevated or unknown risk; consumers must ask for more evidence
    BLOCK_NEW_ENTRIES = "BLOCK_NEW_ENTRIES"  # no new entry, and no pending entry may fill
    NO_TRADE = "NO_TRADE"  # as above, and pending entries are cancelled

    @property
    def rank(self) -> int:
        return list(EventRestriction).index(self)


class MarketConditions(Contract):
    """Current market relative to its own normal (1.0). ``None`` = not measured."""

    as_of: UtcDatetime
    volatility_ratio: Ratio | None = None
    spread_ratio: Ratio | None = None
    depth_ratio: Ratio | None = None


class EventContribution(Contract):
    event_id: NonEmptyStr
    title: NonEmptyStr
    category: EventCategory
    verification_status: VerificationStatus
    score: Score
    restriction: EventRestriction
    reason: NonEmptyStr


class EventRiskAssessment(Contract):
    """Potential market risk from events, never a price direction."""

    symbol: Symbol
    as_of: UtcDatetime
    score: Score
    restriction: EventRestriction
    data_restricted: bool = False  # execution venue outage: its data is not trusted
    execution_restricted: bool = False
    contributions: tuple[EventContribution, ...] = ()
    next_block_at: UtcDatetime | None = None  # start of the next known block window
    unavailable: tuple[NonEmptyStr, ...] = ()
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @property
    def entries_allowed(self) -> bool:
        return self.restriction.rank < EventRestriction.BLOCK_NEW_ENTRIES.rank

    @model_validator(mode="after")
    def _check(self) -> Self:
        if any(c.restriction.rank > self.restriction.rank for c in self.contributions):
            raise ValueError("the restriction cannot be weaker than one of its contributions")
        if any(c.score > self.score for c in self.contributions):
            raise ValueError("the score cannot be lower than one of its contributions")
        if self.unavailable and self.restriction is EventRestriction.NONE:
            raise ValueError("unknown event risk is never 'no risk'")
        if (self.data_restricted or self.execution_restricted) and (
            self.restriction is not EventRestriction.NO_TRADE
        ):
            raise ValueError("a venue outage always means NO_TRADE")
        return self


class EventReaction(Contract):
    """What one market did after an event. Known only at ``known_at``."""

    event_id: NonEmptyStr
    symbol: Symbol
    category: EventCategory
    macro_kind: MacroKind | None = None
    expected_impact: ImpactLevel
    event_at: UtcDatetime
    known_at: UtcDatetime
    return_pct: float = Field(allow_inf_nan=False)
    max_move_pct: Ratio  # largest move away from the last price before the event
    volatility_ratio: Ratio  # after / before
    expected_volatility_ratio: Ratio | None = None  # median of earlier events of this kind
    expected_from_samples: int = Field(default=0, ge=0)
    spread_ratio: Ratio | None = None
    depth_ratio: Ratio | None = None
    unavailable: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.known_at <= self.event_at:
            raise ValueError("a reaction cannot be known before the event is over")
        return self
