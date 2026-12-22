"""Phase 12: the health checks of spec §23, one planted fault at a time."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from btcbot.contracts.operations import CheckState, HealthCheck, Heartbeat, SystemHealth
from btcbot.contracts.paper import AccountKind
from btcbot.core.time import to_epoch_ms, utc_now
from btcbot.risk.engine import Evidence
from btcbot.storage.db import connect
from btcbot.storage.live_repo import MICRO, TICKER, LiveRepository
from btcbot.watchdog import checks
from btcbot.watchdog.__main__ import main
from btcbot.watchdog.checks import CHECKS, examine
from tests.dashboard_helpers import COINS, book, build_world, heal, scan, ticker
from tests.paper_helpers import M5, Desk, hourly, instrument, proposal
from tests.strategy_helpers import cfg

NOW = datetime(2026, 12, 22, 10, 0, 7, tzinfo=UTC)
CFG = cfg(watchdog={"history_days": 1})  # the invented candles go back 25 hours
SEC = timedelta(seconds=1)
Conn = sqlite3.Connection


@pytest.fixture(scope="module")
def healthy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("health") / "desk.sqlite"
    build_world(path, NOW)
    with closing(connect(str(path))) as c:
        heal(c, NOW)
    return path


@pytest.fixture
def conn(healthy: Path) -> Conn:
    """A copy in memory: every test plants its own fault."""
    out = sqlite3.connect(":memory:", isolation_level=None)
    with closing(sqlite3.connect(healthy)) as c:
        c.backup(out)
    out.row_factory = sqlite3.Row
    return out


def states(h: SystemHealth) -> dict[str, str]:
    return {c.name: c.state.value for c in h.checks}


def test_a_healthy_system_may_open_positions(conn: Conn) -> None:
    h = examine(conn, CFG, NOW)
    assert set(states(h).values()) == {"OK"}, [c for c in h.checks if c.state.value != "OK"]
    assert h.entries_allowed
    assert len(h.checks) == 18


def test_an_empty_system_may_not() -> None:
    h = examine(connect(":memory:"), CFG, NOW)
    assert not h.entries_allowed
    found = states(h)
    for name in ("application", "data freshness", "candles", "market scan", "news and calendars"):
        assert found[name] == "FAILED"
    assert found["websocket"] == found["order books"] == found["clock"] == "UNKNOWN"


# --------------------------------------------------------- planted faults
def beat(c: Conn, at: datetime = NOW, **details: int | str | bool | None) -> None:
    base: dict[str, int | str | bool | None] = {"connects": 1, "disconnects": 0,
        "streams_fresh": True, "stale_count": 0, "stale_streams": None}  # fmt: skip
    LiveRepository(c).beat(
        Heartbeat(component="market", at=at, started_at=NOW, details=base | details)
    )


def run(sql: str) -> Callable[[Conn], None]:
    def plant(c: Conn) -> None:
        for one in sql.split(";;"):
            c.execute(one)

    return plant


def silent(c: Conn) -> None:
    c.execute("DELETE FROM latest_views WHERE component='heartbeat:market'")
    beat(c, NOW - timedelta(seconds=16))


def micro(symbol: str, **change: object) -> Callable[[Conn], None]:
    def plant(c: Conn) -> None:
        body = json.loads(book(symbol, NOW).model_dump_json()) | change
        LiveRepository(c).put(MICRO, symbol, NOW, json.dumps(body))

    return plant


def price(symbol: str, received: datetime, made: datetime) -> Callable[[Conn], None]:
    def plant(c: Conn) -> None:
        c.execute("DELETE FROM latest_views WHERE component='ticker' AND symbol=?", (symbol,))
        t = ticker(symbol, made, "100")
        LiveRepository(c).put(TICKER, symbol, received, t.model_dump_json())

    return plant


def failing_scan(c: Conn) -> None:
    s = scan("SOLUSDT", NOW)
    LiveRepository(c).add_scan(s)


def rest_gone(c: Conn) -> None:
    LiveRepository(c).beat(
        Heartbeat(component="rest", at=NOW, started_at=NOW, details={"reachable": False,
                                                                     "error": "planted"})
    )  # fmt: skip


def answers(good: int, bad: int) -> Callable[[Conn], None]:
    def plant(c: Conn) -> None:
        c.execute("DROP TABLE ai_calls")
        c.execute("CREATE TABLE ai_calls (started_at_ms INTEGER, payload TEXT)")
        for status, n in (("OK", good), ("TIMEOUT", bad)):
            for _ in range(n):
                c.execute(
                    "INSERT INTO ai_calls VALUES (?,?)",
                    (to_epoch_ms(NOW), json.dumps({"status": status})),
                )

    return plant


def stray_money(c: Conn) -> None:
    c.execute(
        "INSERT INTO account_ledger (entry_id, at_ms, trading_day, kind, amount, position_id)"
        " VALUES ('planted', ?, '2026-12-22', 'FEE', '-1', 'ghost')",
        (to_epoch_ms(NOW),),
    )


M = to_epoch_ms(NOW)
FAULTS: list[tuple[str, str, str, Callable[[Conn], None], str]] = [
    ("a missing migration", "database", "FAILED",
     run("DELETE FROM schema_migrations WHERE version=11"), "needs 11"),
    ("a silent process", "application", "FAILED", silent, "silent for 16 s"),
    ("a silent process, seen from the streams", "websocket", "UNKNOWN", silent, "silent"),
    ("a report from the future", "application", "FAILED",
     lambda c: beat(c, NOW + 5 * SEC), "from the future"),
    ("a silent trading loop", "trading loop", "FAILED",
     run("DELETE FROM latest_views WHERE component LIKE '%trading'"), "does not run"),
    ("no connection yet", "websocket", "FAILED", lambda c: beat(c, connects=0), "no connection"),
    ("a stale stream", "websocket", "FAILED",
     lambda c: beat(c, streams_fresh=False, stale_count=1, stale_streams="tickers.BTCUSDT"),
     "1 silent streams: tickers.BTCUSDT"),
    ("no REST", "rest", "WARNING", rest_gone, "planted"),
    ("an old price", "data freshness", "FAILED",
     price("XRPUSDT", NOW - 31 * SEC, NOW - 31 * SEC), "XRPUSDT"),
    ("no price at all", "data freshness", "FAILED",
     run("DELETE FROM latest_views WHERE component='ticker' AND symbol='LTCUSDT'"), "LTCUSDT"),
    ("a clock that is wrong", "clock", "FAILED",
     price("BTCUSDT", NOW, NOW - 60 * SEC), "differs"),
    ("a candle from the future", "clock", "FAILED",
     run(f"UPDATE candles SET open_time_ms={M + 1} WHERE symbol='ETHUSDT' AND timeframe='60'"
         " AND open_time_ms=(SELECT MAX(open_time_ms) FROM candles WHERE timeframe='60')"),
     "future"),
    ("one missing bar", "candles", "FAILED",
     run(f"DELETE FROM candles WHERE symbol='ETHUSDT' AND timeframe='5'"
         f" AND open_time_ms={M // 300_000 * 300_000 - 20 * 300_000}"), "ETHUSDT 1"),
    ("no order book of BTC", "order books", "FAILED",
     micro("BTCUSDT", state="DATA_UNAVAILABLE"), "BTCUSDT"),
    ("no order book of one coin", "order books", "WARNING",
     micro("ETHUSDT", state="DATA_UNAVAILABLE"), "ETHUSDT"),
    ("a wide spread", "spreads", "WARNING", micro("SOLUSDT", spread_bps=20.5), "20.5 bps"),
    ("a scan that failed", "market scan", "FAILED", failing_scan, "failed for SOLUSDT"),
    ("a scan that is too old", "market scan", "FAILED",
     run("DELETE FROM coin_scans WHERE symbol='BNBUSDT'"), "BNBUSDT"),
    ("a calendar that was never read", "news and calendars", "FAILED",
     run("DROP TRIGGER IF EXISTS event_fetches_kept;;"
         "DELETE FROM event_fetches WHERE source_id LIKE '%calendar%'"), "calendar"),
    ("some useless AI answers", "AI answers", "WARNING", answers(3, 1), "3 of 4"),
    ("only useless AI answers", "AI answers", "FAILED", answers(0, 2), "0 of 2"),
    ("a changed balance", "profit and loss", "FAILED",
     run("UPDATE paper_account SET last_equity='1'"), "as stored"),
    ("one dollar too much", "profit and loss", "FAILED",
     run("UPDATE paper_account SET last_equity=CAST(last_equity + 1 AS TEXT)"), "as stored"),
    ("money of a position that does not exist", "profit and loss", "FAILED", stray_money, "ghost"),
    ("a price beyond the stop", "stop-loss and take-profit", "FAILED",
     run("UPDATE paper_marks SET price='97' WHERE symbol='ETHUSDT'"), "beyond the stop-loss"),
    ("a state that is ahead of its position", "position states", "FAILED",
     run("UPDATE trade_states SET state='PARTIAL_TP1' WHERE entity_id='open'"), "differ: open"),
    ("a position without its state", "position states", "FAILED",
     run("DROP TRIGGER IF EXISTS trade_states_kept;;"
         "DROP TRIGGER state_transitions_kept;;"
         "DELETE FROM state_transitions WHERE entity_id='open';;"
         "DELETE FROM trade_states WHERE entity_id='open'"), "open"),
    ("a position that nobody follows", "position states", "FAILED",
     run(f"UPDATE paper_marks SET at_ms={M - 13 * 60_000} WHERE symbol='ETHUSDT'"),
     "not being followed: ETHUSDT"),
    ("errors in the data", "recent data problems", "WARNING",
     run(f"INSERT INTO data_quality_events (kind, severity, detected_at_ms, details)"
         f" VALUES ('GAP', 'WARNING', {M - 1000}, 'planted')"), "1 GAP"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "state", "plant", "text"), [f[1:] for f in FAULTS], ids=[f[0] for f in FAULTS]
)
def test_every_fault_is_found(
    conn: Conn, name: str, state: str, plant: Callable[[Conn], None], text: str
) -> None:
    conn.execute("PRAGMA foreign_keys = OFF")
    plant(conn)
    h = examine(conn, CFG, NOW)
    found = next(c for c in h.checks if c.name == name)
    assert found.state.value == state, found
    assert text in found.detail
    assert (name in [c.name for c in h.blocking]) == (
        found.required and state in ("FAILED", "UNKNOWN")
    )


def test_every_check_has_a_planted_fault() -> None:
    planted = {f[1] for f in FAULTS} | {"duplicate signals"}
    assert planted == {name for name, _, _ in CHECKS}


def test_a_setup_that_was_entered_twice(conn: Conn) -> None:
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("DROP INDEX IF EXISTS one_entry_per_setup")
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='trade_states'"
        " AND sql IS NOT NULL")]  # fmt: skip
    for n in names:  # the database itself refuses it as well
        conn.execute(f"DROP INDEX {n}")
    conn.execute("UPDATE trade_states SET strategy_id='trend', setup_id='same' WHERE entered=1")
    h = examine(conn, CFG, NOW)
    assert states(h)["duplicate signals"] == "FAILED"
    assert "duplicate signals" in [c.name for c in h.blocking]


def test_a_position_without_a_valid_stop(conn: Conn) -> None:
    conn.execute(
        "UPDATE paper_positions SET payload=json_set(payload, '$.current_stop_loss', '500')"
        " WHERE position_id='open'"
    )
    h = examine(conn, CFG, NOW)
    assert states(h)["stop-loss and take-profit"] == "FAILED"
    assert not h.entries_allowed


def test_the_price_of_a_short_must_stay_below_its_stop(tmp_path: Path) -> None:
    d = Desk(CFG, AccountKind.STUDY, str(tmp_path / "short.sqlite"), at=NOW - 5 * M5)
    p = proposal("SHORT", created_at=d.now)
    spec = instrument(p.symbol, retrieved_at=d.now)
    a = d.engine.submit(p, Evidence(instrument=spec, hourly=hourly(), slippage_bps=Decimal(1)),
                        d.now)  # fmt: skip
    assert a.approved, a.rejection_reasons
    d.bar(100, 100, 100, 100)
    name = "stop-loss and take-profit"
    assert states(examine(d.conn, CFG, NOW))[name] == "OK"
    d.conn.execute("UPDATE paper_marks SET price='103'")
    assert states(examine(d.conn, CFG, NOW))[name] == "FAILED"
    d.conn.close()


def test_too_many_positions(conn: Conn) -> None:
    risk = CFG.risk.model_copy(update={"max_simultaneous_positions": 0})
    h = examine(conn, CFG.model_copy(update={"risk": risk}), NOW)
    assert "1 open positions, 0 allowed" in [c.detail for c in h.blocking]


def test_a_judgement_gets_too_old(conn: Conn) -> None:
    later = NOW + timedelta(minutes=CFG.watchdog.scan_minutes + 1)
    found = next(c for c in examine(conn, CFG, later).checks if c.name == "market scan")
    assert "no judgement in the last" in found.detail


def test_more_missing_bars_than_allowed(conn: Conn) -> None:
    some = cfg(watchdog={"history_days": 1, "max_missing_bars": 1})
    newest = M // 300_000 * 300_000
    for k, state in ((20, "OK"), (30, "FAILED")):
        conn.execute("DELETE FROM candles WHERE symbol='ETHUSDT' AND timeframe='5'"
                     " AND open_time_ms=?", (newest - k * 300_000,))  # fmt: skip
        assert states(examine(conn, some, NOW))["candles"] == state


# --------------------------------------------------------------- the rules
def test_what_a_new_position_needs() -> None:
    assert {n for n, _, required in CHECKS if not required} == {
        "rest", "spreads", "AI answers", "recent data problems",
    }  # fmt: skip


def test_a_check_that_breaks_blocks_and_hides_nothing(
    conn: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: checks.Watchdog) -> checks.Answer:
        raise RuntimeError("planted")

    changed = tuple((n, broken if n == "clock" else f, r) for n, f, r in CHECKS)
    monkeypatch.setattr(checks, "CHECKS", changed)
    h = examine(conn, CFG, NOW)
    clock = next(c for c in h.checks if c.name == "clock")
    assert clock.state is CheckState.UNKNOWN
    assert "planted" in clock.detail
    assert [c.name for c in h.blocking] == ["clock"]


def test_trading_resumes_only_with_valid_data(conn: Conn) -> None:
    live = LiveRepository(conn)
    silent(conn)
    assert not examine(conn, CFG, NOW).entries_allowed
    beat(conn, streams_fresh=False, stale_count=9, stale_streams="tickers.BTCUSDT")
    assert not examine(conn, CFG, NOW).entries_allowed  # connected again is not enough
    beat(conn)
    assert examine(conn, CFG, NOW).entries_allowed
    # And one coin with an old price stops it again.
    later = NOW + 40 * SEC
    beat(conn, later)
    for s in COINS[1:]:
        live.put(TICKER, s, later, ticker(s, later, "100").model_dump_json())
    h = examine(conn, CFG, later)
    assert next(c for c in h.checks if c.name == "data freshness").detail.endswith(COINS[0])


def test_a_warning_does_not_block_and_unknown_does() -> None:
    def health(state: CheckState, required: bool = True) -> SystemHealth:
        c = HealthCheck(name="x", state=state, detail="d", required=required)
        return SystemHealth(as_of=NOW, checks=(c,))

    assert health(CheckState.OK).entries_allowed
    assert health(CheckState.WARNING).entries_allowed
    assert not health(CheckState.UNKNOWN).entries_allowed
    assert not health(CheckState.FAILED).entries_allowed
    assert health(CheckState.FAILED, required=False).entries_allowed
    twice = (health(CheckState.OK).checks[0],) * 2
    with pytest.raises(ValidationError, match="once"):
        SystemHealth(as_of=NOW, checks=twice)


def test_only_changes_are_stored(conn: Conn) -> None:
    live = LiveRepository(conn)
    assert live.note_health(examine(conn, CFG, NOW)) == 18
    assert live.note_health(examine(conn, CFG, NOW)) == 0
    rest_gone(conn)
    assert live.note_health(examine(conn, CFG, NOW)) == 1
    last = live.health_changes(NOW, NOW + SEC)[-1]
    assert (last["name"], last["state"]) == ("rest", "WARNING")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM health_changes")


def test_looking_changes_no_position(conn: Conn) -> None:
    def all_of(table: str) -> list[tuple[object, ...]]:
        return [tuple(r) for r in conn.execute(f"SELECT * FROM {table}")]

    tables = ("paper_positions", "paper_orders", "account_ledger", "trade_states")
    before = [all_of(t) for t in tables]
    silent(conn)
    assert not examine(conn, CFG, NOW).entries_allowed
    assert [all_of(t) for t in tables] == before


def test_the_command_fails_while_entries_are_blocked(
    healthy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--db", str(tmp_path / "none")]) == 1
    assert main(["--db", str(healthy), "--integrity"]) == 1  # by now the data are old
    body = json.loads(capsys.readouterr().out)
    assert body["entries_allowed"] is False
    assert body["file_integrity"] == "ok"
    assert main(["--db", str(healthy), "--alive"]) == 1
    copy = tmp_path / "alive.sqlite"
    with closing(connect(str(copy))) as c:
        beat(c, utc_now())
    assert main(["--db", str(copy), "--alive"]) == 0


def test_the_ledger_check_uses_exact_money(conn: Conn) -> None:
    row = conn.execute("SELECT entry_id, amount FROM account_ledger WHERE position_id='won'")
    entry, amount = row.fetchone()
    triggers = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='account_ledger'"
    ).fetchall()
    for (name,) in triggers:
        conn.execute(f"DROP TRIGGER {name}")
    changed = str(Decimal(amount) + Decimal("0.00000001"))
    conn.execute("UPDATE account_ledger SET amount=? WHERE entry_id=?", (changed, entry))
    check = next(c for c in examine(conn, CFG, NOW).checks if c.name == "profit and loss")
    assert check.state is CheckState.FAILED
    assert "won" in check.detail
