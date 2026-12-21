"""Readers for the three open formats official sources use: RSS, Atom and iCalendar.

Input is untrusted. Documents that declare a DTD are refused (entity attacks).
A time without a zone stays unknown; it is never assumed to be UTC.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfoNotFoundError

from btcbot.core.time import from_local
from btcbot.events.normalise import RawItem

_ATOM = "{http://www.w3.org/2005/Atom}"


class FeedError(ValueError):
    """The document as a whole cannot be read: the fetch counts as failed."""


def _root(body: bytes) -> ET.Element:
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", body.replace(b"\x00", b""), re.IGNORECASE):
        raise FeedError("document type declarations are refused")
    try:
        return ET.fromstring(body)  # noqa: S314 (DTDs and entities refused above)
    except ET.ParseError as exc:
        raise FeedError(f"not well-formed XML: {exc}") from exc


def _aware(value: datetime) -> datetime | None:
    return value.astimezone(UTC) if value.utcoffset() is not None else None


def _rfc822(raw: str | None) -> datetime | None:
    try:
        return _aware(parsedate_to_datetime(raw)) if raw else None
    except (ValueError, TypeError, OverflowError):
        return None


def _iso(raw: str | None) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(raw.strip())) if raw else None
    except (ValueError, OverflowError):
        return None


def parse_rss(body: bytes) -> list[RawItem]:
    channel = _root(body).find("channel")
    if channel is None:
        raise FeedError("no RSS channel")
    out = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or "").strip() or link
        if guid:
            out.append(
                RawItem(
                    item_id=guid,
                    url=link or guid,
                    title=item.findtext("title") or "",
                    summary=item.findtext("description") or "",
                    published_at=_rfc822(item.findtext("pubDate")),
                )
            )
    return out


def parse_atom(body: bytes) -> list[RawItem]:
    root = _root(body)
    if root.tag != f"{_ATOM}feed":
        raise FeedError("no Atom feed")
    out = []
    for entry in root.findall(f"{_ATOM}entry"):
        links = {
            x.get("rel", "alternate"): x.get("href", "") for x in entry.findall(f"{_ATOM}link")
        }
        link = links.get("alternate", "").strip()
        key = (entry.findtext(f"{_ATOM}id") or "").strip() or link
        published = entry.findtext(f"{_ATOM}published") or entry.findtext(f"{_ATOM}updated")
        if key:
            out.append(
                RawItem(
                    item_id=key,
                    url=link or key,
                    title=entry.findtext(f"{_ATOM}title") or "",
                    summary=entry.findtext(f"{_ATOM}summary") or "",
                    published_at=_iso(published),
                )
            )
    return out


@dataclass(frozen=True, slots=True)
class CalendarEntry:
    uid: str
    summary: str
    start: datetime
    end: datetime | None  # exclusive end of the day for a date without a time
    url: str = ""
    cancelled: bool = False


@dataclass(slots=True)
class CalendarFile:
    entries: list[CalendarEntry] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)  # reported, never guessed


def _ics_time(
    value: str, params: dict[str, str], day_zone: str
) -> tuple[datetime, datetime | None]:
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        day = datetime.strptime(value, "%Y%m%d").date()  # noqa: DTZ007 (a date, no time)
        return day_bounds(day, day_zone)
    if value.endswith("Z"):
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ")  # noqa: DTZ007 (zone set below)
        return parsed.replace(tzinfo=UTC), None
    if "TZID" not in params:
        raise ValueError("a local time without a zone")
    parsed = datetime.strptime(value, "%Y%m%dT%H%M%S")  # noqa: DTZ007 (zone set below)
    return from_local(parsed.date(), parsed.time(), params["TZID"]), None


def day_bounds(day: date, zone: str) -> tuple[datetime, datetime]:
    """A date without a time could be any moment of that day at the publisher."""
    return (
        from_local(day, time(0), zone),
        from_local(day + timedelta(days=1), time(0), zone),
    )


def parse_ics(body: bytes, day_zone: str) -> CalendarFile:
    """``day_zone`` is the publisher's timezone, used for entries with only a date."""
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FeedError("calendar is not UTF-8") from exc
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()
    if not lines or lines[0].strip().upper() != "BEGIN:VCALENDAR":
        raise FeedError("no iCalendar file")
    if "END:VCALENDAR" not in (x.strip().upper() for x in lines[-3:]):
        raise FeedError("calendar file is cut off")
    out = CalendarFile()
    cur: dict[str, tuple[str, dict[str, str]]] | None = None
    for line in lines:
        name, _, value = line.partition(":")
        head, *raw_params = name.split(";")
        key = head.strip().upper()
        if key == "BEGIN" and value.strip().upper() == "VEVENT":
            cur = {}
        elif key == "END" and value.strip().upper() == "VEVENT" and cur is not None:
            _finish(cur, day_zone, out)
            cur = None
        elif cur is not None and key not in cur:
            params = dict(p.split("=", 1) for p in raw_params if "=" in p)
            cur[key] = (value.strip(), {k.upper(): v.strip('"') for k, v in params.items()})
    return out


def _finish(cur: dict[str, tuple[str, dict[str, str]]], day_zone: str, out: CalendarFile) -> None:
    def text(key: str) -> str:
        raw = cur.get(key, ("", {}))[0]
        return re.sub(r"\\([,;\\])", r"\1", re.sub(r"\\[nN]", " ", raw))

    label = text("SUMMARY") or text("UID") or "entry without a name"
    if "RRULE" in cur:
        out.unreadable.append(f"{label}: repeating entries are not supported")
        return
    try:
        start, end = _ics_time(*cur["DTSTART"], day_zone)
    except (KeyError, ValueError, ZoneInfoNotFoundError) as exc:
        out.unreadable.append(f"{label}: {exc!r}")
        return
    if not text("UID"):
        out.unreadable.append(f"{label}: no UID")
        return
    out.entries.append(
        CalendarEntry(
            uid=text("UID"),
            summary=text("SUMMARY"),
            start=start,
            end=end,
            url=text("URL"),
            cancelled=text("STATUS").upper() == "CANCELLED",
        )
    )
