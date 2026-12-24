"""The AI trial on every candle since 2020: the halving cycle, a test per year, strategies that are
tried again, and trading that goes on meanwhile. No real AI is ever asked."""

# ruff: noqa: F811 - the fixtures of test_trial
from __future__ import annotations

import asyncio
import itertools
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from btcbot.backtest.market import Tape
from btcbot.contracts.committee import TrialRole
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import FundingRate
from btcbot.contracts.trial import (
    METHOD,
    Chart,
    Condition,
    Op,
    Playbook,
    Rule,
    RuleTest,
    Side,
    Trend,
    YearTest,
)
from btcbot.contracts.trial import TestedRule as Judged
from btcbot.core.time import floor
from btcbot.data.ingest import IngestReport
from btcbot.data.rest_client import BybitRestClient
from btcbot.orchestrator import desk as desks
from btcbot.orchestrator.desk import Upkeep
from btcbot.orchestrator.trial import Apartment
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.trial import cycle, history, prompts, strategist
from btcbot.trial.account import register, wanted
from btcbot.trial.history import Played, figures, play, said, years
from btcbot.trial.language import LanguageError, read, read_rule, without_cycle
from btcbot.trial.material import history_text, live_text
from btcbot.trial.mind import NoAnswerError
from btcbot.trial.strategist import Periods, accounts, design, lessons, rules_of, signals
from tests.backtest_helpers import ETH
from tests.dashboard_helpers import bars
from tests.test_trial import (  # noqa: F401 - fixtures
    CFG,
    DAY,
    HOUR,
    LAST,
    NOTES,
    Desk,
    book_of,
    both,
    chooses,
    conn,
    db,
    here,
    known,
    looped,
    mind,
    minutes,
    quick,
    ready,
    rule,
    trade,
    world,
    written,
)
from tests.test_watch import BTC

UP = {"left": "cycle_up", "op": "above", "right": "0"}
DOWN = {"left": "cycle_up", "op": "below", "right": "1"}
CROSS = {"left": "close", "op": "crosses_above", "right": "ema(20)"}


def day(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# ----------------------------------------------------------------------- the cycle
def test_the_phases_are_those_of_the_owner() -> None:
    """500 days before until 500 days after a halving. The start is what was expected then: the
    halving of 2024 came 18 days early, so the rise of 2022 was expected a little later."""
    found = [
        (p.rising, f"{p.start:%Y-%m-%d}")
        for p in cycle.phases(day("2020-01-01"), day("2027-01-01"))
    ]
    assert found == [
        (True, "2020-01-01"), (False, "2021-09-23"), (True, "2022-12-26"),
        (False, "2025-09-02"), (True, "2026-12-04"),
    ]  # fmt: skip
    text = cycle.now_text(day("2026-12-24"))
    assert "977 days ago (2024-04-20)" in text and "RISING, since 2026-12-04" in text


def test_every_moment_agrees_with_its_phase() -> None:
    parts = cycle.phases(day("2017-01-01"), day("2034-01-01"))
    assert all(a.end == b.start and a.rising != b.rising for a, b in itertools.pairwise(parts))
    for p in parts:
        t = p.start
        while t < p.end:
            now = cycle.phase(t)
            assert now.rising == p.rising and now.start <= t < now.end
            t += 5 * DAY


def test_a_halving_is_not_known_before_it_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the later halvings in the list every earlier moment is the same."""
    moments = [day("2016-08-01") + k * 7 * DAY for k in range(195)]
    assert moments[-1] < cycle.HALVINGS[2]
    before = [(cycle.phase(t), cycle.now_text(t)) for t in moments]
    monkeypatch.setattr(cycle, "HALVINGS", cycle.HALVINGS[:2])
    assert [(cycle.phase(t), cycle.now_text(t)) for t in moments] == before


def test_a_halving_that_is_not_in_the_list_counts_from_its_expected_day() -> None:
    assert "44 days ago (2028-04-17)" in cycle.now_text(day("2028-06-01"))
    assert cycle.rising(day("2029-08-01")) and not cycle.rising(day("2029-10-01"))


# -------------------------------------------------------------------- the language
@pytest.mark.parametrize(
    ("left", "op", "right"),
    [("cycle_up", "above", "1"), ("cycle_up", "crosses_above", "0"), ("cycle_up", "below", "0"),
     ("0", "above", "cycle_up"), ("close", "above", "cycle_up"), ("cycle_up@3", "above", "0")],
)  # fmt: skip
def test_the_cycle_has_two_forms_and_no_other(left: str, op: str, right: str) -> None:
    for good in (UP, DOWN):
        read(Condition.model_validate(good))
    with pytest.raises(LanguageError):
        read(Condition(left=left, op=Op(op), right=right))


def test_the_cycle_alone_is_no_strategy() -> None:
    with pytest.raises(LanguageError, match="alone"):
        read_rule(rule("only-up", conditions=[UP]))
    r = rule("one", conditions=[CROSS, UP])
    assert without_cycle(r) == rule("one", conditions=[CROSS])
    assert without_cycle(rule("one")) is None


@pytest.fixture
def turn(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """The cycle turns from rising to falling 15 days before the last candle."""
    t = LAST - 15 * DAY
    monkeypatch.setattr(cycle, "HALVINGS", (t - cycle.AROUND,))
    return t


def test_a_strategy_with_the_cycle_speaks_only_in_its_phase(db: str, turn: datetime) -> None:
    how = {"trend": "SIDEWAYS", "chart": "1H"}
    rules = [
        rule("all", **how), rule("up-only", **how, conditions=[CROSS, UP]),
        rule("down-only", **how, conditions=[CROSS, DOWN]),
    ]  # fmt: skip
    found = said(db, CFG, rules, 1, (BTC, ETH), LAST - 30 * DAY, LAST)
    at = {k: [(x.signal.symbol, x.signal.as_of) for x in v] for k, v in found.items()}
    assert at["up-only"] == [x for x in at["all"] if x[1] < turn] != []
    assert at["down-only"] == [x for x in at["all"] if x[1] >= turn] != []


# ------------------------------------------------------------------- a test per year
def test_the_calculations_that_are_left_out_change_no_signal(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = (*both(), *(r.model_copy(update={"name": f"m-{r.name}"}) for r in both("30M")))
    with_ = (db, CFG, rules, 1, (BTC, ETH), LAST - 8 * DAY, LAST)
    quickly = said(*with_)
    monkeypatch.setattr(history, "PLAIN", frozenset())
    assert sum(map(len, quickly.values())) > 10
    full = said(*with_)
    for k, v in quickly.items():
        assert [x.signal for x in full[k]] == [x.signal for x in v]
        assert [x.btc for x in full[k]] == [x.btc for x in v]


def test_years_follow_each_other() -> None:
    a, b = day("2023-03-01"), day("2025-01-01")
    assert years(a, b) == [(a, day("2024-01-01")), (day("2024-01-01"), b)]
    assert years(a, a) == []


def test_in_parts_the_signals_are_the_same(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A part starts with 36 days of candles before it, like the program after a start."""
    a, cut = LAST - 24 * DAY, floor(LAST - 9 * DAY, DAY)
    whole = said(db, CFG, both(), 1, (BTC, ETH), a, LAST)
    monkeypatch.setattr(strategist, "years", lambda *_: [(a, cut), (cut, LAST)])
    parts = asyncio.run(signals(here, db, CFG, both(), 1, (BTC, ETH), a, LAST))
    assert sum(map(len, parts.values())) > 10

    def seen(x: Any) -> Any:
        return {k: [(s.signal.symbol, s.signal.as_of, s.signal.stop_loss) for s in v]
                for k, v in x.items()}  # fmt: skip

    order = {k: sorted(v, key=lambda s: (s[1], s[0])) for k, v in seen(whole).items()}
    assert seen(parts) == order


def test_every_year_has_an_account_of_its_own(db: str) -> None:
    a, b, c = LAST - 24 * DAY, floor(LAST - 9 * DAY, DAY), LAST
    found = {"x": [s for v in said(db, CFG, both(), 1, (BTC, ETH), a, c).values() for s in v]}
    parts = [(a, b), (b, c)]
    both_ = asyncio.run(accounts(here, db, CFG, found, (BTC, ETH), parts))["x"]
    one, two = (play(db, CFG, found, (BTC, ETH), p, c)["x"] for p in parts)
    assert one.trades and two.trades
    assert both_ == figures([one, two])
    assert both_.trades == len(one.trades) + len(two.trades)
    # The second part starts with the full balance, whatever the first one lost.
    later = {"x": [s for s in found["x"] if s.signal.as_of >= b]}
    assert play(db, CFG, later, (BTC, ETH), (b, c), c)["x"] == two


def test_the_figures_of_all_years_together() -> None:
    t = figures([
        Played(2021, 9, ((1.0, 50.0), (-1.0, -40.0), (2.0, 90.0)), 100.0, 5.0),
        Played(2022, 7, tuple((-0.5, -10.0) for _ in range(4)), -40.0, 12.0),
        Played(2023, 0, (), 0.0, 0.0),
    ])  # fmt: skip
    assert (t.signals, t.trades, t.net_pnl, t.max_drawdown_pct) == (16, 7, 60.0, 12.0)
    assert t.average_r == pytest.approx(0.0) and t.win_rate == pytest.approx(2 / 7)
    assert t.without_best_5 == pytest.approx(-0.75)
    assert t.profit_factor == pytest.approx(140 / 80)
    assert [(y.year, y.trades, y.average_r) for y in t.years] == [
        (2021, 3, pytest.approx(2 / 3)), (2022, 4, -0.5), (2023, 0, None),
    ]  # fmt: skip


# ------------------------------------------------------------------------ material
def test_the_ai_reads_the_cycle_and_no_candle_after_the_end(db: str, turn: datetime) -> None:
    p = Periods.until(LAST, CFG)
    text = history_text(db, CFG, ETH, p.read, p.unseen)
    assert "THE HALVING CYCLE" in text and "ONLY IN THE RISING PHASES" in text
    assert f"{ETH} 1W" in text and "can be chance" in text
    d = p.unseen + DAY
    while d < LAST:
        assert f"{d:%Y-%m-%d}" not in text
        d += DAY
    live = live_text(db, CFG, (BTC, ETH), (), LAST).text
    assert "FALLING, since" in live and "RISING 2" in live


def test_the_question_about_seven_years_fits() -> None:
    """Rows in the longest possible form, for a coin that exists since 2020."""
    from btcbot.trial.material import READ_ROWS, STRETCH

    weeks, stretches = 7 * 53, 5
    rows = weeks + sum(READ_ROWS.values()) + stretches * STRETCH
    assert rows * 36 < 0.9 * CFG.committee.ai.max_prompt_bytes


# -------------------------------------------------------------- tried, and tried again
def judged(r: Rule, average: float, kept: bool, **more: Any) -> Judged:
    t = RuleTest(signals=60, trades=40, average_r=average, without_best_5=average - 0.1)
    return Judged(rule=r, design=t, kept=kept, why="synthetic", **more)


def half(trial_id: str, made: datetime, number: int = 1, method: int = METHOD) -> Playbook:
    """A strategy for SIDEWAYS is used; those for BULL and BEAR lost."""
    side = rule("side", conditions=[{"left": "close", "op": "above", "right": "sma(2)"}])
    secret = RuleTest(signals=9, trades=7, average_r=-0.7777, net_pnl=-777.77)
    return book_of(trial_id, [side], made, number, method).model_copy(
        update={
            "observations": {ETH: {Trend.BULL: ("seen before",)}},
            "rules": (
                judged(side, 0.3, True, unseen=secret),
                judged(rule("bull-one", trend="BULL"), -0.2, False, unseen=secret),
            ),
            "tried": (judged(rule("bear-one", trend="BEAR"), -0.4, False),),
        }
    )


def test_lessons_say_what_was_tried_and_nothing_about_the_newest_candles() -> None:
    old, new = half("t", LAST - DAY), half("t", LAST, 2)
    rows, count = lessons([new, old])
    assert count == 3 and len(rows) == 3  # the same strategy counts once
    assert {r["verdict"] for r in rows} == {"used", "synthetic"}
    assert "0.7777" not in json.dumps(rows) and "777.77" not in json.dumps(rows)
    rows, count = lessons([new, old], [Trend.BEAR])
    assert count == 3 and [r["trend"] for r in rows] == ["BEAR"]
    assert lessons([]) == ([], 0)


def test_only_trends_without_a_strategy_are_written_again(
    db: str, conn: sqlite3.Connection, quick: dict[Any, Any]
) -> None:
    repo = TrialRepository(conn)
    trial = register(repo, CFG, LAST - 3 * HOUR)
    first = half(trial.trial_id, LAST - DAY).model_copy(update={"full_at": LAST - 3 * DAY})
    assert first.without == (Trend.BULL, Trend.BEAR)
    offer = [
        rule("new-bull", trend="BULL"), rule("new-bear", trend="BEAR", direction="SHORT"),
        rule("not-asked"), rule("side", trend="BULL"),
    ]  # fmt: skip
    m = mind(conn, lambda _: written(offer))
    book = asyncio.run(design(m, here, db, CFG, trial, 2, books=[first], again=True))
    asked = m.provider.requests  # type: ignore[union-attr]
    assert [r.role for r in asked] == [TrialRole.STRATEGIST] * 2  # the candles are not read again
    assert "seen before" in asked[0].shared
    assert "one for BULL, one for BEAR, and" in asked[0].task
    assert "TRIED BEFORE" in asked[0].task and "3 different strategies" in asked[0].task
    assert all("0.7777" not in r.task + r.shared for r in asked)
    assert "no strategy for SIDEWAYS was asked" in asked[1].task
    assert "side: the name is used twice" in asked[1].task
    assert [x.rule.name for x in book.rules] == ["new-bull", "new-bear", "side"]
    assert book.asked_for == (Trend.BULL, Trend.BEAR)
    assert (book.full_at, book.made_at, book.method) == (LAST - 3 * DAY, LAST, METHOD)
    assert [x.rule.name for x in book.tried] == ["new-bull", "new-bear"]


def test_a_strategy_with_the_cycle_is_tested_without_it_too(
    db: str, conn: sqlite3.Connection, quick: dict[Any, Any], turn: datetime
) -> None:
    offer = [rule("with-cycle", conditions=[CROSS, UP]), rule("plain")]
    m = mind(conn, lambda r: NOTES if r.role is TrialRole.READER else written(offer))
    trial = register(TrialRepository(conn), CFG, LAST - 3 * HOUR)
    book = asyncio.run(design(m, here, db, CFG, trial, 1))
    with_, plain = book.rules
    assert plain.without_cycle is None and with_.without_cycle == plain.design
    assert "average_r_without_the_cycle" in m.provider.requests[-1].task  # type: ignore[union-attr]
    assert [x.rule.name for x in book.rules] == ["with-cycle", "plain"]
    # The newest candles are all in the falling phase: one of the two is silent there.
    assert with_.unseen is not None and with_.unseen.signals == 0
    assert plain.unseen is not None and plain.unseen.signals > 0


def test_the_newest_candles_decide_nothing(db: str) -> None:
    """With other candles after the studied part every figure and verdict is the same."""
    p = Periods.until(LAST, CFG)
    rules = (*both(), rule("with-cycle", conditions=[CROSS, UP]))

    def judge() -> Any:
        draft = strategist._try(here, db, CFG, (BTC, ETH), 1, p, ("", rules, ()), ())
        d = asyncio.run(draft)
        return d.alone, d.without_cycle, d.verdict, d.all

    before = judge()
    with closing(connect(db)) as c:
        c.execute(
            "UPDATE candles SET high='90000', low='1' WHERE open_time_ms >= ?",
            (int(p.unseen.timestamp()) * 1000,),
        )
    assert judge() == before
    assert sum(t.trades for t in before[0].values()) > 10


def test_a_repair_may_not_replace_what_works() -> None:
    raw = written([rule("side", trend="BULL"), rule("other"), rule("fine", trend="BULL")])
    reply = prompts.DesignReply.model_validate_json(json.dumps(raw))
    good, refused = rules_of(reply, [Trend.BULL], ["side"])
    assert [r.name for r in good] == ["fine"] and len(refused) == 2


# ------------------------------------------------------------------------- the loop


@pytest.mark.usefixtures("looped")
def test_a_trend_without_a_strategy_is_tried_again_the_next_day(
    db: str, conn: sqlite3.Connection
) -> None:
    start = LAST - 3 * DAY
    d = ready(db, conn, lambda r: written([rule("new-bull", trend="BULL")]), start)
    trial = d.repo.newest()
    assert trial is not None
    d.repo.add_playbook(half(trial.trial_id, d.now, 2))
    d.at(start + 20 * HOUR + minutes(9))  # not on a close to decide at
    assert d.loaded == [] and len(d.repo.playbooks(trial.trial_id)) == 2
    d.at(start + DAY + minutes(9))
    book = d.repo.playbook(trial.trial_id)
    assert book is not None and book.number == 3 and book.asked_for == (Trend.BULL, Trend.BEAR)
    assert "side" in {x.rule.name for x in book.rules}
    assert book.all_written == start - minutes(1)


@pytest.mark.usefixtures("looped")
def test_strategies_of_the_old_method_are_replaced_at_once(
    db: str, conn: sqlite3.Connection
) -> None:
    start = LAST - 2 * DAY
    d = Desk(db, conn, chooses(), start)
    t = register(d.repo, CFG, start - DAY)
    d.repo.add_playbook(book_of(t.trial_id, both("4H"), start - DAY, method=1))
    d.at(start + minutes(9))
    books = d.repo.playbooks(t.trial_id)
    assert [(b.number, b.method) for b in books] == [(2, METHOD), (1, 1)]
    assert d.repo.newest() == t  # the same trial: both accounts go on


@pytest.mark.usefixtures("looped")
def test_the_trial_decides_while_strategies_are_written(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 40 * HOUR
    d = Desk(db, conn, chooses(trade()), start - minutes(1))
    t = register(d.repo, CFG, d.now)
    d.repo.add_playbook(book_of(t.trial_id, both("4H", often=True), d.now, method=1))

    async def go() -> None:
        loading = asyncio.Event()

        async def slow(_: datetime, tell: Any) -> bool:
            tell("loading the candles of ETHUSDT, coin 2 of 2")
            await loading.wait()
            return True

        d.runner._history = slow
        for m in (1, 6):
            d.now = start + minutes(m)
            ms = int(d.now.timestamp()) * 1000
            ready_ = [
                r for r in d.later if r[3] + Timeframe(r[1]).duration.total_seconds() * 1000 <= ms
            ]
            d.later = [r for r in d.later if r not in ready_]
            if ready_:
                conn.executemany("INSERT INTO candles VALUES (" + ",".join("?" * 12) + ")", ready_)
            await d.runner.work()
            await asyncio.sleep(0)
        assert d.runner.writing is not None and not d.runner.writing.done()
        assert len(d.decisions) == 1 and d.repo.entries(t.trial_id)
        assert "coin 2 of 2" in d.beats[-1]["doing"]
        assert "waiting for the next close" in d.beats[-1]["doing"]
        assert d.repo.result(t.trial_id, Side.AI) is not None
        # The program stops in the middle of it.
        await d.runner.close()
        assert d.runner.writing.cancelled()

    asyncio.run(go())
    assert len(d.repo.playbooks(t.trial_id)) == 1


@pytest.mark.usefixtures("looped")
def test_a_connection_that_fails_while_loading_is_tried_again_soon(
    db: str, conn: sqlite3.Connection
) -> None:
    start = LAST - 30 * HOUR
    d = ready(db, conn, chooses(), start)
    trial = d.repo.newest()
    assert trial is not None
    d.repo.add_playbook(book_of(trial.trial_id, both("4H"), d.now, 2, method=1))
    tries = []

    async def broken(*_: Any) -> bool:
        tries.append(d.now)
        raise ConnectionError("planted")

    d.runner._history = broken
    for m in (31, 35, 47):
        d.at(start + minutes(m))
    assert len(tries) == 2
    assert "ConnectionError" in d.beats[-1]["problem"]
    book = d.repo.playbook(trial.trial_id)
    assert book is not None and book.number == 2  # the old strategies go on


def test_a_playbook_of_the_first_version_can_still_be_read(conn: sqlite3.Connection) -> None:
    repo = TrialRepository(conn)
    trial = register(repo, CFG, LAST)
    raw = json.loads(book_of(trial.trial_id, both(), LAST).model_dump_json())
    for k in ("method", "full_at", "asked_for", "tried"):
        del raw[k]
    for t in (raw["design_together"], raw["unseen_together"]):
        del t["years"]
    for x in raw["rules"]:
        del x["without_cycle"], x["design"]["years"], x["unseen"]["years"]
    old = Playbook.model_validate_json(json.dumps(raw))
    assert (old.method, old.all_written, old.tried) == (1, old.made_at, ())


def test_no_answer_when_nothing_was_written(db: str, conn: sqlite3.Connection) -> None:
    trial = register(TrialRepository(conn), CFG, LAST)
    first = half(trial.trial_id, LAST - DAY)
    with pytest.raises(NoAnswerError):
        asyncio.run(
            design(mind(conn, lambda _: "x"), here, db, CFG, trial, 2, books=[first], again=True)
        )


# ----------------------------------------------------------------------- the candles
def test_history_is_loaded_from_the_listing_of_a_coin_and_only_once(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, listed = datetime(2026, 12, 22, 10, 1, tzinfo=UTC), day("2026-02-10") + 9 * HOUR
    market = MarketRepository(conn)
    asked: list[tuple[Timeframe, datetime, datetime]] = []
    paid: list[tuple[datetime, datetime]] = []
    calls: list[datetime] = []

    async def recover(
        _: Any, repo: MarketRepository, s: str, tf: Timeframe, a: datetime, b: datetime, *__: Any
    ) -> IngestReport:
        calls.append(a)
        a = max(
            floor(a, tf.duration), listed if tf.duration <= HOUR else floor(listed, tf.duration)
        )
        n = int((b - a) / tf.duration) if b > a else 0
        if n > repo.bar_count(s, tf, a, b):
            asked.append((tf, a, b))
            repo.upsert_candles(bars(s, tf, b, n, 100))
        return IngestReport()

    async def funding(_: Any, repo: MarketRepository, s: str, a: datetime, b: datetime) -> Any:
        paid.append((a, b))
        t, rates = floor(a, 8 * HOUR) + 8 * HOUR, []
        while t <= b:
            rates.append(
                FundingRate(symbol=s, funding_time=t, funding_rate="0.0001", source="bybit.rest",
                            source_ts=t, ingest_ts=now)
            )  # fmt: skip
            t += 8 * HOUR
        repo.save_funding(rates)

    monkeypatch.setattr(desks, "recover_gaps_rest", recover)
    monkeypatch.setattr(desks, "backfill_funding", funding)

    async def no_interest(*_: Any) -> list[Any]:
        return []

    monkeypatch.setattr(BybitRestClient, "open_interest", no_interest)
    u = Upkeep(CFG, conn, (ETH,), lambda: now)
    u._rest_tried.set()
    u._rest_works = True
    told: list[str] = []
    assert asyncio.run(u.history(day("2020-01-01"), told.append))
    assert told == [
        f"loading the {what} of {ETH}, coin 1 of 1" for what in ("candles", "open interest")
    ]
    assert min(calls) > listed - 2 * timedelta(days=160)  # not all years before the listing
    end = floor(now, 4 * HOUR)
    for tf in list(Timeframe)[:-1]:
        times = market.open_times(ETH, tf, day("2020-01-01"), end)
        assert times[0] == floor(listed, tf.duration), tf
        assert len(times) == (end - times[0]) // tf.duration
    assert all(a >= floor(listed, DAY) for _, a, _ in asked)
    assert paid == [(floor(listed, DAY), end)]
    asked.clear()
    assert asyncio.run(u.history(day("2020-01-01")))
    assert asked == [] and len(paid) == 1
    u._rest_works = False
    assert not asyncio.run(u.history(day("2020-01-01")))


def test_the_years_of_a_test_are_stored() -> None:
    t = RuleTest(signals=1, trades=1, years=(YearTest(year=2021, trades=1, average_r=0.5),))
    assert RuleTest.model_validate_json(t.model_dump_json()) == t
    assert {c.value for c in Chart} == {"30M", "1H", "4H"} and timedelta(0) < cycle.AROUND


def test_a_long_calculation_does_not_hold_up_the_stop() -> None:
    async def go() -> float:
        apart = Apartment()
        await apart(abs, -1)  # the processes are there
        work = asyncio.create_task(apart(time.sleep, 60))
        await asyncio.sleep(0.2)
        running = list((apart._pool._processes or {}).values()) if apart._pool else []
        assert running
        start = time.monotonic()
        work.cancel()
        apart.stop()
        for p in running:
            p.join(10)
        assert not any(p.is_alive() for p in running)
        return time.monotonic() - start

    assert asyncio.run(go()) < 10


def test_other_settings_of_the_design_are_no_new_trial() -> None:
    """The accounts go on when only the way strategies are written changes."""
    before = wanted(CFG, LAST).rules_hash
    more = CFG.trial.model_copy(update={"history_from": date(2021, 1, 1), "retry_days": 3})
    assert wanted(CFG.model_copy(update={"trial": more}), LAST).rules_hash == before
    risk = CFG.risk.model_copy(update={"max_new_trades_per_day": 9})
    assert wanted(CFG.model_copy(update={"risk": risk}), LAST).rules_hash != before


def test_a_year_needs_no_older_slow_candles(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    a = LAST - 20 * DAY
    found = {"x": [s for v in said(db, CFG, both(), 1, (BTC, ETH), a, LAST).values() for s in v]}
    short = play(db, CFG, found, (BTC, ETH), (a, LAST), LAST)
    monkeypatch.setattr(history, "Tape", lambda repo, cfg, end, _: Tape(repo, cfg, end))
    assert play(db, CFG, found, (BTC, ETH), (a, LAST), LAST) == short
    assert short["x"].trades
