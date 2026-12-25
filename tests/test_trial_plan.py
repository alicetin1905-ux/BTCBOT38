"""How close a strategy is to a signal: the same as at a real close, and nothing from later."""

# ruff: noqa: F811 - the fixtures of test_trial
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import timedelta
from typing import Any

import pytest

from btcbot.committee import gather
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.trial import Rule, TrialOutcome
from btcbot.core.time import floor
from btcbot.orchestrator import trial as runner
from btcbot.regime import classifier
from btcbot.storage.db import connect
from btcbot.storage.live_repo import PLAN, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.trial import history
from btcbot.trial import plan as plans
from btcbot.trial.clusters import load
from btcbot.trial.history import _judge, _speaking
from btcbot.trial.plan import plan
from tests.backtest_helpers import ETH
from tests.test_trial import (  # noqa: F401 - fixtures
    CFG,
    HOUR,
    LAST,
    both,
    chooses,
    conn,
    db,
    forget_after,
    here,
    known,
    looped,
    minutes,
    ready,
    rule,
    world,
)
from tests.test_trial_liquidations import full  # noqa: F401 - fixture
from tests.test_watch import BTC

COINS = (BTC, ETH)
NOT_YET = ("not true: ", "the market is ", "not enough data for ")
VOLUME = {"left": "volume_ratio(20)", "op": "above", "right": "1"}
OFTEN = {"left": "close", "op": "above", "right": "sma(2)"}


def rows(path: str, rules: tuple[Rule, ...], now: Any) -> dict[tuple[str, str], dict[str, Any]]:
    found = plan(path, CFG, rules, COINS, now)["rows"]
    assert len(found) == len(rules) * len(COINS)
    return {(r["strategy"], r["symbol"]): r for r in found}


def test_at_a_close_it_says_what_the_strategy_says(full: str) -> None:
    near = [{"left": "liq_above(5)", "op": "above", "right": "0.2"}, OFTEN]
    cluster = [{"left": "close", "op": "above", "right": "cluster_below"}, OFTEN]
    rules = (
        *both("1H", often=True),
        rule("near", conditions=near),
        rule("cluster", conditions=cluster, chart="30M"),
        rule("slow", conditions=[OFTEN], chart="4H"),
        rule("turn", conditions=[{"left": "cycle_up", "op": "below", "right": "1"}, OFTEN]),
    )
    ready_, not_ready = 0, 0
    for k in range(5):
        t = LAST - k * 4 * HOUR
        seen: dict[str, Any] = {}
        speaking = _speaking(CFG, rules, 1, True, seen)
        said = _judge(full, CFG, COINS, speaking, [t], True, refusals=True, estimates=seen)
        found = rows(full, rules, t)
        for name, answers in said.items():
            for x in answers:
                row = found[name, x.signal.symbol]
                assert row["closes_at"] == t.isoformat()
                text = " ".join(x.signal.evidence)
                blocked = x.signal.action.value == "NO_TRADE" and any(n in text for n in NOT_YET)
                assert (row["true"] < row["of"]) == blocked, (name, x.signal.symbol, t, text)
                ready_, not_ready = ready_ + (not blocked), not_ready + blocked
    assert ready_ >= 5 and not_ready >= 5


def test_an_estimate_is_the_one_that_is_known_now(full: str, conn: sqlite3.Connection) -> None:
    now = LAST - 6 * HOUR + minutes(95)  # in the middle of a 4H candle
    r = rule("one", chart="4H", conditions=[{"left": "liq_above(5)", "op": "above", "right": "0"},
                                            VOLUME])  # fmt: skip
    row = rows(full, (r,), now)["one", ETH]
    e = load(MarketRepository(conn), ETH, now - timedelta(days=40), now)
    known_now = e.above(now, row["price"], 5)
    assert known_now and row["conditions"][0]["left"] == pytest.approx(known_now)


@pytest.mark.parametrize("chart", ["30M", "1H", "4H"])
def test_an_open_candle_is_made_of_what_has_closed(
    db: str, conn: sqlite3.Connection, chart: str
) -> None:
    r = rule(
        "one", chart=chart, conditions=[
            {"left": "close", "op": "above", "right": "highest(20)"},
            {"left": "high", "op": "above", "right": "low@1"},
            VOLUME,
        ],
    )  # fmt: skip
    now = LAST - 7 * HOUR + minutes(17)  # some seconds count for nothing
    t = floor(now, minutes(5))
    before = rows(db, (r,), now)
    forget_after(conn, t)
    assert rows(db, (r,), now) == before  # nothing after it was read
    row = before["one", ETH]
    step = r.chart.timeframe.duration
    start = floor(t, step)
    m = MarketRepository(conn)
    five = m.get_candles(ETH, Timeframe.M5, start, t)
    slow = m.get_candles(ETH, r.chart.timeframe, start - 20 * step, start)
    assert len(slow) == 20 and row["closes_at"] == (start + step).isoformat()
    close, highest = float(five[-1].close), max(float(c.high) for c in slow)
    first, second, volume = row["conditions"]
    assert (row["price"], first["left"], first["right"]) == (close, close, highest)
    assert first["away_pct"] == pytest.approx((highest / close - 1) * 100, abs=0.001)
    assert first["holds"] is (close > highest)
    assert second["left"] == max(float(c.high) for c in five) > float(five[-1].high)
    average = sum(float(c.volume) for c in slow) / 20
    assert volume["left"] == pytest.approx(sum(float(c.volume) for c in five) / average)
    assert (volume["is_price"], volume["away_pct"]) == (False, None)


def test_the_open_4h_candle_only_counts_for_the_trend_if_it_closes_too(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ends = []
    real = classifier.classify

    def classify(a: Any, i: int, c: Any) -> Any:
        ends.append(a.bars.close_time(i))
        return real(a, i, c)

    monkeypatch.setattr(plans, "classify", classify)
    four = floor(LAST, 4 * HOUR) - 8 * HOUR
    for now, chart, end in (
        (four + minutes(35), "1H", four),
        (four + minutes(215), "1H", four + 4 * HOUR),
        (four + minutes(35), "4H", four + 4 * HOUR),
        (four, "1H", four),
    ):
        ends.clear()
        rows(db, (rule("one", chart=chart),), now)
        assert set(ends) == {end}


def test_a_missing_candle_is_unknown_and_never_guessed(db: str, conn: sqlite3.Connection) -> None:
    now = LAST - 6 * HOUR + minutes(20)
    conn.execute(
        "DELETE FROM candles WHERE symbol=? AND timeframe='5' AND open_time_ms=?",
        (ETH, int((now - minutes(10)).timestamp()) * 1000),
    )
    found = rows(db, (rule("one"),), now)
    x = found["one", ETH]
    assert (x["price"], x["conditions"], x["of"]) == (None, [], 2)
    assert found["one", BTC]["price"] is not None


def test_a_cross_that_was_there_already_is_too_late(db: str) -> None:
    up, down = (
        rule(n, conditions=[{"left": "close", "op": f"crosses_{n}", "right": "sma(5)"}])
        for n in ("above", "below")
    )
    seen = {True: 0, False: 0}
    for k in range(12):
        found = rows(db, (up, down), LAST - k * HOUR)
        for s in COINS:
            for name, op in (("above", 1), ("below", -1)):
                (c,) = found[name, s]["conditions"]
                right_side = (c["left"] - c["right"]) * op > 0
                assert c["too_late"] == (right_side and not c["holds"])
                seen[c["too_late"]] += 1
    assert seen[True] and seen[False]


def test_the_closest_comes_first_and_closed_coins_are_named(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = gather.event_risk

    def risk(c: Any, cfg: Any, s: str, t: Any) -> Any:
        found = real(c, cfg, s, t)
        closed = {"restriction": EventRestriction.BLOCK_NEW_ENTRIES}
        return found.model_copy(update=closed) if s == BTC else found

    monkeypatch.setattr(plans, "event_risk", risk)
    found = plan(db, CFG, both(), COINS, LAST - minutes(30))
    lack = [r["of"] - r["true"] for r in found["rows"]]
    assert lack == sorted(lack) and len(set(lack)) > 1
    assert set(found["closed_coins"]) == {BTC}
    assert found["next_look"] == LAST.isoformat()  # a fixed moment
    later = plan(db, CFG, (), COINS, LAST)
    assert (later["rows"], later["next_look"]) == ([], (LAST + 4 * HOUR).isoformat())


@pytest.mark.usefixtures("looped")
def test_the_dashboard_gets_it_and_nothing_depends_on_it(
    db: str, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = LAST - 28 * HOUR
    d = ready(db, conn, chooses(), start)
    d.at(start + minutes(1))
    at, x = LiveRepository(conn).latest(PLAN)[""]
    assert (at, x["playbook_id"], x["full"]) == (d.now, "trial-design-1", "")
    assert len(x["rows"]) == 12 and x["as_of"] == start.isoformat()

    def broken(*_: Any) -> Any:
        raise RuntimeError("planted")

    monkeypatch.setattr(runner, "plan", broken)
    d.at(start + 4 * HOUR + minutes(1))
    assert [y.outcome for y in d.decisions] == [TrialOutcome.NO_TRADE] * 2
    assert LiveRepository(conn).latest(PLAN)[""][0] == at
    with closing(connect(db)) as c:
        assert c.execute("SELECT count(*) FROM trial_results").fetchone()[0] == 2


def test_timedelta_of_a_look_divides_a_day() -> None:
    assert timedelta(days=1) % timedelta(hours=CFG.trial.look_hours) == timedelta(0)


def test_strategies_are_tested_across_a_candle_that_does_not_exist(
    db: str, conn: sqlite3.Connection
) -> None:
    """The exchange has a few candles that contradict themselves; those stay a hole."""
    rules = both("4H", often=True)
    start, end = LAST - 12 * 24 * HOUR, LAST
    before = history.said(db, CFG, rules, 1, COINS, start, end)
    hole = LAST - 5 * 24 * HOUR + minutes(25)
    conn.execute(
        "DELETE FROM candles WHERE symbol=? AND timeframe='5' AND open_time_ms=?",
        (ETH, int(hole.timestamp()) * 1000),
    )
    after = history.said(db, CFG, rules, 1, COINS, start, end)
    assert sum(map(len, before.values())) > 5
    assert {k: [x.signal.as_of for x in v] for k, v in after.items()} == {
        k: [x.signal.as_of for x in v] for k, v in before.items()
    }
    played = history.play(db, CFG, {"all": history.together(after)}, COINS, (start, end), end)
    assert played["all"].trades
