"""The official source adapters, on responses recorded on 2026-12-21.

Recorded: BEA, Federal Reserve, CFTC (public domain) and the New York Fed (copying
allowed with attribution). Other feeds are format examples written by hand.
No test uses the network.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from btcbot.config import load_config
from btcbot.contracts.events import EventRestriction, MacroKind, SourceFetch, SourceTier
from btcbot.core.time import from_local, to_local
from btcbot.events import adapters
from btcbot.events.__main__ import agenda
from btcbot.events.adapters import NEW_YORK, OMB_2027, OmbSchedule
from btcbot.events.registry import ADAPTERS, enabled_sources
from btcbot.events.risk import EventRiskEngine, Known
from btcbot.events.service import Batch, EventService, SourceHttp
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository

K = MacroKind
CFG = load_config().config
FIX = Path(__file__).parent / "fixtures" / "events"
NOW = datetime(2026, 12, 21, 21, 22, tzinfo=UTC)
PDF = b"stand-in for the official schedule"
NY = "https://www.newyorkfed.org/research/calendars/"

#: Same structure as the ECB, BoE and BoJ feeds: CDATA-free, 'Z' or an offset, http links.
FOREIGN = b"""<rss version="2.0"><channel><title>x</title>
<item><title>Format example one</title><link>http://bank.example/1</link>
<guid isPermaLink="false">{AB-1}</guid><pubDate>Mon, 21 Dec 2026 12:38:39 Z</pubDate></item>
<item><title>Format example two</title><description></description>
<pubDate>Mon, 21 Dec 2026 11:00:00 +0900</pubDate><link>http://bank.example/2</link></item>
</channel></rss>"""


def recorded(name: str) -> bytes:
    return (FIX / name).read_bytes()


def ny(day: date, at: time = time(8, 30)) -> datetime:
    return from_local(day, at, NEW_YORK)


def pages() -> dict[str, bytes]:
    by_url = {s.spec.url: FOREIGN for s in adapters.SOURCES}
    return by_url | {
        ADAPTERS["omb-indicators-2027"].spec.url: PDF,
        NY + "i-dec26.html": recorded("nyfed_2026_12.html"),
        NY + "i-jan27.html": recorded("nyfed_2027_01.html"),
        ADAPTERS["bea-calendar"].spec.url: recorded("bea.ics"),
        ADAPTERS["fomc-calendar"].spec.url: recorded("fomc.html"),
        ADAPTERS["fed-press"].spec.url: recorded("fedall.xml"),
        ADAPTERS["cftc-press"].spec.url: recorded("cftc.xml"),
    }


def http(content: dict[str, bytes]) -> SourceHttp:
    def handle(req: httpx2.Request) -> httpx2.Response:
        body = content.get(str(req.url))
        return httpx2.Response(200, content=body) if body is not None else httpx2.Response(404)

    return SourceHttp(httpx2.MockTransport(handle))


def sources() -> list[Any]:
    """The enabled sources; the schedule document is replaced by a stand-in."""
    out: list[Any] = enabled_sources(CFG.events)
    digest = hashlib.sha256(PDF).hexdigest()
    return [replace(s, sha256=digest) if isinstance(s, OmbSchedule) else s for s in out]


def read(sid: str, content: dict[str, bytes] | None = None, now: datetime = NOW) -> Batch:
    source = next(s for s in sources() if s.spec.source_id == sid)
    batch: Batch = asyncio.run(source.fetch(http(content or pages()), now))
    return batch


def times(batch: Batch, kind: MacroKind) -> list[datetime]:
    return sorted(i.event_at for i in batch.items if i.macro_kind is kind and i.event_at)


class World:
    def __init__(self, content: dict[str, bytes] | None = None, now: datetime = NOW) -> None:
        self.now = now
        self.content = content or pages()
        self.repo = EventRepository(connect(":memory:"))
        self.sources = sources()
        self.specs = [s.spec for s in self.sources]

    def poll(self) -> dict[str, SourceFetch]:
        service = EventService(
            self.sources, self.repo, http(self.content), CFG.universe.symbols, lambda: self.now
        )
        return {f.source_id: f for f in asyncio.run(service.poll())}

    def assess(self, t: datetime, symbol: str = "BTCUSDT") -> Any:
        known = Known(
            reports=self.repo.reports(t),
            fetches={s.source_id: self.repo.fetches(t, s.source_id) for s in self.specs},
        )
        return EventRiskEngine(CFG.events, self.specs).assess(symbol, t, known)


# ----------------------------------------------------------------------- the choice


def test_enabled_sources_are_official_and_state_their_terms() -> None:
    chosen = enabled_sources(CFG.events)
    assert {s.spec.source_id for s in chosen} == set(ADAPTERS)
    for s in chosen:
        assert (
            s.spec.tier <= SourceTier.OFFICIAL_PROJECT
            and s.spec.terms
            and s.spec.url.startswith("https://")
        )
        assert len(s.spec.allowed_hosts) == 1


def test_sources_together_cover_every_major_release() -> None:
    covered = {k for s in enabled_sources(CFG.events) for k in s.spec.covers}
    assert covered >= set(CFG.events.major_macro)


# ------------------------------------------------------------------------ OMB 2027


def test_schedule_is_complete_and_on_working_days() -> None:
    source = ADAPTERS["omb-indicators-2027"]
    assert isinstance(source, OmbSchedule)
    items = source.items()
    assert len(items) == 60 and all(len(d) == 12 for d in OMB_2027.values())
    for i in items:
        assert i.event_at is not None
        local = to_local(i.event_at, NEW_YORK)
        assert local.weekday() < 5 and (local.hour, local.minute) == (8, 30)


def test_transcribed_schedule_agrees_with_bea() -> None:
    """Two official publications, read independently."""
    omb, bea = read("omb-indicators-2027"), read("bea-calendar")
    for kind in (K.GDP, K.PCE):
        assert times(omb, kind) == [t for t in times(bea, kind) if t >= ny(date(2027, 1, 1))]


def test_transcribed_schedule_equals_the_text_of_the_document() -> None:
    names = {
        "The Employment Situation": K.EMPLOYMENT,
        "Producer Price Indexes": K.PPI,
        "Consumer Price Index": K.CPI,
        "Gross Domestic Product": K.GDP,
        "Personal Income and Outlays": K.PCE,
    }
    found = {}
    for line in recorded("omb_2027.txt").decode().splitlines():
        if not line.startswith("#"):
            name = line.rstrip("0123456789 ")
            found[names[name]] = tuple(int(d) for d in line[len(name) :].split())
    assert found == OMB_2027


def test_changed_schedule_document_fails_the_source() -> None:
    w = World(pages() | {ADAPTERS["omb-indicators-2027"].spec.url: PDF + b"."})
    out = w.poll()["omb-indicators-2027"]
    assert not out.ok and "read again" in out.detail and out.coverage_until is None


# -------------------------------------------------------------------- New York Fed


def test_new_york_fed_month() -> None:
    batch = read("nyfed-calendar")
    assert not batch.problems
    assert {i.macro_kind: i.event_at for i in batch.items} == {
        K.EMPLOYMENT: ny(date(2026, 12, 4)),
        K.CPI: ny(date(2026, 12, 10)),
        K.PPI: ny(date(2026, 12, 15)),
        K.GDP: ny(date(2026, 12, 23)),
        K.PCE: ny(date(2026, 12, 23)),
    }


def test_half_filled_month_is_not_covered() -> None:
    first, new_year = ny(date(2026, 12, 1), time(0)), ny(date(2027, 1, 1), time(0))
    assert read("nyfed-calendar").coverage == (first, new_year)
    content = pages()
    december = content[NY + "i-dec26.html"]
    content[NY + "i-dec26.html"] = december.replace(b"Producer Price", b"Other Price")
    assert read("nyfed-calendar", content).coverage is None


@pytest.mark.parametrize("shown", [b"", b"(TBD)", b"(08:30) Producer Price Index (08:30)"])
def test_release_without_a_single_time_is_reported(shown: bytes) -> None:
    content = pages()
    page = content[NY + "i-dec26.html"]
    start = page.index(b"(08:30)", page.index(b"Consumer Price Index"))
    content[NY + "i-dec26.html"] = page[:start] + shown + page[start + 7 :]
    out = World(content).poll()["nyfed-calendar"]
    assert not out.ok and "Consumer Price Index" in out.detail


@pytest.mark.parametrize("body", [b"<html>maintenance</html>", recorded("nyfed_2027_01.html")])
def test_wrong_calendar_page_fails(body: bytes) -> None:
    out = World(pages() | {NY + "i-dec26.html": body}).poll()["nyfed-calendar"]
    assert not out.ok and out.coverage_until is None


def test_next_month_must_be_the_page_asked_for() -> None:
    """December served again under January would claim a complete January."""
    out = World(pages() | {NY + "i-jan27.html": recorded("nyfed_2026_12.html")}).poll()
    assert not out["nyfed-calendar"].ok and "asked for 2027-01" in out["nyfed-calendar"].detail


def test_page_without_days_is_not_an_empty_month() -> None:
    page = recorded("nyfed_2027_01.html")
    bare = page[: page.index(b"research-table-1col")]
    out = World(pages() | {NY + "i-jan27.html": bare}).poll()["nyfed-calendar"]
    assert not out.ok and "no days" in out.detail


# ---------------------------------------------------------------------------- BEA


def test_bea_reads_national_releases_only() -> None:
    batch = read("bea-calendar")
    assert not batch.problems
    regional = ("GDP by", "Gross Domestic Product by", "Gross Domestic Product for")
    assert not any(i.summary.startswith(regional) for i in batch.items)
    assert len(times(batch, K.GDP)) == 35 and len(times(batch, K.PCE)) == 35
    assert ny(date(2026, 12, 23)) in times(batch, K.GDP)
    assert batch.coverage is not None
    assert batch.coverage[1] == min(times(batch, K.GDP)[-1], times(batch, K.PCE)[-1])


def test_bea_without_gdp_fails() -> None:
    body = recorded("bea.ics").replace(b"GDP", b"X").replace(b"Gross Domestic", b"X")
    out = World(pages() | {ADAPTERS["bea-calendar"].spec.url: body}).poll()["bea-calendar"]
    assert not out.ok and "missing" in out.detail


def test_cancelled_release_does_not_count() -> None:
    body = recorded("bea.ics")
    last = b"DTSTART:20271222T133000Z"
    assert body.count(last) == 2, "GDP and PCE"
    body = body.replace(last, b"STATUS:CANCELLED\r\n" + last)
    batch = read("bea-calendar", pages() | {ADAPTERS["bea-calendar"].spec.url: body})
    assert sum(i.cancelled for i in batch.items) == 2
    assert batch.coverage is not None and batch.coverage[1] == ny(date(2027, 11, 24))


# --------------------------------------------------------------------------- FOMC


def test_fomc_dates_and_times() -> None:
    batch = read("fomc-calendar")
    assert not batch.problems
    decisions = [t for t in times(batch, K.FOMC_DECISION) if t.year == 2027]
    days = [(1, 27), (3, 17), (4, 28), (6, 9), (7, 28), (9, 15), (11, 17)]
    assert decisions == [ny(date(2027, m, d), time(14)) for m, d in days]
    press = times(batch, K.FOMC_PRESS_CONFERENCE)
    assert press == [t + timedelta(minutes=30) for t in times(batch, K.FOMC_DECISION)]
    assert batch.coverage == (ny(date(2026, 1, 1), time(0)), ny(date(2028, 1, 1), time(0)))


def test_strategy_meeting_is_not_presented_as_a_decision() -> None:
    other = [i for i in read("fomc-calendar").items if i.macro_kind is K.OTHER]
    assert [to_local(i.event_at, NEW_YORK).date() for i in other if i.event_at] == [
        date(2027, 10, 27)
    ]
    assert "no rate decision" in other[0].title


def test_strategy_exception_ends_when_the_schedule_changes() -> None:
    body = recorded("fomc.html").replace(b"16-17*</div>\n", b"15-16*</div>\n")
    changed = read("fomc-calendar", pages() | {ADAPTERS["fomc-calendar"].spec.url: body})
    assert ny(date(2027, 10, 27), time(14)) in times(changed, K.FOMC_DECISION)


def test_fomc_year_without_all_meetings_is_not_covered() -> None:
    body = recorded("fomc.html").replace(b">26-27<", b">22 (notation vote)<")
    batch = read("fomc-calendar", pages() | {ADAPTERS["fomc-calendar"].spec.url: body})
    assert batch.coverage is not None and batch.coverage[1] == ny(date(2027, 1, 1), time(0))


@pytest.mark.parametrize(
    ("month", "days", "expected"),
    [
        ("Jan/Feb", "31-1", date(2023, 2, 1)),
        ("Oct/Nov", "31-1", date(2023, 11, 1)),
        ("March", "21-22*", date(2023, 3, 22)),
        ("August", "22 (notation vote)", None),
    ],
)
def test_meeting_day_forms(month: str, days: str, expected: date | None) -> None:
    assert adapters._meeting_day(2023, month, days) == expected


@pytest.mark.parametrize(
    ("month", "days"), [("January", "31-1"), ("Jan/Feb", "26-27"), ("March", "TBD"), ("", "1-2")]
)
def test_unknown_meeting_form_is_refused(month: str, days: str) -> None:
    with pytest.raises(ValueError, match="unknown meeting date"):
        adapters._meeting_day(2023, month, days)


def test_unknown_meeting_form_fails_the_calendar() -> None:
    body = recorded("fomc.html").replace(b">14-15*<", b">to be announced<")
    out = World(pages() | {ADAPTERS["fomc-calendar"].spec.url: body}).poll()["fomc-calendar"]
    assert not out.ok and "to be announced" in out.detail


# --------------------------------------------------------------------- news feeds


def test_every_feed_is_read_with_its_time() -> None:
    w = World()
    assert all(f.ok and f.items and not f.rejected for f in w.poll().values())
    news = [r for r in w.repo.reports(NOW) if r.event_at is None]
    assert {r.source_id for r in news} == {
        s.spec.source_id for s in w.sources if not s.spec.is_calendar
    }
    assert all(r.published_at is not None and r.published_at <= NOW for r in news)
    assert {r.published_at for r in news if r.source_id == "boe-news"} == {
        datetime(2026, 12, 21, 12, 38, 39, tzinfo=UTC),
        datetime(2026, 12, 21, 2, tzinfo=UTC),
    }


def test_empty_feed_is_a_failure() -> None:
    empty = b"<rss><channel><title>x</title></channel></rss>"
    out = World(pages() | {ADAPTERS["ecb-press"].spec.url: empty}).poll()["ecb-press"]
    assert not out.ok and "empty" in out.detail


# ------------------------------------------------------------------- all together


def test_agenda_in_brussels_time() -> None:
    w = World()
    w.poll()
    days = agenda(w.repo.reports(NOW), NOW, date(2026, 12, 21), 38, "Europe/Brussels")
    assert {d: [(e["local_time"], e["kind"]) for e in v] for d, v in days.items()} == {
        "2026-12-23": [("14:30", "GDP"), ("14:30", "PCE")],
        "2027-01-08": [("14:30", "EMPLOYMENT")],
        "2027-01-13": [("14:30", "CPI")],
        "2027-01-14": [("14:30", "PPI")],
        "2027-01-27": [("20:00", "FOMC_DECISION"), ("20:30", "FOMC_PRESS_CONFERENCE")],
    }


def test_entries_open_when_healthy_and_blocked_around_a_release() -> None:
    w = World()
    w.poll()
    assert w.assess(NOW).entries_allowed
    release = ny(date(2026, 12, 23))
    w.now = release - timedelta(minutes=31)
    w.poll()
    assert w.assess(w.now).entries_allowed
    w.now = release - timedelta(minutes=5)
    w.poll()
    blocked = w.assess(w.now)
    assert (
        blocked.restriction.rank >= EventRestriction.BLOCK_NEW_ENTRIES.rank
        and not blocked.unavailable
    )


def test_known_start_of_the_schedule_does_not_cover_the_time_before_it() -> None:
    """Fifteen minutes before the new year only the next schedule is readable."""
    w = World(now=datetime(2027, 1, 1, 4, 45, tzinfo=UTC))
    for url in [u for u in w.content if u.startswith(NY)]:
        del w.content[url]
    w.poll()
    assert not w.assess(w.now).entries_allowed


def test_reading_nothing_blocks_entries() -> None:
    w = World()
    w.poll()
    assert w.assess(NOW + timedelta(minutes=59)).unavailable == ()
    late = w.assess(NOW + timedelta(hours=2))
    assert not late.entries_allowed, "no news source was read for two hours"
    assert any("no news source" in u for u in late.unavailable)


def test_stale_calendar_no_longer_counts() -> None:
    w = World()
    w.poll()
    known = Known(
        reports=w.repo.reports(NOW),
        fetches={s.source_id: w.repo.fetches(NOW, s.source_id) for s in w.specs},
    )
    t = NOW + timedelta(days=3)
    fresh_news = {
        s.source_id: [SourceFetch(source_id=s.source_id, at=t, ok=True, items=1)]
        for s in w.specs
        if not s.is_calendar
    }
    x = EventRiskEngine(CFG.events, w.specs).assess(
        "BTCUSDT", t, replace(known, fetches={**(known.fetches or {}), **fresh_news})
    )
    assert not x.entries_allowed and any("no calendar covers" in u for u in x.unavailable)


def test_one_failing_news_source_is_only_a_caution() -> None:
    content = pages()
    del content[ADAPTERS["ecb-press"].spec.url]
    w = World(content)
    w.poll()
    x = w.assess(NOW)
    assert x.entries_allowed and x.restriction is EventRestriction.CAUTION


def test_no_gap_at_the_turn_of_the_year() -> None:
    """December comes from the New York Fed, January from the yearly schedule."""
    w = World(now=datetime(2027, 1, 1, 4, 45, tzinfo=UTC))
    w.poll()
    assert w.assess(w.now).unavailable == ()


@pytest.mark.parametrize("lost", ["nyfed-calendar", "fomc-calendar"])
def test_losing_the_only_calendar_blocks_entries(lost: str) -> None:
    content = pages()
    for url in [u for u in content if u.startswith(ADAPTERS[lost].spec.url)]:
        del content[url]
    w = World(content)
    w.poll()
    assert not w.assess(NOW).entries_allowed


def test_disagreeing_calendars_block_at_both_times() -> None:
    body = recorded("bea.ics").replace(b"20270128T133000Z", b"20270129T133000Z")
    w = World(pages() | {ADAPTERS["bea-calendar"].spec.url: body})
    checks: list[Any] = []
    w.poll()
    for day in (28, 29):
        w.now = ny(date(2027, 1, day)) - timedelta(minutes=5)
        # New York Fed pages of these months are not recorded; the yearly schedule covers them.
        w.poll()
        checks.append(w.assess(w.now))
    assert all(x.restriction.rank >= EventRestriction.BLOCK_NEW_ENTRIES.rank for x in checks)
    titles = [[c.title for c in x.contributions] for x in checks]
    assert all(any("Gross Domestic" in t for t in row) for row in titles)


def test_uncovered_future_blocks_entries() -> None:
    """After the last transcribed schedule nothing is assumed to be quiet."""
    w = World(now=datetime(2028, 1, 5, 12, tzinfo=UTC))
    w.poll()
    x = w.assess(w.now)
    assert not x.entries_allowed and any("no calendar covers" in u for u in x.unavailable)
