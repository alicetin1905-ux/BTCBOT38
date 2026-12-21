"""Event intelligence CLI: ``python -m btcbot.events --db PATH <command>``.

poll     read every enabled source that is due, once
sources  health of the enabled sources
agenda   scheduled events per calendar day in the reporting timezone
assess   event risk of one symbol, now or at a past moment

Output is JSON. It reports risk and restrictions; it cannot propose a trade.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from btcbot.config import load_config
from btcbot.contracts.events import EventReport
from btcbot.core.time import ensure_utc, local_date, to_local, utc_now
from btcbot.events.dedup import build_stories
from btcbot.events.registry import enabled_sources
from btcbot.events.risk import EventRiskEngine, Known
from btcbot.events.service import EventService, SourceHttp
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _known(repo: EventRepository, source_ids: Sequence[str], t: datetime) -> Known:
    return Known(
        reports=repo.reports(t),
        fetches={s: repo.fetches(t, s) for s in source_ids},
        releases=repo.releases(t),
    )


def agenda(
    reports: Sequence[EventReport], t: datetime, first: date, days: int, zone: str
) -> dict[str, list[dict[str, str]]]:
    """Scheduled events known at ``t``, grouped by local calendar day in ``zone``."""
    cfg = load_config().config.events
    wanted = {first + timedelta(days=k) for k in range(days)}
    out: dict[str, list[dict[str, str]]] = {}
    for s in build_stories(reports, t, cfg):
        for start, end in s.windows():
            day = local_date(start, zone)
            if day in wanted:
                whole_day = end - start >= timedelta(hours=23)
                out.setdefault(day.isoformat(), []).append(
                    {
                        "local_time": "time not stated"
                        if whole_day
                        else f"{to_local(start, zone):%H:%M}",
                        "utc": start.isoformat(),
                        "event": s.primary().title,
                        "kind": str(s.macro_kind() or s.category()),
                        "status": s.verification(cfg.min_independent_origins).value,
                    }
                )
    return {d: sorted(v, key=lambda e: e["utc"]) for d, v in sorted(out.items())}


async def _poll(repo: EventRepository) -> list[dict[str, Any]]:
    c = load_config().config
    http = SourceHttp()
    try:
        service = EventService(enabled_sources(c.events), repo, http, c.universe.symbols)
        return [f.model_dump(mode="json") for f in await service.poll()]
    finally:
        await http.aclose()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.events", description=__doc__)
    p.add_argument("--db", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("poll")
    sub.add_parser("sources")
    s = sub.add_parser("agenda")
    s.add_argument("--from", dest="first", help="local date YYYY-MM-DD (default: today)")
    s.add_argument("--days", type=int, default=7)
    s = sub.add_parser("assess")
    s.add_argument("--symbol", default="BTCUSDT")
    s.add_argument("--at", help="ISO-8601 time with offset (default: now)")
    a = p.parse_args(argv)

    c = load_config().config
    zone = c.reporting.timezone
    sources = enabled_sources(c.events)
    specs = [x.spec for x in sources]
    ids = [x.source_id for x in specs]
    engine = EventRiskEngine(c.events, specs)
    conn = connect(a.db)
    try:
        repo = EventRepository(conn)
        now = utc_now()
        if a.cmd == "poll":
            result = asyncio.run(_poll(repo))
            _dump({"enabled": ids, "read": result})
            return 1 if any(not r["ok"] for r in result) else 0
        if a.cmd == "sources":
            _dump([h.model_dump(mode="json") for h in engine.health(_known(repo, ids, now), now)])
        elif a.cmd == "agenda":
            first = date.fromisoformat(a.first) if a.first else local_date(now, zone)
            _dump({"timezone": zone, "days": agenda(repo.reports(now), now, first, a.days, zone)})
        else:
            t = ensure_utc(datetime.fromisoformat(a.at)) if a.at else now
            x = engine.assess(a.symbol, t, _known(repo, ids, t))
            _dump({**x.model_dump(mode="json"), "entries_allowed": x.entries_allowed})
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
