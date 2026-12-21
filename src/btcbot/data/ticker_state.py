"""Merge Bybit linear ticker ``snapshot`` and ``delta`` messages.

Per Bybit docs: a field absent from a delta has not changed. A delta that
arrives before any snapshot cannot be applied (state would be incomplete).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from btcbot.contracts.market import Ticker
from btcbot.core.time import from_epoch_ms
from btcbot.data.bybit_parse import JSON, ParseError, build_ticker


class MissingSnapshotError(ParseError):
    """A delta arrived for a symbol with no snapshot on this connection.

    The stream cannot recover by itself: a resubscription is needed."""


class TickerState:
    def __init__(self) -> None:
        self._fields: dict[str, dict[str, Any]] = {}

    def apply(self, message: JSON, ingest_ts: datetime) -> Ticker:
        data = message["data"]
        symbol = data.get("symbol")
        if not symbol:
            raise ParseError("ticker message without symbol")
        kind = message.get("type")
        if kind == "snapshot":
            self._fields[symbol] = dict(data)
        elif kind == "delta":
            if symbol not in self._fields:
                raise MissingSnapshotError(f"ticker delta for {symbol} before any snapshot")
            self._fields[symbol].update(data)
        else:
            raise ParseError(f"unknown ticker message type {kind!r}")
        return build_ticker(
            self._fields[symbol], "bybit.ws", from_epoch_ms(int(message["ts"])), ingest_ts
        )

    def reset(self) -> None:
        """Forget all state (required after a reconnect: a fresh snapshot follows)."""
        self._fields.clear()
