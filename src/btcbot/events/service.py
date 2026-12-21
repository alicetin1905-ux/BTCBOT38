"""Polls the enabled sources politely and stores what they said.

* One failing source never stops the others; its failure is logged as evidence.
* HTTPS only, and only to the hosts a source declares, also after a redirect.
* A refusal (401/403/451) is respected: no retry for a day and no detour.
* 429 waits as long as asked. Other failures back off up to a day.
* Waiting times are stored, so a restart does not hammer a source.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx2

from btcbot.contracts.events import EventReport, SourceFetch
from btcbot.core.http import USER_AGENT
from btcbot.core.time import utc_now
from btcbot.events.feeds import FeedError
from btcbot.events.normalise import RawItem, Rejected, SourceSpec, normalise
from btcbot.storage.event_repo import EventRepository

MAX_BODY = 8_000_000
_DAY = timedelta(days=1)
_MAX_REDIRECTS = 3


class SourceRefusedError(Exception):
    """The source does not want this client. Respected, never worked around."""


class RateLimitedError(Exception):
    def __init__(self, wait: timedelta) -> None:
        super().__init__(f"rate limited, wait {wait}")
        self.wait = wait


class SourceUnavailableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Batch:
    items: Sequence[RawItem]
    #: Calendars: the period in which this schedule is complete.
    coverage: tuple[datetime, datetime] | None = None
    problems: Sequence[str] = field(default=())


class EventSource(Protocol):
    @property
    def spec(self) -> SourceSpec: ...

    async def fetch(self, http: SourceHttp, now: datetime) -> Batch: ...


class SourceHttp:
    def __init__(
        self, transport: httpx2.AsyncBaseTransport | None = None, timeout_seconds: float = 20.0
    ) -> None:
        self._http = httpx2.AsyncClient(
            transport=transport,
            timeout=timeout_seconds,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(self, spec: SourceSpec, url: str) -> bytes:
        for _ in range(_MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.hostname not in spec.allowed_hosts:
                raise SourceRefusedError(f"{parts.hostname} is not a declared host")
            try:
                async with self._http.stream("GET", url) as resp:
                    code = resp.status_code
                    if code in (301, 302, 303, 307, 308):
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    if code in (401, 403, 451):
                        raise SourceRefusedError(f"HTTP {code}")
                    if code == 429:
                        raise RateLimitedError(_retry_after(resp.headers.get("retry-after")))
                    if code != 200:
                        raise SourceUnavailableError(f"HTTP {code}")
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BODY:
                            raise SourceUnavailableError("response is too large")
                    return bytes(body)
            except httpx2.HTTPError as exc:
                raise SourceUnavailableError(f"{type(exc).__name__}: {exc}") from exc
        raise SourceUnavailableError("too many redirects")


def _retry_after(raw: str | None) -> timedelta:
    seconds = int(raw) if raw and raw.strip().isdigit() else 3600
    return timedelta(seconds=min(max(seconds, 60), 7 * 86_400))


class EventService:
    def __init__(
        self,
        sources: Sequence[EventSource],
        repo: EventRepository,
        http: SourceHttp,
        symbols: Sequence[str],
        clock: Callable[[], datetime] = utc_now,
        source_timeout: float = 60.0,
    ) -> None:
        ids = [s.spec.source_id for s in sources]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate event source")
        self._sources = tuple(sources)
        self._repo = repo
        self._http = http
        self._symbols = tuple(symbols)
        self._clock = clock
        self._timeout = source_timeout

    def due(self, now: datetime) -> list[EventSource]:
        out = []
        for s in self._sources:
            log = self._repo.fetches(now, s.spec.source_id)
            last = log[-1] if log else None
            if last is None or (
                now >= last.at + self._wait(s.spec, log) and now >= (last.retry_at or last.at)
            ):
                out.append(s)
        return out

    @staticmethod
    def _wait(spec: SourceSpec, log: Sequence[SourceFetch]) -> timedelta:
        failures = 0
        for f in reversed(log):
            if f.ok:
                break
            failures += 1
        return min(spec.poll_interval * 2 ** min(failures, 16), max(_DAY, spec.poll_interval))

    async def poll(self) -> list[SourceFetch]:
        """Read every source that is due. Returns the outcome per source."""
        due = self.due(self._clock())
        results = await asyncio.gather(*(self._read(s) for s in due))
        done = []
        for reports, record in results:  # one writer: SQLite and revision numbering
            self._repo.add_reports(reports)
            self._repo.log_fetch(record)
            done.append(record)
        return done

    async def _read(self, s: EventSource) -> tuple[list[EventReport], SourceFetch]:
        sid = s.spec.source_id
        retry: timedelta | None = None
        try:
            async with asyncio.timeout(self._timeout):
                batch = await s.fetch(self._http, self._clock())
        except SourceRefusedError as exc:
            detail, retry = f"refused: {exc}", _DAY
        except RateLimitedError as exc:
            detail, retry = str(exc), exc.wait
        except TimeoutError:
            detail = "timed out"
        except (SourceUnavailableError, FeedError) as exc:
            detail = str(exc)
        except Exception as exc:  # a broken adapter must not take the others down
            detail = f"adapter error {type(exc).__name__}: {exc}"
        else:
            return self._accept(s.spec, batch)
        now = self._clock()
        return [], SourceFetch(
            source_id=sid,
            at=now,
            ok=False,
            retry_at=now + retry if retry else None,
            detail=detail[:500],
        )

    def _accept(self, spec: SourceSpec, batch: Batch) -> tuple[list[EventReport], SourceFetch]:
        now = self._clock()
        reports: dict[str, EventReport] = {}
        problems = list(batch.problems)
        for raw in batch.items:
            r = normalise(raw, spec, now, self._symbols)
            if isinstance(r, Rejected):
                problems.append(f"{r.item_id}: {r.reason}")
            else:
                reports.setdefault(r.key, r)
        # A calendar with an unreadable entry may miss exactly the one that matters.
        broken = (bool(problems) and spec.is_calendar) or (bool(problems) and not reports)
        empty = spec.is_calendar and not reports
        covered = None if broken or empty else batch.coverage
        return list(reports.values()), SourceFetch(
            source_id=spec.source_id,
            at=now,
            ok=not broken and not empty,
            items=len(reports),
            rejected=len(problems),
            coverage_from=covered[0] if covered else None,
            coverage_until=covered[1] if covered else None,
            detail=("; ".join(problems) or ("the calendar is empty" if empty else ""))[:500],
        )
