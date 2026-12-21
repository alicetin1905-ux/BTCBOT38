"""Bybit v5 **public** WebSocket client with heartbeat and automatic recovery.

Lifecycle per connection: connect → subscribe (batches of 10 topics) →
receive loop with a receive timeout, plus a ping task (``{"op":"ping"}``).
Any failure (timeout, close, network error) → DISCONNECT event → exponential
backoff with jitter → reconnect → resubscribe → RECONNECT event.
``on_reconnect`` lets consumers drop state that a reconnect invalidates
(ticker deltas, local order books).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import websockets

from btcbot.contracts.market import DataQualityEvent, QualityIssueKind, QualitySeverity
from btcbot.core.time import utc_now

SUBSCRIBE_BATCH = 10
# A dead (e.g. half-open) connection never completes the closing handshake.
# Closing is bounded so the reconnect loop can never hang on it. The library's
# own close timeout (which aborts the transport) is set slightly lower, so our
# bound is only a backstop.
CLOSE_TIMEOUT_SECONDS = 5.0
LIBRARY_CLOSE_TIMEOUT_SECONDS = 4.0


class WsConnection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


Connector = Callable[[str], Awaitable[WsConnection]]
MessageHandler = Callable[[dict[str, Any], datetime], Awaitable[None] | None]
EventHandler = Callable[[DataQualityEvent], None]


async def default_connector(url: str) -> WsConnection:
    # Heartbeat is done at application level (Bybit op=ping), so the library's
    # own protocol pings are disabled.
    conn: WsConnection = await websockets.connect(
        url,
        open_timeout=15,
        close_timeout=LIBRARY_CLOSE_TIMEOUT_SECONDS,
        ping_interval=None,
        max_size=2**23,
    )
    return conn


@dataclass
class WsStats:
    connects: int = 0
    disconnects: int = 0
    messages: int = 0
    pongs: int = 0
    subscribe_failures: int = 0


class BybitPublicWs:
    def __init__(
        self,
        url: str,
        topics: Sequence[str],
        on_message: MessageHandler,
        *,
        on_event: EventHandler | None = None,
        on_reconnect: Callable[[], None] | None = None,
        ping_interval: float = 20.0,
        receive_timeout: float = 30.0,
        max_backoff: float = 60.0,
        connector: Connector = default_connector,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] = utc_now,
        rng: random.Random | None = None,
        close_timeout: float = CLOSE_TIMEOUT_SECONDS,
    ) -> None:
        if "/private" in url:
            raise ValueError("private WebSocket streams are not permitted")
        if not topics:
            raise ValueError("at least one topic is required")
        self.url = url
        self.topics = list(dict.fromkeys(topics))
        self._on_message = on_message
        self._on_event = on_event or (lambda e: None)
        self._on_reconnect = on_reconnect or (lambda: None)
        self._ping_interval = ping_interval
        self._receive_timeout = receive_timeout
        self._max_backoff = max_backoff
        self._close_timeout = close_timeout
        self._connector = connector
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()  # noqa: S311 (jitter, not security)
        self._conn: WsConnection | None = None
        self._pending_close: asyncio.Future[None] | None = None
        self._delivered = False  # current connection delivered at least one message
        self.stats = WsStats()

    def force_reconnect(self) -> None:
        """Close the current socket, exactly like a network drop (recovery tests)."""
        if self._conn is not None:
            self._pending_close = asyncio.ensure_future(self._close_bounded(self._conn))

    async def run(self, stop: asyncio.Event) -> None:
        attempt = 0
        while not stop.is_set():
            try:
                self._conn = await self._connector(self.url)
            except (OSError, websockets.WebSocketException, TimeoutError) as exc:
                self._emit(QualityIssueKind.DISCONNECT, f"connect failed: {exc!r}")
                attempt += 1
                await self._backoff(attempt, stop)
                continue
            self.stats.connects += 1
            if self.stats.connects > 1:
                self._on_reconnect()
                self._emit(
                    QualityIssueKind.RECONNECT,
                    f"reconnected (connection #{self.stats.connects})",
                    QualitySeverity.INFO,
                )
            self._delivered = False
            try:
                await self._subscribe()
                await self._serve(stop)
            except (
                OSError,
                TimeoutError,
                websockets.WebSocketException,
                json.JSONDecodeError,
            ) as exc:
                self.stats.disconnects += 1
                self._emit(QualityIssueKind.DISCONNECT, f"connection lost: {exc!r}")
            finally:
                await self._close_bounded(self._conn)
                self._conn = None
            if self._delivered:
                # The connection worked: a later drop is a fresh failure, not the
                # next in a series, so backoff starts again from the minimum.
                attempt = 0
            if not stop.is_set():
                attempt += 1
                await self._backoff(attempt, stop)

    async def _close_bounded(self, conn: WsConnection) -> None:
        """Close, but never wait longer than ``close_timeout``.

        Incoming frames are drained (and discarded) while closing: websockets
        stops reading from the socket once its receive queue is full, and then
        the server's close frame could never be read, so every close of a busy
        stream would run into the timeout. On timeout the transport is aborted
        when the connection exposes one (websockets does) and the connection is
        abandoned either way.
        """
        drain = asyncio.ensure_future(self._drain(conn))
        try:
            await asyncio.wait_for(conn.close(), self._close_timeout)
        except TimeoutError:
            self._emit(
                QualityIssueKind.DISCONNECT,
                f"close did not complete within {self._close_timeout}s; connection abandoned",
            )
            transport = getattr(conn, "transport", None)
            if transport is not None:
                with contextlib.suppress(Exception):
                    transport.abort()
        except Exception:  # noqa: S110 (closing a broken connection may fail; it is discarded)
            pass
        finally:
            drain.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await drain

    @staticmethod
    async def _drain(conn: WsConnection) -> None:
        with contextlib.suppress(Exception):
            while True:
                await conn.recv()

    async def _subscribe(self) -> None:
        assert self._conn is not None
        for i in range(0, len(self.topics), SUBSCRIBE_BATCH):
            batch = self.topics[i : i + SUBSCRIBE_BATCH]
            await self._conn.send(json.dumps({"op": "subscribe", "args": batch}))

    async def _serve(self, stop: asyncio.Event) -> None:
        assert self._conn is not None
        conn = self._conn
        ping_task = asyncio.create_task(self._ping_loop(conn))
        stop_task = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                recv_task: asyncio.Future[Any] = asyncio.ensure_future(conn.recv())
                waiting: set[asyncio.Future[Any]] = {recv_task, stop_task}
                done, _ = await asyncio.wait(
                    waiting,
                    timeout=self._receive_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if recv_task not in done:
                    recv_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await recv_task
                    if stop_task in done:
                        break  # prompt shutdown, not after the receive timeout
                    raise TimeoutError(
                        f"no message for {self._receive_timeout}s (stale connection)"
                    )
                raw = recv_task.result()  # re-raises connection errors
                self._delivered = True
                await self._dispatch(json.loads(raw))
        finally:
            for task in (ping_task, stop_task):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        if op == "subscribe":
            if not msg.get("success", False):
                self.stats.subscribe_failures += 1
                self._emit(
                    QualityIssueKind.API_ERROR,
                    f"subscribe rejected: {msg.get('ret_msg')}",
                    QualitySeverity.CRITICAL,
                )
            return
        if op in ("ping", "pong") or msg.get("ret_msg") == "pong":
            self.stats.pongs += 1
            return
        if "topic" in msg:
            self.stats.messages += 1
            result = self._on_message(msg, self._clock())
            if asyncio.iscoroutine(result):
                await result

    async def _ping_loop(self, conn: WsConnection) -> None:
        while True:
            await self._sleep(self._ping_interval)
            await conn.send(json.dumps({"op": "ping"}))

    async def _backoff(self, attempt: int, stop: asyncio.Event) -> None:
        delay = min(self._max_backoff, 2 ** min(attempt - 1, 10))
        delay *= 0.5 + self._rng.random()  # jitter in [0.5x, 1.5x)
        delay = min(delay, self._max_backoff)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=delay)

    def _emit(
        self,
        kind: QualityIssueKind,
        details: str,
        severity: QualitySeverity = QualitySeverity.WARNING,
    ) -> None:
        self._on_event(
            DataQualityEvent(
                kind=kind,
                severity=severity,
                detected_at=self._clock(),
                details=details[:500],
                stream=self.url,
            )
        )
