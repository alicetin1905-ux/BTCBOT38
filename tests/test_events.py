"""Phase 6 acceptance: news and event intelligence (spec §16, §38)."""

from __future__ import annotations

import ast
import asyncio
import json
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, ValidationError

from btcbot.config.loader import ConfigError, parse_config
from btcbot.contracts import events as ev
from btcbot.contracts.analysis import MarketRegime, RegimeLabel
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import (
    EventCategory,
    EventReaction,
    EventRelease,
    EventReport,
    EventRestriction,
    EventRiskAssessment,
    ImpactLevel,
    MacroKind,
    MarketConditions,
    SourceFetch,
    SourceState,
    VerificationStatus,
)
from btcbot.core.time import InvalidLocalTimeError, from_local, to_local
from btcbot.events import feeds
from btcbot.events.__main__ import agenda, main
from btcbot.events.dedup import Story, _Builder, build_stories
from btcbot.events.normalise import (
    RawItem,
    Rejected,
    SourceSpec,
    canonical_url,
    clean_text,
    normalise,
)
from btcbot.events.reaction import measure_reaction, volatility_ratio
from btcbot.events.registry import enabled_sources
from btcbot.events.risk import EventRiskEngine, Known, is_stable, source_health, with_event_label
from btcbot.events.service import Batch, EventService, SourceHttp
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository
from tests.event_helpers import (
    CALENDAR,
    CFG,
    HOUR,
    MIN,
    NOW,
    SPECS,
    SYMBOLS,
    WIRE,
    assess,
    calm,
    healthy,
    macro,
    report,
    spec,
)
from tests.quant_helpers import START, candle

R = EventRestriction
V = VerificationStatus
BRUSSELS = "Europe/Brussels"
NEW_YORK = "America/New_York"
OTHER = spec("wire-b", 6)
THIRD = spec("wire-c", 6)
SOCIAL = spec("social", 9)
VENUE = spec("bybit-status", 3, owner="Bybit")
HACK = "Bybit hacked, 400,000 ETH stolen from cold wallet"
HACK_B = "Attackers drained Bybit cold wallet: 400,000 ETH stolen"


def stories(*reports: EventReport, t: datetime = NOW + HOUR) -> list[Story]:
    return build_stories(reports, t, CFG)


def verdict(*reports: EventReport) -> VerificationStatus:
    found: list[Story] = stories(*reports)
    assert len(found) == 1
    status = found[0].verification(CFG.min_independent_origins)
    assert found[0].to_event(CFG).verification_status is status
    return status


# ------------------------------------------------------------ 1. timestamps


def raw(**kw: Any) -> RawItem:
    base = {"item_id": "1", "url": "https://wire-a.example/1", "title": "x", "published_at": NOW}
    return RawItem(**{**base, **kw})


def test_naive_missing_or_future_publication_times_are_rejected() -> None:
    for bad in (NOW.replace(tzinfo=None), None, NOW + timedelta(minutes=6)):
        out = normalise(raw(published_at=bad), WIRE, NOW, SYMBOLS)
        assert isinstance(out, Rejected) and out.reason
    small = normalise(raw(published_at=NOW + timedelta(minutes=4)), WIRE, NOW, SYMBOLS)
    assert isinstance(small, EventReport)
    assert small.published_at == NOW + timedelta(minutes=4), "kept as stated, not repaired"


def test_source_zones_become_utc() -> None:
    brussels = NOW.astimezone(to_local(NOW, BRUSSELS).tzinfo)
    out = normalise(raw(published_at=brussels), WIRE, NOW, SYMBOLS)
    assert isinstance(out, EventReport)
    assert out.published_at == NOW and out.published_at.tzinfo is UTC


def test_event_end_needs_a_start_and_macro_needs_a_time() -> None:
    with pytest.raises(AssertionError, match="event_end_at"):
        macro(NOW, event_end_at=NOW - MIN)
    out = normalise(raw(category=EventCategory.MACRO_SCHEDULED), WIRE, NOW, SYMBOLS)
    assert isinstance(out, Rejected)


def test_wall_clock_conversion_rejects_impossible_times() -> None:
    assert from_local(date(2027, 1, 13), time(8, 30), NEW_YORK) == datetime(
        2027, 1, 13, 13, 30, tzinfo=UTC
    )
    with pytest.raises(InvalidLocalTimeError):  # skipped in spring
        from_local(date(2027, 3, 28), time(2, 30), BRUSSELS)
    with pytest.raises(InvalidLocalTimeError):  # happens twice in autumn
        from_local(date(2027, 10, 31), time(2, 30), BRUSSELS)


def test_calendar_items_without_a_publication_time_use_first_retrieval() -> None:
    item = raw(published_at=None, event_at=NOW + HOUR, category=EventCategory.PROTOCOL_UPGRADE)
    out = normalise(item, CALENDAR, NOW, SYMBOLS)
    assert isinstance(out, EventReport) and out.published_at == NOW


# ------------------------------------------------------------ 2. duplicates


def test_unchanged_item_is_stored_once_and_an_edit_is_a_new_revision() -> None:
    repo = EventRepository(connect(":memory:"))
    first = report("ECB statement", item="a")
    again = report("ECB statement", item="a", at=NOW + HOUR, published=NOW + HOUR)
    edited = report("ECB statement (corrected)", item="a", at=NOW + 2 * HOUR)
    assert [repo.add_reports([r]) for r in (first, first, again, edited)] == [1, 0, 0, 1]
    stored = repo.reports(NOW + 3 * HOUR)
    assert [(r.revision, r.title) for r in stored] == [
        (1, "ECB statement"),
        (2, "ECB statement (corrected)"),
    ]
    assert len(repo.reports(NOW + HOUR)) == 1, "an edit is unknown before it was retrieved"
    assert len(stories(*stored, t=NOW + 3 * HOUR)) == 1


def test_older_retrieval_cannot_rewrite_history() -> None:
    repo = EventRepository(connect(":memory:"))
    repo.add_reports([report("A", item="a", at=NOW)])
    with pytest.raises(ValueError, match="older"):
        repo.add_reports([report("B", item="a", at=NOW - HOUR)])
    assert [r.title for r in repo.reports(NOW)] == ["A"]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        (HACK, HACK_B, True),
        (HACK, "OKX hacked, 400,000 ETH stolen from cold wallet", False),
        ("SEC approves spot Solana ETF", "SEC rejects spot Solana ETF", False),
        ("SEC approves spot Solana ETF", "Spot Solana ETF approved by SEC", True),
        ("SEC approves spot Solana ETF", "SEC approves spot Litecoin ETF", False),
        ("Fed raises interest rates by 25 bps", "Fed cuts interest rates by 25 bps", False),
        ("Kraken halts withdrawals", "Kraken resumes withdrawals", False),
        ("Kraken was hacked", "Kraken was not hacked", False),
        ("Kraken hacked", "Kraken denies being hacked", False),
    ],
)
def test_story_matching(a: str, b: str, same: bool) -> None:
    got = stories(report(a), report(b, OTHER))
    assert (len(got) == 1) is same
    assert (len(stories(report(b, OTHER), report(a))) == 1) is same


def test_time_slots_find_the_same_stories_as_a_full_search() -> None:
    rng = random.Random(9)
    titles = [HACK, HACK_B, "Kraken hacked", "SEC sues Kraken", "Kraken sued by SEC"]
    items = [
        report(rng.choice(titles), rng.choice([WIRE, OTHER, THIRD]), at, item=str(k))
        for k in range(150)
        for at in [NOW + rng.randint(0, 20 * 24 * 60) * MIN]
    ]
    end = NOW + 21 * 24 * HOUR

    class Full(_Builder):
        def _slot(self, r: EventReport) -> tuple[bool, int]:
            return r.event_at is not None, 0

    full = Full(CFG)
    for r in sorted(items, key=lambda r: (r.retrieved_at, r.source_id, r.item_id)):
        full.add(r)
    got = build_stories(items, end, CFG)
    assert 5 < len(got) < 100
    assert [set(s.revisions) for s in got] == [set(s.revisions) for s in full.stories]


def test_same_words_much_later_are_a_new_event() -> None:
    late = NOW + timedelta(hours=CFG.story_window_hours + 1)
    assert len(stories(report(HACK), report(HACK_B, OTHER, late), t=late)) == 2


def test_tracking_parameters_do_not_hide_a_duplicate() -> None:
    a = "https://www.wire-a.example/story/?utm_source=x&id=7#top"
    assert canonical_url(a) == canonical_url("http://wire-a.example/story?id=7")
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "nonsense"):
        with pytest.raises(ValueError):
            canonical_url(bad)


def test_many_small_stories_never_add_up_to_a_crisis() -> None:
    one = assess([report("Kraken lists new contract 0")])
    many = assess([report(f"Kraken lists new contract {k}", item=str(k)) for k in range(200)])
    assert many.score == one.score


# ---------------------------------------------------------- 3. verification


def test_independent_origins_confirm_and_repeats_do_not() -> None:
    a = report(HACK)
    assert verdict(a) is V.REPORTED_UNVERIFIED
    assert verdict(a, report(HACK, OTHER)) is V.REPORTED_UNVERIFIED, "same wording"
    cites = report(HACK_B, OTHER, summary="The theft was first reported by Wire-a.")
    assert verdict(a, cites) is V.REPORTED_UNVERIFIED, "cites the first report"
    assert verdict(a, report(HACK_B, OTHER)) is V.CONFIRMED


def test_two_outlets_citing_one_third_party_are_one_origin() -> None:
    a = report(HACK, summary="according to Bloomberg News")
    b = report(HACK_B, OTHER, summary="according to Bloomberg")
    story = stories(a, b)[0]
    assert story.origins() == {"bloomberg"}
    assert verdict(a, b) is V.REPORTED_UNVERIFIED


def test_unnamed_sources_never_add_up() -> None:
    items = [
        report(HACK, summary="people familiar with the matter said"),
        report(HACK_B, OTHER, summary="allegedly"),
        report("Bybit cold wallet drained: 400,000 ETH stolen", THIRD, summary="reportedly"),
    ]
    assert verdict(*items) is V.REPORTED_UNVERIFIED
    named = report(HACK, item="named")
    assert verdict(named, items[1]) is V.REPORTED_UNVERIFIED, "one named origin is not two"


def test_ten_copies_are_still_one_report() -> None:
    copies = [report(HACK, spec(f"copy-{k}", 6)) for k in range(10)]
    event = stories(*copies)[0].to_event(CFG)
    assert event.verification_status is V.REPORTED_UNVERIFIED
    assert event.independent_origins == 1 and event.corroborating_event_ids == ()
    assert len(event.report_keys) == 10


def test_official_source_confirms_only_its_own_subject() -> None:
    assert verdict(report("Bybit withdrawals suspended", VENUE)) is V.CONFIRMED
    rival = spec("okx-news", 3, owner="OKX")
    assert verdict(report("Bybit withdrawals suspended", rival)) is V.REPORTED_UNVERIFIED


def test_hedged_wording_is_speculation() -> None:
    for title in ("Kraken may be hacked", "Rumors of a Kraken hack", "Was Kraken hacked?"):
        assert verdict(report(title)) is V.SPECULATION
    assert verdict(report("Kraken hacked on May 14")) is V.REPORTED_UNVERIFIED


def test_status_improves_only_once_the_evidence_is_retrieved() -> None:
    a, b = report(HACK), report(HACK_B, OTHER, NOW + HOUR)
    status = [
        build_stories([b, a], t, CFG)[0].verification(2)
        for t in (NOW, NOW + HOUR - MIN, NOW + HOUR)
    ]
    assert status == [V.REPORTED_UNVERIFIED, V.REPORTED_UNVERIFIED, V.CONFIRMED]


# ------------------------------------------------ scheduled windows, boundaries


@pytest.mark.parametrize(
    ("minutes", "blocked"),
    [(-31, False), (-30, True), (-1, True), (0, True), (14, True), (15, False), (16, False)],
)
def test_macro_block_window(minutes: int, blocked: bool) -> None:
    x = assess([macro(NOW)], NOW + minutes * MIN)
    assert x.entries_allowed is not blocked
    assert x.restriction is (R.BLOCK_NEW_ENTRIES if blocked else R.CAUTION)


def test_window_is_configurable() -> None:
    cfg = CFG.model_copy(update={"pre_event_block_minutes": 60})
    t = NOW - 45 * MIN
    known = Known(reports=[macro(NOW)], fetches=healthy(t))
    assert not EventRiskEngine(cfg, SPECS).assess("BTCUSDT", t, known).entries_allowed
    assert EventRiskEngine(CFG, SPECS).assess("BTCUSDT", t, known).entries_allowed


def test_score_rises_towards_the_event_and_fades_after_it() -> None:
    before = [assess([macro(NOW)], NOW - m * MIN).score for m in (300, 240, 180, 90, 31, 30, 0)]
    assert before[:2] == [0, 0] and before == sorted(before)
    after = [assess([macro(NOW)], NOW + m * MIN).score for m in (14, 15, 60, 119, 120, 500)]
    assert after == sorted(after, reverse=True) and after[-2:] == [0, 0]


def test_reschedule_moves_the_window_from_the_moment_it_is_known() -> None:
    old, new = NOW, NOW + 24 * HOUR
    moved = macro(new, item="CPI-2027-01", seen=NOW - 2 * HOUR).model_copy(update={"revision": 2})
    reports = [macro(old), moved]
    assert assess(reports, NOW).entries_allowed
    assert not assess(reports, new).entries_allowed
    early = assess(reports, NOW - 3 * HOUR)
    assert early.next_block_at == old - 30 * MIN, "the move was not known yet"


def test_cancelled_event_no_longer_blocks() -> None:
    gone = macro(NOW, seen=NOW - HOUR, cancelled=True).model_copy(update={"revision": 2})
    assert not assess([macro(NOW)]).entries_allowed
    assert assess([macro(NOW), gone]).entries_allowed


def test_disagreeing_calendars_block_both_times() -> None:
    second = spec("calendar-2", 1, is_calendar=True)
    reports = [macro(NOW), macro(NOW + 3 * HOUR, source=second)]
    assert not assess(reports, NOW).entries_allowed
    assert not assess(reports, NOW + 3 * HOUR).entries_allowed
    assert len(stories(macro(NOW), macro(NOW, source=second))) == 1, "agreement is one event"


def test_date_without_a_time_blocks_the_whole_publisher_day() -> None:
    start, end = feeds.day_bounds(date(2027, 1, 13), NEW_YORK)
    r = macro(start, event_end_at=end)
    for t, blocked in (
        (start - 31 * MIN, False),
        (start, True),
        (start + 12 * HOUR, True),
        (end, True),
        (end + 15 * MIN, False),
    ):
        assert assess([r], t).entries_allowed is not blocked


def test_minor_macro_does_not_block() -> None:
    x = assess([macro(NOW, MacroKind.TREASURY)])
    assert x.entries_allowed and x.score > 0


def test_next_block_is_announced() -> None:
    x = assess([macro(NOW + 5 * HOUR), macro(NOW + 9 * HOUR, MacroKind.PPI)])
    assert x.next_block_at == NOW + 4.5 * HOUR


# ------------------------------------------------- 4. Brussels calendar rules


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2027, 2, 11), "14:30"),  # both on winter time
        (date(2027, 3, 16), "13:30"),  # US on summer time, Brussels not yet
        (date(2027, 4, 13), "14:30"),  # both on summer time
        (date(2027, 11, 5), "13:30"),  # Brussels on winter time, US not yet
        (date(2027, 11, 10), "14:30"),
    ],
)
def test_us_release_time_in_brussels(day: date, expected: str) -> None:
    at = from_local(day, time(8, 30), NEW_YORK)
    got = agenda([macro(at)], NOW, day, 1, BRUSSELS)
    assert got[day.isoformat()][0]["local_time"] == expected


def test_event_late_in_the_us_belongs_to_the_next_brussels_day() -> None:
    at = from_local(date(2027, 1, 13), time(19, 0), NEW_YORK)  # 01:00 in Brussels
    assert list(agenda([macro(at)], NOW, date(2027, 1, 13), 3, BRUSSELS)) == ["2027-01-14"]


def test_agenda_covers_the_25_hour_day() -> None:
    day = date(2027, 10, 31)
    first = from_local(day, time(0), BRUSSELS)
    reports = [macro(first + h * HOUR, item=str(h)) for h in range(26)]
    got = agenda(reports, NOW, day, 1, BRUSSELS)
    assert len(got[day.isoformat()]) == 25


def test_block_window_is_exact_across_a_clock_change() -> None:
    change = datetime(2027, 3, 28, 1, 0, tzinfo=UTC)  # Brussels jumps from 02:00 to 03:00
    r = macro(change + 10 * MIN)
    assert not assess([r], change - 20 * MIN).entries_allowed
    assert assess([r], change - 21 * MIN).entries_allowed


# -------------------------------------------------------------- 5. stale news


def test_old_news_found_today_does_not_block() -> None:
    old = report(HACK, published=NOW - timedelta(days=3))
    twin = report(HACK_B, OTHER, published=NOW - timedelta(days=3))
    x = assess([old, twin])
    assert x.score == 0 and x.restriction is R.NONE


def test_republishing_does_not_make_news_fresh() -> None:
    first = report("Kraken trading halted", at=NOW - 23 * HOUR)
    again = report("Kraken trading halted", OTHER, at=NOW)
    alone, both = assess([first]), assess([first, again])
    assert both.score == alone.score < assess([again]).score


def test_ordinary_news_fades_out() -> None:
    r = report("SEC sues Kraken")
    scores = [assess([r], NOW + h * HOUR).score for h in (0, 6, 12, 23, 24, 48)]
    assert scores == sorted(scores, reverse=True) and scores[0] > 0 and scores[-2:] == [0, 0]


def test_news_is_invisible_before_it_was_retrieved() -> None:
    late = report(HACK, at=NOW, published=NOW - 5 * HOUR)
    assert assess([late], NOW - MIN).score == 0
    assert not assess([late], NOW).entries_allowed


# ---------------------------------------------------------- 6. source failures


def fetch(at: datetime, ok: bool, sid: str = "wire-a", **kw: Any) -> SourceFetch:
    return SourceFetch(source_id=sid, at=at, ok=ok, detail="" if ok else "HTTP 503", **kw)


def test_source_health_states() -> None:
    def state(*log: SourceFetch, t: datetime = NOW) -> SourceState:
        return source_health(WIRE, log, t).state

    ok = fetch(NOW - 10 * MIN, True)
    assert state() is SourceState.NEVER_FETCHED
    assert state(fetch(NOW, False)) is SourceState.NEVER_FETCHED
    assert state(ok) is SourceState.OK
    assert state(ok, fetch(NOW - MIN, False)) is SourceState.FAILING
    assert state(ok, t=NOW + HOUR) is SourceState.STALE
    assert state(ok, fetch(NOW + HOUR, False)) is SourceState.OK, "later failures are unknown"


def test_unknown_risk_is_never_no_risk() -> None:
    quiet = assess([])
    assert (quiet.score, quiet.restriction, quiet.unavailable) == (0, R.NONE, ())
    down = assess([], fetches={**healthy(NOW), "wire-a": []})
    assert down.restriction is R.BLOCK_NEW_ENTRIES, "the only news source is down"
    assert down.score == float(CFG.unknown_risk_score)
    assert not down.entries_allowed and down.unavailable
    with pytest.raises(ValidationError, match="never"):
        EventRiskAssessment(
            symbol="BTCUSDT",
            as_of=NOW,
            score=0,
            restriction=R.NONE,
            unavailable=("x",),
            reasons=("x",),
        )


def test_no_calendar_blocks_entries() -> None:
    bare = EventRiskEngine(CFG).assess("BTCUSDT", NOW, Known())
    assert not bare.entries_allowed and "no calendar covers" in bare.unavailable[0]
    partial = spec("c", 1, is_calendar=True, covers=frozenset({MacroKind.CPI}))
    x = EventRiskEngine(CFG, (partial, WIRE)).assess(
        "BTCUSDT", NOW, Known(fetches=healthy(NOW, (partial, WIRE)))
    )
    assert not x.entries_allowed
    assert "CPI," not in x.unavailable[0] and "FOMC_DECISION" in x.unavailable[0]


def test_calendar_that_ends_too_soon_blocks_entries() -> None:
    logs = healthy(NOW)
    for left, allowed in ((31, True), (29, False)):
        logs["calendar"] = [
            fetch(
                NOW - MIN,
                True,
                "calendar",
                items=1,
                coverage_from=NOW - HOUR,
                coverage_until=NOW + left * MIN,
            )
        ]
        assert assess([], fetches=logs).entries_allowed is allowed


def test_failing_calendar_keeps_its_known_schedule() -> None:
    logs = healthy(NOW)
    logs["calendar"].append(fetch(NOW, False, "calendar"))
    x = assess([macro(NOW + 2 * HOUR)], fetches=logs)
    assert x.restriction is R.CAUTION and x.next_block_at == NOW + 90 * MIN


class FakeSource:
    def __init__(self, s: SourceSpec, act: Callable[[], Batch]) -> None:
        self.spec = s
        self._act = act
        self.calls = 0

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        self.calls += 1
        return self._act()


class HttpSource(FakeSource):
    def __init__(self, s: SourceSpec) -> None:
        super().__init__(s, lambda: Batch(()))

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        self.calls += 1
        return Batch(feeds.parse_rss(await http.get(self.spec, self.spec.url)))


RSS = b"""<rss version="2.0"><channel><title>t</title><item>
<title>SEC &amp;amp; Kraken settle</title>
<link>https://wire-a.example/1</link><guid>g1</guid><description>&lt;b&gt;Synthetic&lt;/b&gt;</description>
<pubDate>Wed, 13 Jan 2027 04:00:00 EST</pubDate></item></channel></rss>"""


def service(
    sources: list[Any],
    handler: Callable[[httpx2.Request], httpx2.Response] | None = None,
    clock: Callable[[], datetime] = lambda: NOW,
) -> tuple[EventService, EventRepository]:
    repo = EventRepository(connect(":memory:"))
    transport = httpx2.MockTransport(handler or (lambda _: httpx2.Response(200, content=RSS)))
    return EventService(sources, repo, SourceHttp(transport), SYMBOLS, clock, 0.05), repo


def test_one_broken_source_does_not_stop_the_others() -> None:
    def boom() -> Batch:
        raise RuntimeError("adapter bug")

    svc, repo = service([FakeSource(OTHER, boom), HttpSource(WIRE)])
    results = {f.source_id: f for f in asyncio.run(svc.poll())}
    assert not results["wire-b"].ok and "adapter bug" in results["wire-b"].detail
    assert results["wire-a"].ok
    stored = repo.reports(NOW)
    assert [r.title for r in stored] == ["SEC & Kraken settle"]
    assert stored[0].published_at == NOW - HOUR and stored[0].summary == "Synthetic"


def test_hanging_source_times_out() -> None:
    class Hangs(FakeSource):
        async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
            await asyncio.sleep(60)
            raise AssertionError

    svc, _ = service([Hangs(WIRE, lambda: Batch(()))])
    assert asyncio.run(svc.poll())[0].detail == "timed out"


@pytest.mark.parametrize("code", [401, 403, 451])
def test_refusal_is_respected_for_a_day(code: int) -> None:
    now = [NOW]
    src = HttpSource(WIRE)
    svc, _ = service([src], lambda _: httpx2.Response(code), lambda: now[0])
    for hours in (0, 1, 12, 23.9):
        now[0] = NOW + timedelta(hours=hours)
        asyncio.run(svc.poll())
    assert src.calls == 1
    now[0] = NOW + timedelta(hours=24)
    asyncio.run(svc.poll())
    assert src.calls == 2


def test_rate_limit_waits_as_long_as_asked_also_after_a_restart() -> None:
    now = [NOW]
    src = HttpSource(WIRE)

    def limited(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, headers={"retry-after": "7200"})

    svc, repo = service([src], limited, lambda: now[0])
    asyncio.run(svc.poll())
    restarted = EventService([src], repo, SourceHttp(), SYMBOLS, lambda: now[0])
    now[0] = NOW + 119 * MIN
    assert restarted.due(now[0]) == []
    now[0] = NOW + 120 * MIN
    assert restarted.due(now[0]) == [src]


def test_repeated_failures_back_off() -> None:
    now = [NOW]
    src = HttpSource(WIRE)
    svc, _ = service([src], lambda _: httpx2.Response(503), lambda: now[0])
    for k in range(24 * 60):
        now[0] = NOW + k * MIN
        asyncio.run(svc.poll())
    assert src.calls <= 8, "10, 20, 40 ... minutes instead of 144 attempts"


def test_requests_stay_on_declared_https_hosts() -> None:
    seen: list[str] = []

    def redirect(req: httpx2.Request) -> httpx2.Response:
        seen.append(str(req.url))
        return httpx2.Response(302, headers={"location": "https://elsewhere.example/x"})

    svc, _ = service([HttpSource(WIRE)], redirect)
    assert "not a declared host" in asyncio.run(svc.poll())[0].detail
    assert seen == [WIRE.url]
    with pytest.raises(ValueError, match="https"):
        SourceSpec("s", "s", "s", WIRE.tier, "http://s.example/", frozenset({"s.example"}), "ok")
    with pytest.raises(ValueError, match="terms"):
        SourceSpec("s", "s", "s", WIRE.tier, "https://s.example/", frozenset({"s.example"}), " ")


def test_unreadable_calendar_entry_fails_the_calendar_but_keeps_the_rest() -> None:
    good = RawItem("cpi", "https://calendar.example/c", "CPI", event_at=NOW + HOUR)

    def batch() -> Batch:
        return Batch([good], (NOW, NOW + timedelta(days=30)), problems=["FOMC: no time"])

    svc, repo = service([FakeSource(CALENDAR, batch)])
    out = asyncio.run(svc.poll())[0]
    assert not out.ok and out.coverage_until is None and "FOMC" in out.detail
    assert len(repo.reports(NOW)) == 1
    svc, _ = service([FakeSource(CALENDAR, lambda: Batch([], (NOW, NOW + HOUR)))])
    assert not asyncio.run(svc.poll())[0].ok, "an empty calendar is not a quiet year"


def test_last_success_survives_many_failures_in_the_log() -> None:
    repo = EventRepository(connect(":memory:"))
    repo.log_fetch(fetch(NOW, True))
    for k in range(80):
        repo.log_fetch(fetch(NOW + (k + 1) * MIN, False))
    log = repo.fetches(NOW + 5 * HOUR, "wire-a")
    assert log[0].ok and len(log) == 51


# ------------------------------------------------------- 7. unverified social media


def test_social_media_alone_never_confirms_or_blocks() -> None:
    posts = [report(f"{HACK} {k}", spec(f"s{k}", 9)) for k in range(20)]
    event = stories(*posts)[0].to_event(CFG)
    assert event.verification_status is V.REPORTED_UNVERIFIED and event.independent_origins == 0
    x = assess(posts)
    assert x.restriction is R.CAUTION and x.entries_allowed
    assert x.score <= float(CFG.social_score_cap)


def test_social_media_does_not_help_a_single_report() -> None:
    wire = report(HACK)
    assert verdict(wire, report(HACK_B, SOCIAL)) is V.REPORTED_UNVERIFIED
    echo = report(HACK_B, OTHER, summary="according to a post on X")
    assert verdict(wire, echo) is V.REPORTED_UNVERIFIED
    assert verdict(report(HACK_B, SOCIAL), echo) is V.REPORTED_UNVERIFIED


def test_corroborated_social_post_becomes_confirmed() -> None:
    x = verdict(report(HACK, SOCIAL), report(HACK_B, OTHER), report(HACK, VENUE))
    assert x is V.CONFIRMED


# ------------------------------------------------- critical events and release


def test_critical_event_restriction_follows_verification() -> None:
    single = assess([report(HACK)])
    assert single.restriction is R.BLOCK_NEW_ENTRIES
    both = assess([report(HACK), report(HACK_B, OTHER)])
    assert both.restriction is R.NO_TRADE and both.score > single.score
    rumour = assess([report("Rumors: Bybit hacked")])
    assert rumour.entries_allowed


def test_no_trade_holds_until_conditions_are_stable() -> None:
    engine = EventRiskEngine(CFG, SPECS)
    reports = [report(HACK), report(HACK_B, OTHER)]
    late = NOW + 50 * HOUR

    def due(t: datetime, conditions: list[MarketConditions]) -> list[EventRelease]:
        return engine.due_releases(t, Known(reports=reports, conditions=conditions))

    assert due(NOW + 59 * MIN, calm(NOW + 59 * MIN)) == [], "minimum hold"
    assert due(late, []) == [], "unmeasured is not stable"
    assert assess(reports, late).restriction is R.NO_TRADE, "time alone releases nothing"
    release = due(NOW + HOUR, calm(NOW + HOUR))
    assert len(release) == 1
    after = NOW + HOUR + MIN
    assert assess(reports, after, releases=release).entries_allowed
    assert not assess(reports, NOW + 30 * MIN, releases=release).entries_allowed


def test_new_independent_evidence_arms_the_event_again() -> None:
    release = [EventRelease(event_id=report(HACK).key, released_at=NOW + HOUR, reason="calm")]
    t = NOW + 3 * HOUR
    copy, fresh = report(HACK, OTHER, NOW + 2 * HOUR), report(HACK_B, OTHER, NOW + 2 * HOUR)
    assert assess([report(HACK), copy], t, releases=release).entries_allowed
    assert not assess([report(HACK), fresh], t, releases=release).entries_allowed


@pytest.mark.parametrize(
    "bad",
    [
        {"volatility_ratio": 1.6},
        {"spread_ratio": 1.6},
        {"depth_ratio": 0.5},
        {"volatility_ratio": None},
        {"spread_ratio": None},
        {"depth_ratio": None},
    ],
)
def test_one_abnormal_or_missing_measurement_is_not_stable(bad: dict[str, Any]) -> None:
    rows = calm(NOW)
    assert is_stable(rows, NOW, CFG)[0]
    rows[7] = MarketConditions(**{**rows[7].model_dump(), **bad})
    assert not is_stable(rows, NOW, CFG)[0]


def test_stability_needs_the_whole_window() -> None:
    rows = calm(NOW)
    assert not is_stable(rows[8:], NOW, CFG)[0]
    assert not is_stable(rows[:8], NOW, CFG)[0]
    assert not is_stable(rows[:4] + rows[12:], NOW, CFG)[0]


def test_execution_venue_outage_restricts_data_and_execution() -> None:
    down = report(
        "Trading halted on Bybit", VENUE, item="i1", incident_state="ONGOING", impact="CRITICAL"
    )
    x = assess([down])
    assert (x.restriction, x.data_restricted, x.execution_restricted) == (R.NO_TRADE, True, True)
    t = NOW + 5 * HOUR
    engine = EventRiskEngine(CFG, SPECS)
    assert engine.due_releases(t, Known(reports=[down], conditions=calm(t))) == [], "ongoing"
    up = report("Trading halted on Bybit", VENUE, NOW + HOUR, item="i1", incident_state="RESOLVED")
    up = up.model_copy(update={"revision": 2, "expected_impact": ImpactLevel.CRITICAL})
    assert len(engine.due_releases(t, Known(reports=[down, up], conditions=calm(t)))) == 1


def test_other_exchange_outage_is_no_data_restriction() -> None:
    x = assess([report("Coinbase trading halted", spec("cb", 3, owner="Coinbase"))])
    assert x.entries_allowed and not x.data_restricted and x.score > 0
    with pytest.raises(ValidationError, match="outage"):
        EventRiskAssessment(
            symbol="BTCUSDT",
            as_of=NOW,
            score=10,
            restriction=R.CAUTION,
            data_restricted=True,
            reasons=("x",),
        )


# ---------------------------------------------------------- classification, assets


@pytest.mark.parametrize(
    ("title", "category", "impact"),
    [
        (HACK, "SECURITY_INCIDENT", "CRITICAL"),
        ("USDT loses its peg", "SECURITY_INCIDENT", "CRITICAL"),
        ("Solana network outage", "SECURITY_INCIDENT", "CRITICAL"),
        ("Small crypto lender exploited for $2M", "SECURITY_INCIDENT", "HIGH"),
        ("Bitfinex hacker sentenced to five years", "SECURITY_INCIDENT", "MEDIUM"),
        ("Kraken suspends withdrawals", "EXCHANGE_OUTAGE", "CRITICAL"),
        ("Bybit scheduled maintenance on Tuesday", "EXCHANGE_ANNOUNCEMENT", "MEDIUM"),
        ("SEC approves spot Solana ETF", "ETF", "HIGH"),
        ("SEC rejects spot Solana ETF", "ETF", "HIGH"),
        ("SEC names new director in Denver office", "REGULATORY", "LOW"),
        ("Fed announces emergency rate decision", "CENTRAL_BANK", "CRITICAL"),
        ("Ethereum hard fork set for March", "PROTOCOL_UPGRADE", "MEDIUM"),
        ("Hyperliquid token unlock on Friday", "TOKEN_UNLOCK", "MEDIUM"),
        ("BlackRock acquires more bitcoin", "INSTITUTIONAL", "LOW"),
        ("CVE-2024-52911 - bitcoin node remote crash exploit", "SECURITY_INCIDENT", "MEDIUM"),
        ("Football results", "OTHER", "LOW"),
    ],
)
def test_classification(title: str, category: str, impact: str) -> None:
    r = report(title)
    assert (r.category.value, r.expected_impact.value) == (category, impact)


def test_side_remark_in_a_summary_never_stops_trading() -> None:
    """Found on the real Ethereum blog: a harmless post whose summary says "exploit"."""
    blog = spec("project-blog", 4)
    r = report("Introducing the Ethereum Kernel", blog, summary="It makes an exploit harder.")
    assert r.expected_impact is ImpactLevel.HIGH
    x = assess([r])
    assert x.entries_allowed and x.restriction is R.CAUTION


def test_asset_mapping_does_not_guess() -> None:
    def assets(title: str) -> set[str]:
        return {a for a in report(title).affected_assets if a != ev.MARKET_WIDE}

    assert assets("Ethereum and $LINK rise") == {"ETHUSDT", "LINKUSDT"}
    assert assets("Click the LINK for hype about a link") == set()
    assert assets("together with a new method") == set()
    assert assets("SOLUSDT and Litecoin") == {"SOLUSDT", "LTCUSDT"}


def test_relevance_per_symbol() -> None:
    r = report("Solana network outage")
    assert assess([r], symbol="SOLUSDT").score > 0
    assert assess([r], symbol="ETHUSDT").score == 0
    btc = report("Bitcoin chain split")
    alt, own = assess([btc], symbol="ETHUSDT"), assess([btc], symbol="BTCUSDT")
    assert 0 < alt.score < own.score and alt.restriction is own.restriction


def test_unrecognised_asset_with_serious_impact_still_counts() -> None:
    r = report("Protocol X", impact="HIGH")
    assert r.affected_assets == () and assess([r]).score > 0


# ------------------------------------------------ 8. news cannot trigger trades

SRC = Path(ev.__file__).resolve().parents[1]
TRADE_WORDS = {"direction", "side", "action", "signal", "bias", "sentiment", "bullish", "bearish"}


def test_event_contracts_have_no_direction() -> None:
    models = [
        m
        for m in vars(ev).values()
        if isinstance(m, type) and issubclass(m, BaseModel) and m.__module__ == ev.__name__
    ]
    assert len(models) >= 9
    for m in models:
        assert not {f for f in m.model_fields if set(f.split("_")) & TRADE_WORDS}, m
    values = {v.value for v in EventRestriction} | {v.value for v in EventCategory}
    assert not values & {"LONG", "SHORT", "BUY", "SELL"}


def test_event_code_cannot_reach_a_trade_type() -> None:
    forbidden = {
        "Direction",
        "SignalAction",
        "Side",
        "StrategySignal",
        "TradeProposal",
        "PaperOrder",
        "PaperPosition",
    }
    files = [*list((SRC / "events").glob("*.py")), SRC / "contracts" / "events.py"]
    assert len(files) >= 11
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom | ast.Import):
                names |= {a.name.split(".")[-1] for a in node.names}
                assert "trading" not in (getattr(node, "module", "") or "").split(".")
        assert not names & forbidden, path


@pytest.mark.parametrize(
    ("good", "bad"),
    [
        ("SEC approves spot Solana ETF", "SEC rejects spot Solana ETF"),
        ("BlackRock buys bitcoin", "BlackRock sells bitcoin"),
        ("Fed cuts interest rates", "Fed raises interest rates"),
        ("Bitcoin to the moon: buy now, go long", "Bitcoin will crash: sell now, go short"),
    ],
)
def test_good_and_bad_news_give_the_same_result(good: str, bad: str) -> None:
    a, b = (assess([report(x, item="same")], symbol="SOLUSDT") for x in (good, bad))
    assert (a.score, a.restriction) == (b.score, b.restriction)


def test_more_news_never_loosens_a_restriction() -> None:
    rng = random.Random(6)
    pool = [
        report(HACK),
        report(HACK_B, OTHER),
        report("Everything is resolved, Bybit fully operational", OTHER),
        report("Bybit denies hack", THIRD),
        report("Bitcoin rally: buy now", THIRD),
        report("SEC approves spot Solana ETF", THIRD),
        macro(NOW),
    ]
    for _ in range(200):
        chosen = rng.sample(pool, rng.randint(1, len(pool)))
        less, more = assess(chosen[:-1]), assess(chosen)
        assert more.restriction.rank >= less.restriction.rank and more.score >= less.score


# ------------------------------------------------------------- no lookahead


def test_truncation_changes_nothing() -> None:
    rng = random.Random(38)
    sources = [WIRE, OTHER, THIRD, SOCIAL, VENUE]
    titles = [HACK, HACK_B, "SEC sues Kraken", "Kraken sued by SEC", "Solana network outage"]
    reports: list[EventReport] = []
    for k in range(120):
        t = NOW + rng.randint(0, 96 * 60) * MIN
        published = t - rng.randint(0, 600) * MIN
        reports.append(report(rng.choice(titles), rng.choice(sources), t, published, item=str(k)))
    reports += [
        macro(NOW + h * HOUR, item=str(h), seen=NOW + (h % 5) * HOUR) for h in range(9, 90, 9)
    ]
    releases = [
        EventRelease(event_id=r.key, released_at=r.retrieved_at + 90 * MIN, reason="synthetic")
        for r in reports[::3]
    ]
    log = {
        s.source_id: [fetch(NOW + h * HOUR, h % 4 != 0, s.source_id) for h in range(96)]
        for s in SPECS
    }
    seen = set()
    for _ in range(40):
        t = NOW + rng.randint(0, 96 * 60) * MIN
        full = Known(reports=reports, fetches=log, releases=releases)
        head = Known(
            reports=[r for r in reports if r.retrieved_at <= t],
            fetches={k: [f for f in v if f.at <= t] for k, v in log.items()},
            releases=[r for r in releases if r.released_at <= t],
        )
        engine = EventRiskEngine(CFG, SPECS)
        x = engine.assess("SOLUSDT", t, full)
        assert x == engine.assess("SOLUSDT", t, head)
        seen.add(len(x.contributions))
    assert len(seen) > 3, "the comparison must cover different situations"


# ------------------------------------------------------------- reactions


def bars(n: int, jump_at: int | None = None, skip: int | None = None) -> Bars:
    """Synthetic: 0.1% ranges, then ten times that from ``jump_at``."""
    out = []
    for i in range(n):
        half = 0.5 if jump_at is not None and i >= jump_at else 0.05
        if i != skip:
            out.append(candle(i, 100, 100 + half, 100 - half, 100))
    return Bars.from_candles(out)


def cpi_event(index: int, item: str = "") -> Any:
    at = START + 5 * index * MIN
    return stories(macro(at, seen=START, item=item or str(index)), t=at)[0].to_event(CFG)


def test_reaction_is_measured_only_after_the_bars_closed() -> None:
    b, e = bars(400, 300), cpi_event(300)
    done = START + 5 * 312 * MIN
    assert measure_reaction(e, b, done - MIN, (), CFG) == (
        "the bars after the event have not closed yet"
    )
    r = measure_reaction(e, b, done, (), CFG)
    assert isinstance(r, EventReaction)
    assert r.volatility_ratio == pytest.approx(10) and r.max_move_pct == pytest.approx(0.5)
    assert r.known_at == done and r.expected_volatility_ratio is None
    assert any("strategy performance" in u for u in r.unavailable)
    assert any(u.startswith("spread") for u in r.unavailable)
    assert measure_reaction(e, b.upto(done), done, (), CFG) == r


def test_reaction_refuses_gaps_and_short_history() -> None:
    done = START + 5 * 312 * MIN
    assert "gap" in str(measure_reaction(cpi_event(300), bars(400, 300, 150), done, (), CFG))
    assert "history" in str(measure_reaction(cpi_event(100), bars(400), done, (), CFG))


def test_expectation_uses_only_reactions_known_before_the_event() -> None:
    b, e = bars(400, 300), cpi_event(300)
    done = START + 5 * 312 * MIN
    base = measure_reaction(e, b, done, (), CFG)
    assert isinstance(base, EventReaction)

    def past(k: int, ratio: float, known: datetime, **kw: Any) -> EventReaction:
        early = {"event_id": f"p{k}", "event_at": known - HOUR, "known_at": known}
        return base.model_copy(update={**early, "volatility_ratio": ratio, **kw})

    before = [past(k, 2.0 + k, e.event_at - (k + 1) * HOUR) for k in range(5)]
    noise = [
        past(9, 99, e.event_at + MIN),
        past(10, 99, e.event_at - HOUR, macro_kind=MacroKind.PPI),
        past(11, 99, e.event_at - HOUR, symbol="ETHUSDT"),
    ]
    r = measure_reaction(e, b, done, [*before, *noise], CFG)
    assert isinstance(r, EventReaction)
    assert (r.expected_volatility_ratio, r.expected_from_samples) == (4.0, 5)
    few = measure_reaction(e, b, done, [*before[:4], *noise], CFG)
    assert isinstance(few, EventReaction) and few.expected_volatility_ratio is None


def test_spread_and_depth_reaction_need_measurements_on_both_sides() -> None:
    b, e = bars(400, 300), cpi_event(300)
    done = START + 5 * 312 * MIN
    before = MarketConditions(as_of=e.event_at, spread_ratio=1.0, depth_ratio=2.0)
    after = MarketConditions(as_of=done, spread_ratio=3.0, depth_ratio=1.0)
    r = measure_reaction(e, b, done, (), CFG, before, after)
    assert isinstance(r, EventReaction)
    assert (r.spread_ratio, r.depth_ratio) == (3.0, 0.5)
    late = after.model_copy(update={"as_of": done + MIN})
    r = measure_reaction(e, b, done, (), CFG, before, late)
    assert isinstance(r, EventReaction) and r.spread_ratio is None


def test_volatility_ratio_for_the_stability_check() -> None:
    b, before = bars(400, 300), START + 5 * 300 * MIN
    assert volatility_ratio(b, before, START + 5 * 310 * MIN, CFG) == pytest.approx(10)
    assert volatility_ratio(b, before, START + 5 * 420 * MIN, CFG) is None, "candles too old"
    assert volatility_ratio(bars(400, 300, 305), before, START + 5 * 310 * MIN, CFG) is None


def test_releases_and_reactions_are_stored_point_in_time() -> None:
    repo = EventRepository(connect(":memory:"))
    r = measure_reaction(cpi_event(300), bars(400, 300), START + 5 * 312 * MIN, (), CFG)
    assert isinstance(r, EventReaction)
    assert repo.add_reaction(r)
    assert not repo.add_reaction(r.model_copy(update={"volatility_ratio": 1.0}))
    assert repo.reactions(r.known_at) == [r] and repo.reactions(r.known_at - MIN) == []
    x = EventRelease(event_id="e", released_at=NOW, reason="calm")
    repo.add_release(x)
    assert repo.releases(NOW) == [x] and repo.releases(NOW - MIN) == []


# ------------------------------------------------------------- feeds


def test_text_is_cleaned_not_interpreted() -> None:
    assert clean_text("<b>A&amp;B</b>\n\x00 &lt;script&gt;x&lt;/script&gt; C", 50) == "A&B x C"


@pytest.mark.parametrize(
    "bad",
    [
        b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss><channel/></rss>",
        b"<rss><channel>",
        b"<html><body>Access denied</body></html>",
    ],
)
def test_bad_xml_is_refused(bad: bytes) -> None:
    for parse in (feeds.parse_rss, feeds.parse_atom):
        with pytest.raises(feeds.FeedError):
            parse(bad)


def test_feed_time_without_zone_stays_unknown() -> None:
    body = RSS.replace(b" EST", b"")
    assert feeds.parse_rss(body)[0].published_at is None


def test_atom_feed() -> None:
    body = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>i</id><title>T</title>'
        b'<link rel="self" href="https://a.example/self"/><link href="https://a.example/1"/>'
        b"<updated>2027-01-13T11:00:00+01:00</updated></entry></feed>"
    )
    item = feeds.parse_atom(body)[0]
    assert (item.item_id, item.url, item.published_at) == ("i", "https://a.example/1", NOW)


def ics(*events: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n".encode()


def test_calendar_file() -> None:
    got = feeds.parse_ics(
        ics(
            "UID:1\r\nSUMMARY:GDP\\, advance\r\n  estimate\r\nDTSTART:20270128T133000Z",
            "UID:2\r\nSUMMARY:Zoned\r\nDTSTART;TZID=America/New_York:20270716T083000",
            "UID:3\r\nSUMMARY:Day\r\nDTSTART;VALUE=DATE:20270113\r\nSTATUS:CANCELLED",
            "UID:4\r\nSUMMARY:Floating\r\nDTSTART:20270128T133000",
            "UID:5\r\nSUMMARY:Repeats\r\nDTSTART:20270128T133000Z\r\nRRULE:FREQ=DAILY",
            "UID:6\r\nSUMMARY:Bad zone\r\nDTSTART;TZID=Mars/Base:20270128T133000",
            "SUMMARY:Nameless\r\nDTSTART:20270128T133000Z",
        ),
        NEW_YORK,
    )
    a, b, c = got.entries
    assert (a.summary, a.start) == (
        "GDP, advance estimate",
        datetime(2027, 1, 28, 13, 30, tzinfo=UTC),
    )
    assert b.start == datetime(2027, 7, 16, 12, 30, tzinfo=UTC)
    assert c.cancelled and c.end is not None and c.end - c.start == 24 * HOUR
    assert len(got.unreadable) == 4
    for bad in (b"<html>", b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:1"):
        with pytest.raises(feeds.FeedError):
            feeds.parse_ics(bad, NEW_YORK)


# ------------------------------------------------- regime, configuration, CLI


def test_event_driven_label() -> None:
    regime = MarketRegime(
        symbol="ETHUSDT",
        timeframe=Timeframe.H4,
        as_of=NOW,
        primary=RegimeLabel.RANGE,
        features={"x": 1.0},
        reasons=("synthetic",),
    )
    busy = with_event_label(regime, assess([macro(NOW)]))
    assert busy.secondary == (RegimeLabel.EVENT_DRIVEN,) and busy.primary is RegimeLabel.RANGE
    assert with_event_label(regime, assess([])) == regime
    unknown = assess([], fetches={})
    assert with_event_label(regime, unknown) == regime, "unknown is not an event"
    with pytest.raises(ValueError, match="lookahead"):
        with_event_label(regime, assess([], NOW + MIN))
    with pytest.raises(ValueError, match="symbols"):
        with_event_label(regime, assess([], symbol="BTCUSDT"))


def test_unknown_source_is_refused(default_toml: str) -> None:
    named = parse_config(default_toml.replace('"bitcoin-core"]', '"x"]'))
    with pytest.raises(ValueError, match="no adapter"):
        enabled_sources(named.events)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("impact_low = 15", "impact_low = 80"),
        ("factor_speculation = 0.4", "factor_speculation = 0.9"),
        ("min_independent_origins = 2", "min_independent_origins = 1"),
        ("approach_minutes = 240", "approach_minutes = 10"),
        ("unknown_risk_score = 50", "unknown_risk_score = 0"),
        ("repeat_similarity = 0.85", "repeat_similarity = 0.3"),
    ],
)
def test_contradictory_settings_are_refused(default_toml: str, old: str, new: str) -> None:
    assert old in default_toml
    with pytest.raises(ConfigError):
        parse_config(default_toml.replace(old, new))


def test_cli_without_sources_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("btcbot.events.__main__.enabled_sources", lambda _: [])
    db = str(tmp_path / "e.sqlite")
    assert main(["--db", db, "poll"]) == 0
    assert json.loads(capsys.readouterr().out) == {"enabled": [], "read": []}
    assert main(["--db", db, "assess", "--at", "2027-01-13T11:00:00+01:00"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["entries_allowed"] is False and out["unavailable"]
    assert main(["--db", db, "agenda", "--from", "2027-01-13"]) == 0
    assert json.loads(capsys.readouterr().out) == {"timezone": BRUSSELS, "days": {}}
