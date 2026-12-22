from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from btcbot.contracts.common import Timeframe
from btcbot.core.http import USER_AGENT
from btcbot.core.time import from_epoch_ms, to_epoch_ms
from btcbot.data.rest_client import (
    BybitRestClient,
    RateLimiter,
    RestAccessBlockedError,
    RestApiError,
    RestError,
    RestUnavailableError,
)

Handler = Callable[[httpx2.Request], httpx2.Response]


def ok(result: dict[str, Any], time_ms: int = 1797860000000) -> httpx2.Response:
    return httpx2.Response(
        200, json={"retCode": 0, "retMsg": "OK", "result": result, "time": time_ms}
    )


class Recorder:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.handler(request)


async def _no_sleep(_: float) -> None:
    return None


def client(rec: Recorder, retries: int = 3) -> BybitRestClient:
    return BybitRestClient(
        "https://api.bybit.com",
        rate_per_second=1000,
        max_retries=retries,
        transport=httpx2.MockTransport(rec),
        sleep=_no_sleep,
    )


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_server_time_and_user_agent() -> None:
    rec = Recorder(lambda r: ok({"timeSecond": "1797860000"}))
    t = run(client(rec).server_time())
    assert t == from_epoch_ms(1797860000000)
    assert rec.requests[0].url.path == "/v5/market/time"
    agent = rec.requests[0].headers["user-agent"]
    assert agent == USER_AGENT and "btcbot" not in agent.casefold()


def test_only_allow_listed_public_paths() -> None:
    rec = Recorder(lambda r: ok({}))
    with pytest.raises(ValueError, match="allow-listed"):
        run(client(rec).get("/v5/order/create"))
    with pytest.raises(ValueError):
        run(client(rec).get("/v5/account/wallet-balance"))
    assert rec.requests == []


def test_geo_block_403_is_classified_and_never_retried(rest_docs: dict[str, Any]) -> None:
    body = rest_docs["geo_block_403_body"]
    rec = Recorder(lambda r: httpx2.Response(403, text=body))
    with pytest.raises(RestAccessBlockedError) as err:
        run(client(rec).server_time())
    assert err.value.reason == "geo_block"
    assert len(rec.requests) == 1


def test_other_403_treated_as_ip_ban_and_not_retried() -> None:
    rec = Recorder(lambda r: httpx2.Response(403, text="Forbidden"))
    with pytest.raises(RestAccessBlockedError) as err:
        run(client(rec).server_time())
    assert err.value.reason == "ip_ban_or_forbidden"
    assert len(rec.requests) == 1


def test_transient_errors_retried_then_succeed() -> None:
    responses = iter(
        [
            httpx2.Response(502),
            httpx2.Response(429),
            httpx2.Response(200, json={"retCode": 10006, "retMsg": "Too many visits"}),
            ok({}),
        ]
    )
    rec = Recorder(lambda r: next(responses))
    run(client(rec).server_time())
    assert len(rec.requests) == 4


def test_timeouts_retried_then_exhausted() -> None:
    def boom(r: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("timed out", request=r)

    rec = Recorder(boom)
    with pytest.raises(RestUnavailableError, match="3 attempts"):
        run(client(rec, retries=2).server_time())
    assert len(rec.requests) == 3


def test_non_retryable_api_error() -> None:
    rec = Recorder(
        lambda r: httpx2.Response(200, json={"retCode": 10001, "retMsg": "params error"})
    )
    with pytest.raises(RestApiError) as err:
        run(client(rec).server_time())
    assert err.value.ret_code == 10001
    assert len(rec.requests) == 1


def test_malformed_json_is_an_api_error() -> None:
    rec = Recorder(lambda r: httpx2.Response(200, text="<html>maintenance</html>"))
    with pytest.raises(RestApiError, match="malformed"):
        run(client(rec).server_time())


def test_kline_pagination_and_window(rest_docs: dict[str, Any]) -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    hour = timedelta(hours=1)
    end = start + 5 * hour
    server = to_epoch_ms(end + hour)  # all bars closed

    def rows(first: int, last: int) -> list[list[str]]:  # newest first, Bybit order
        return [
            [str(to_epoch_ms(start + i * hour)), "10", "11", "9", "10.5", "1", "10"]
            for i in range(last, first - 1, -1)
        ]

    def handler(r: httpx2.Request) -> httpx2.Response:
        q = dict(r.url.params)
        assert q["interval"] == "60" and q["category"] == "linear"
        page_end = int(q["end"])
        newest = min(4, (page_end - to_epoch_ms(start)) // 3_600_000)
        return ok({"list": rows(max(0, newest - 2), newest)}, server)

    rec = Recorder(handler)
    candles = run(client(rec).klines("BTCUSDT", Timeframe.H1, start, end))
    assert [c.open_time for c in candles] == [start + i * hour for i in range(5)]
    assert all(c.confirmed for c in candles)
    assert len(rec.requests) == 2  # paged backwards by moving `end`


def test_instruments_cursor_pagination(rest_docs: dict[str, Any]) -> None:
    item = rest_docs["instruments_linear"]["result"]["list"][0]
    eth = {**copy.deepcopy(item), "symbol": "ETHUSDT", "baseCoin": "ETH"}
    pages = iter(
        [ok({"list": [item], "nextPageCursor": "abc"}), ok({"list": [eth], "nextPageCursor": ""})]
    )
    rec = Recorder(lambda r: next(pages))
    insts = run(client(rec).instruments())
    assert [i.symbol for i in insts] == ["BTCUSDT", "ETHUSDT"]
    assert dict(rec.requests[1].url.params)["cursor"] == "abc"


def test_one_unreadable_contract_does_not_hide_the_others(rest_docs: dict[str, Any]) -> None:
    item = rest_docs["instruments_linear"]["result"]["list"][0]
    foreign = {**copy.deepcopy(item), "symbol": "\u5e01USDT", "baseCoin": "\u5e01"}
    broken = {k: v for k, v in item.items() if k != "lotSizeFilter"} | {"symbol": "ETHUSDT"}
    empty = {**copy.deepcopy(item), "symbol": "SOLUSDT", "fundingInterval": ""}
    short = {**copy.deepcopy(item), "symbol": "4USDT", "baseCoin": "4"}  # a real one
    listed = [foreign, broken, item, empty, short]
    rec = Recorder(lambda r: ok({"list": listed, "nextPageCursor": ""}))
    bad: list[str] = []
    assert [i.symbol for i in run(client(rec).instruments(bad))] == ["BTCUSDT", "4USDT"]
    assert [b.split(":")[0] for b in bad] == ["\u5e01USDT", "ETHUSDT", "SOLUSDT"]
    assert all("\n" not in b and len(b) <= 200 for b in bad)
    nothing = Recorder(lambda r: ok({"list": [foreign], "nextPageCursor": ""}))
    with pytest.raises(RestError, match="no contract could be read"):
        run(client(nothing).instruments())


def test_funding_history_pages_backwards(rest_docs: dict[str, Any]) -> None:
    base = to_epoch_ms(datetime(2026, 12, 1, tzinfo=UTC))
    eight_h = 8 * 3_600_000

    def handler(r: httpx2.Request) -> httpx2.Response:
        end = int(dict(r.url.params)["endTime"])
        times = [t for t in range(base, base + 6 * eight_h, eight_h) if t <= end][-3:][::-1]
        items = [
            {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingRateTimestamp": str(t)}
            for t in times
        ]
        return ok({"category": "linear", "list": items})

    rec = Recorder(handler)
    start, stop = from_epoch_ms(base), from_epoch_ms(base + 5 * eight_h)
    rates = run(client(rec).funding_history("BTCUSDT", start, stop))
    assert len(rates) == 6 and rates[0].funding_time == start


def test_rate_limiter_spaces_requests() -> None:
    clock = {"t": 0.0}
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        clock["t"] += s

    async def go() -> None:
        lim = RateLimiter(4.0, sleep=fake_sleep, monotonic=lambda: clock["t"])
        for _ in range(3):
            await lim.acquire()

    asyncio.run(go())
    assert slept == pytest.approx([0.25, 0.25])


def test_kline_request_carries_no_credentials() -> None:
    rec = Recorder(lambda r: ok({"list": []}))
    t = datetime(2026, 12, 1, tzinfo=UTC)
    run(client(rec).klines("BTCUSDT", Timeframe.M5, t, t + timedelta(hours=1)))
    headers = {k.lower() for k in rec.requests[0].headers}
    assert not any(h.startswith("x-bapi") for h in headers)
    assert "api_key" not in json.dumps(dict(rec.requests[0].url.params))
