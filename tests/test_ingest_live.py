from __future__ import annotations

import asyncio
import copy
import gzip
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest

from btcbot.config import load_config
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle, Instrument, QualityIssueKind, QualitySeverity
from btcbot.core.time import from_epoch_ms, to_epoch_ms
from btcbot.data.ingest import (
    CandleIngestor,
    backfill_archive,
    detect_metadata_changes,
    discover_instruments,
    missing_ranges,
    recover_gaps_rest,
    rest_failure_event,
)
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.data.rest_client import (
    BybitRestClient,
    RestAccessBlockedError,
    RestUnavailableError,
)
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from tests.conftest import ws_pick

T = datetime(2026, 12, 20, tzinfo=UTC)
M5 = timedelta(minutes=5)


def bar(i: int, close: str = "100", source: str = "bybit.archive") -> Candle:
    return Candle.model_validate(
        {
            "symbol": "BTCUSDT",
            "source": source,
            "source_ts": T + (i + 1) * M5,
            "ingest_ts": T,
            "timeframe": "5",
            "open_time": T + i * M5,
            "open": "100",
            "high": "101",
            "low": "99",
            "close": close,
            "volume": "1",
            "turnover": "100",
            "confirmed": True,
        }
    )


@pytest.fixture
def repo() -> MarketRepository:
    return MarketRepository(connect(":memory:"))


# ------------------------------------------------------------------ ingestor
def test_ingest_counts_and_records_events(repo: MarketRepository) -> None:
    ing = CandleIngestor(repo, clock=lambda: T)
    r1 = ing.ingest([bar(0), bar(1), bar(1).model_copy(update={"confirmed": False})])
    assert (r1.inserted, r1.unconfirmed_skipped, r1.events) == (2, 1, [])
    r2 = ing.ingest([bar(1), bar(1, close="100.5")])
    assert (r2.inserted, r2.duplicates, r2.conflicts) == (0, 1, 1)
    assert [e.kind for e in r2.events] == [
        QualityIssueKind.DUPLICATE,
        QualityIssueKind.REVISION_CONFLICT,
    ]
    assert repo.get_candles("BTCUSDT", Timeframe.M5)[1].close == Decimal(100)


def test_gap_against_last_stored_bar(repo: MarketRepository) -> None:
    ing = CandleIngestor(repo, clock=lambda: T)
    ing.ingest([bar(0)])
    r = ing.ingest([bar(4), bar(5)])
    (gap,) = [e for e in r.events if e.kind is QualityIssueKind.GAP]
    assert (gap.window_start, gap.window_end) == (T + M5, T + 3 * M5)
    assert "3 missing" in gap.details
    assert repo.quality_events()[0].kind is QualityIssueKind.GAP


def test_older_backfill_is_not_reported_as_gap(repo: MarketRepository) -> None:
    ing = CandleIngestor(repo, clock=lambda: T)
    ing.ingest([bar(10)])
    assert ing.ingest([bar(3), bar(4)]).events == []


def test_missing_ranges(repo: MarketRepository) -> None:
    repo.upsert_candles([bar(0), bar(1), bar(4)])
    assert missing_ranges(repo, "BTCUSDT", Timeframe.M5, T, T + 6 * M5) == [
        (T + 2 * M5, T + 3 * M5),
        (T + 5 * M5, T + 5 * M5),
    ]


def test_recover_gaps_via_rest(repo: MarketRepository) -> None:
    repo.upsert_candles([bar(0), bar(3)])
    requested: list[tuple[int, int]] = []

    def handler(r: httpx2.Request) -> httpx2.Response:
        q = dict(r.url.params)
        s, e = int(q["start"]), int(q["end"])
        requested.append((s, e))
        rows = [
            [str(t), "100", "101", "99", "100", "1", "100"]
            for t in range(e - e % 300_000, s - 1, -300_000)
            if t >= s
        ]
        return httpx2.Response(
            200,
            json={"retCode": 0, "result": {"list": rows}, "time": to_epoch_ms(T + timedelta(1))},
        )

    async def go() -> Any:
        rest = BybitRestClient(
            "https://api.bybit.com", rate_per_second=1000, transport=httpx2.MockTransport(handler)
        )
        return await recover_gaps_rest(rest, repo, "BTCUSDT", Timeframe.M5, T, T + 4 * M5)

    report = asyncio.run(go())
    assert report.inserted == 2
    assert requested == [(to_epoch_ms(T + M5), to_epoch_ms(T + 3 * M5) - 1)]
    assert missing_ranges(repo, "BTCUSDT", Timeframe.M5, T, T + 4 * M5) == []


@pytest.mark.parametrize("wrong", [2, 4, 1])  # in a page, its oldest, and the oldest of all
def test_one_wrong_candle_of_the_exchange_does_not_stop_the_rest(
    repo: MarketRepository, wrong: int
) -> None:
    """Seen in the history of a real coin. Pages of three, so the paging is part of it."""
    now, asked = T + timedelta(days=30), []

    def handler(r: httpx2.Request) -> httpx2.Response:
        s, e = int(r.url.params["start"]), int(r.url.params["end"])
        asked.append((s, e))
        times = [t for t in range(e - e % 300_000, s - 1, -300_000) if t >= s][:3]
        high = {to_epoch_ms(T + wrong * M5): "99.5"}
        rows = [[str(t), "100", high.get(t, "101"), "99", "100", "1", "100"] for t in times]
        return httpx2.Response(
            200, json={"retCode": 0, "result": {"list": rows}, "time": to_epoch_ms(now)}
        )

    def load() -> Any:
        async def go() -> Any:
            rest = BybitRestClient(
                "https://api.bybit.com",
                rate_per_second=1000,
                transport=httpx2.MockTransport(handler),
            )
            return await recover_gaps_rest(
                rest, repo, "BTCUSDT", Timeframe.M5, T + M5, T + 7 * M5, lambda: now
            )

        return asyncio.run(go())

    assert load().inserted == 5
    hole = T + wrong * M5
    assert missing_ranges(repo, "BTCUSDT", Timeframe.M5, T + M5, T + 7 * M5) == [(hole, hole)]
    found = [e for e in repo.quality_events() if e.kind is QualityIssueKind.INVALID_RECORD]
    assert [(e.window_start, e.severity.value) for e in found] == [(hole, "INFO")]
    assert "99.5" in found[0].details
    asked.clear()
    assert load().inserted == 0  # only the hole is asked again, and that is no error either
    assert len(asked) == 1


def _archive_body(day_start: datetime, base: int) -> bytes:
    header = (
        "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,"
        "homeNotional,foreignNotional,RPI"
    )
    s0 = int(day_start.timestamp())
    rows = [
        f"{s0 + i * 300 + 1}.0,BTCUSDT,Buy,1,{base + i},PlusTick,x,0,1,{base + i},0"
        for i in range(288)
    ]
    return gzip.compress("\n".join([header, *rows]).encode())


def _archive_backfill(
    repo: MarketRepository, files: dict[str, bytes], days: list[date], tfs: list[Timeframe]
) -> tuple[Any, list[str]]:
    requested: list[str] = []

    def handler(r: httpx2.Request) -> httpx2.Response:
        requested.append(r.url.path.rsplit("BTCUSDT", 1)[1])
        for day, body in files.items():
            if r.url.path.endswith(f"{day}.csv.gz"):
                return httpx2.Response(200, content=body)
        return httpx2.Response(404)

    async def go() -> Any:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
            return await backfill_archive(
                http,
                "https://public.bybit.com",
                repo,
                "BTCUSDT",
                days,
                tfs,
                clock=lambda: T + timedelta(days=2),
            )

    return asyncio.run(go()), requested


ALL_TFS = [Timeframe.M5, Timeframe.H1, Timeframe.H4, Timeframe.D1]
D19, D20 = date(2026, 12, 19), date(2026, 12, 20)


def test_backfill_archive_with_missing_previous_day(repo: MarketRepository) -> None:
    files = {"2026-12-20": _archive_body(T, 100)}
    (missing, ok), _ = _archive_backfill(repo, files, [D19, D20], ALL_TFS)
    assert missing.status == "missing" and ok.status == "ok"
    # No price before 12-20 is known, so the first bar's open is undetermined:
    # it is skipped, and so is every higher-timeframe window that contains it.
    assert ok.carry_in_source is None and ok.undetermined_bars == 1
    counts = {tf: len(repo.get_candles("BTCUSDT", tf)) for tf in ALL_TFS}
    assert counts == {Timeframe.M5: 287, Timeframe.H1: 23, Timeframe.H4: 5, Timeframe.D1: 0}
    details = [e.details for e in repo.quality_events() if e.kind is QualityIssueKind.GAP]
    assert any("no archive file" in d for d in details)
    assert any("1 bar(s) skipped" in d for d in details)
    # Re-running the same backfill is idempotent.
    (_, again), _ = _archive_backfill(repo, files, [D19, D20], ALL_TFS)
    assert again.ingest.inserted == 0 and again.ingest.duplicates == 287 + 23 + 5


def test_backfill_archive_carries_last_price_across_days(repo: MarketRepository) -> None:
    files = {
        "2026-12-19": _archive_body(T - timedelta(days=1), 1000),
        "2026-12-20": _archive_body(T, 100),
    }
    (d19, d20), requested = _archive_backfill(repo, files, [D20, D19], ALL_TFS)  # any order
    assert d19.carry_in_source is None  # 12-18 does not exist
    assert d20.carry_in_source == "previous_day_in_run" and d20.undetermined_bars == 0
    first = repo.get_candles("BTCUSDT", Timeframe.M5, T, T + M5)[0]
    assert first.open == Decimal(1000 + 287)  # last trade of 12-19
    (daily,) = repo.get_candles("BTCUSDT", Timeframe.D1, T, T + timedelta(days=1))
    assert (daily.open, daily.low, daily.close) == (Decimal(1287), Decimal(100), Decimal(387))
    assert requested.count("2026-12-20.csv.gz") == 1  # no duplicate download


def test_backfill_archive_carry_in_from_store_or_previous_file(
    repo: MarketRepository,
) -> None:
    files = {
        "2026-12-19": _archive_body(T - timedelta(days=1), 1000),
        "2026-12-20": _archive_body(T, 100),
    }
    # Nothing stored yet: the previous day's file is fetched for its last price.
    (rep,), requested = _archive_backfill(repo, files, [D20], [Timeframe.M5])
    assert rep.carry_in_source == "previous_archive_day"
    assert requested == ["2026-12-19.csv.gz", "2026-12-20.csv.gz"]
    assert repo.get_candles("BTCUSDT", Timeframe.M5, T, T + M5)[0].open == Decimal(1287)
    # The stored bar ending at midnight is used when present (no extra download).
    _archive_backfill(repo, files, [D19], [Timeframe.M5])
    (rep,), requested = _archive_backfill(repo, files, [D20], [Timeframe.M5])
    assert rep.carry_in_source == "stored_bar"
    assert requested == ["2026-12-20.csv.gz"]


def test_metadata_change_detection(rest_docs: dict[str, Any]) -> None:
    from btcbot.data.bybit_parse import parse_instrument

    item = rest_docs["instruments_linear"]["result"]["list"][0]
    old = parse_instrument(item, T)
    assert old is not None
    halted = Instrument.model_validate({**old.model_dump(), "status": "Closed", "tick_size": "0.5"})
    (event,) = detect_metadata_changes({"BTCUSDT": old}, [halted], T)
    assert event.severity is QualitySeverity.CRITICAL
    assert "tick_size" in event.details and "status" in event.details
    assert detect_metadata_changes({"BTCUSDT": old}, [old], T) == []


def test_discovery_stores_what_it_can_read_and_says_what_not(
    repo: MarketRepository, rest_docs: dict[str, Any]
) -> None:
    from btcbot.data.bybit_parse import parse_instrument

    good = parse_instrument(rest_docs["instruments_linear"]["result"]["list"][0], T)

    class Rest:
        async def instruments(self, unreadable: list[str]) -> list[Any]:
            unreadable.append("\u5e01USDT: ParseError: the name")
            return [good]

    rep = asyncio.run(discover_instruments(Rest(), repo, lambda: T))  # type: ignore[arg-type]
    assert (rep.total, len(rep.unreadable)) == (1, 1)
    assert list(repo.latest_instruments()) == ["BTCUSDT"]
    (event,) = repo.quality_events()
    assert (event.kind, event.severity) == (
        QualityIssueKind.INVALID_RECORD,
        QualitySeverity.INFO,  # no warning on the dashboard: such a contract is never traded
    )
    assert "\u5e01USDT" in event.details


# ---------------------------------------------------------------- live service
def live(repo: MarketRepository, now: list[datetime]) -> LiveMarketData:
    cfg = load_config().config.data
    topics = build_topics(["ETHUSDT"], [Timeframe.M5], orderbook_depth=50)
    return LiveMarketData(cfg, repo, topics, clock=lambda: now[0])


def test_topics() -> None:
    assert build_topics(["BTCUSDT"], [Timeframe.M5, Timeframe.H1], 50) == [
        "tickers.BTCUSDT",
        "kline.5.BTCUSDT",
        "kline.60.BTCUSDT",
        "orderbook.50.BTCUSDT",
        "publicTrade.BTCUSDT",
    ]


def test_silent_liquidation_stream_does_not_block_entries(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    topics = build_topics(["ETHUSDT"], [], None, trades=False, liquidations=True)
    assert topics == ["tickers.ETHUSDT", "allLiquidation.ETHUSDT"]
    svc = LiveMarketData(load_config().config.data, repo, topics, clock=lambda: now[0])
    assert not svc.entries_allowed()[0]
    svc.handle(ws_pick(ws_recorded, "tickers", "snapshot")[0], now[0])
    assert svc.entries_allowed() == (True, []) and svc.record_staleness() == []


def test_live_routing_with_recorded_messages(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    svc = live(repo, now)
    assert svc.entries_allowed()[0] is False  # nothing received yet: fail closed
    for m in ws_recorded:
        if "topic" in m and not m["topic"].startswith("kline.1."):
            svc.handle(m, now[0])
    assert svc.stats.parse_errors == 0
    assert svc.latest_ticker["ETHUSDT"].last_price > 0
    assert ("ETHUSDT", Timeframe.M5) in svc.forming  # recorded bar was still forming
    assert (
        svc.last_book_snapshot["ETHUSDT"].bids[0].price
        < svc.last_book_snapshot["ETHUSDT"].asks[0].price
    )
    allowed, stale = svc.entries_allowed()
    assert allowed and stale == []
    now[0] += timedelta(seconds=11)  # order book limit is 10 s
    allowed, stale = svc.entries_allowed()
    assert not allowed and stale == ["orderbook.50.ETHUSDT"]
    assert [e.kind for e in svc.record_staleness()] == [QualityIssueKind.STALE]


def test_live_persists_only_confirmed_bars(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    svc = live(repo, now)
    msg = copy.deepcopy(ws_pick(ws_recorded, "kline.5.")[0])
    svc.handle(msg, now[0])
    assert repo.count("candles") == 0
    msg["data"][0]["confirm"] = True
    msg["ts"] += 1
    svc.handle(msg, now[0])
    assert repo.count("candles") == 1 and svc.stats.confirmed_bars_stored == 1
    assert ("ETHUSDT", Timeframe.M5) not in svc.forming


def test_live_drops_out_of_order_and_malformed(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    svc = live(repo, now)
    snap = ws_pick(ws_recorded, "tickers", "snapshot")[0]
    svc.handle(snap, now[0])
    older = copy.deepcopy(ws_pick(ws_recorded, "tickers", "delta")[0])
    older["ts"] = snap["ts"] - 1000
    svc.handle(older, now[0])
    assert svc.stats.out_of_order == 1
    bad = copy.deepcopy(ws_pick(ws_recorded, "publicTrade")[0])
    bad["data"][0]["p"] = "-5"
    svc.handle(bad, now[0])
    assert svc.stats.parse_errors == 1
    kinds = {e.kind for e in repo.quality_events()}
    assert {QualityIssueKind.OUT_OF_ORDER, QualityIssueKind.INVALID_RECORD} <= kinds


def test_reconnect_clears_snapshot_dependent_state(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    svc = live(repo, now)
    svc.handle(ws_pick(ws_recorded, "tickers", "snapshot")[0], now[0])
    svc.handle(ws_pick(ws_recorded, "orderbook", "snapshot")[0], now[0])
    svc._on_reconnect()
    assert svc.last_book_snapshot == {}
    resyncs: list[int] = []
    svc.ws.force_reconnect = lambda: resyncs.append(1)  # type: ignore[method-assign]
    for delta in ws_pick(ws_recorded, "tickers", "delta"):  # deltas without a snapshot
        svc.handle(delta, now[0])
    assert svc.stats.parse_errors == 2
    # The stream cannot heal by itself: one resubscription is requested per connection.
    assert resyncs == [1] and svc.stats.resyncs_requested == 1


def test_reconnect_resets_message_ordering(
    repo: MarketRepository, ws_recorded: list[dict[str, Any]]
) -> None:
    """A new connection's snapshot may carry an older exchange timestamp than the
    last message of the previous connection. It must still be accepted."""
    now = [datetime(2026, 12, 21, 15, tzinfo=UTC)]
    svc = live(repo, now)
    snapshot = ws_pick(ws_recorded, "tickers", "snapshot")[0]
    delta = ws_pick(ws_recorded, "tickers", "delta")[0]
    svc.handle(snapshot, now[0])
    svc.handle({**delta, "ts": int(snapshot["ts"]) + 10_000}, now[0])
    svc._on_reconnect()
    svc.handle({**snapshot, "ts": int(snapshot["ts"]) + 5_000}, now[0])
    svc.handle({**delta, "ts": int(snapshot["ts"]) + 6_000}, now[0])
    assert svc.stats.out_of_order == 0 and svc.stats.parse_errors == 0
    assert svc.latest_ticker["ETHUSDT"].source_ts == from_epoch_ms(int(snapshot["ts"]) + 6_000)


def test_ts_helpers_are_consistent() -> None:
    assert from_epoch_ms(to_epoch_ms(T)) == T


def test_rest_failures_map_to_quality_events() -> None:
    blocked = rest_failure_event(
        RestAccessBlockedError("geo_block", "blocked"), "discover", clock=lambda: T
    )
    assert blocked.kind is QualityIssueKind.ACCESS_BLOCKED
    assert blocked.severity is QualitySeverity.CRITICAL
    assert blocked.stream == "bybit.rest"
    assert blocked.detected_at == T
    assert "discover" in blocked.details
    other = rest_failure_event(RestUnavailableError("timeout"), "backfill-rest", symbol="BTCUSDT")
    assert other.kind is QualityIssueKind.API_ERROR
    assert other.severity is QualitySeverity.WARNING
    assert other.symbol == "BTCUSDT"


def test_cli_records_rest_access_block(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, rest_docs: dict[str, Any], capsys: Any
) -> None:
    import btcbot.data.__main__ as cli

    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(403, text=rest_docs["geo_block_403_body"])

    def fake_rest(cfg: Any) -> BybitRestClient:
        return BybitRestClient("https://api.bybit.com", transport=httpx2.MockTransport(handler))

    monkeypatch.setattr(cli, "_rest", fake_rest)
    db = tmp_path / "cli.sqlite"
    assert cli.main(["--db", str(db), "discover"]) == 2
    assert len(calls) == 1  # 403 is never retried
    assert '"ok": false' in capsys.readouterr().out
    events = MarketRepository(connect(db)).quality_events(5)
    assert [e.kind for e in events] == [QualityIssueKind.ACCESS_BLOCKED]
    assert events[0].severity is QualitySeverity.CRITICAL
