"""Follow the market: ``python -m btcbot.orchestrator [--db PATH] [--seconds N]``.

Stores candles, the last market state, one measurement per coin per minute, news and
calendars, and what every strategy says about every coin after each 5M close. A signal of an
approved strategy goes to the committee, the supervisor and the Risk Engine, and only then to
the simulated account. PAPER ONLY: there are no real orders. Stop with Ctrl-C.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
from pathlib import Path
from typing import IO

from btcbot.config import load_config
from btcbot.core.logs import setup
from btcbot.orchestrator.desk import run
from btcbot.storage.db import connect

log = logging.getLogger("btcbot.desk")


def only_one(db: str) -> IO[str]:
    """Two market processes on one database would both trade on the same account. The system
    frees the lock when this process ends, however it ends."""
    lock = Path(f"{db}.lock").open("a")  # noqa: SIM115 - held as long as the process lives
    try:
        import fcntl
    except ImportError:  # Windows
        return lock
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise SystemExit("the market process already runs on this database") from None
    return lock


async def _main(db: str, symbols: list[str] | None, seconds: float | None) -> dict[str, object]:
    cfg = load_config().config
    chosen = symbols or list(cfg.universe.symbols)
    unknown = set(chosen) - set(cfg.universe.symbols)
    if unknown:
        raise SystemExit(f"not in the configured universe: {', '.join(sorted(unknown))}")
    stop, loop = asyncio.Event(), asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(s, stop.set)
    if seconds is not None:
        loop.call_later(seconds, stop.set)
    conn = connect(db)
    try:
        log.info("following the market", extra={"coins": len(chosen), "mode": "paper"})
        return dict(await run(cfg, conn, db, chosen, stop))
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.orchestrator", description=__doc__)
    p.add_argument("--db", help="default: the configured database")
    p.add_argument("--symbols", help="comma separated; default: the whole universe")
    p.add_argument("--seconds", type=float, help="stop after this time (for a check)")
    a = p.parse_args(argv)
    setup()
    db = a.db or load_config().config.data.db_path
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    lock = only_one(db)
    result = asyncio.run(_main(db, a.symbols.split(",") if a.symbols else None, a.seconds))
    lock.close()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
