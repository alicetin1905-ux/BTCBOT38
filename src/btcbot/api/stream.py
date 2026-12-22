"""``WS /api/v1/stream``: which sections changed. Never the data itself.

The first message holds the version of every section, later ones only what changed. A client
fetches a section again and replaces it, so a message that arrives twice, late or not at
all can never show a trade twice.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect

from btcbot.api.sections import Sections
from btcbot.core.time import utc_now

LOOK_SECONDS = 1.0
ALIVE_SECONDS = 10.0


def same_origin(ws: WebSocket) -> bool:
    """A page of another site may not listen. Programs send no origin."""
    origin = ws.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == ws.headers.get("host")


class Stream:
    def __init__(self, sections: Sections) -> None:
        self._sections = sections
        self._known: tuple[float, dict[str, str]] | None = None
        self._lock = asyncio.Lock()

    async def _versions(self) -> dict[str, str]:
        """One look at the database per second, however many windows are open."""
        async with self._lock:
            now = asyncio.get_running_loop().time()
            if self._known is None or now - self._known[0] >= LOOK_SECONDS * 0.9:
                self._known = now, await asyncio.to_thread(self._sections.versions)
            return self._known[1]

    async def serve(self, ws: WebSocket) -> None:
        if not same_origin(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        gone = asyncio.create_task(self._until_closed(ws))
        sent: dict[str, str] = {}
        last = 0.0
        loop = asyncio.get_running_loop()
        try:
            while not gone.done():
                found = await self._versions()
                new = {k: v for k, v in found.items() if sent.get(k) != v}
                if new or loop.time() - last >= ALIVE_SECONDS:
                    await ws.send_json(
                        {"type": "versions", "at": utc_now().isoformat(), "versions": new}
                    )
                    sent |= new
                    last = loop.time()
                await asyncio.wait({gone}, timeout=LOOK_SECONDS)
        except (WebSocketDisconnect, RuntimeError):
            pass  # the window was closed while we were sending
        finally:
            gone.cancel()

    @staticmethod
    async def _until_closed(ws: WebSocket) -> None:
        """Anything a client sends is ignored: the stream has no commands."""
        try:
            while True:
                await ws.receive()
        except (WebSocketDisconnect, RuntimeError):
            return
