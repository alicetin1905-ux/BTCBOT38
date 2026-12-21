"""Stories: groups of reports about one event, as known at a moment ``t``.

Reports are assigned once, in the order they were retrieved, using their first
revision. So a later report can join a story but never rearrange an earlier one,
and the stories at ``t`` do not depend on anything retrieved after ``t``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from btcbot.config.models import EventConfig
from btcbot.contracts.events import (
    MARKET_WIDE,
    EventCategory,
    EventReport,
    ImpactLevel,
    IncidentState,
    MacroKind,
    NewsEvent,
    SourceTier,
    VerificationStatus,
)
from btcbot.events.classify import SOCIAL_ORIGIN, UNNAMED_ORIGIN

_STOP = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "by",
    "for",
    "from",
    "has",
    "have",
    "in",
    "into",
    "is",
    "it",
    "its",
    "of",
    "on",
    "or",
    "that",
    "the",
    "to",
    "was",
    "were",
    "will",
    "with",
    "after",
    "over",
    "says",
    "said",
    "report",
    "reports",
}
#: Words that contradict each other: such titles never describe the same outcome.
_OPPOSITES = [
    ({"approve", "clear", "greenlight"}, {"reject", "deny", "delay", "disapprove", "block"}),
    ({"raise", "hike", "increase"}, {"cut", "lower", "decrease", "hold"}),
    ({"cut", "lower", "decrease"}, {"hold", "unchanged"}),
    ({"halt", "suspend", "pause", "freeze"}, {"resume", "restore", "reopen"}),
    ({"list"}, {"delist"}),
]
_NEGATION = {"not", "no", "never", "deny", "refute", "false", "fake", "hoax"}
_IMPACT_ORDER = list(ImpactLevel)
_RELIABILITY = {1: 95.0, 2: 95.0, 3: 90.0, 4: 85.0, 5: 70.0, 6: 55.0, 9: 15.0}
#: Reports of one scheduled event may differ by this much in their stated time.
_SAME_SCHEDULE = timedelta(minutes=5)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _stem(word: str) -> str:
    if word in {"denied", "denies"}:
        return "deny"
    for suffix in ("ings", "ing", "ied", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    # approve/approv(ed), pause/paus(ing), halt/halt(ed), cutt(ing), refute/refut(es)
    if len(word) > 4 and word[-1] == word[-2]:
        word = word[:-1]
    return word.rstrip("e") if len(word) > 3 else word


def _stems(words: set[str]) -> set[str]:
    return {_stem(w) for w in words}


_OPPOSITE_STEMS = [(_stems(a), _stems(b)) for a, b in _OPPOSITES]
_NEGATION_STEMS = _stems(_NEGATION)


@lru_cache(maxsize=20_000)
def tokens(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", title.casefold())
    return frozenset(_stem(w) for w in words if w not in _STOP)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def contradict(a: frozenset[str], b: frozenset[str]) -> bool:
    if bool(a & _NEGATION_STEMS) != bool(b & _NEGATION_STEMS):
        return True
    return any((a & x and b & y) or (a & y and b & x) for x, y in _OPPOSITE_STEMS)


def _norm_origin(name: str) -> str:
    n = re.sub(r"\.(com|co|org|net)\b", "", name.casefold())
    n = re.sub(r"\b(news|the|inc|ltd)\b", "", n)
    return " ".join(re.findall(r"[a-z0-9]+", n)) or name.casefold()


_SOCIAL = {SOCIAL_ORIGIN, "x", "twitter", "telegram", "reddit", "discord"}


def _speaks_officially(r: EventReport) -> bool:
    """An official source counts as proof only about its own subject."""
    if r.source_tier <= SourceTier.CENTRAL_BANK_OR_REGULATOR:
        return True
    if r.source_tier > SourceTier.OFFICIAL_PROJECT:
        return False
    return not r.affected_venues or r.owner.upper() in r.affected_venues


@dataclass
class Story:
    """Mutable while it is built; read-only for everyone else."""

    first: EventReport
    revisions: dict[str, list[EventReport]] = field(default_factory=dict)  # key -> oldest first
    origin_of: dict[str, str] = field(default_factory=dict)  # key -> origin
    repeats: dict[str, str] = field(default_factory=dict)  # key -> key it repeats
    armed_at: list[datetime] = field(default_factory=list)  # new evidence, see ``arm``

    @property
    def event_id(self) -> str:
        return self.first.key

    @property
    def latest(self) -> list[EventReport]:
        return [v[-1] for v in self.revisions.values()]

    def assets(self) -> frozenset[str]:
        return frozenset(a for r in self.latest for a in r.affected_assets)

    def venues(self) -> frozenset[str]:
        return frozenset(v for r in self.latest for v in r.affected_venues)

    def published_at(self) -> datetime:
        """Oldest publication time: a republication does not make old news new."""
        return min(r.published_at for v in self.revisions.values() for r in v)

    def first_retrieved_at(self) -> datetime:
        return self.first.retrieved_at

    def windows(self) -> list[tuple[datetime, datetime]]:
        """Every scheduled time any report currently states. Disagreement keeps them all."""
        found = {
            (r.event_at, r.event_end_at or r.event_at)
            for r in self.latest
            if r.event_at is not None and not r.cancelled
        }
        return sorted(found)

    def origins(self) -> set[str]:
        """Independent news origins. Social media, repeats and speculation add none."""
        return {
            self.origin_of[r.key]
            for r in self.latest
            if r.source_tier is not SourceTier.SOCIAL_MEDIA
            and not r.speculative
            and self.origin_of[r.key] not in _SOCIAL
        }

    def official(self) -> list[EventReport]:
        return [r for r in self.latest if _speaks_officially(r)]

    def social_only(self) -> bool:
        return not self.official() and not self.origins()

    def verification(self, min_origins: int) -> VerificationStatus:
        if self.official():
            return VerificationStatus.CONFIRMED
        named = self.origins() - {UNNAMED_ORIGIN}
        if len(named) >= min_origins:
            return VerificationStatus.CONFIRMED
        if any(not r.speculative for r in self.latest):
            return VerificationStatus.REPORTED_UNVERIFIED
        return VerificationStatus.SPECULATION

    def impact(self) -> ImpactLevel:
        return max((r.expected_impact for r in self.latest), key=_IMPACT_ORDER.index)

    def macro_kind(self) -> MacroKind | None:
        return next((r.macro_kind for r in self.latest if r.macro_kind is not None), None)

    def incident_state(self) -> IncidentState | None:
        """Only an official source can declare an incident over."""
        stated = [r for r in self.official() if r.incident_state is not None]
        if not stated:
            return None
        ongoing = any(r.incident_state is IncidentState.ONGOING for r in stated)
        return IncidentState.ONGOING if ongoing else IncidentState.RESOLVED

    def primary(self) -> EventReport:
        def order(r: EventReport) -> tuple[int, bool, bool, datetime, str]:
            repeat = r.key in self.repeats
            return (r.source_tier.value, repeat, r.speculative, r.retrieved_at, r.key)

        return min(self.latest, key=order)

    def category(self) -> EventCategory:
        """The category behind the highest impact, the primary report's on a tie."""
        top, p = self.impact(), self.primary()
        return (
            p.category
            if p.expected_impact is top
            else next(r.category for r in self.latest if r.expected_impact is top)
        )

    def _corroborating(self, primary: EventReport) -> tuple[str, ...]:
        seen = {self.origin_of[primary.key]}
        out: list[str] = []
        officials = {r.key for r in self.official()}
        for r in self.latest:
            o = self.origin_of[r.key]
            counts = r.key in officials or (o in self.origins() and not r.speculative)
            if counts and o not in seen and o != UNNAMED_ORIGIN and r.key not in self.repeats:
                seen.add(o)
                out.append(r.key)
        return tuple(out)

    def to_event(self, cfg: EventConfig) -> NewsEvent:
        p = self.primary()
        status = self.verification(cfg.min_independent_origins)
        base = _RELIABILITY[p.source_tier.value]
        if status is VerificationStatus.CONFIRMED:
            base = max(base, 85.0)
        elif status is VerificationStatus.SPECULATION:
            base = min(base, 25.0)
        return NewsEvent(
            event_id=self.event_id,
            dedup_key=self.first.source_url,
            original_report_id=self.repeats.get(p.key),
            source_name=p.source_name,
            source_url=p.source_url,
            source_tier=p.source_tier,
            title=p.title,
            category=self.category(),
            published_at=self.published_at(),
            event_at=p.event_at,
            retrieved_at=self.first_retrieved_at(),
            affected_assets=tuple(sorted(self.assets())),
            verification_status=status,
            corroborating_event_ids=self._corroborating(p),
            reliability=base,
            expected_impact=self.impact(),
            macro_kind=self.macro_kind(),
            event_end_at=p.event_end_at,
            incident_state=self.incident_state(),
            affected_venues=tuple(sorted(self.venues())),
            report_keys=tuple(self.revisions),
            independent_origins=len(self.origins() - {UNNAMED_ORIGIN}),
        )


class _Builder:
    def __init__(self, cfg: EventConfig) -> None:
        self._window = timedelta(hours=cfg.story_window_hours)
        self._same = float(cfg.story_similarity)
        self._repeat = float(cfg.repeat_similarity)
        self.stories: list[Story] = []
        self._by_key: dict[str, Story] = {}
        self._words: dict[str, frozenset[str]] = {}
        # Story numbers per time slot, so a report meets only stories near it in time.
        self._slots: dict[tuple[bool, int], list[int]] = {}

    def add(self, r: EventReport) -> None:
        known = self._by_key.get(r.key)
        if known is not None:
            before = known.revisions[r.key][-1]
            known.revisions[r.key].append(r)
            worse = _IMPACT_ORDER.index(r.expected_impact) > _IMPACT_ORDER.index(
                before.expected_impact
            )
            reopened = (
                r.incident_state is IncidentState.ONGOING
                and before.incident_state is IncidentState.RESOLVED
            )
            if worse or reopened:
                known.armed_at.append(r.retrieved_at)
            return
        self._words[r.key] = tokens(r.title)
        scheduled, slot = self._slot(r)
        near = sorted(n for k in (-1, 0, 1) for n in self._slots.get((scheduled, slot + k), ()))
        story = next((self.stories[n] for n in near if self._matches(self.stories[n], r)), None)
        if story is None:
            story = Story(first=r)
            self._slots.setdefault((scheduled, slot), []).append(len(self.stories))
            self.stories.append(story)
        self._by_key[r.key] = story
        before_origins = story.origins()
        had_official = bool(story.official())
        story.revisions[r.key] = [r]
        self._assign_origin(story, r)
        fresh = story.origins() - before_origins
        if len(story.revisions) == 1 or fresh or (story.official() and not had_official):
            story.armed_at.append(r.retrieved_at)

    def _slot(self, r: EventReport) -> tuple[bool, int]:
        """Slots as long as the matching window: a match is never more than one slot away."""
        at, size = (r.event_at, _SAME_SCHEDULE) if r.event_at else (r.published_at, self._window)
        return r.event_at is not None, (at - _EPOCH) // size

    def _matches(self, s: Story, r: EventReport) -> bool:
        f = s.first
        if (f.event_at is None) != (r.event_at is None):
            return False
        if f.event_at is not None and r.event_at is not None:
            if f.macro_kind is not r.macro_kind or abs(f.event_at - r.event_at) > _SAME_SCHEDULE:
                return False
            if f.macro_kind not in (
                None,
                MacroKind.OTHER,
                MacroKind.OTHER_CENTRAL_BANK_DECISION,
                MacroKind.TREASURY,
            ):
                return True
        elif abs(f.published_at - r.published_at) > self._window:
            return False
        if r.source_url == f.source_url and f.source_id != r.source_id:
            return True
        for mine, theirs in (
            (s.assets() - {MARKET_WIDE}, set(r.affected_assets) - {MARKET_WIDE}),
            (s.venues(), set(r.affected_venues)),
        ):
            if mine and theirs and not mine & theirs:
                return False
        words = self._words[r.key]
        # Compare with the first report only: chaining drifts to unrelated subjects.
        first = self._words[f.key]
        return similarity(words, first) >= self._same and not contradict(words, first)

    def _assign_origin(self, story: Story, r: EventReport) -> None:
        words = self._words[r.key]
        own = _norm_origin(r.owner)
        if r.source_tier is SourceTier.SOCIAL_MEDIA:
            origin = SOCIAL_ORIGIN
        elif r.attributed_to is not None:
            origin = r.attributed_to
            origin = origin if origin in (UNNAMED_ORIGIN, SOCIAL_ORIGIN) else _norm_origin(origin)
        else:
            origin = own
        for key, revs in story.revisions.items():
            other = revs[0]
            if key == r.key:
                continue
            same_origin = story.origin_of[key] == origin
            copied = (
                _norm_origin(other.owner) != own
                and not _speaks_officially(r)
                and (
                    similarity(words, self._words[key]) >= self._repeat
                    or other.source_url == r.source_url
                )
            )
            if same_origin or copied:
                story.repeats[r.key] = story.repeats.get(key, key)
                origin = story.origin_of[key]
                break
        story.origin_of[r.key] = origin


def build_stories(reports: Sequence[EventReport], t: datetime, cfg: EventConfig) -> list[Story]:
    """Stories from the reports retrieved by ``t``; later ones are ignored."""
    known = [r for r in reports if r.retrieved_at <= t]
    known.sort(key=lambda r: (r.retrieved_at, r.source_id, r.item_id, r.revision))
    b = _Builder(cfg)
    for r in known:
        b.add(r)
    return b.stories
