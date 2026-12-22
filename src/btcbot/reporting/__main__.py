"""Reports: ``python -m btcbot.reporting [--db PATH] <command>``.

due                              make every finished period that has no report yet
make {daily|weekly|monthly} [--day YYYY-MM-DD]   one period; the running one is not final
list                             what is stored
export ID --to FOLDER            one report as HTML and JSON
audit                            check the risk rules again on everything that happened

Periods are calendar days, ISO weeks and months in the configured timezone (Brussels).
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

from btcbot.config import load_config
from btcbot.contracts.operations import PeriodKind, PeriodReport
from btcbot.core.time import local_date, utc_now
from btcbot.reporting.audit import audit
from btcbot.reporting.make import due, make
from btcbot.reporting.periods import period_of
from btcbot.reporting.render import html
from btcbot.storage.db import connect
from btcbot.storage.live_repo import LiveRepository


def export(r: PeriodReport, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{r.kind.value.lower()}-{r.label}" + ("" if r.final else f"-{r.report_id[:8]}")
    page, data = folder / f"{name}.html", folder / f"{name}.json"
    page.write_text(html(r), encoding="utf-8")
    data.write_text(r.model_dump_json(indent=2), encoding="utf-8")
    return [page, data]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m btcbot.reporting",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("due")
    sub.add_parser("list")
    sub.add_parser("audit")
    m = sub.add_parser("make")
    m.add_argument("kind", choices=[k.value.lower() for k in PeriodKind])
    m.add_argument("--day", type=date.fromisoformat, help="a local day in the period")
    m.add_argument("--to", type=Path, help="also write HTML and JSON here")
    e = sub.add_parser("export")
    e.add_argument("id")
    e.add_argument("--to", type=Path, required=True)
    a = p.parse_args(argv)

    cfg, now = load_config().config, utc_now()
    db, zone = a.db or Path(cfg.data.db_path), cfg.reporting.timezone
    if not db.is_file():
        print(f"no database at {db}", file=sys.stderr)
        return 1
    with closing(connect(db)) as conn:
        live = LiveRepository(conn)
        if a.command == "list":
            print(json.dumps(live.reports(), indent=2))
            return 0
        if a.command == "audit":
            found = audit(conn, cfg)
            rows = [
                {"rule": f.rule, "state": f.state, "checked": f.checked, "broken": f.broken}
                for f in found
            ]
            print(json.dumps(rows, indent=2))
            return 1 if any(f.broken for f in found) else 0
        if a.command == "due":
            made = [make(conn, cfg, x, now) for x in due(conn, cfg, now)]
            print(json.dumps([f"{r.kind.value} {r.label}" for r in made]))
            return 0
        if a.command == "make":
            period = period_of(PeriodKind(a.kind.upper()), a.day or local_date(now, zone), zone)
            if period.start > now:
                print(f"{period.label} has not started", file=sys.stderr)
                return 1
            report: PeriodReport | None = make(conn, cfg, period, now)
        else:
            report = live.report(a.id)
        if report is None:
            print(f"no report {a.id}", file=sys.stderr)
            return 1
        files = [str(f) for f in export(report, a.to)] if a.to else []
        states = {s.key: s.state.value for s in report.sections}
        print(json.dumps({"id": report.report_id, "period": report.label, "final": report.final,
                          "sections": states, "files": files}, indent=2))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
