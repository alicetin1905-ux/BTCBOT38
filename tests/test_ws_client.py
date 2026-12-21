from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

import pytest

from btcbot.contracts.market import DataQualityEvent, QualityIssueKind
from btcbot.data.ws_client import BybitPublicWs, WsConnection

URL = "wss://stream.bybit.com/v5/public/linear"


class FakeConn:
    """Scripted connection: yields queued messages, then blocks (or closes)."""

    def __init__(self, messages: list[dict[str, Any]], close_after: bool = False) -> None:
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        for m in messages:
            self.inbox.put_nowait(json.dumps(m))
        if close_after:
            self.inbox.put_nowait(None)
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        item = await self.inbox.get()
        if item is None or self.closed:
            raise ConnectionResetError("closed")
        return item

    async def close(self) -> None:
        self.closed = True
        self.inbox.put_nowait(None)


def make(
    conns: list[FakeConn],
    topics: list[str],
    received: list[dict[str, Any]],
    events: list[DataQualityEvent],
    resets: list[int],
    **kw: Any,
) -> BybitPublicWs:
    it = iter(conns)

    async def connector(url: str) -> WsConnection:
        assert url == URL
        try:
            return next(it)
        except StopIteration:
            raise OSError("no more connections") from None

    def on_message(msg: dict[str, Any], at: datetime) -> None:
        received.append(msg)

    params: dict[str, Any] = {
        "ping_interval": 60.0,
        "receive_timeout": 0.2,
        "max_backoff": 0.01,
    }
    params.update(kw)
    return BybitPublicWs(
        URL,
        topics,
        on_message,
        on_event=events.append,
        on_reconnect=lambda: resets.append(1),
        connector=connector,
        **params,
    )


async def run_until(ws: BybitPublicWs, cond: Any, timeout: float = 3.0) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(ws.run(stop))
    try:
        async with asyncio.timeout(timeout):
            while not cond():
                await asyncio.sleep(0.01)
    finally:
        stop.set()
        await asyncio.wait_for(task, 2)


def topic_msg(topic: str, ts: int = 1) -> dict[str, Any]:
    return {"topic": topic, "type": "snapshot", "ts": ts, "data": {}}


def test_private_streams_and_empty_topics_rejected() -> None:
    with pytest.raises(ValueError, match="private"):
        BybitPublicWs("wss://stream.bybit.com/v5/private", ["order"], lambda m, t: None)
    with pytest.raises(ValueError):
        BybitPublicWs(URL, [], lambda m, t: None)


def test_subscribes_in_batches_and_dispatches() -> None:
    topics = [f"tickers.S{i}USDT" for i in range(23)]
    conn = FakeConn(
        [
            {"success": True, "op": "subscribe"},
            {"success": True, "ret_msg": "pong", "op": "ping"},  # recorded Bybit format
            topic_msg("tickers.S0USDT"),
        ]
    )
    got: list[dict[str, Any]] = []
    ws = make([conn], topics, got, [], [])

    asyncio.run(run_until(ws, lambda: len(got) == 1))
    subs = [m for m in conn.sent if m["op"] == "subscribe"]
    assert [len(s["args"]) for s in subs] == [10, 10, 3]
    assert ws.stats.pongs == 1 and ws.stats.messages == 1


def test_subscribe_rejection_is_reported() -> None:
    conn = FakeConn([{"success": False, "ret_msg": "error:handler not found", "op": "subscribe"}])
    events: list[DataQualityEvent] = []
    ws = make([conn], ["tickers.XUSDT"], [], events, [])
    asyncio.run(run_until(ws, lambda: ws.stats.subscribe_failures == 1))
    assert events[0].kind is QualityIssueKind.API_ERROR
    assert events[0].severity.value == "CRITICAL"


def test_receive_timeout_triggers_reconnect_and_resubscribe() -> None:
    first = FakeConn([topic_msg("tickers.AUSDT", 1)])  # then silence -> stale
    second = FakeConn([topic_msg("tickers.AUSDT", 2)])
    got: list[dict[str, Any]] = []
    events: list[DataQualityEvent] = []
    resets: list[int] = []
    ws = make([first, second], ["tickers.AUSDT"], got, events, resets)

    asyncio.run(run_until(ws, lambda: len(got) == 2))
    kinds = [e.kind for e in events]
    assert QualityIssueKind.DISCONNECT in kinds and QualityIssueKind.RECONNECT in kinds
    assert "stale connection" in events[0].details
    assert second.sent[0] == {"op": "subscribe", "args": ["tickers.AUSDT"]}
    assert resets == [1] and ws.stats.connects == 2
    assert first.closed


class _Transport:
    def __init__(self) -> None:
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True


class DeadConn(FakeConn):
    """Half-open connection: nothing arrives and the close handshake never completes."""

    def __init__(self) -> None:
        super().__init__([])
        self.transport = _Transport()

    async def close(self) -> None:
        await asyncio.Event().wait()


def test_dead_connection_close_cannot_hang_reconnect() -> None:
    dead = DeadConn()
    second = FakeConn([topic_msg("tickers.AUSDT", 2)])
    got: list[dict[str, Any]] = []
    events: list[DataQualityEvent] = []
    ws = make([dead, second], ["tickers.AUSDT"], got, events, [], close_timeout=0.1)

    asyncio.run(run_until(ws, lambda: len(got) == 1))
    assert dead.transport.aborted
    assert ws.stats.connects == 2
    assert any("connection abandoned" in e.details for e in events)


def test_server_close_triggers_reconnect() -> None:
    first = FakeConn([topic_msg("tickers.AUSDT")], close_after=True)
    second = FakeConn([topic_msg("tickers.AUSDT", 2)])
    got: list[dict[str, Any]] = []
    ws = make([first, second], ["tickers.AUSDT"], got, [], [], receive_timeout=5)
    asyncio.run(run_until(ws, lambda: len(got) == 2))
    assert ws.stats.disconnects == 1


def test_connect_failures_back_off_and_recover() -> None:
    conns: list[Any] = []
    attempts = {"n": 0}
    good = FakeConn([topic_msg("tickers.AUSDT")])
    got: list[dict[str, Any]] = []
    events: list[DataQualityEvent] = []

    async def flaky(url: str) -> WsConnection:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError("network unreachable")
        return good

    ws = make(conns, ["tickers.AUSDT"], got, events, [])
    ws._connector = flaky
    asyncio.run(run_until(ws, lambda: len(got) == 1))
    assert attempts["n"] == 3
    assert sum(e.kind is QualityIssueKind.DISCONNECT for e in events) == 2


def _record_backoff(ws: BybitPublicWs) -> list[int]:
    attempts: list[int] = []
    real = ws._backoff

    async def recording(attempt: int, stop: asyncio.Event) -> None:
        attempts.append(attempt)
        await real(attempt, stop)

    ws._backoff = recording  # type: ignore[method-assign]
    return attempts


def test_backoff_escalates_only_while_connections_fail() -> None:
    attempts_seen = {"n": 0}

    async def flaky(url: str) -> WsConnection:
        attempts_seen["n"] += 1
        if attempts_seen["n"] in (2, 3):
            raise OSError("network unreachable")
        return FakeConn([topic_msg("tickers.AUSDT", attempts_seen["n"])], close_after=True)

    got: list[dict[str, Any]] = []
    ws = make([], ["tickers.AUSDT"], got, [], [])
    ws._connector = flaky
    attempts = _record_backoff(ws)
    asyncio.run(run_until(ws, lambda: len(got) >= 3))  # connections cycle faster than polling
    # working conn drops -> 1; two failed connects -> 2, 3; working conn drops -> 1 again
    assert attempts[:4] == [1, 2, 3, 1]


def test_force_reconnect_drops_live_socket() -> None:
    first = FakeConn([topic_msg("tickers.AUSDT", 1)])
    second = FakeConn([topic_msg("tickers.AUSDT", 2)])
    got: list[dict[str, Any]] = []
    ws = make([first, second], ["tickers.AUSDT"], got, [], [], receive_timeout=30)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(ws.run(stop))
        while len(got) < 1:
            await asyncio.sleep(0.01)
        ws.force_reconnect()  # recv() is blocked with a 30 s timeout
        async with asyncio.timeout(2):
            while len(got) < 2:
                await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())
    assert first.closed and ws.stats.connects == 2


def test_ping_is_sent_periodically() -> None:
    conn = FakeConn([])
    ws = make([conn], ["tickers.AUSDT"], [], [], [], ping_interval=0.02, receive_timeout=1)
    asyncio.run(run_until(ws, lambda: sum(m["op"] == "ping" for m in conn.sent) >= 2))


def test_stop_is_prompt_even_with_long_receive_timeout() -> None:
    conn = FakeConn([topic_msg("tickers.AUSDT")])
    got: list[dict[str, Any]] = []
    ws = make([conn], ["tickers.AUSDT"], got, [], [], receive_timeout=30)

    async def scenario() -> float:
        stop = asyncio.Event()
        task = asyncio.create_task(ws.run(stop))
        while not got:
            await asyncio.sleep(0.01)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        stop.set()
        await asyncio.wait_for(task, 2)
        return loop.time() - t0

    assert asyncio.run(scenario()) < 0.5
