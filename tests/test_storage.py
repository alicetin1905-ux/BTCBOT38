from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    FundingRate,
    Instrument,
    QualityIssueKind,
    QualitySeverity,
)
from btcbot.storage import db
from btcbot.storage.__main__ import main as backup_command
from btcbot.storage.market_repo import MarketRepository

T = datetime(2026, 12, 21, tzinfo=UTC)
M5 = timedelta(minutes=5)


def bar(i: int, source: str = "bybit.archive", close: str = "100", **over: Any) -> Candle:
    base: dict[str, Any] = {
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
        "volume": "1.5",
        "turnover": "150.25",
        "confirmed": True,
    }
    return Candle.model_validate({**base, **over})


@pytest.fixture
def repo() -> MarketRepository:
    return MarketRepository(db.connect(":memory:"))


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "t.sqlite"
    conn = db.connect(path)
    assert db.applied_versions(conn) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert db.migrate(conn) == []
    conn.close()
    assert db.applied_versions(db.connect(path)) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]


def test_unknown_migration_in_database_is_refused(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "t.sqlite")
    conn.execute("INSERT INTO schema_migrations VALUES (99, 'future', 0)")
    with pytest.raises(db.MigrationError, match="unknown"):
        db.migrate(conn)


def test_insert_duplicate_and_conflict(repo: MarketRepository) -> None:
    r1 = repo.upsert_candles([bar(0), bar(1)])
    assert (r1.inserted, r1.duplicates, len(r1.conflicts)) == (2, 0, 0)
    r2 = repo.upsert_candles([bar(0), bar(1)])
    assert (r2.inserted, r2.duplicates) == (0, 2)
    r3 = repo.upsert_candles([bar(1, close="100.5")])
    assert len(r3.conflicts) == 1
    stored = repo.get_candles("BTCUSDT", Timeframe.M5)
    assert stored[1].close == Decimal(100)  # original kept
    assert repo.count("candles") == 2


def test_duplicate_within_one_batch(repo: MarketRepository) -> None:
    r = repo.upsert_candles([bar(0), bar(0)])
    assert (r.inserted, r.duplicates) == (1, 1)


def test_unconfirmed_bars_are_never_persisted(repo: MarketRepository) -> None:
    with pytest.raises(ValueError, match="confirmed"):
        repo.upsert_candles([bar(0, confirmed=False)])
    assert repo.count("candles") == 0


def test_exact_decimal_round_trip(repo: MarketRepository) -> None:
    c = bar(0, volume="0.000000123456789", turnover="12345678901234.123456789")
    repo.upsert_candles([c])
    assert repo.get_candles("BTCUSDT", Timeframe.M5)[0] == c


def test_source_preference_and_window(repo: MarketRepository) -> None:
    repo.upsert_candles([bar(0, "bybit.archive", close="100"), bar(1, "bybit.archive")])
    repo.upsert_candles([bar(0, "bybit.rest", close="100.1")])
    got = repo.get_candles("BTCUSDT", Timeframe.M5)
    assert [c.source for c in got] == ["bybit.rest", "bybit.archive"]
    only_archive = repo.get_candles("BTCUSDT", Timeframe.M5, sources=("bybit.archive",))
    assert only_archive[0].close == Decimal(100)
    assert len(repo.get_candles("BTCUSDT", Timeframe.M5, start=T + M5, end=T + 2 * M5)) == 1
    assert repo.last_open_time("BTCUSDT", Timeframe.M5) == T + M5
    assert repo.last_open_time("ETHUSDT", Timeframe.M5) is None


def test_data_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "t.sqlite"
    MarketRepository(db.connect(path)).upsert_candles([bar(0)])
    assert MarketRepository(db.connect(path)).count("candles") == 1


def test_instruments_latest_snapshot(repo: MarketRepository) -> None:
    base: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "base_coin": "BTC",
        "quote_coin": "USDT",
        "contract_type": "LinearPerpetual",
        "status": "Trading",
        "tick_size": "0.10",
        "qty_step": "0.001",
        "min_order_qty": "0.001",
        "max_order_qty": "100",
        "max_leverage": "100",
        "funding_interval_minutes": 480,
        "retrieved_at": T,
    }
    assert repo.save_instruments([Instrument.model_validate(base)]) == 1
    later = Instrument.model_validate({**base, "tick_size": "0.5", "retrieved_at": T + M5})
    repo.save_instruments([later])
    assert repo.latest_instruments()["BTCUSDT"].tick_size == Decimal("0.5")


def test_funding_insert_or_ignore(repo: MarketRepository) -> None:
    f = FundingRate(
        symbol="BTCUSDT",
        source="bybit.rest",
        source_ts=T,
        ingest_ts=T,
        funding_rate=Decimal("-0.0001"),
        funding_time=T,
    )
    assert repo.save_funding([f]) == 1
    assert repo.save_funding([f]) == 0


def test_quality_event_round_trip(repo: MarketRepository) -> None:
    e = DataQualityEvent(
        kind=QualityIssueKind.GAP,
        severity=QualitySeverity.WARNING,
        detected_at=T,
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        stream="bybit.archive",
        window_start=T,
        window_end=T + M5,
        details="2 missing bar(s)",
    )
    repo.record_quality_events([e])
    assert repo.quality_events() == [e]


def test_count_rejects_unknown_table(repo: MarketRepository) -> None:
    with pytest.raises(ValueError):
        repo.count("candles; DROP TABLE candles")


def test_backup_is_complete_checked_and_never_overwrites(tmp_path: Path) -> None:
    path, copy = tmp_path / "t.sqlite", tmp_path / "copies" / "one.sqlite"
    conn = db.connect(path)  # stays open: the program goes on during a backup
    conn.execute("INSERT INTO health_changes (at_ms, name, state, detail) VALUES (1,'x','OK','x')")
    assert backup_command(["backup", str(copy), "--db", str(path)]) == 0
    assert [p.name for p in copy.parent.iterdir()] == ["one.sqlite"]
    assert db.connect(copy).execute("SELECT name FROM health_changes").fetchone()[0] == "x"
    assert backup_command(["backup", str(copy), "--db", str(path)]) == 1
    assert backup_command(["backup", str(tmp_path / "x"), "--db", str(tmp_path / "none")]) == 1
    assert not (tmp_path / "x").exists()
