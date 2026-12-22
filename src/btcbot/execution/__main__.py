"""Paper account from the command line. PAPER ONLY.

python -m btcbot.execution open       # once: a new simulated account
python -m btcbot.execution status     # balance, day, positions and pending entries
python -m btcbot.execution history ID # every state change of one trade, with reasons
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from btcbot.config import load_config
from btcbot.contracts.paper import AccountKind
from btcbot.core.time import utc_now
from btcbot.execution import report
from btcbot.execution.engine import ExecutionError, PaperEngine
from btcbot.storage.db import connect
from btcbot.storage.paper_repo import PaperRepository


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="btcbot.execution", description=report.NOTE)
    parser.add_argument("--db", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("open", help="open the simulated account (once)")
    sub.add_parser("status")
    sub.add_parser("history").add_argument("id")
    a = parser.parse_args(argv)
    cfg = load_config().config
    db = a.db or Path(cfg.data.db_path)
    if a.command != "open" and not db.is_file():
        print(f"no database at {db}", file=sys.stderr)
        return 1
    conn = connect(db)
    try:
        if a.command == "open":
            PaperEngine.open_account(conn, cfg, AccountKind.PAPER, utc_now())
        elif a.command == "history":
            _dump([t.model_dump(mode="json") for t in PaperRepository(conn).transitions(a.id)])
            return 0
        _dump(report.account(conn, cfg) | {"positions": report.positions(conn)})
        return 0
    except ExecutionError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
