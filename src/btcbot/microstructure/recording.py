"""Recording and replay of raw order-flow messages.

The only source of historical microstructure is a recording like this: raw
messages with their arrival times, gzip JSON lines. Replay sends them through
the same live service and engine, so a replayed assessment is computed exactly
like a live one. A moment that was not recorded gives DATA_UNAVAILABLE.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Self, TextIO

from btcbot.config.models import DataConfig, MicrostructureConfig
from btcbot.core.time import from_epoch_ms
from btcbot.data.live import LiveMarketData
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository

FORMAT = "btcbot-microstructure"
VERSION = 1
RECORDED_KINDS = ("orderbook", "publicTrade", "allLiquidation")
_EPOCH = from_epoch_ms(0)
_US = timedelta(microseconds=1)


class RecordingError(ValueError):
    """Not a usable recording."""


class Recorder:
    """A ``Tap`` for ``LiveMarketData``. Never overwrites an existing file."""

    def __init__(self, path: Path, topics: Sequence[str]) -> None:
        self._file: TextIO = gzip.open(  # noqa: SIM115 (open for the whole run; see close)
            path, "xt", encoding="utf-8", compresslevel=5
        )
        self.messages = 0
        kept = [t for t in topics if t.split(".", 1)[0] in RECORDED_KINDS]
        self._write({"format": FORMAT, "version": VERSION, "topics": kept})

    def _write(self, row: dict[str, Any]) -> None:
        self._file.write(json.dumps(row, separators=(",", ":")) + "\n")

    def __call__(self, msg: dict[str, Any] | None, at: datetime) -> None:
        if msg is None:
            self._write({"rx": (at - _EPOCH) // _US, "e": "reconnect"})
        elif str(msg.get("topic", "")).split(".", 1)[0] in RECORDED_KINDS:
            self._write({"rx": (at - _EPOCH) // _US, "m": msg})
            self.messages += 1

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def read(path: Path) -> tuple[list[str], Iterator[tuple[datetime, dict[str, Any] | None]]]:
    """Header topics and the (arrival time, message) rows. A file cut off by a
    crash yields everything up to the cut."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            head = json.loads(f.readline())
        known = head.get("format") == FORMAT and head.get("version") == VERSION
    except (OSError, EOFError, zlib.error, ValueError, AttributeError) as exc:
        raise RecordingError(f"{path} is not a recording: {exc}") from exc
    if not known:
        raise RecordingError(f"{path} is not a version {VERSION} {FORMAT} file")

    def rows() -> Iterator[tuple[datetime, dict[str, Any] | None]]:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            f.readline()
            while True:
                try:
                    line = f.readline()
                    if not line:
                        return
                    row = json.loads(line)
                except (EOFError, zlib.error, json.JSONDecodeError):
                    return  # truncated tail
                yield _EPOCH + row["rx"] * _US, row.get("m")

    return list(head["topics"]), rows()


class Replay:
    """Feeds a recording through the live code path, on the recorded clock."""

    def __init__(self, path: Path, micro: MicrostructureConfig, data: DataConfig) -> None:
        topics, self._rows = read(path)
        if not topics:
            raise RecordingError(f"{path} contains no order-flow topics")
        prefix = "allLiquidation."
        self.engine = MicrostructureEngine(
            micro, data, [t.removeprefix(prefix) for t in topics if t.startswith(prefix)]
        )
        self.now: datetime | None = None
        self._pending: tuple[datetime, dict[str, Any] | None] | None = None
        self._conn: sqlite3.Connection = connect(":memory:")
        self.live = LiveMarketData(
            data,
            MarketRepository(self._conn),
            topics,
            clock=lambda: self.now or _EPOCH,
            observer=self.engine,
        )

    def close(self) -> None:
        self._conn.close()

    def _next(self) -> tuple[datetime, dict[str, Any] | None] | None:
        if self._pending is None:
            self._pending = next(self._rows, None)
        return self._pending

    def advance(self, t: datetime) -> bool:
        """Apply everything received up to and including ``t``.
        Returns False when the recording has ended before ``t``."""
        while (row := self._next()) is not None and row[0] <= t:
            self._pending = None
            self.now, msg = row
            if msg is None:
                self.live.reset_connection_state()
            else:
                self.live.handle(msg, self.now)
        return self._pending is not None

    def step(self) -> datetime | None:
        """Apply the next row; its arrival time, or None at the end."""
        row = self._next()
        if row is not None:
            self.advance(row[0])
            return row[0]
        return None


def replay_at[T](
    path: Path,
    micro: MicrostructureConfig,
    data: DataConfig,
    times: Sequence[datetime],
    ask: Callable[[MicrostructureEngine, datetime], T],
) -> list[T]:
    """Evaluate ``ask`` at each time using only what had been received by then."""
    if list(times) != sorted(times):
        raise ValueError("times must be ascending")
    with closing(Replay(path, micro, data)) as rp:
        out = []
        for t in times:
            rp.advance(t)
            out.append(ask(rp.engine, t))
        return out
