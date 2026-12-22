"""What a result depends on: code, data and settings. The same identity, the same result."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import btcbot
from btcbot.core.time import to_epoch_ms

_ROOT = Path(btcbot.__file__).resolve().parent
#: Packages that decide which signals exist. The rest only decides what becomes of them.
SIGNAL_CODE = (
    "contracts",
    "quant",
    "regime",
    "btc_influence",
    "microstructure",
    "events",
    "strategies",
)


def sha(x: Any) -> str:
    text = json.dumps(x, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


@lru_cache
def code_digest(packages: Sequence[str] = ()) -> str:
    """Hash of the source files: a version number alone does not change with every edit."""
    roots = [_ROOT / p for p in packages] if packages else [_ROOT]
    h = hashlib.sha256()
    for f in sorted(f for r in roots for f in r.rglob("*") if f.suffix in (".py", ".sql")):
        h.update(f.relative_to(_ROOT).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def data_digest(
    conn: sqlite3.Connection,
    symbols: Iterable[str],
    timeframes: Iterable[str],
    start: datetime,
    end: datetime,
) -> str:
    """Hash of every stored bar (all sources) that opens in the period, and of its funding."""
    h, window = hashlib.sha256(), (to_epoch_ms(start), to_epoch_ms(end))
    for symbol in sorted(set(symbols)):
        for tf in sorted(set(timeframes)):
            rows = conn.execute(
                "SELECT source, open_time_ms, open, high, low, close, volume FROM candles"
                " WHERE symbol=? AND timeframe=? AND open_time_ms>=? AND open_time_ms<?"
                " ORDER BY source, open_time_ms",
                (symbol, tf, *window),
            )
            h.update(f"{symbol} {tf}".encode())
            for row in rows:
                h.update("|".join(map(str, row)).encode())
        rates = conn.execute(
            "SELECT funding_time_ms, funding_rate FROM funding_rates"
            " WHERE symbol=? AND funding_time_ms>=? AND funding_time_ms<? ORDER BY 1",
            (symbol, *window),
        )
        for row in rates:
            h.update("|".join(map(str, row)).encode())
    return h.hexdigest()
