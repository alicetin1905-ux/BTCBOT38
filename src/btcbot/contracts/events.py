"""News and event contracts.

A ``NewsEvent`` deliberately has no direction field: news may restrict or
block trading via the Event Risk Score but can never trigger LONG/SHORT.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Self

from pydantic import Field, model_validator

from btcbot.contracts.common import Contract, NonEmptyStr, Score, UtcDatetime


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

    @model_validator(mode="after")
    def _check(self) -> Self:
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
