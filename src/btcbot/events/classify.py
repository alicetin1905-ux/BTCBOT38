"""Rule-based category, impact, hedging and attribution of a news text.

Deterministic and explainable. The rules ask "how disruptive could this be",
never "good or bad": an approval and a rejection get the same impact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from btcbot.contracts.events import EventCategory, ImpactLevel, IncidentState, SourceTier

EXECUTION_VENUE = "BYBIT"
#: Origin shared by every item that gives no source for a second-hand claim.
UNNAMED_ORIGIN = "unnamed sources"
SOCIAL_ORIGIN = "social media"


def _rx(words: str) -> re.Pattern[str]:
    return re.compile(rf"(?i)\b(?:{words})\b")


_HACK = _rx(
    r"hack(?:ed|s|ers?)?|exploit(?:ed|s)?|breach(?:ed)?|stolen|drain(?:ed|s)|"
    r"compromised|security incident|private keys? leak(?:ed)?"
)
_DEPEG = _rx(
    r"de-?peg(?:s|ged|ging)?|loses? (?:its )?(?:dollar )?peg|lost (?:its )?(?:dollar )?peg"
)
_CHAIN_HALT = _rx(
    r"(?:network|blockchain|mainnet|chain) (?:outage|halt(?:s|ed)?|down|stalls?|stalled)|"
    r"(?:halted|stopped) (?:block production|producing blocks)|consensus failure|chain split"
)
_WITHDRAWALS = _rx(
    r"(?:halt|suspend|paus|freez|stop)(?:s|e|es|ed|ing)? (?:all |customer |user )?withdrawals?|"
    r"withdrawals? (?:are |were |have been |has been )?(?:halted|suspended|paused|frozen)|"
    r"insolven(?:t|cy)|bankruptcy"
)
_OUTAGE = _rx(
    r"outage|service disruption|degraded (?:performance|service)|"
    r"trading (?:is )?(?:halted|suspended)|"
    r"(?:halts|suspends|pauses) trading|goes down|went down|system failure|connectivity issues?|"
    r"api (?:errors?|issues?)|unavailable"
)
_MAINTENANCE = _rx(r"(?:scheduled|planned|system|routine) (?:maintenance|upgrade)|maintenance")
_RETROSPECTIVE = _rx(
    r"sentenced|arrested|convicted|pleads? guilty|extradited|anniversary|"
    r"years? (?:after|ago|later)|"
    r"annual report|recap|lessons|recovered|in (?:19|20)\d\d"
)
_ADVISORY = _rx(r"cve-\d{4}-\d+|vulnerability disclosures?|security advisory")
_ETF = _rx(r"etfs?|etps?|exchange-traded (?:fund|product)s?")
_DECISION = _rx(
    r"approv(?:e|es|ed|al)|reject(?:s|ed|ion)?|den(?:y|ies|ied)|disapprov(?:e|es|ed|al)|"
    r"delay(?:s|ed)?|halt(?:s|ed)?"
)
_UNLOCK = _rx(r"token unlocks?|unlock(?:s|ed|ing)? .{0,40}tokens?|vesting")
_UPGRADE = _rx(r"hard ?forks?|soft ?forks?|network upgrade|mainnet (?:upgrade|release)|halving")
_CB = _rx(
    r"fomc|federal reserve|the fed|ecb|european central bank|bank of (?:england|japan)|"
    r"(?:interest|policy) rates?|rate (?:decision|cut|hike)|monetary policy"
)
_EMERGENCY = _rx(r"emergency|unscheduled|inter-?meeting|intermeeting")
_REG = _rx(
    r"(?-i:SEC)|cftc|esma|mica|regulat(?:or|ors|ion|ions|ory)|lawsuit|sues?|sued|charge[sd]?|"
    r"ban(?:s|ned)?|sanction(?:s|ed)?|subpoena|indict(?:ed|ment)|executive order|"
    r"treasury department"
)
_LISTING = _rx(r"(?:de)?list(?:s|ed|ing|ings)|new (?:perpetual|contract)s?|launch pool")
_INSTITUTION = _rx(
    r"(?:adds|acquires|buys|purchases|sells|holds) .{0,40}(?:btc|bitcoin|eth|ethereum)|"
    r"treasury (?:strategy|reserve)|blackrock|fidelity|institutional"
)

_SPECULATIVE = re.compile(
    r"(?i:\b(?:rumou?r(?:s|ed)?|speculat(?:ion|es?|ed|ing)|might|could|possibl[ey]|considering|"
    r"weigh(?:s|ing)|poised to|set to|likely|expected to|predict(?:s|ed|ion)?|what if)\b)"
    r"|\bmay\b(?! \d)|\?\s*$"
)
_SECOND_HAND = _rx(
    r"reportedly|allegedly|unconfirmed|people familiar|sources (?:say|said|close)|unnamed sources?|"
    r"anonymous sources?"
)
_ATTRIBUTION = re.compile(
    r"\b(?i:according to|first reported by|reported by|citing|as reported by|told)\s+(?:the\s+)?"
    r"((?:[A-Z][\w&.'-]*)(?:\s+[A-Z][\w&.'-]*){0,3})"
)
_SOCIAL_ATTRIBUTION = re.compile(
    r"(?i)\b(?:post(?:s|ed)? on|on|via|tweet(?:s|ed)?|thread on)\s+"
    r"(?:(?-i:X)\b|twitter|telegram|reddit|discord|social media)|\btweet(?:s|ed)?\b"
)


@dataclass(frozen=True, slots=True)
class Classification:
    category: EventCategory
    impact: ImpactLevel
    speculative: bool
    attributed_to: str | None
    rule: str


def _category(
    text: str, assets: tuple[str, ...], venues: tuple[str, ...], market: bool
) -> tuple[EventCategory, ImpactLevel, str]:
    c, lvl = EventCategory, ImpactLevel
    past = _RETROSPECTIVE.search(text) is not None
    if _ADVISORY.search(text):
        return c.SECURITY_INCIDENT, lvl.MEDIUM, "published software vulnerability"
    crypto = bool(assets or venues or market)
    if _DEPEG.search(text) and market:
        return c.SECURITY_INCIDENT, lvl.MEDIUM if past else lvl.CRITICAL, "stablecoin depeg"
    if _HACK.search(text) and crypto:
        if past:
            return c.SECURITY_INCIDENT, lvl.MEDIUM, "security incident, looking back"
        big = bool(venues or assets)
        return c.SECURITY_INCIDENT, lvl.CRITICAL if big else lvl.HIGH, "security incident"
    if _CHAIN_HALT.search(text) and assets:
        return c.SECURITY_INCIDENT, lvl.MEDIUM if past else lvl.CRITICAL, "blockchain incident"
    if venues and _WITHDRAWALS.search(text) and not _MAINTENANCE.search(text):
        return c.EXCHANGE_OUTAGE, lvl.MEDIUM if past else lvl.CRITICAL, "withdrawals or solvency"
    if venues and _MAINTENANCE.search(text):
        return c.EXCHANGE_ANNOUNCEMENT, lvl.MEDIUM, "announced maintenance"
    if venues and _OUTAGE.search(text):
        own = EXECUTION_VENUE in venues
        return c.EXCHANGE_OUTAGE, lvl.CRITICAL if own and not past else lvl.MEDIUM, "outage"
    if _ETF.search(text) and crypto:
        decided = _DECISION.search(text) is not None
        return c.ETF, lvl.HIGH if decided else lvl.MEDIUM, "exchange-traded product"
    if _UNLOCK.search(text):
        return c.TOKEN_UNLOCK, lvl.MEDIUM, "token unlock"
    if _UPGRADE.search(text) and assets:
        return c.PROTOCOL_UPGRADE, lvl.MEDIUM, "protocol upgrade"
    if _CB.search(text):
        urgent = _EMERGENCY.search(text) is not None
        return c.CENTRAL_BANK, lvl.CRITICAL if urgent else lvl.MEDIUM, "central bank"
    if _REG.search(text):
        if assets or venues:
            return c.REGULATORY, lvl.HIGH, "regulator and a named asset or venue"
        return c.REGULATORY, lvl.MEDIUM if market else lvl.LOW, "regulator"
    if venues and _LISTING.search(text):
        return c.EXCHANGE_ANNOUNCEMENT, lvl.LOW, "listing change"
    if _INSTITUTION.search(text):
        return c.INSTITUTIONAL, lvl.LOW, "institutional"
    return c.OTHER, lvl.LOW, "no rule matched"


def _attribution(text: str) -> str | None:
    if _SOCIAL_ATTRIBUTION.search(text):
        return SOCIAL_ORIGIN
    m = _ATTRIBUTION.search(text)
    if m:
        return m.group(1).rstrip(".'")
    return UNNAMED_ORIGIN if _SECOND_HAND.search(text) else None


def classify(
    title: str,
    summary: str,
    tier: SourceTier,
    assets: tuple[str, ...],
    venues: tuple[str, ...],
    market: bool,
) -> Classification:
    text = f"{title}. {summary}" if summary else title
    # The title decides first: summaries mention many side subjects.
    category, impact, rule = _category(title, assets, venues, market)
    if category is EventCategory.OTHER:
        category, impact, rule = _category(text, assets, venues, market)
        # A side remark in a summary is no headline: it may warn, never stop trading.
        if impact is ImpactLevel.CRITICAL:
            impact, rule = ImpactLevel.HIGH, f"{rule} (summary only)"
    official = tier <= SourceTier.OFFICIAL_PROJECT
    return Classification(
        category=category,
        impact=impact,
        speculative=not official and _SPECULATIVE.search(title) is not None,
        attributed_to=None if official else _attribution(text),
        rule=rule,
    )


_RESOLVED = _rx(r"resolved|completed|restored|resumed|resumes|operational")


def incident_state(text: str) -> IncidentState:
    return IncidentState.RESOLVED if _RESOLVED.search(text) else IncidentState.ONGOING
