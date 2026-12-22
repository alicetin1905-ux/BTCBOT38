"""Phase 11: trade memory, counterfactuals, similar setups and calibration. Made-up data."""

from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from btcbot.backtest.market import Tape
from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.committee import CommitteeOutcome
from btcbot.contracts.common import Direction
from btcbot.contracts.memory import (
    Alternative,
    CalibrationStatus,
    DecisionKind,
    DecisionRecord,
    Fact,
    Gate,
    Outcome,
    SetupFeatures,
)
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.supervision import SupervisorVerdict
from btcbot.memory import alternatives as alt
from btcbot.memory.calibration import Scored, calibrate, scored, wilson
from btcbot.memory.collect import collect, features, results
from btcbot.memory.report import overview
from btcbot.memory.similar import similar
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.supervisor.engine import Supervisor
from btcbot.supervisor.rules import Case
from tests.committee_helpers import NOW, R, Room, S, Scripted, by, make_snapshot, signal
from tests.memory_helpers import M5, Path, Row, record, result, review_of
from tests.paper_helpers import FREE, Desk, T, proposal
from tests.strategy_helpers import cfg
from tests.test_risk_engine import complete, meeting, paper

A = Alternative
D = Decimal
DAY = timedelta(days=1)
C = cfg(
    costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0},
    validation={"bootstrap_samples": 1000},
)


def repo() -> MemoryRepository:
    return MemoryRepository(connect(":memory:"))


# ------------------------------------------------- immutable snapshots
def test_the_id_is_the_content() -> None:
    r = record(T)
    again = DecisionRecord.model_validate_json(r.model_dump_json())
    assert again == r
    a = Fact(name="risk", as_of=T, payload="1")
    with pytest.raises(ValueError, match="one fact per name"):
        record(T, facts=(a, a))
    for change in (
        {"entry_price": D(101)},
        {"reasons": ("x",)},
        {"committee_score": 90.0},
        {"facts": (Fact(name="proposal", as_of=T, payload='{"a":1}'),)},
        {"features": SetupFeatures(rsi=20)},
    ):
        with pytest.raises(ValueError):
            DecisionRecord.model_validate({**r.model_dump(), **change})


def test_the_memory_cannot_be_changed() -> None:
    m, r = repo(), record(T)
    assert m.remember(r)
    assert not m.remember(r)
    m.add_outcome(result(r, 1.5))
    for table in ("decision_records", "decision_outcomes"):
        for sql in (f"UPDATE {table} SET payload='x'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                m._c.execute(sql)
    with pytest.raises(ValueError, match="other information"):
        m.remember(record(T, reasons=("changed my mind",), kind="REJECTED"))
    with pytest.raises(ValueError, match="another result"):
        m.add_outcome(result(r, 2))
    assert m.record(r.record_id) == r


def test_a_change_behind_the_back_of_the_database_is_noticed() -> None:
    m, r = repo(), record(T)
    m.remember(r)
    m._c.execute("DROP TRIGGER decision_records_fixed")
    m._c.execute("UPDATE decision_records SET payload=replace(payload, '\"98\"', '\"97\"')")
    with pytest.raises(ValueError, match="record_id"):
        m.record(r.record_id)


def test_a_record_holds_nothing_from_after_the_decision() -> None:
    late = Fact(name="price", as_of=T + timedelta(seconds=1), payload="1")
    with pytest.raises(ValueError, match="not known at the decision: price"):
        record(T, facts=(late,))
    m, r = repo(), record(T)
    m.remember(r)
    for at in (T, T - M5):
        with pytest.raises(ValueError, match="cannot be known"):
            m.add_outcome(result(r, 1, known_at=at))
    with pytest.raises(ValueError, match="remembered"):
        m.add_outcome(result(record(T, "unknown"), 1))


@pytest.mark.parametrize(
    "wrong",
    [
        {"kind": "TRADE", "stopped_by": "RISK_ENGINE", "reasons": ("x",)},
        {"kind": "NO_TRADE", "stopped_by": "COMMITTEE", "reasons": ("x",)},  # with levels
        {"kind": "REJECTED", "stopped_by": None},
        {"stop_loss": None},
        {"setup_id": None},
        {"stop_loss": D(101)},
        {"take_profits": (D(103),)},
    ],
)
def test_a_record_is_complete_and_consistent(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        record(T, **wrong)


# ------------------------------------------------- what is remembered
def _names(r: DecisionRecord) -> set[str]:
    return {f.name for f in r.facts}


def _desk_with_committee() -> Desk:
    """A paper account whose database also holds the committee decision."""
    k = paper()
    s, d = make_snapshot(), meeting()
    c = CommitteeRepository(k.conn)
    c.save_snapshot(s)
    c.save_decision(d, "ETHUSDT", FREE.committee.model_dump_json())
    return k


def test_an_executed_trade_is_remembered_with_everything() -> None:
    p, known = complete()
    k = _desk_with_committee()
    MemoryRepository(k.conn).add_review(known["review"])
    k.submit(p, **known)
    m = MemoryRepository(k.conn)
    assert collect(k.conn, m, FREE) == 1
    r = m.about("PAPER", "p1")
    assert r is not None
    assert (r.kind, r.stopped_by, r.waived, r.complete) == (DecisionKind.TRADE, None, (), True)
    assert _names(r) == {"proposal", "risk", "snapshot", "committee", "supervisor", "btc", "events"}
    assert (r.entry_price, r.stop_loss, r.take_profits) == (D(100), D(98), p.take_profits)
    assert r.committee_score == meeting().final_score
    assert r.features.rsi is None  # the synthetic snapshot has no 15M RSI: not invented
    assert r.features.stop_atr == 1.5
    snap = r.fact("snapshot")
    assert snap is not None
    assert snap.value()["snapshot_id"] == p.snapshot_id
    risk = r.fact("risk")
    assert risk is not None
    assert risk.value()["context"]["code_version"] == r.code_version != "not recorded"
    # Later events change nothing in the record.
    k.bar(100, 100, 100, 100, rule=None)
    assert collect(k.conn, m, FREE) == 0
    assert m.about("PAPER", "p1") == r


@pytest.mark.parametrize(
    ("change", "gate"),
    [
        ({"decision": None}, Gate.COMMITTEE),
        ({"review": None}, Gate.SUPERVISOR),
        ({"events": None}, Gate.RISK_ENGINE),
    ],
)
def test_a_refused_trade_says_who_stopped_it(change: dict[str, Any], gate: Gate) -> None:
    p, known = complete()
    k = paper()
    assert not k.submit(p, **{**known, **change}).approved
    m = MemoryRepository(k.conn)
    collect(k.conn, m, FREE)
    r = m.about("PAPER", "p1")
    assert r is not None
    assert (r.kind, r.stopped_by) == (DecisionKind.REJECTED, gate)
    assert r.reasons
    assert results(k.conn, m) == 0  # there is no account result, also later


def test_information_from_after_the_decision_is_named_and_left_out() -> None:
    p, known = complete()
    late = known["btc"].model_copy(update={"as_of": p.created_at + M5})
    k = paper()
    k.submit(p, **{**known, "btc": late})
    m = MemoryRepository(k.conn)
    collect(k.conn, m, FREE)
    r = m.about("PAPER", "p1")
    assert r is not None
    assert "btc" not in _names(r)
    assert any("dated after the decision" in x and "btc" in x for x in r.reasons)


@pytest.mark.parametrize(
    ("script", "kind", "outcome"),
    [
        # Everybody 60 points: below the threshold, but there was a concrete trade.
        (by({(s, r): {"score": 60} for s in S for r in R if s is not S.CHALLENGE}),
         DecisionKind.REJECTED, CommitteeOutcome.BELOW_THRESHOLD),
        (by({(S.FINAL, R.HEAD_TRADER): {"direction": "NO_TRADE", "strategy_id": None}}),
         DecisionKind.NO_TRADE, CommitteeOutcome.NO_TRADE),
    ],
)  # fmt: skip
def test_what_the_committee_refused_is_remembered(script: Any, kind: Any, outcome: Any) -> None:
    room = Room(script)
    levels: dict[str, Any] = {
        "take_profits": (D(3045), D(3075), D(3105)),
        "as_of": NOW - timedelta(seconds=10),
    }
    risk = signal().risk
    assert risk is not None
    three = risk.model_copy(update={"reward_to_risk": (1.5, 2.5, 3.5)})
    d = room.decide(make_snapshot(candidates=(signal(risk=three, **levels),)))
    assert d.outcome is outcome
    conn = room.repo._conn
    m = MemoryRepository(conn)
    assert collect(conn, m, FREE) == 1
    r = m.about("PAPER", f"committee {d.decision_id}")
    assert r is not None
    assert (r.kind, r.stopped_by) == (kind, Gate.COMMITTEE)
    assert outcome.value in r.reasons[0]
    assert (r.entry_price is not None) == (kind is DecisionKind.REJECTED)
    assert r.disagreements == tuple(x for x in d.disagreements if x)
    assert collect(conn, m, FREE) == 0


def test_a_candidate_that_can_never_be_a_proposal_has_no_levels() -> None:
    low = by({(s, r): {"score": 60} for s in S for r in R if s is not S.CHALLENGE})
    room = Room(low)
    d = room.decide()  # its only candidate has one target instead of three
    m = MemoryRepository(room.repo._conn)
    collect(room.repo._conn, m, FREE)
    r = m.about("PAPER", f"committee {d.decision_id}")
    assert r is not None
    assert (r.kind, r.entry_price) == (DecisionKind.NO_TRADE, None)


def test_a_candidate_on_its_way_is_not_a_decision_yet() -> None:
    room = Room()
    assert room.decide().outcome is CommitteeOutcome.CANDIDATE
    assert collect(room.repo._conn, MemoryRepository(room.repo._conn), FREE) == 0


def test_features_come_from_the_snapshot() -> None:
    from tests.test_supervisor import book

    payload = {
        "timeframes": {
            "240": {"trend": "BULLISH", "regime": {"primary": "BULL_TREND"}},
            "60": {"indicators": {"atr_pct": 0.012}},
            "15": {"indicators": {"rsi": 58.5, "relative_volume": 1.4}},
        },
        "btc_influence": {"LONG": {"score": 71}, "SHORT": {"score": 12}},
        "microstructure": book(spread_bps=0.4).model_dump(mode="json"),
    }
    s = make_snapshot(payload=json.dumps(payload))
    f = features(s, FREE, Direction.LONG, "pullback")
    assert f == SetupFeatures(
        regime="BULL_TREND", trend_4h="BULLISH", rsi=58.5, relative_volume=1.4,
        atr_pct=0.012, btc_score=71, spread_bps=0.4, stop_atr=1.5,
    )  # fmt: skip


# ------------------------------------------------- results
def test_results_are_added_later_and_only_when_final() -> None:
    k = Desk()
    k.submit(proposal())
    m = MemoryRepository(k.conn)
    collect(k.conn, m, FREE, "STUDY x")
    assert results(k.conn, m, "STUDY x") == 0  # the entry is pending
    k.bar(100, 100, 100, 100)
    assert results(k.conn, m, "STUDY x") == 0  # open
    k.bar(98, 98, 98, 98)
    assert results(k.conn, m, "STUDY x") == 1
    assert results(k.conn, m, "STUDY x") == 0
    r = m.about("STUDY x", "p1")
    assert r is not None
    o = m.outcomes(k.now, None)[r.record_id]
    assert (o.net_r, o.known_at, o.filled) == (D(-1), k.now, True)
    assert m.outcomes(k.now - timedelta(milliseconds=1), None) == {}


def test_an_entry_that_never_filled_has_result_zero() -> None:
    k = Desk()
    p = proposal(order_type="LIMIT")
    k.submit(p)
    k.bar(101, 101, 101, 101)
    k.engine.cancel("ETHUSDT", k.now, "too late")
    m = MemoryRepository(k.conn)
    collect(k.conn, m, FREE, "STUDY x")
    assert results(k.conn, m, "STUDY x") == 1
    (o,) = m.outcomes(k.now, None).values()
    assert (o.filled, float(o.net_r)) == (False, 0)
    assert "too late" in o.detail


def test_good_process_and_good_result_are_counted_apart() -> None:
    m, now = repo(), T + DAY
    for i, (waived, r) in enumerate([((), 1.5), ((), -1), ((), -1), (("events_allow",), 3)]):
        x = record(T + i * M5, f"s{i}", waived=waived)
        m.remember(x)
        m.add_outcome(result(x, r, alternative=None))
    got = overview(m, C, now)["process_and_result"]
    assert got == {
        "complete": {"profit": 1, "loss": 2},
        "incomplete": {"profit": 1, "loss": 0},
    }


def test_missed_opportunities_are_counted_per_gate() -> None:
    m = repo()
    for i, (gate, r) in enumerate([("SUPERVISOR", 2), ("SUPERVISOR", -1), ("RISK_ENGINE", -1)]):
        x = record(T + i * M5, f"s{i}", kind="REJECTED", stopped_by=gate)
        m.remember(x)
        m.add_outcome(result(x, r))
    got = overview(m, C, T + DAY)["refused_trades"]
    assert got["SUPERVISOR"] == {"refused": 2, "would_have_won": 1, "sum_r": 1}
    assert got["RISK_ENGINE"] == {"refused": 1, "would_have_won": 0, "sum_r": -1}


# ------------------------------------------------- counterfactuals
def test_plans_are_made_without_any_candle() -> None:
    assert set(inspect.signature(alt.plans).parameters) == {"r", "cfg"}
    r = record(T)
    got = {p.alternative: p for p in alt.plans(r, C)}
    assert set(got) == set(A) - {A.NO_TRADE}

    def levels(a: Alternative) -> tuple[Any, ...]:
        p = got[a]
        return (
            p.direction.value,
            *(float(x) for x in (p.entry_price, p.stop_loss, *p.take_profits)),
        )

    assert levels(A.AS_SIGNALLED) == ("LONG", 100, 98, 103, 105, 107)
    assert levels(A.SMALL_PULLBACK) == ("LONG", 99.5, 98, 103, 105, 107)
    assert levels(A.DEEP_PULLBACK) == ("LONG", 99, 98, 103, 105, 107)
    assert levels(A.SECOND_CONFIRMATION) == ("LONG", 100, 98, 103, 105, 107)
    assert levels(A.TIGHT_STOP) == ("LONG", 100, 98.5, 103, 105, 107)
    assert levels(A.WIDE_STOP) == ("LONG", 100, 97, 103, 105, 107)
    assert levels(A.NEAR_TARGETS) == ("LONG", 100, 98, 102, 103, 104)
    assert levels(A.FAR_TARGETS) == ("LONG", 100, 98, 104, 108, 112)
    assert levels(A.OPPOSITE) == ("SHORT", 100, 102, 97, 95, 93)
    assert levels(A.OPPOSITE) == tuple(
        x if isinstance(x, str) else float(x)
        for x in _mirror(alt.plans(record(T, side="SHORT"), C)[0])
    )


def _mirror(p: Any) -> tuple[Any, ...]:
    return (p.direction.value, p.entry_price, p.stop_loss, *p.take_profits)


def test_a_refusal_without_a_trade_has_no_alternatives() -> None:
    none: dict[str, Any] = {
        "strategy_id": None,
        "strategy_version": None,
        "setup_id": None,
        "direction": None,
        "entry_price": None,
        "stop_loss": None,
        "take_profits": (),
    }
    r = record(T, kind="NO_TRADE", stopped_by="COMMITTEE", reasons=("x",), **none)
    assert alt.plans(r, C) == []


def follow(rows: list[Row], at: Any = T, **kw: Any) -> dict[Alternative, Outcome]:
    r = record(at)
    path = Path(T, rows, **kw)
    out = alt.measure([r], lambda _: set(), path, C)
    return {o.alternative: o for o in out if o.alternative}


def rise(a: float, b: float) -> list[Row]:
    """Half a point per bar, so no bar holds two levels at once."""
    n = round((b - a) * 2)
    return [(a + i / 2, a + (i + 1) / 2, a + i / 2, a + (i + 1) / 2) for i in range(n)]


UP: list[Row] = [(100, 101, 99.8, 101), (101, 108, 101, 107.5)]


def test_what_followed_is_calculated_by_hand() -> None:
    got = follow(rise(100, 108))
    # 40% at 103, 30% at 105, 30% at 107: 1.5, 2.5 and 3.5 R.
    assert got[A.AS_SIGNALLED].net_r == D("2.4")
    assert got[A.AS_SIGNALLED].known_at == T + 15 * M5  # 107 must be passed, not touched
    assert got[A.TIGHT_STOP].net_r == pytest.approx(D("3.2"))
    assert got[A.WIDE_STOP].net_r == D("1.6")
    assert got[A.NEAR_TARGETS].net_r == pytest.approx(D("1.45"))
    assert got[A.OPPOSITE].net_r == D(-1)
    for a in (A.SMALL_PULLBACK, A.DEEP_PULLBACK):
        assert (got[a].filled, float(got[a].net_r)) == (False, 0)
    # The first bar closes far higher: the entry at 101 is too late then.
    assert not follow(UP)[A.SECOND_CONFIRMATION].filled


def test_a_pullback_enters_after_the_bar_that_reached_it() -> None:
    got = follow([(100, 100, 98.9, 99.2), *rise(99.2, 107.7)])
    o = got[A.SMALL_PULLBACK]
    assert o.filled
    unit = D("1.2")  # from 99.2 to 98
    want = (D("3.8") * D("0.4") + D("5.8") * D("0.3") + D("7.8") * D("0.3")) / unit
    assert o.net_r == pytest.approx(want)
    assert not got[A.DEEP_PULLBACK].filled  # 99 was touched, but never the close


def test_a_pullback_through_the_stop_is_no_entry() -> None:
    got = follow([(100, 100, 97.9, 99.2), (99.2, 108, 99.2, 108)])
    assert not got[A.SMALL_PULLBACK].filled
    assert "stop was reached" in got[A.SMALL_PULLBACK].detail
    assert got[A.AS_SIGNALLED].net_r == -1


def test_a_second_confirmation_enters_one_bar_later() -> None:
    got = follow([(100, 100.3, 99.9, 100.2), (100.2, 108, 100.2, 108)])
    o = got[A.SECOND_CONFIRMATION]
    assert o.filled
    assert o.net_r < got[A.AS_SIGNALLED].net_r


def test_unknown_is_not_zero() -> None:
    """The candles stop while the trade is open: no result at all."""
    got = follow([(100, 100.5, 99.5, 100)], end=T + DAY)
    assert A.AS_SIGNALLED not in got
    assert A.OPPOSITE not in got
    assert got[A.SMALL_PULLBACK].filled is False
    # The candles stop while the entry is still possible.
    assert A.SMALL_PULLBACK not in follow([(100, 100.5, 99.6, 100)], end=T + 2 * M5)
    # One candle is missing: also unknown, for a trade and for an entry.
    r, path = record(T), Path(T, [(100, 100.5, 99.6, 100)])
    path.gap = T + 3 * M5
    known = {o.alternative for o in alt.measure([r], lambda _: set(), path, C)}
    assert known == {A.SECOND_CONFIRMATION}  # its three bars were there: no entry


def test_nothing_after_the_end_is_read() -> None:
    r, path = record(T), Path(T, [(100, 100.5, 99.5, 100)], end=T + 3 * DAY)
    alt.measure([r], lambda _: set(), path, C)
    assert max(path.asked) < path.end
    assert min(path.asked) >= T


def test_an_order_between_two_bars_waits_for_the_next_one() -> None:
    assert alt.next_open(T) == T
    assert alt.next_open(T + timedelta(seconds=1)) == T + M5
    late = follow([(100, 90, 90, 90), *UP], at=T + timedelta(seconds=61))
    assert late[A.AS_SIGNALLED].filled is True


def _many(n: int, base: Any, other: Any, a: Alternative = A.NEAR_TARGETS) -> list[Any]:
    rng = np.random.default_rng(5)
    records = [record(T + i * DAY, f"s{i}") for i in range(n)]
    noise = rng.normal(0, 1, n)
    x = {r.record_id: result(r, round(base + noise[i], 6)) for i, r in enumerate(records)}
    y = {
        r.record_id: result(r, round(other + noise[i] + rng.normal(0, 0.2), 6), alternative=a)
        for i, r in enumerate(records)
    }
    return alt.lessons(records, {A.AS_SIGNALLED: x, a: y}, C)


@pytest.mark.parametrize(
    ("n", "other", "verdict"),
    [
        (99, 1, "INSUFFICIENT_SAMPLE"),
        (100, 1, "HELPS"),
        (100, -1, "HARMS"),
        (100, 0, "NO_EVIDENCE"),
    ],
)
def test_one_lesson_needs_many_trades(n: int, other: float, verdict: str) -> None:
    found = {x.alternative: x for x in _many(n, 0, other)}
    x = found[A.NEAR_TARGETS]
    assert (x.trades, x.verdict) == (n, verdict)
    assert (x.difference_r is None) == (verdict == "INSUFFICIENT_SAMPLE")
    assert found[A.OPPOSITE].verdict == "INSUFFICIENT_SAMPLE"  # not measured
    assert found[A.NO_TRADE].trades == n  # always known: zero


def test_not_trading_is_compared_too() -> None:
    lose = {x.alternative: x for x in _many(120, -0.6, 0)}[A.NO_TRADE]
    win = {x.alternative: x for x in _many(120, 0.6, 0)}[A.NO_TRADE]
    assert (lose.verdict, win.verdict) == ("HELPS", "HARMS")


def test_a_setup_counts_once() -> None:
    a, b = record(T, "s", subject="1"), record(T + M5, "s", subject="2")
    c = record(T + 2 * M5, "s", subject="3", source="STUDY x")
    other = record(T, "s", subject="4", strategy_version="1.0.1")
    assert alt.one_per_setup([b, a, c]) == [a]
    study_first = record(T - M5, "s", subject="5", source="STUDY x")
    assert alt.one_per_setup([study_first, b, a]) == [a]  # the paper account wins
    assert len(alt.one_per_setup([a, other])) == 2


# ------------------------------------------------- similar setups
def _past(
    n: int, r: float = 0.5, days: int = 1, **over: Any
) -> tuple[list[DecisionRecord], dict[str, Outcome]]:
    rng = np.random.default_rng(6)
    out, known = [], {}
    for i in range(n):
        f = SetupFeatures(
            regime="BULL_TREND", trend_4h="BULLISH", rsi=55 + rng.normal(0, 5),
            relative_volume=1.5 + rng.normal(0, 0.2), atr_pct=0.01 + rng.normal(0, 0.002),
            btc_score=70 + rng.normal(0, 8), room_r=3, stop_atr=1 + rng.normal(0, 0.1),
        )  # fmt: skip
        x = record(T + i * days * DAY, f"s{i}", **{"features": f, **over})
        out.append(x)
        known[x.record_id] = result(x, round(r + rng.normal(0, 0.5), 6))
    return out, known


def ask(records: list[DecisionRecord], known: Mapping[str, Outcome], at: Any, **over: Any) -> Any:
    now = {
        "now": record(T).features,
        "regime": RegimeLabel.BULL_TREND,
        "strategy": ("trend", "1.0.0"),
        "direction": Direction.LONG,
        **over,
    }
    return similar(now["now"], now["regime"], now["strategy"], now["direction"], at, records,
                   known, C)  # fmt: skip


def test_similar_setups_give_a_sample_and_its_limits() -> None:
    records, known = _past(200)
    a = ask(records, known, T + 300 * DAY)
    assert a.candidates == 200
    assert 30 <= a.found <= 100
    assert a.sufficient
    assert a.low < 0.5 < a.high
    assert a.sources == {"PAPER": a.found}
    assert a.limitations
    assert any("spread_bps" in x for x in a.limitations)
    assert "spread_bps" not in a.compared_on


def test_only_results_known_at_the_moment_count() -> None:
    records, known = _past(200)
    at = T + 100 * DAY
    before = ask(records, known, at)
    assert before.candidates == 100
    # What came later may be anything: the answer is the same.
    wild = {
        k: o.model_copy(update={"net_r": D(99)}) if o.known_at > at else o for k, o in known.items()
    }
    assert ask(records, wild, at) == before
    assert ask([r for r in records if r.as_of < at], known, at) == before
    # Decided before, but the result came after.
    slow = {k: o.model_copy(update={"known_at": at + M5}) for k, o in known.items()}
    assert ask(records, slow, at).candidates == 0


def test_too_few_gives_no_average() -> None:
    records, known = _past(29, days=5)  # more than 8 weeks
    a = ask(records, known, T + 300 * DAY)
    assert (a.sufficient, a.average_r, a.win_rate, a.low) == (False, None, None, None)
    assert any("fewer than 30" in x for x in a.limitations)


@pytest.mark.parametrize(
    "over",
    [
        {"strategy": ("trend", "1.0.1")},  # another version
        {"strategy": ("breakout", "1.0.0")},
        {"direction": Direction.SHORT},
        {"regime": RegimeLabel.RANGE},
    ],
)
def test_other_versions_directions_and_regimes_do_not_count(over: dict[str, Any]) -> None:
    records, known = _past(60)
    assert ask(records, known, T + 300 * DAY, **over).candidates == 0


def test_a_different_market_is_not_similar() -> None:
    records, known = _past(60)
    far = record(T).features.model_copy(update={"rsi": 95.0, "btc_score": 5.0, "atr_pct": 0.05})
    assert ask(records, known, T + 300 * DAY, now=far).found == 0
    against = record(T).features.model_copy(update={"trend_4h": "BEARISH"})
    assert ask(records, known, T + 300 * DAY, now=against).found == 0
    little = SetupFeatures(regime="BULL_TREND", trend_4h="BULLISH", rsi=55, btc_score=70)
    assert ask(records, known, T + 300 * DAY, now=little).found == 0


# ------------------------------------------------- calibration
def _scores(n: int, honest: bool, seed: int = 3) -> list[Scored]:
    rng = np.random.default_rng(seed)
    score = rng.uniform(0.3, 0.9, n)
    chance = score if honest else np.full(n, 0.4)
    return [Scored(float(s), bool(rng.uniform() < c)) for s, c in zip(score, chance, strict=True)]


def test_a_score_is_a_probability_only_when_measured() -> None:
    good = calibrate(_scores(3000, True), T, C)
    assert good.status is CalibrationStatus.CALIBRATED, good.reasons
    assert good.probability(80) == 0.8
    assert good.brier is not None
    assert good.brier_of_base_rate is not None
    assert good.brier < good.brier_of_base_rate
    assert sum(b.trades for b in good.bins) == good.trades == 3000
    bad = calibrate(_scores(3000, False), T, C)
    assert bad.status is CalibrationStatus.NOT_CALIBRATED
    assert bad.probability(80) is None
    few = calibrate(_scores(199, True), T, C)
    assert (few.status, few.bins, few.brier) == (CalibrationStatus.INSUFFICIENT_SAMPLE, (), None)
    assert few.probability(80) is None


def test_brier_and_log_loss_by_hand() -> None:
    x = [Scored(0.8, True)] * 160 + [Scored(0.8, False)] * 40
    c = calibrate(x, T, C)
    assert c.brier == pytest.approx(0.8 * 0.04 + 0.2 * 0.64)
    assert c.log_loss == pytest.approx(-(0.8 * np.log(0.8) + 0.2 * np.log(0.2)))
    assert c.calibration_error == pytest.approx(0)
    # Perfect, but one group shows nothing about other scores.
    a = [Scored(0.8, True)] * 160 + [Scored(0.8, False)] * 40
    b = [Scored(0.89, True)] * 178 + [Scored(0.89, False)] * 22
    one = calibrate(a + b, T, C)
    assert one.brier is not None
    assert one.brier_of_base_rate is not None
    assert one.brier < one.brier_of_base_rate
    assert (len(one.bins), one.status) == (1, CalibrationStatus.NOT_CALIBRATED)


def test_small_groups_are_joined() -> None:
    x = _scores(400, True) + [Scored(0.05, False)] * 3 + [Scored(0.99, True)] * 2
    c = calibrate(x, T, C)
    assert min(b.trades for b in c.bins) >= C.memory.min_bin_trades
    assert sum(b.trades for b in c.bins) == 405


def test_wilson_interval() -> None:
    # Known value: 8 of 10 at 95% is 0.490 to 0.943.
    assert wilson(8, 10, 95) == pytest.approx((0.4902, 0.9433), abs=1e-4)
    assert wilson(0, 10, 95)[0] == pytest.approx(0)
    assert wilson(10, 10, 95)[1] == 1


def test_refused_trades_count_for_calibration_and_later_results_do_not() -> None:
    a = record(T, "a", committee_score=80)
    b = record(T, "b", kind="REJECTED", stopped_by="COMMITTEE", committee_score=40)
    c = record(T, "c")  # without a score
    known = {r.record_id: result(r, 1) for r in (a, b, c)}
    assert sorted(x.score for x in scored([a, b, c], known, T + M5)) == [0.4, 0.8]
    assert scored([a, b, c], known, T) == []


# ------------------------------------------------- the whole path
def test_a_study_account_goes_into_the_memory(tmp_path: Any) -> None:
    from tests.backtest_helpers import FREE as CHEAP
    from tests.backtest_helpers import UP as WIN
    from tests.backtest_helpers import T as START
    from tests.backtest_helpers import idea, market, play

    prices = market({START: WIN})
    m, seen = repo(), []

    def keep(conn: sqlite3.Connection) -> None:
        seen.append((collect(conn, m, CHEAP, "STUDY x"), results(conn, m, "STUDY x")))

    sim = play([idea()], prices, keep=keep)
    assert seen == [(1, 1)]
    (r,) = m.records(START + DAY)
    assert r.kind is DecisionKind.TRADE
    assert not r.complete  # no committee, no events: named as waived
    assert {"committee", "supervisor", "events_allow"} <= set(r.waived)
    (o,) = m.outcomes(START + DAY, None).values()
    assert o.net_r == sim.trades[0].net_r
    tape = Tape(prices, CHEAP, START + 4 * DAY)
    more = {x.alternative: x for x in alt.measure([r], m.has, tape, CHEAP)}
    assert more[A.AS_SIGNALLED].net_r == pytest.approx(o.net_r)


def test_the_supervisor_stops_and_the_memory_keeps_the_review() -> None:
    p, known = complete()
    k = _desk_with_committee()
    m = MemoryRepository(k.conn)
    no = review_of(p, p.created_at, SupervisorVerdict.REJECT)
    m.add_review(no)
    k.submit(p, **{**known, "review": no})
    collect(k.conn, m, FREE)
    r = m.about("PAPER", "p1")
    assert r is not None
    assert (r.stopped_by, "supervisor" in _names(r)) == (Gate.SUPERVISOR, True)


@pytest.mark.parametrize(
    ("answer", "verdict", "traded"),
    [
        ({}, SupervisorVerdict.APPROVE, True),
        ({"verdict": "REDUCE_RISK"}, SupervisorVerdict.REDUCE_RISK, True),
        ({"verdict": "REJECT"}, SupervisorVerdict.REJECT, False),
    ],
)
def test_from_committee_to_memory(answer: Any, verdict: SupervisorVerdict, traded: bool) -> None:
    """Every real part in a row: committee, supervisor, Risk Engine, paper account, memory."""
    from tests.test_supervisor import YES, analogues, book

    room = Room()
    s = make_snapshot()
    d = room.decide(s)
    p, known = complete(committee_decision_id=d.decision_id)
    k, at = paper(), p.created_at
    c = CommitteeRepository(k.conn)
    c.save_snapshot(s)
    c.save_decision(d, "ETHUSDT", FREE.committee.model_dump_json())
    m = MemoryRepository(k.conn)
    look = Case(
        p, s, d, analogues(as_of=at), known["regime"], known["btc"], book(as_of=at),
        known["events"], StrategyStatus.APPROVED,
    )  # fmt: skip
    sup = Supervisor(cfg(), Scripted(lambda _: {**YES, **answer}), c, m, clock=lambda: at)
    r = asyncio.run(sup.review(look))
    assert r.verdict is verdict
    a = k.submit(p, **{**known, "decision": d, "review": r})
    assert a.approved is traded
    collect(k.conn, m, FREE)
    x = m.about("PAPER", p.proposal_id)
    assert x is not None
    assert (x.kind is DecisionKind.TRADE) is traded
    assert x.stopped_by is (None if traded else Gate.SUPERVISOR)
    fact = x.fact("supervisor")
    assert fact is not None
    assert fact.value()["review_id"] == r.review_id
