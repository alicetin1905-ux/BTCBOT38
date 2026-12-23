"""Phase 11: a stored study goes into the memory, without looking at the final test period."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from btcbot.backtest import signals
from btcbot.backtest import study as studies
from btcbot.backtest.study import StudyError, find_signals
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.memory import Alternative, DecisionRecord
from btcbot.memory import __main__ as cli
from btcbot.memory.history import _Market, remember_study, source_of
from btcbot.quant.analysis import analyse
from btcbot.quant.indicators import compute
from btcbot.quant.series import Bars
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from tests.backtest_helpers import T
from tests.test_backtest import Loud
from tests.test_backtest_validation import BTC, END, START, conn, db, path_of, slots_, small

__all__ = ["conn", "db"]  # fixtures


class Now(Loud):
    """An entry every eight hours. The real strategies see nothing in 21 made-up days."""

    def evaluate(self, ctx: Any) -> Any:
        x = super().evaluate(ctx)
        if ctx.as_of.hour % 8 or ctx.as_of.minute > 10:
            return x.model_copy(update={"action": SignalAction.NO_TRADE})
        price = Decimal(round(ctx.frames[self.tf_entry].last_close))
        unit = Decimal(300)
        levels = {"entry_price": price, "stop_loss": price - unit}
        targets = tuple(price + unit * Decimal(r) for r in ("1.5", "2.5", "3.5"))
        name = f"{ctx.as_of:%d-%H}"
        return x.model_copy(update={**levels, "take_profits": targets, "setup_id": name})


@pytest.fixture(scope="module", autouse=True)
def _loud() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as m:
        for where in (signals, studies):
            m.setattr(where, "slots", lambda c, n, only=None: slots_(c, n) | {"trend": Now(c)})
        yield


@pytest.fixture(scope="module")
def done(db: str, _loud: None) -> studies.Outcome:
    return studies.run_study(db, small(), [BTC], START, END, neighbours=False, jobs=1)


@pytest.fixture(scope="module")
def ideas(db: str, done: studies.Outcome) -> dict[str, Any]:
    run = done[0]
    return find_signals(
        db,
        small(),
        run.symbols,
        run.period_start,
        run.period_end,
        neighbours=False,
        cache=None,
        jobs=1,
        say=lambda _: None,
    ).ideas


def _ruin(c: sqlite3.Connection) -> None:
    c.execute(
        "UPDATE candles SET close=open, high='99999999', low='1' WHERE open_time_ms>=?",
        (int((END.timestamp() - 30 * 86400) * 1000),),
    )


def _all(c: sqlite3.Connection) -> list[DecisionRecord]:
    return MemoryRepository(c).records(END)


def test_every_decision_of_a_study_is_remembered(
    done: studies.Outcome, conn: sqlite3.Connection, ideas: dict[str, Any], tmp_path: Path
) -> None:
    run, journals, curves = done
    BacktestRepository(conn).save_run(run, journals, curves, T)
    asked: list[datetime] = []
    real = MarketRepository.get_candles

    def spy(self: Any, symbol: str, tf: Any, start: Any = None, end: Any = None) -> Any:
        asked.append(end)
        return real(self, symbol, tf, start, end)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(MarketRepository, "get_candles", spy)
        got = remember_study(conn, small(), run, ideas)
    assert max(asked) <= run.period_end
    records = _all(conn)
    assert got["decisions"] == len(records) > 0
    # A trade that ends at a moving stop is not rebuilt: its decisions are left out, and it says so.
    kept = [s.strategy_id for s in run.strategies if s.strategy_id != "chandelier"]
    trades = sum(len(journals[k]) for k in kept)
    assert trades > 0
    assert sum(r.kind.value == "TRADE" for r in records) >= trades
    # Offered again every five minutes: the first refusal is kept, and the entry if it came.
    kinds = Counter((r.setup_id, r.kind.value) for r in records)
    assert set(kinds.values()) == {1}
    assert "REJECTED" in {k for _, k in kinds}
    assert "chandelier" not in {r.strategy_id for r in records}
    assert {r.source for r in records} == {source_of(run.run_id)}
    assert all(START <= r.as_of < run.period_end for r in records)
    assert all(r.features.rsi is not None and r.features.trend_4h for r in records)
    assert all(r.features.spread_bps is None for r in records)  # does not exist for history
    # The market of a record is what a history that ends at the decision says.
    q, first = small().quant, run.period_start - timedelta(days=small().backtest.context_days)
    for r in records[:: max(1, len(records) // 12)]:

        def closed(tf: Timeframe, at: datetime = r.as_of) -> Bars:
            last = at - tf.duration + timedelta(milliseconds=1)
            return Bars.from_candles(MarketRepository(conn).get_candles(BTC, tf, first, last))

        rsi = compute(closed(Timeframe.M15), q).at(-1).get("rsi")
        assert r.features.rsi == pytest.approx(rsi)
        assert r.features.trend_4h == analyse(closed(Timeframe.H4), q).structure.trend[-1]
    # The 4H trend, at every 4H close and just before it.
    market, bars = _Market(MarketRepository(conn), small(), run), closed(Timeframe.H4, END)
    numbers: Any = [str(i) for i in range(len(bars))]  # the trend itself is always neutral here
    named: Any = SimpleNamespace(trend=numbers)
    market._trend[BTC] = named
    for i, opened in enumerate(bars.open_time[1:]):
        if opened < run.period_end:
            assert market.trend(BTC, opened) == numbers[i]
            assert i == 0 or market.trend(BTC, opened - timedelta(minutes=5)) == numbers[i - 1]
    memory = MemoryRepository(conn)
    results = memory.outcomes(END, None)
    assert sorted(o.net_r for o in results.values() if o.filled) == sorted(
        t.net_r for k in kept for t in journals[k]
    )
    everything = [o for a in (*Alternative, None) for o in memory.outcomes(END, a).values()]
    assert max(o.known_at for o in everything) <= run.period_end
    assert got["alternatives"] == len(everything) - len(results) > 0
    # Again: nothing new.
    assert set(remember_study(conn, small(), run, ideas).values()) == {0}

    # The final test period holds nonsense: the memory is the same.
    path = tmp_path / "ruined.sqlite"
    other = sqlite3.connect(path)
    conn.backup(other)
    other.close()
    c = connect(path)
    for t in ("decision_outcomes", "decision_records"):
        c.execute(f"DROP TRIGGER {t}_kept")
        c.execute(f"DELETE FROM {t}")
    _ruin(c)
    assert remember_study(c, small(), run, ideas) == got
    assert _all(c) == records
    assert {
        (o.record_id, o.alternative, o.net_r, o.known_at)
        for a in (*Alternative, None)
        for o in MemoryRepository(c).outcomes(END, a).values()
    } == {(o.record_id, o.alternative, o.net_r, o.known_at) for o in everything}
    c.close()


def test_other_trades_than_those_of_the_study_are_refused(
    done: studies.Outcome, conn: sqlite3.Connection, ideas: dict[str, Any]
) -> None:
    run, journals, curves = done
    BacktestRepository(conn).save_run(run, journals, curves, T)
    with pytest.raises(StudyError, match="are not those of"):
        remember_study(conn, small(), run, {k: [] for k in ideas})
    c = small()
    dearer = c.model_copy(
        update={"costs": c.costs.model_copy(update={"base_slippage_bps": Decimal(9)})}
    )
    with pytest.raises(StudyError, match="are not those of"):
        remember_study(conn, dearer, run, ideas)
    names = [s.strategy_id for s in run.strategies if journals[s.strategy_id]]
    assert not [r for r in _all(conn) if r.strategy_id == names[0]]


def test_the_command_line(
    done: studies.Outcome,
    conn: sqlite3.Connection,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Loaded:
        config = small()

    monkeypatch.setattr(cli, "load_config", lambda: Loaded)
    run, journals, curves = done

    def call(*a: str) -> Any:
        assert cli.main(["--db", path_of(conn), *a]) == 0
        return json.loads(capsys.readouterr().out)

    with pytest.raises(SystemExit, match="no such run"):
        cli.main(["--db", path_of(conn), "study"])
    BacktestRepository(conn).save_run(run, journals, curves, T)
    got = call("study", "--jobs", "1", "--cache", str(tmp_path / "c"))
    assert got["decisions"] > 0
    assert call("collect") == {"decisions": 0, "results": 0, "alternatives": 0}
    r = _all(conn)[-1]
    shown = call("show", r.record_id)
    assert (shown["record_id"], shown["symbol"]) == (r.record_id, r.symbol)
    assert {"proposal", "risk"} <= set(shown["facts"])
    near = call("similar", r.record_id)
    assert near["sufficient"] is False
    assert near["average_r"] is None
    now, before = call("report"), call("report", "--at", START.isoformat())
    assert sum(now["decisions"].values()) == got["decisions"]
    assert before["decisions"] == {}
    assert all(
        x["verdict"] == "INSUFFICIENT_SAMPLE" for v in now["alternatives"].values() for x in v
    )
    assert now["calibration"]["status"] == "INSUFFICIENT_SAMPLE"
    with pytest.raises(SystemExit, match="no such decision"):
        cli.main(["--db", path_of(conn), "show", "x"])
