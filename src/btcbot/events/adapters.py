"""Official sources chosen by the user (DECISION_LOG D-048, option A).

Every ``terms`` text was read on 2026-12-21 and allows this use: personal,
non-commercial, automated reading at a low rate, with the source named.
Rejected after reading their terms: see IMPLEMENTATION_PLAN.md, Phase 6.
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

from btcbot.contracts.events import EventCategory, ImpactLevel, MacroKind, SourceTier
from btcbot.core.time import InvalidLocalTimeError, from_local, to_local
from btcbot.events import feeds
from btcbot.events.normalise import RawItem, SourceSpec
from btcbot.events.service import Batch, SourceHttp

NEW_YORK = "America/New_York"
K = MacroKind
_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
_TITLES = {
    K.CPI: "US Consumer Price Index",
    K.PPI: "US Producer Price Index",
    K.EMPLOYMENT: "US Employment Situation",
    K.GDP: "US Gross Domestic Product",
    K.PCE: "US Personal Income and Outlays (PCE)",
    K.FOMC_DECISION: "FOMC rate decision",
    K.FOMC_PRESS_CONFERENCE: "FOMC press conference",
}


def _macro(kind: MacroKind, item_id: str, at: datetime, url: str, detail: str = "") -> RawItem:
    return RawItem(
        item_id=item_id,
        url=url,
        title=_TITLES[kind],
        summary=detail,
        event_at=at,
        category=EventCategory.MACRO_SCHEDULED,
        macro_kind=kind,
        impact=ImpactLevel.HIGH,
    )


def _year_start(year: int) -> datetime:
    return from_local(date(year, 1, 1), time(0), NEW_YORK)


def _strip(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


# --------------------------------------------------------------------- news feeds


@dataclass(frozen=True, slots=True)
class FeedSource:
    spec: SourceSpec
    parse: Callable[[bytes], list[RawItem]] = feeds.parse_rss

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        items = self.parse(await http.get(self.spec, self.spec.url))
        if not items:
            raise feeds.FeedError("the feed is empty")
        return Batch(items)


# --------------------------------------------- OMB: principal economic indicators

#: Day of the month per month (January first), transcribed from the 2027 schedule.
OMB_2027: dict[MacroKind, tuple[int, ...]] = {
    K.EMPLOYMENT: (8, 5, 5, 2, 7, 4, 2, 6, 3, 8, 5, 3),
    K.PPI: (14, 12, 12, 14, 13, 11, 15, 10, 10, 15, 12, 15),
    K.CPI: (13, 11, 10, 13, 12, 10, 14, 11, 14, 14, 10, 10),
    K.GDP: (28, 25, 31, 29, 27, 25, 29, 25, 30, 28, 24, 22),
    K.PCE: (28, 25, 31, 29, 27, 25, 29, 25, 30, 28, 24, 22),
}
OMB_2027_SHA256 = "20482c7a2c35871c387c0d86d77d2f63a9e1dcc53ec301b32d331845414bde20"
#: The schedule states days only. BLS and BEA publish these at 8:30 Eastern; the
#: New York Fed and BEA calendars state that time and are compared with it.
RELEASE_TIME = time(8, 30)


@dataclass(frozen=True, slots=True)
class OmbSchedule:
    """The yearly schedule, transcribed once and tied to the exact document read.

    A changed document fails the source: a person must read it again.
    """

    spec: SourceSpec
    year: int
    days: dict[MacroKind, tuple[int, ...]]
    sha256: str

    def items(self) -> list[RawItem]:
        return [
            _macro(
                kind,
                f"{kind.value}-{self.year}-{month:02d}",
                from_local(date(self.year, month, day), RELEASE_TIME, NEW_YORK),
                self.spec.url,
            )
            for kind, days in self.days.items()
            for month, day in enumerate(days, 1)
        ]

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        body = await http.get(self.spec, self.spec.url)
        if hashlib.sha256(body).hexdigest() != self.sha256:
            raise feeds.FeedError("the official schedule has changed and must be read again")
        return Batch(self.items(), (_year_start(self.year), _year_start(self.year + 1)))


# --------------------------------------------------------- New York Fed calendar

_NY_KINDS = (
    (K.CPI, re.compile(r"^Consumer Price Index")),
    (K.PPI, re.compile(r"^Producer Price Ind")),
    (K.EMPLOYMENT, re.compile(r"^(The )?Employment Situation")),
    (K.GDP, re.compile(r"^(Gross Domestic Product|GDP)\b")),
    (K.PCE, re.compile(r"^Personal Income")),
)
_NY_REQUIRED = {K.CPI, K.PPI, K.EMPLOYMENT}
_NY_TIME = re.compile(r"^(?P<name>.*?)\s*\((?P<h>\d\d):(?P<m>\d\d)\)$")


def parse_ny_month(body: bytes, url: str) -> tuple[date, list[RawItem], list[str]]:
    """Month, major releases and unreadable entries of one calendar page."""
    text = body.decode("utf-8", errors="replace")
    head = re.search(r'ts-data-table-head">\s*<div[^>]*>\s*([A-Z][a-z]+) (\d{4})\s*<', text)
    if head is None or head.group(1) not in _MONTHS:
        raise feeds.FeedError("no month on the calendar page")
    month = date(int(head.group(2)), _MONTHS.index(head.group(1)) + 1, 1)
    items: list[RawItem] = []
    problems: list[str] = []
    count: dict[MacroKind, int] = {}
    days = 0
    for cell in re.split(r"<td\b", text[head.end() :]):
        day = re.search(r"<div>\s*(\d\d)\s*(?=<)", cell)
        if day is None:
            continue
        days += 1
        shown = cell[day.end() :].split("</td>")[0]
        for entry in re.split(r"(?:<br\s*/?>\s*){2}", shown):
            label = _strip(entry)
            kind = next((k for k, rx in _NY_KINDS if rx.search(label)), None)
            if kind is None:
                continue
            stated = _NY_TIME.match(label)
            try:
                if stated is None or re.search(r"\(\d\d:\d\d\)", stated["name"]):
                    raise ValueError("no single time")
                at = from_local(
                    month.replace(day=int(day.group(1))),
                    time(int(stated["h"]), int(stated["m"])),
                    NEW_YORK,
                )
            except (ValueError, InvalidLocalTimeError) as exc:
                problems.append(f"{label}: {exc}")
                continue
            count[kind] = count.get(kind, 0) + 1
            item_id = f"{kind.value}-{month:%Y-%m}-{count[kind]}"
            items.append(_macro(kind, item_id, at, url, stated["name"]))
    if days < 20:
        raise feeds.FeedError("the calendar page has no days")
    return month, items, problems


def _next_month(m: date) -> date:
    return (m.replace(day=1) + timedelta(days=32)).replace(day=1)


@dataclass(frozen=True, slots=True)
class NewYorkFedCalendar:
    """This month and the next. A month counts as complete only when CPI, PPI and the
    jobs report are all on it: pages of coming months are published half-filled."""

    spec: SourceSpec

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        this = to_local(now, NEW_YORK).date().replace(day=1)
        items: list[RawItem] = []
        problems: list[str] = []
        until: datetime | None = None
        start = from_local(this, time(0), NEW_YORK)
        contiguous = True
        for month in (this, _next_month(this)):
            url = f"{self.spec.url}i-{_MONTHS[month.month - 1][:3].lower()}{month:%y}.html"
            shown, found, bad = parse_ny_month(await http.get(self.spec, url), url)
            if shown != month:
                raise feeds.FeedError(f"asked for {month:%Y-%m}, got {shown:%Y-%m}")
            items += found
            problems += bad
            contiguous = contiguous and {i.macro_kind for i in found} >= _NY_REQUIRED
            if contiguous:
                until = from_local(_next_month(month), time(0), NEW_YORK)
        return Batch(items, (start, until) if until else None, problems)


# --------------------------------------------------------------- BEA: GDP and PCE

_BEA_GDP = re.compile(r"^(GDP|Gross Domestic Product)\b(?! (by|for)\b)")
_BEA_PCE = re.compile(r"^Personal Income and Outlays\b")


@dataclass(frozen=True, slots=True)
class BeaCalendar:
    spec: SourceSpec

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        cal = feeds.parse_ics(await http.get(self.spec, self.spec.url), NEW_YORK)
        page = "https://www.bea.gov/news/schedule"
        items: list[RawItem] = []
        last: dict[MacroKind, datetime] = {}
        for e in cal.entries:
            kind = (
                K.GDP
                if _BEA_GDP.search(e.summary)
                else K.PCE
                if _BEA_PCE.search(e.summary)
                else None
            )
            if kind is None:
                continue
            raw = _macro(kind, e.uid, e.start, page, e.summary)
            items.append(replace(raw, event_end_at=e.end, cancelled=e.cancelled))
            if not e.cancelled:
                last[kind] = max(last.get(kind, e.start), e.start)
        if len(last) < 2:
            raise feeds.FeedError("GDP or personal income is missing from the calendar")
        # Complete up to the last release of both; nothing is claimed after that.
        first = min(e.start for e in cal.entries)
        return Batch(items, (first, min(last.values())), cal.unreadable)


# ------------------------------------------------------------------ FOMC meetings

_DECISION_TIME = time(14, 0)
_PRESS_TIME = time(14, 30)
_MEETING = re.compile(
    r"fomc-meeting__month[^>]*>\s*<strong>([^<]*)</strong>.*?fomc-meeting__date[^>]*>([^<]*)<",
    re.DOTALL,
)


#: Fed release of 2026-11-12 (monetary20261112a): the 26-27 October 2027 meeting is for
#: strategy and brings no policy decision. The calendar page does not say so. This holds
#: only while the page shows exactly the schedule of that release.
FOMC_2027 = tuple(
    date(2027, m, d)
    for m, d in ((1, 27), (3, 17), (4, 28), (6, 9), (7, 28), (9, 15), (10, 27), (11, 17))
)
FOMC_WITHOUT_DECISION = date(2027, 10, 27)


def _meeting_day(year: int, month: str, days: str) -> date | None:
    """Last day of a regular meeting; None for votes held outside a meeting."""
    if "notation vote" in days:
        return None
    span = re.fullmatch(r"(\d{1,2})-(\d{1,2})\*?", days)
    if span is None:
        raise ValueError(f"unknown meeting date {month} {days}")
    first, last = int(span[1]), int(span[2])
    names = month.split("/")
    name = names[-1] if last < first else names[0]
    number = next((i for i, m in enumerate(_MONTHS, 1) if m.startswith(name)), None)
    if number is None or len(name) < 3 or (last < first) != (len(names) == 2):
        raise ValueError(f"unknown meeting date {month} {days}")
    return date(year, number, last)


@dataclass(frozen=True, slots=True)
class FomcCalendar:
    """The page states days. The decision comes at 14:00 and the press conference at
    14:30 Eastern on the last day, as at every regular meeting since 2019."""

    spec: SourceSpec

    def _strategy_meeting(self, day: date) -> RawItem:
        start, end = feeds.day_bounds(day, NEW_YORK)
        return RawItem(
            item_id=f"FOMC_STRATEGY-{day:%Y-%m}",
            url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm",
            title="FOMC strategy meeting, no rate decision planned",
            event_at=start,
            event_end_at=end,
            category=EventCategory.MACRO_SCHEDULED,
            macro_kind=K.OTHER,
            impact=ImpactLevel.MEDIUM,
        )

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch:
        text = (await http.get(self.spec, self.spec.url)).decode("utf-8", errors="replace")
        this = to_local(now, NEW_YORK).year
        parts = re.split(r">\s*(\d{4}) FOMC Meetings\s*<", text)
        years = {int(y): body for y, body in zip(parts[1::2], parts[2::2], strict=True)}
        items: list[RawItem] = []
        problems: list[str] = []
        until: datetime | None = None
        for year in range(this, max(years, default=0) + 1):
            meetings: list[date] = []
            for month, days in _MEETING.findall(years.get(year, "")):
                try:
                    day = _meeting_day(year, month.strip(), days.strip())
                except ValueError as exc:
                    problems.append(str(exc))
                    continue
                if day is not None:
                    meetings.append(day)
            for day in meetings:
                if day == FOMC_WITHOUT_DECISION and tuple(meetings) == FOMC_2027:
                    items.append(self._strategy_meeting(day))
                    continue
                for kind, at in (
                    (K.FOMC_DECISION, _DECISION_TIME),
                    (K.FOMC_PRESS_CONFERENCE, _PRESS_TIME),
                ):
                    # The month identifies a meeting, so a moved day is a revision.
                    items.append(
                        _macro(
                            kind,
                            f"{kind.value}-{day:%Y-%m}",
                            from_local(day, at, NEW_YORK),
                            self.spec.url,
                        )
                    )
            if len(meetings) < 8:  # the law requires four, the practice is eight
                break
            until = _year_start(year + 1)
        return Batch(items, (_year_start(this), until) if until else None, problems)


# ----------------------------------------------------------------------- registry

_US_GOV = "US government work, not copyrighted"
_FAST = {"poll_interval": timedelta(minutes=10), "stale_after": timedelta(hours=1)}
_SLOW = {"poll_interval": timedelta(hours=6), "stale_after": timedelta(days=2)}


def _spec(
    source_id: str,
    name: str,
    owner: str,
    url: str,
    terms: str,
    tier: SourceTier = SourceTier.CENTRAL_BANK_OR_REGULATOR,
    covers: Sequence[MacroKind] = (),
) -> SourceSpec:
    host = url.split("/")[2]
    return SourceSpec(
        source_id=source_id,
        name=name,
        owner=owner,
        tier=tier,
        url=url,
        allowed_hosts=frozenset({host}),
        terms=terms,
        is_calendar=bool(covers),
        covers=frozenset(covers),
        **(_SLOW if covers else _FAST),
    )


SOURCES: tuple[FeedSource | OmbSchedule | NewYorkFedCalendar | BeaCalendar | FomcCalendar, ...] = (
    OmbSchedule(
        _spec(
            "omb-indicators-2027",
            "OMB schedule of principal federal economic indicators",
            "US Office of Management and Budget",
            "https://www.whitehouse.gov/wp-content/uploads/2026/10/FY2027-PFEI.pdf",
            _US_GOV,
            SourceTier.OFFICIAL_GOVERNMENT,
            tuple(OMB_2027),
        ),
        2027,
        OMB_2027,
        OMB_2027_SHA256,
    ),
    NewYorkFedCalendar(
        _spec(
            "nyfed-calendar",
            "New York Fed economic indicators calendar",
            "Federal Reserve Bank of New York",
            "https://www.newyorkfed.org/research/calendars/",
            "Terms allow access 'manually or through an automated process', with attribution",
            covers=(K.CPI, K.PPI, K.EMPLOYMENT),
        )
    ),
    BeaCalendar(
        _spec(
            "bea-calendar",
            "BEA release calendar",
            "US Bureau of Economic Analysis",
            "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics",
            f"{_US_GOV}; the calendar is offered for subscription",
            SourceTier.OFFICIAL_GOVERNMENT,
            (K.GDP, K.PCE),
        )
    ),
    FomcCalendar(
        _spec(
            "fomc-calendar",
            "FOMC meeting calendar",
            "US Federal Reserve",
            "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
            "Public domain, the Board asks to be cited",
            covers=(K.FOMC_DECISION, K.FOMC_PRESS_CONFERENCE),
        )
    ),
    FeedSource(
        _spec(
            "fed-press",
            "Federal Reserve press releases",
            "US Federal Reserve",
            "https://www.federalreserve.gov/feeds/press_all.xml",
            "Public domain, the Board asks to be cited",
        )
    ),
    FeedSource(
        _spec(
            "cftc-press",
            "CFTC press releases",
            "US CFTC",
            "https://www.cftc.gov/RSS/RSSGP/rssgp.xml",
            "Public domain, the CFTC asks to be acknowledged",
        )
    ),
    FeedSource(
        _spec(
            "ecb-press",
            "ECB press releases",
            "European Central Bank",
            "https://www.ecb.europa.eu/rss/press.html",
            "Free use with the ECB cited as the source",
        )
    ),
    FeedSource(
        _spec(
            "boe-news",
            "Bank of England news",
            "Bank of England",
            "https://www.bankofengland.co.uk/rss/news",
            "Download for personal, non-commercial use",
        )
    ),
    FeedSource(
        _spec(
            "boj-news",
            "Bank of Japan news",
            "Bank of Japan",
            "https://www.boj.or.jp/en/rss/whatsnew.xml",
            "Copying allowed with the source named, except for commercial purposes",
        )
    ),
    FeedSource(
        _spec(
            "bitcoin-core",
            "Bitcoin Core announcements",
            "Bitcoin Core",
            "https://bitcoincore.org/en/rss.xml",
            "No terms of use published; public feed, robots.txt excludes nothing",
            SourceTier.OFFICIAL_PROJECT,
        )
    ),
)
