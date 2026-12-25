"""Async client for Bybit v5 **public market** REST endpoints.

* Only allow-listed GET paths under /v5/market/ can be requested.
* Requests are rate-limited (token bucket) well below Bybit's 600 req / 5 s.
* Transient failures (timeouts, 5xx, 429, retCode 10006/10016) are retried with
  bounded exponential backoff.
* HTTP 403 is **never retried**: it means a geo-block or an IP ban, and retrying
  extends a ban (Bybit docs, rate-limit page).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx2

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    FundingRate,
    Instrument,
    LongShortRatio,
    OpenInterest,
    Ticker,
)
from btcbot.core.http import USER_AGENT
from btcbot.core.time import from_epoch_ms, to_epoch_ms, utc_now
from btcbot.data import bybit_parse as bp

ALLOWED_PATHS = frozenset(
    {
        "/v5/market/time",
        "/v5/market/instruments-info",
        "/v5/market/kline",
        "/v5/market/tickers",
        "/v5/market/funding/history",
        "/v5/market/open-interest",
        "/v5/market/account-ratio",
        "/v5/market/orderbook",
    }
)
_RETRY_RET_CODES = {10006, 10016}  # rate limited, server error
_GEO_MARKER = "block access from your country"


class RestError(Exception):
    pass


class RestAccessBlockedError(RestError):
    def __init__(self, reason: Literal["geo_block", "ip_ban_or_forbidden"], detail: str) -> None:
        super().__init__(f"Bybit REST access blocked ({reason}): {detail}")
        self.reason = reason


class RestApiError(RestError):
    def __init__(self, ret_code: int, ret_msg: str, path: str) -> None:
        super().__init__(f"{path}: retCode={ret_code} {ret_msg}")
        self.ret_code = ret_code


class RestUnavailableError(RestError):
    """Retries exhausted on a transient failure."""


@dataclass(frozen=True)
class RestResponse:
    path: str
    result: dict[str, Any]
    server_time: datetime


class RateLimiter:
    def __init__(
        self,
        rate_per_second: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate must be positive")
        self._interval = 1.0 / rate_per_second
        self._sleep = sleep
        self._monotonic = monotonic
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = self._monotonic()
            wait = self._next - now
            if wait > 0:
                await self._sleep(wait)
                now = self._next
            self._next = now + self._interval


class BybitRestClient:
    def __init__(
        self,
        base_url: str,
        *,
        rate_per_second: float = 5.0,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._http = httpx2.AsyncClient(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
            headers={"User-Agent": USER_AGENT},
        )
        self._limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self._max_retries = max_retries
        self._clock = clock

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> BybitRestClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------ transport
    async def get(self, path: str, params: dict[str, Any] | None = None) -> RestResponse:
        if path not in ALLOWED_PATHS:
            raise ValueError(f"path {path!r} is not an allow-listed public market endpoint")
        last_error = ""
        for attempt in range(self._max_retries + 1):
            if attempt:
                await self._sleep(min(8.0, 0.5 * 2 ** (attempt - 1)))
            await self._limiter.acquire()
            try:
                resp = await self._http.get(path, params=params)
            except (httpx2.TimeoutException, httpx2.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                continue
            if resp.status_code == 403:
                body = resp.text[:300]
                reason: Literal["geo_block", "ip_ban_or_forbidden"] = (
                    "geo_block" if _GEO_MARKER in body else "ip_ban_or_forbidden"
                )
                raise RestAccessBlockedError(reason, body.strip())
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}"
                continue
            if resp.status_code != 200:
                raise RestApiError(-resp.status_code, resp.text[:200], path)
            try:
                payload = resp.json()
                ret_code = int(payload["retCode"])
            except (ValueError, KeyError, TypeError) as exc:
                raise RestApiError(-1, f"malformed response: {exc}", path) from exc
            if ret_code in _RETRY_RET_CODES:
                last_error = f"retCode {ret_code} {payload.get('retMsg')}"
                continue
            if ret_code != 0:
                raise RestApiError(ret_code, str(payload.get("retMsg")), path)
            server_time = (
                from_epoch_ms(int(payload["time"])) if "time" in payload else self._clock()
            )
            return RestResponse(path, payload.get("result") or {}, server_time)
        raise RestUnavailableError(
            f"{path}: gave up after {self._max_retries + 1} attempts: {last_error}"
        )

    # ------------------------------------------------------------ endpoints
    async def server_time(self) -> datetime:
        return (await self.get("/v5/market/time")).server_time

    async def instruments(self, unreadable: list[str] | None = None) -> list[Instrument]:
        """Every USDT perpetual. A contract that cannot be read (a name in other letters, a
        missing field) is left out and added to ``unreadable``: it must not hide the rest."""
        out: list[Instrument] = []
        bad: list[str] = []
        cursor = ""
        for _ in range(100):  # hard page bound
            params: dict[str, Any] = {"category": "linear", "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            r = await self.get("/v5/market/instruments-info", params)
            for item in r.result.get("list", []):
                try:
                    inst = bp.parse_instrument(item, r.server_time)
                except (ValueError, KeyError, TypeError) as exc:  # ParseError is a ValueError
                    name = item.get("symbol") if isinstance(item, dict) else item
                    bad.append(f"{name}: {type(exc).__name__}: {' '.join(str(exc).split())}"[:200])
                    continue
                if inst is not None:
                    out.append(inst)
            cursor = r.result.get("nextPageCursor") or ""
            if not cursor:
                if bad and not out:
                    raise RestError(f"no contract could be read; the first: {bad[0]}")
                if unreadable is not None:
                    unreadable += bad
                return out
        raise RestError("instrument pagination did not terminate")

    async def klines(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        bad: list[tuple[datetime, str]] | None = None,
    ) -> list[Candle]:
        """All bars with open_time in [start, end). Includes the unconfirmed
        current bar if it falls in range (flagged ``confirmed=False``).
        ``bad``: see ``parse_rest_klines``."""
        start_ms, cur_end = to_epoch_ms(start), to_epoch_ms(end) - 1
        by_time: dict[datetime, Candle] = {}
        for _ in range(10_000):
            r = await self.get(
                "/v5/market/kline",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "interval": timeframe.value,
                    "start": start_ms,
                    "end": cur_end,
                    "limit": 1000,
                },
            )
            rows = r.result.get("list", [])
            if not rows:
                break
            page = bp.parse_rest_klines(symbol, timeframe, rows, r.server_time, self._clock(), bad)
            for c in page:
                if start <= c.open_time < end:
                    by_time[c.open_time] = c
            oldest = min(int(row[0]) for row in rows)  # also if that candle was left out
            if oldest <= start_ms or oldest - 1 >= cur_end:
                break
            cur_end = oldest - 1
        return [by_time[t] for t in sorted(by_time)]

    async def tickers(self, symbol: str | None = None) -> list[Ticker]:
        params: dict[str, Any] = {"category": "linear"}
        if symbol:
            params["symbol"] = symbol
        r = await self.get("/v5/market/tickers", params)
        now = self._clock()
        return [
            bp.build_ticker(item, "bybit.rest", r.server_time, now)
            for item in r.result.get("list", [])
            if str(item.get("symbol", "")).endswith("USDT")
        ]

    async def funding_history(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[FundingRate]:
        start_ms, cur_end = to_epoch_ms(start), to_epoch_ms(end)
        found: dict[datetime, FundingRate] = {}
        for _ in range(10_000):
            r = await self.get(
                "/v5/market/funding/history",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "startTime": start_ms,
                    "endTime": cur_end,
                    "limit": 200,
                },
            )
            items = r.result.get("list", [])
            if not items:
                break
            now = self._clock()
            page = [bp.parse_funding(i, r.server_time, now) for i in items]
            for f in page:
                found[f.funding_time] = f
            oldest = min(to_epoch_ms(f.funding_time) for f in page)
            if oldest <= start_ms or oldest - 1 >= cur_end:
                break
            cur_end = oldest - 1
        return [found[t] for t in sorted(found)]

    async def open_interest(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[OpenInterest]:
        found: dict[datetime, OpenInterest] = {}
        cursor = ""
        for _ in range(10_000):
            params: dict[str, Any] = {
                "category": "linear",
                "symbol": symbol,
                "intervalTime": interval,
                "startTime": to_epoch_ms(start),
                "endTime": to_epoch_ms(end),
                "limit": 200,
            }
            if cursor:
                params["cursor"] = cursor
            r = await self.get("/v5/market/open-interest", params)
            now = self._clock()
            for item in r.result.get("list", []):
                oi = bp.parse_open_interest(symbol, interval, item, now)
                found[oi.source_ts] = oi
            cursor = r.result.get("nextPageCursor") or ""
            if not cursor:
                break
        return [found[t] for t in sorted(found)]

    async def long_short_ratio(
        self, symbol: str, period: str, limit: int = 500
    ) -> list[LongShortRatio]:
        r = await self.get(
            "/v5/market/account-ratio",
            {"category": "linear", "symbol": symbol, "period": period, "limit": limit},
        )
        now = self._clock()
        items = [bp.parse_long_short(i, period, now) for i in r.result.get("list", [])]
        return sorted(items, key=lambda x: x.source_ts)
