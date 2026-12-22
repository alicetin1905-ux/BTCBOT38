"""Health of the system: ``python -m btcbot.watchdog [--db PATH] [--integrity | --alive]``.

Exit code 0 only when every check that a new position needs is fine. With ``--alive``: only
whether the market process runs, for a supervisor that restarts it.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from pathlib import Path

from btcbot.config import load_config
from btcbot.contracts.operations import CheckState
from btcbot.core.time import utc_now
from btcbot.storage.db import connect_read_only
from btcbot.watchdog.checks import Watchdog, examine


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.watchdog", description=__doc__)
    p.add_argument("--db", type=Path)
    p.add_argument("--integrity", action="store_true", help="also read the whole file (slow)")
    p.add_argument("--alive", action="store_true", help="only: does the market process run?")
    a = p.parse_args(argv)
    cfg = load_config().config
    db = a.db or Path(cfg.data.db_path)
    if not db.is_file():
        print(f"no database at {db}", file=sys.stderr)
        return 1
    with closing(connect_read_only(db)) as conn:
        if a.alive:
            state, detail = Watchdog(conn, cfg, utc_now()).application()
            print(detail)
            return 0 if state is CheckState.OK else 1
        h = examine(conn, cfg, utc_now())
        whole = "not checked"
        if a.integrity:
            whole = conn.execute("PRAGMA integrity_check").fetchone()[0]
    body = h.model_dump(mode="json") | {
        "state": h.state.value,
        "entries_allowed": h.entries_allowed,
        "file_integrity": whole,
    }
    print(json.dumps(body, indent=2))
    return 0 if h.entries_allowed and whole in ("ok", "not checked") else 1


if __name__ == "__main__":
    sys.exit(main())
