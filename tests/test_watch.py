"""Watching strategies on live prices without trades: what is judged, kept and calculated."""

from __future__ import annotations

import asyncio
import random
import shutil
import sqlite3
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.backtest import watch
from btcbot.backtest.market import Tape
from btcbot.backtest.signals import Found, Idea
from btcbot.backtest.simulate import simulate
from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import FundingRate
from btcbot.contracts.watching import WatchedSignal, WatchPeriod
from btcbot.data.resample import resample
from btcbot.orchestrator import desk as desks
from btcbot.orchestrator.desk import Upkeep, Watcher
from btcbot.storage.db import connect
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.strategies.catalog import STRATEGIES
from tests.backtest_helpers import DAY, ETH, FLAT, M5, UP, Row, idea
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

BTC, SOL = "BTCUSDT", "SOLUSDT"
HOUR = timedelta(hours=1)
START = datetime.fromisoformat("2026-06-10T12:00:00+00:00")
LAST = START + 3 * DAY  # the newest candle closes here
FREE: dict[str, Any] = {
    "costs": {"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0},
    "backtest": {"spread_bps": 0, "impact_coefficient": 0},
    "paper": {"funding_reserve_pct": 0},
    "universe": {"symbols": (BTC, ETH)},
}
CFG = cfg(**FREE)
FRAMES = (Timeframe.M15, Timeframe.M30, Timeframe.H1, Timeframe.H4)


def changed(**sections: Any) -> AppConfig:
    raw = CFG.model_dump()
    for k, v in sections.items():
        raw[k] |= v
    return AppConfig.model_validate(raw)


def walk(seed: int, n: int) -> list[Row]:
    """A wandering price, so that the real strategies have something to say."""
    r, price, drift, out = random.Random(seed), 100.0, 0.0, []
    for i in range(n):
        if i % 400 == 0:
            drift = r.choice((-1, 1)) * 0.0004
        close = price * (1 + drift + r.gauss(0, 0.002))
        high, low = max(price, close) * 1.0008, min(price, close) * 0.9992
        out.append((round(price, 2), round(high, 2), round(low, 2), round(close, 2)))
        price = close
    return out


def fill(
    db: Path,
    rows: Mapping[str, Mapping[datetime, Sequence[Row]]] | None = None,
    moving: bool = False,
    days: int = 17,
) -> None:
    """Candles of both coins in every timeframe, until ``LAST``."""
    first = LAST - days * DAY
    with closing(connect(str(db))) as conn:
        repo = MarketRepository(conn)
        for k, s in enumerate((BTC, ETH)):
            special = {
                t + i * M5: r
                for t, some in (rows or {}).get(s, {}).items()
                for i, r in enumerate(some)
            }
            path = walk(k + 7, days * 288) if moving else [FLAT] * (days * 288)
            bars = [
                candle(i, *special.get(first + i * M5, r), "1000.5" if i % 2 else "1000.4",
                       start=first).model_copy(update={"symbol": s})
                for i, r in enumerate(path)
            ]  # fmt: skip
            repo.upsert_candles(bars)
            for tf in FRAMES:
                repo.upsert_candles(resample(bars, tf, LAST, LAST))


@pytest.fixture(scope="module")
def quiet(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("quiet") / "watch.sqlite"
    fill(path, {ETH: {START + 2 * HOUR: UP}})
    return path


@pytest.fixture(scope="module")
def lively(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("lively") / "watch.sqlite"
    fill(path, moving=True, days=33)
    return path


def copy(source: Path, to: Path) -> Path:
    """The last connection to ``source`` is closed, so its file is complete."""
    shutil.copy(source, to)
    return to


@pytest.fixture
def db(quiet: Path, tmp_path: Path) -> Path:
    return copy(quiet, tmp_path / "watch.sqlite")


@pytest.fixture
def conn(db: Path) -> Iterator[sqlite3.Connection]:
    c = connect(str(db))
    yield c
    c.close()


Say = Callable[[datetime], list[Idea]]


def says(monkeypatch: pytest.MonkeyPatch, *ideas: Idea) -> None:
    """The strategies say exactly this. The candles and all bookkeeping stay real."""

    def scan(
        found: Any, c: Any, who: Mapping[str, Any], symbols: Sequence[str], a: datetime, b: datetime
    ) -> Found:
        out = Found({k: [] for k in who}, evaluations=len(symbols))
        for x in ideas:
            if x.signal.symbol in symbols and a < x.signal.as_of <= b:
                out.ideas[x.signal.strategy_id].append(x)
        return out

    monkeypatch.setattr(watch, "scan", scan)
    monkeypatch.setattr(watch, "analyses", lambda *_: {})


def keep(repo: WatchRepository, pieces: Sequence[watch.Piece]) -> None:
    by_id = {w.watch_id: w for w in repo.newest().values()}
    for period, signals in pieces:
        repo.add_period(by_id[period.watch_id], period, signals)


def follow(conn: sqlite3.Connection, db: Path, now: datetime, c: AppConfig = CFG) -> int:
    repo, n = WatchRepository(conn), 0
    while pieces := watch.judge(str(db), c, now):
        keep(repo, pieces)
        n += 1
    return n


def until(conn: sqlite3.Connection) -> datetime | None:
    repo = WatchRepository(conn)
    (found,) = {repo.judged_until(w) for w in repo.newest().values()}
    return found


# ------------------------------------------------------------ what is followed
def test_the_two_strategies_the_owner_asked_for_are_followed_with_all_coins() -> None:
    real = load_config().config
    found = watch.wanted(real, START)
    assert [(w.strategy_id, w.strategy_version) for w in found] == [
        ("drift", "1.0.0"), ("chandelier", "1.0.0"),
    ]  # fmt: skip
    assert all(w.symbols == tuple(real.universe.symbols) for w in found)


def test_a_watch_starts_once_and_goes_on_after_a_restart(conn: sqlite3.Connection) -> None:
    repo = WatchRepository(conn)
    assert len(watch.register(repo, CFG, START)) == 2
    assert watch.register(repo, CFG, START + DAY) == []
    assert {w.started_at for w in repo.newest().values()} == {START}


@pytest.mark.parametrize(
    "change",
    [
        {"risk": {"max_margin_per_trade_pct": Decimal(10)}},
        {"costs": {"taker_fee_pct": Decimal("0.02")}},
        {"universe": {"symbols": (BTC, ETH, SOL)}},
        {"backtest": {"spread_bps": Decimal(2)}},
    ],
)
def test_other_rules_are_another_watch(conn: sqlite3.Connection, change: dict[str, Any]) -> None:
    repo = WatchRepository(conn)
    old = watch.register(repo, CFG, START)
    new = watch.register(repo, changed(**change), START + DAY)
    assert len(new) == 2
    assert {w.started_at for w in repo.newest().values()} == {START + DAY}
    assert conn.execute("SELECT COUNT(*) FROM watches").fetchone()[0] == 4  # the old ones stay
    assert not {w.watch_id for w in old} & {w.watch_id for w in new}


def test_a_changed_strategy_is_another_watch_and_leaves_the_other_alone(
    conn: sqlite3.Connection,
) -> None:
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    raw = CFG.model_dump()
    raw["strategies"]["chandelier"]["zlsma_bars"] = 50
    (new,) = watch.register(repo, AppConfig.model_validate(raw), START + DAY)
    assert new.strategy_id == "chandelier"


def test_settings_that_change_no_result_do_not_start_again(conn: sqlite3.Connection) -> None:
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    c = changed(desk={"scan_jobs": 1}, watch={"minutes": 30})
    assert watch.register(repo, c, START + DAY) == []


def test_a_strategy_that_is_no_longer_asked_for_stops(conn: sqlite3.Connection, db: Path) -> None:
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    c = changed(watch={"strategies": ("drift",)})
    assert list(watch.current(repo, c, START + DAY)) == ["drift"]
    none = changed(watch={"strategies": ()})
    assert watch.judge(str(db), none, START + DAY) == []
    assert watch.measure(str(db), none, START + DAY) == []


def test_an_unknown_strategy_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown strategy: tarot"):
        watch.wanted(changed(watch={"strategies": ("tarot",)}), START)


# --------------------------------------------------------------- which closes
def test_every_close_after_the_start_is_judged_once_and_by_day(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, first = idea(at=START, strategy="drift"), idea(at=START + M5, strategy="drift")
    says(monkeypatch, before, first, idea(at=LAST, strategy="drift"))
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    assert watch.judge(str(db), CFG, START) == []  # nothing has closed since
    assert follow(conn, db, START + 7 * HOUR) == 1
    assert follow(conn, db, LAST) == 4
    w = repo.newest()["drift"]
    ends = [(p.start, p.end) for p in repo.periods(w.watch_id)]
    assert ends[0] == (START, START + 7 * HOUR)
    assert ends[1][1] == START + 12 * HOUR  # midnight
    assert ends[-1][1] == LAST
    assert [x.signal.as_of for x in repo.signals(w.watch_id)] == [START + M5, LAST]
    assert repo.signals(repo.newest()["chandelier"].watch_id) == []


def test_the_history_before_a_close_depends_only_on_its_day(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else a restart, or a slow hour, would give a little other average of 60 days."""
    says(monkeypatch)
    asked = []

    def analyses(repo: Any, c: Any, symbols: Any, a: datetime, b: datetime, *_: Any) -> Any:
        asked.append((a, b))
        return {}

    monkeypatch.setattr(watch, "analyses", analyses)
    watch.register(WatchRepository(conn), CFG, START)
    for hours in (1, 5, 12, 13):
        follow(conn, db, START + hours * HOUR)
    midnight, days = START + 12 * HOUR, timedelta(days=CFG.backtest.context_days)
    assert {a for a, b in asked if b <= midnight} == {midnight - DAY - days}
    assert {a for a, b in asked if b > midnight} == {midnight - days}


def test_the_real_strategies_say_the_same_in_parts_and_at_once(
    tmp_path: Path, lively: Path
) -> None:
    said, end = [], START + 11 * HOUR
    for cuts in ((end,), (START + 5 * M5, end)):
        path = copy(lively, tmp_path / f"{len(cuts)}.sqlite")
        with closing(connect(str(path))) as conn:
            repo = WatchRepository(conn)
            watch.register(repo, CFG, START)
            for now in cuts:
                follow(conn, path, now)
            said.append({k: repo.signals(w.watch_id) for k, w in repo.newest().items()})
    assert said[0] == said[1]
    assert sum(len(x) for x in said[0].values()) > 0


def test_a_later_candle_does_not_change_what_was_said(tmp_path: Path, lively: Path) -> None:
    """The same moment, judged with and without the candles after it."""
    said = []
    for cut in (False, True):
        path = copy(lively, tmp_path / f"{cut}.sqlite")
        now = START + 11 * HOUR
        with closing(connect(str(path))) as conn:
            if cut:
                ms = int(now.timestamp()) * 1000
                for tf in (Timeframe.M5, *FRAMES):
                    step = int(tf.duration.total_seconds()) * 1000
                    conn.execute("DELETE FROM candles WHERE timeframe=? AND open_time_ms + ? > ?",
                                 (tf.value, step, ms))  # fmt: skip
            watch.register(WatchRepository(conn), CFG, START)
            said.append(watch.judge(str(path), CFG, now))
    assert said[0] == said[1]


# -------------------------------------------------------------- missing candles
def cut(conn: sqlite3.Connection, symbol: str, tf: Timeframe, at: datetime) -> list[Any]:
    where = (symbol, tf.value, int(at.timestamp()) * 1000)
    sql = "FROM candles WHERE symbol=? AND timeframe=? AND open_time_ms=?"
    rows = [tuple(r) for r in conn.execute(f"SELECT * {sql}", where)]
    assert rows
    conn.execute(f"DELETE {sql}", where)
    return rows


@pytest.mark.parametrize("tf", [Timeframe.M5, Timeframe.H1, Timeframe.H4])
@pytest.mark.parametrize("symbol", [BTC, ETH])
def test_a_missing_candle_is_waited_for(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch, symbol: str, tf: Timeframe
) -> None:
    says(monkeypatch)
    watch.register(WatchRepository(conn), CFG, START)
    opens = START + 4 * HOUR
    rows = cut(conn, symbol, tf, opens)
    now = START + 9 * HOUR
    follow(conn, db, now)
    assert until(conn) == opens + tf.duration - M5  # the last close that did not need it
    marks = ",".join("?" * len(rows[0]))
    conn.executemany(f"INSERT INTO candles VALUES ({marks})", rows)
    follow(conn, db, now)
    assert until(conn) == now
    repo = WatchRepository(conn)
    assert repo.totals(repo.newest()["drift"].watch_id)["missing_bars"] == 0


def test_a_candle_that_never_comes_is_counted_after_the_wait(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    says(monkeypatch)
    watch.register(WatchRepository(conn), CFG, START)
    opens = START + 4 * HOUR
    cut(conn, ETH, Timeframe.M5, opens)
    wait = timedelta(hours=CFG.watch.wait_hours)
    follow(conn, db, opens + wait)
    assert until(conn) == opens
    follow(conn, db, opens + M5 + wait)
    assert until(conn) == opens + M5 + wait
    repo = WatchRepository(conn)
    for w in repo.newest().values():
        assert repo.totals(w.watch_id) == {"missing_bars": 1, "errors": 0}


def test_a_coin_without_any_history_is_not_waited_for(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    says(monkeypatch)
    c = changed(universe={"symbols": (BTC, ETH, SOL)})
    watch.register(WatchRepository(conn), c, START)
    follow(conn, db, START + HOUR, c)
    assert until(conn) == START + HOUR


# ------------------------------------------------------------------ what is kept
@pytest.mark.parametrize("table", ["watches", "watch_periods", "watch_signals"])
def test_what_was_said_cannot_be_changed(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch, table: str
) -> None:
    says(monkeypatch, idea(at=START + HOUR, strategy="drift"))
    watch.register(WatchRepository(conn), CFG, START)
    follow(conn, db, START + 2 * HOUR)
    for sql in (f"UPDATE {table} SET watch_id='x'", f"DELETE FROM {table}"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)


def test_a_period_fits_after_the_last_one_or_nothing_is_stored(conn: sqlite3.Connection) -> None:
    repo = WatchRepository(conn)
    w = next(w for w in watch.register(repo, CFG, START) if w.strategy_id == "drift")

    def period(a: datetime, b: datetime, watch_id: str = w.watch_id) -> WatchPeriod:
        return WatchPeriod(
            watch_id=watch_id, start=a, end=b, judged_at=b, evaluations=1, missing_bars=0, code="x"
        )

    one = WatchedSignal(signal=idea(at=START + HOUR, strategy="drift").signal, btc=None)
    refused: list[tuple[WatchPeriod, list[WatchedSignal], str]] = [
        (period(START + M5, START + HOUR), [], "follow the last"),
        (period(START - M5, START + HOUR), [], "follow the last"),
        (period(START, START + M5), [one], "outside its period"),
        (period(START + HOUR, START + DAY), [one], "outside its period"),
        (period(START, START + DAY, "other"), [], "another watch"),
    ]
    for p, signals, why in refused:
        with pytest.raises(ValueError, match=why):
            repo.add_period(w, p, signals)
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_period(w, period(START, START + DAY), [one, one])
    assert (repo.periods(w.watch_id), repo.signals(w.watch_id)) == ([], [])
    repo.add_period(w, period(START, START + DAY), [one])
    assert repo.signals(w.watch_id) == [one]


# ------------------------------------------------------------------- the results
def test_results_are_those_of_the_study_engine_on_an_account_of_its_own(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    says(
        monkeypatch,
        idea(at=START + 2 * HOUR, strategy="drift"),
        idea(at=START + 30 * HOUR, strategy="drift", side="SHORT"),
    )
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    now = START + 40 * HOUR
    follow(conn, db, now)
    got = {r.result.strategy_id: r for r in watch.measure(str(db), CFG, now)}
    drift, other = got["drift"], got["chandelier"]
    assert (drift.until, drift.result.starting_balance) == (now, Decimal(2000))
    (t,) = drift.trades
    # 40% at 1.5 R, 30% at 2.5 R and 30% at 3.5 R, without costs.
    assert float(t.net_r) == pytest.approx(0.4 * 1.5 + 0.3 * 2.5 + 0.3 * 3.5, abs=1e-3)
    (p,) = drift.open_positions
    assert (p.direction, p.opened_at) == ("SHORT", START + 30 * HOUR)
    assert drift.result.open_at_end == 1
    assert (other.trades, other.open_positions, other.result.net_pnl) == ((), (), Decimal(0))
    ideas = [Idea(x.signal, x.btc) for x in repo.signals(drift.watch_id)]
    same = simulate(ideas, Tape(MarketRepository(conn), CFG, now), CFG, (BTC, ETH), START, now)
    assert tuple(same.trades) == drift.trades
    assert same.ending_balance == drift.result.ending_balance


def test_nothing_after_the_last_judged_close_is_in_a_result(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candles go on after a hole, but the signals do not yet. So the result waits too."""
    says(monkeypatch, idea(at=START + 2 * HOUR, strategy="drift"))
    repo = WatchRepository(conn)
    watch.register(repo, CFG, START)
    rows = cut(conn, BTC, Timeframe.M5, START + 2 * HOUR + M5)  # the first target comes later
    now = START + DAY
    follow(conn, db, now)
    before = watch.measure(str(db), CFG, now)[0]
    assert (before.until, before.trades) == (START + 2 * HOUR + M5, ())
    assert len(before.open_positions) == 1
    conn.executemany(f"INSERT INTO candles VALUES ({','.join('?' * len(rows[0]))})", rows)
    follow(conn, db, now)
    after = watch.measure(str(db), CFG, now)[0]
    assert (after.until, len(after.trades)) == (now, 1)


def test_the_chandelier_moves_its_stop_here_too(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def spy(*a: Any, **k: Any) -> Any:
        seen.append(sorted(k["exits"]))
        return simulate(*a, **k)

    says(monkeypatch)
    monkeypatch.setattr(watch, "simulate", spy)
    watch.register(WatchRepository(conn), CFG, START)
    follow(conn, db, START + HOUR)
    watch.measure(str(db), CFG, START + HOUR)
    assert seen == [[], ["chandelier"]]


def test_the_average_without_the_best_trades() -> None:
    assert watch._without_best([1, 2, 3, 4, 5]) is None
    assert watch._without_best([9, -1, 9, 0.5, 9, 9, 9]) == -0.25


# -------------------------------------------------------------- in the live process
def everything(conn: sqlite3.Connection) -> dict[str, list[Any]]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return {
        n: [tuple(r) for r in conn.execute(f"SELECT * FROM {n}")]
        for n in names
        if not n.startswith("watch")
    }


async def here(work: Callable[..., Any], *a: Any) -> Any:
    return work(*a)


async def known(_: datetime) -> bool:
    return True


def watcher(
    conn: sqlite3.Connection, db: Path, now: datetime,
    apart: Callable[..., Awaitable[Any]] = here,
    funding: Callable[[datetime], Awaitable[bool]] = known, c: AppConfig = CFG,
) -> Watcher:  # fmt: skip
    beat = Upkeep(c, conn, (BTC, ETH), lambda: now).beat
    return Watcher(c, conn, str(db), apart, funding, beat, lambda: now)


def test_it_changes_nothing_but_its_own_tables_and_a_sign_of_life(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    says(monkeypatch, idea(at=START + 2 * HOUR, strategy="drift"))
    before = everything(conn)
    asyncio.run(watcher(conn, db, START).work())
    asyncio.run(watcher(conn, db, LAST).work())  # after three days without the program
    after = everything(conn)
    assert before.pop("latest_views") == []
    assert [r[0] for r in after.pop("latest_views")] == ["heartbeat:watch"]
    assert after == before
    for table in ("paper_account", "paper_orders", "paper_positions", "trade_proposals"):
        assert after[table] == []
    repo = WatchRepository(conn)
    done = repo.result(repo.newest()["drift"].watch_id)
    assert done is not None
    assert (done.until, len(done.trades)) == (LAST, 1)
    details = LiveRepository(conn).beats()["watch"].details
    assert details == {
        "strategies": "drift, chandelier", "until": LAST.isoformat(), "funding_known": True,
    }  # fmt: skip


def test_a_second_look_at_the_same_moment_adds_nothing(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    says(monkeypatch, idea(at=START + 2 * HOUR, strategy="drift"))
    asyncio.run(watcher(conn, db, START).work())
    asyncio.run(watcher(conn, db, START + DAY).work())
    n = conn.execute("SELECT COUNT(*) FROM watch_periods").fetchone()[0]
    first = WatchRepository(conn).newest()["drift"]
    result = WatchRepository(conn).result(first.watch_id)
    asyncio.run(watcher(conn, db, START + DAY).work())
    assert conn.execute("SELECT COUNT(*) FROM watch_periods").fetchone()[0] == n
    assert WatchRepository(conn).result(first.watch_id) == result


def test_without_funding_the_results_still_come(
    conn: sqlite3.Connection, db: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    async def broken(_: datetime) -> bool:
        raise RuntimeError("planted")

    says(monkeypatch, idea(at=START + 30 * HOUR, strategy="drift"))
    asyncio.run(watcher(conn, db, START).work())
    asyncio.run(watcher(conn, db, LAST, funding=broken).work())
    repo = WatchRepository(conn)
    r = repo.result(repo.newest()["drift"].watch_id)
    assert r is not None
    assert r.result.missing_funding > 0  # counted, not guessed
    assert LiveRepository(conn).beats()["watch"].details["funding_known"] is False
    assert "funding for the watched strategies failed" in caplog.text


def test_a_broken_strategy_is_reported_and_the_other_goes_on(
    conn: sqlite3.Connection, db: Path, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    broken = next(s for s in STRATEGIES if s.id == "drift")

    def evaluate(*_: Any) -> Any:
        raise RuntimeError("planted")

    monkeypatch.setattr(broken, "evaluate", evaluate)
    asyncio.run(watcher(conn, db, START).work())
    asyncio.run(watcher(conn, db, START + HOUR).work())
    repo = WatchRepository(conn)
    now = repo.newest()
    assert repo.totals(now["drift"].watch_id)["errors"] == 24  # 12 closes of two coins
    assert repo.totals(now["chandelier"].watch_id)["errors"] == 0
    assert "watching failed" in caplog.text


# ---------------------------------------------------------------------- funding
@pytest.mark.parametrize(
    ("have", "since"),
    [((), 0), ((4, 12), 12), ((12, 20), 0), ((4, 20, 28), 4), ((-4, 4), 4)],
)
def test_funding_is_asked_from_the_first_hole(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, have: tuple[int, ...], since: int
) -> None:
    asked = []

    async def fake(rest: Any, repo: Any, symbol: str, a: datetime, b: datetime) -> tuple[int, int]:
        asked.append((symbol, a, b))
        return 0, 0

    monkeypatch.setattr(desks, "backfill_funding", fake)
    MarketRepository(conn).save_funding(
        [
            FundingRate(
                symbol=ETH, funding_time=START + h * HOUR, funding_rate=Decimal(0),
                source="bybit.rest",
                source_ts=LAST, ingest_ts=LAST,
            )
            for h in have
        ]
    )  # fmt: skip
    u = Upkeep(CFG, conn, (ETH,), lambda: LAST)
    u._rest_works = True
    u._rest_tried.set()
    assert asyncio.run(u.funding_since(START)) is True
    assert asked == [(ETH, START + since * HOUR, LAST)]


def test_without_rest_no_funding_is_asked(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desks, "backfill_funding", None)
    u = Upkeep(CFG, conn, (ETH,), lambda: LAST)
    u._rest_tried.set()
    assert asyncio.run(u.funding_since(START)) is False
