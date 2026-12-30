"""The AI trial: strategies written by an AI, its trades, and two accounts apart.

The answers of the AI are written by these tests; no real AI is ever asked."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import re
import shutil
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from btcbot.backtest.signals import analyses
from btcbot.committee.provider import AiRequest, ProviderError
from btcbot.committee.requests import UnusableAnswerError
from btcbot.config import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import TrialRole
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.trial import (
    METHOD,
    AskedBecause,
    Chart,
    Condition,
    Op,
    Pick,
    Playbook,
    Rule,
    RuleTest,
    Side,
    Trend,
    TrialDecision,
    TrialEntry,
    TrialOutcome,
)
from btcbot.contracts.trial import TestedRule as Judged
from btcbot.core.time import floor
from btcbot.events.registry import enabled_sources
from btcbot.orchestrator import trial as runner
from btcbot.orchestrator.trial import TrialRunner
from btcbot.storage.committee_repo import CommitteeRepository, month_of
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.context import Frame, _Series
from btcbot.trial import account, history, prompts
from btcbot.trial.account import full, measure, register, wanted
from btcbot.trial.history import entries, said, together, worth
from btcbot.trial.language import WORDS, LanguageError, Value, manual, parse, read
from btcbot.trial.material import history_text, live_text
from btcbot.trial.mind import Mind, NoAnswerError
from btcbot.trial.strategist import Periods, design, rules_of
from btcbot.trial.trader import decide, next_close
from tests.backtest_helpers import ETH, M5
from tests.committee_helpers import Scripted
from tests.event_helpers import healthy
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg
from tests.test_watch import BTC, FRAMES, walk

DAY, HOUR = timedelta(days=1), timedelta(hours=1)
#: Every candle closes before this moment.
LAST = datetime.fromisoformat("2026-06-14T12:00:00+00:00")
RAW = cfg(
    universe={"symbols": (BTC, ETH)},
    trial={
        "history_from": (LAST - 76 * DAY).date(),
        "unseen_days": 14,
        "rounds": 2,
        "min_test_trades": 10,
        "practice": False,  # test_trial_practice.py
    },
)


def short(c: AppConfig) -> AppConfig:
    """Fewer days than the settings allow, so that the tests are quick: the trend needs 34."""
    return c.model_copy(update={"backtest": c.backtest.model_copy(update={"context_days": 36})})


CFG = short(RAW)


def changed(**sections: Any) -> AppConfig:
    raw = RAW.model_dump()
    for k, v in sections.items():
        raw[k] |= v
    return short(AppConfig.model_validate(raw))


def rule(name: str = "up", **over: Any) -> Rule:
    base: dict[str, Any] = {
        "name": name, "trend": "SIDEWAYS", "direction": "LONG", "chart": "1H", "stop_atr": 2.0,
        "idea": "synthetic",
        "conditions": [{"left": "close", "op": "crosses_above", "right": "ema(20)"}],
    }  # fmt: skip
    return Rule.model_validate_json(json.dumps(base | over))


def both(chart: str = "1H", often: bool = False) -> tuple[Rule, ...]:
    """In every trend a rule in both directions. ``often``: at nearly every close."""
    how, line = ("", "sma(2)") if often else ("crosses_", "ema(20)")
    return tuple(
        rule(
            f"{t.value.lower()}-{d.value.lower()}", trend=t.value, direction=d.value, chart=chart,
            conditions=[{"left": "close", "op": f"{how}{o}", "right": line}],
        )
        for t in Trend
        for d, o in ((Direction.LONG, "above"), (Direction.SHORT, "below"))
    )  # fmt: skip


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """80 days of made-up candles of two coins, and sources of news that all work."""
    from btcbot.data.resample import resample

    path = tmp_path_factory.mktemp("trial") / "world.sqlite"
    days = 80
    with closing(connect(str(path))) as conn:
        market, news = MarketRepository(conn), EventRepository(conn)
        for k, s in enumerate((BTC, ETH)):
            bars = [
                candle(i, *r, "1000.5" if i % 3 else "1800", start=LAST - days * DAY).model_copy(
                    update={"symbol": s}
                )
                for i, r in enumerate(walk(k + 21, days * 288))
            ]
            market.upsert_candles(bars)
            for tf in FRAMES:
                market.upsert_candles(resample(bars, tf, LAST, LAST))
        t = LAST - 4 * DAY
        while t <= LAST:
            for fetches in healthy(t, [s.spec for s in enabled_sources(CFG.events)]).values():
                for f in fetches:
                    news.log_fetch(f)
            t += 5 * timedelta(minutes=1)
    return path


@pytest.fixture
def db(world: Path, tmp_path: Path) -> str:
    return str(shutil.copy(world, tmp_path / "trial.sqlite"))


@pytest.fixture
def conn(db: str) -> Iterator[sqlite3.Connection]:
    c = connect(db)
    yield c
    c.close()


def forget_after(conn: sqlite3.Connection, t: datetime) -> list[tuple[Any, ...]]:
    """Takes every candle away that had not closed at ``t``."""
    gone: list[tuple[Any, ...]] = []
    for tf in (Timeframe.M5, *FRAMES):
        late = "timeframe=? AND open_time_ms + ? > ?"
        with_ = (tf.value, int(tf.duration.total_seconds()) * 1000, int(t.timestamp()) * 1000)
        gone += [tuple(r) for r in conn.execute(f"SELECT * FROM candles WHERE {late}", with_)]
        conn.execute(f"DELETE FROM candles WHERE {late}", with_)
    assert gone
    return gone


def bring_back(conn: sqlite3.Connection, rows: Sequence[tuple[Any, ...]]) -> None:
    marks = ",".join("?" * len(rows[0]))
    conn.executemany(f"INSERT INTO candles VALUES ({marks})", rows)


async def here(work: Any, *with_: Any) -> Any:
    """In this process, in place of one apart."""
    return work(*with_)


# ---------------------------------------------------------------- the language
def frame(db: str, end: datetime = LAST) -> Frame:
    with closing(connect(db)) as c:
        first = LAST - 50 * DAY
        found = analyses(MarketRepository(c), CFG, (ETH,), first, end, smc=False)
    a = found[(ETH, Timeframe.H1)]
    return Frame(a, len(a.bars) - 1, _Series(a))


@pytest.fixture(scope="module")
def f(world: Path) -> Frame:
    return frame(str(world))


@pytest.fixture(scope="module")
def cut(world: Path, tmp_path_factory: pytest.TempPathFactory) -> Frame:
    """The same candles, 30 hours earlier: the later ones do not exist."""
    path = str(shutil.copy(world, tmp_path_factory.mktemp("cut") / "cut.sqlite"))
    end = LAST - 30 * HOUR
    with closing(connect(path)) as c:
        forget_after(c, end)
    return frame(path, end)


def back(f: Frame, n: int) -> Frame:
    """The same candles as known ``n`` closes earlier."""
    return Frame(f._a, f._i - n, f._series)


def test_every_word_of_the_manual_has_a_value(f: Frame) -> None:
    text = manual()
    for name, w in WORDS.items():
        assert f"- {name}" in text
        value = parse(f"{name}({min(20, w.longest)})" if w.longest else name).at(f)
        assert value is not None and value == value, name


def test_words_mean_what_the_manual_says(f: Frame) -> None:
    b, i = f._a.bars, f._i
    assert parse("close").at(f) == b.close[i]
    assert parse("close@3").at(f) == b.close[i - 3]
    assert parse("highest(5)").at(f) == b.high[i - 5 : i].max()  # the candle itself is not in it
    assert parse("lowest(5)@2").at(f) == b.low[i - 7 : i - 2].min()
    assert parse("sma(4)").at(f) == pytest.approx(b.close[i - 3 : i + 1].mean())
    assert parse("change_pct(6)").at(f) == pytest.approx((b.close[i] / b.close[i - 6] - 1) * 100)
    body = (b.close[i] - b.open[i]) / (b.high[i] - b.low[i])
    assert parse("body").at(f) == pytest.approx(body)
    assert parse(" 1.5 ").at(f) == 1.5


@pytest.mark.parametrize("word", WORDS)
def test_a_later_candle_changes_no_value(f: Frame, cut: Frame, word: str) -> None:
    """The value at a candle is the same when the candles after it do not exist yet."""
    text = f"{word}({min(20, WORDS[word].longest)})" if WORDS[word].longest else word
    assert cut.closed_at == f.closed_at - 30 * HOUR
    value = parse(text).at(cut)
    assert value is not None
    assert parse(f"{text}@30").at(f) == pytest.approx(value, rel=1e-12)
    assert parse(text).at(back(f, 30)) == pytest.approx(value, rel=1e-12)


@pytest.mark.parametrize(
    "text",
    ["__import__('os')", "close.real", "ema", "ema(0)", "ema(101)", "close(5)", "macd(5)",
     "ema(20)@51", "close@-1", "close+1", "1e9", "", "ema(20", "nan", "price"],
)  # fmt: skip
def test_text_outside_the_language_is_refused(text: str) -> None:
    with pytest.raises(LanguageError):
        parse(text)


def test_conditions_that_say_nothing_are_refused() -> None:
    for left, right in (("1", "2"), ("close", " CLOSE")):
        with pytest.raises(LanguageError):
            read(Condition(left=left, op=Op.ABOVE, right=right))


def test_a_crossing_is_an_event_of_one_candle(f: Frame) -> None:
    up = read(Condition(left="close", op=Op.CROSSES_ABOVE, right="ema(20)"))
    above = read(Condition(left="close", op=Op.ABOVE, right="ema(20)"))
    now = [bool(above.holds(back(f, i))) for i in range(400, 0, -1)]
    crossed = [bool(up.holds(back(f, i))) for i in range(399, 0, -1)]
    assert crossed == [b and not a for a, b in itertools.pairwise(now)]
    assert any(crossed)


def test_without_enough_candles_nothing_holds(f: Frame) -> None:
    first = back(f, f._i - 5)
    assert isinstance(parse("ema(50)"), Value)
    assert read(Condition(left="close", op=Op.ABOVE, right="ema(50)")).holds(first) is None


# ----------------------------------------------------------- signals of a rule
@pytest.fixture(scope="module")
def spoken(world: Path) -> dict[str, Any]:
    return said(str(world), CFG, both(), 1, (BTC, ETH), LAST - 30 * DAY, LAST)


def test_a_rule_speaks_in_its_trend_and_direction_at_its_own_closes(
    spoken: dict[str, Any],
) -> None:
    assert sum(len(v) for v in spoken.values()) > 20
    for r in both():
        for x in spoken[r.name]:
            assert x.signal.action is SignalAction(r.direction.value)
            assert Trend.of(x.signal.regime) is r.trend
            assert x.signal.as_of == floor(x.signal.as_of, HOUR)
            assert x.signal.strategy_id == f"ai:{r.name}"


def test_a_slow_strategy_waits_for_its_own_candle_next_to_a_fast_one(world: Path) -> None:
    slow = tuple(r.model_copy(update={"name": f"slow-{r.name}"}) for r in both("4H", often=True))
    found = said(str(world), CFG, (*both("30M"), *slow), 1, (ETH,), LAST - 3 * DAY, LAST)
    at = [x.signal.as_of for r in slow for x in found[r.name]]
    assert at and all(t == floor(t, 4 * HOUR) for t in at)
    assert any(x.signal.as_of.minute == 30 for r in both("30M") for x in found[r.name])


def test_the_stop_is_exactly_what_the_rule_says(f: Frame, spoken: dict[str, Any]) -> None:
    found = [x.signal for v in spoken.values() for x in v if x.signal.symbol == ETH]
    assert found
    atr = f._a.indicators.get("atr")
    for s in found:
        i = f._a.bars.find(s.as_of - HOUR)
        assert i is not None and s.risk is not None
        # A tick of rounding on a price of about 100 is 0.01.
        assert float(s.risk.stop_distance) == pytest.approx(2.0 * atr[i], abs=0.011)


def test_live_and_test_give_the_same_signal(db: str, spoken: dict[str, Any]) -> None:
    """Live there are fewer candles behind the moment, none after it, and news to look at."""
    known = LAST - 4 * DAY  # before that the state of the news is not known
    moments = sorted({x.signal.as_of for v in spoken.values() for x in v})[-2:]
    assert moments[0] > known
    with closing(connect(db)) as c:
        for t in reversed(moments):
            forget_after(c, t)
            now = said(db, CFG, both(), 1, (BTC, ETH), t - M5, t, live=True)
            for name, signals in now.items():
                then = [x.signal for x in spoken[name] if x.signal.as_of == t]
                assert [(s.signal.action, s.signal.stop_loss, s.signal.take_profits)
                        for s in signals] == [(s.action, s.stop_loss, s.take_profits)
                                              for s in then]  # fmt: skip


def test_rules_that_disagree_cancel_each_other(spoken: dict[str, Any]) -> None:
    long = next(x for v in spoken.values() for x in v if x.signal.action is SignalAction.LONG)
    short = long.model_copy(
        update={"signal": long.signal.model_copy(update={"action": SignalAction.SHORT})}
    )
    assert together({"a": [long], "b": [long]}) == [long]
    assert together({"a": [long], "b": [short]}) == []


def test_a_test_uses_no_candle_outside_its_period(db: str, spoken: dict[str, Any]) -> None:
    """The result on the design part does not change when the newer candles are other ones."""
    a, b = LAST - 30 * DAY, LAST - 20 * DAY
    before = history.play(db, CFG, spoken, (BTC, ETH), (a, b), b)
    with closing(connect(db)) as c:
        c.execute(
            "UPDATE candles SET high='90000', low='1' WHERE open_time_ms >= ?",
            (int(b.timestamp()) * 1000,),
        )
    assert history.play(db, CFG, spoken, (BTC, ETH), (a, b), b) == before
    assert sum(len(p.trades) for p in before.values()) > 5


def test_what_a_rule_needs_to_be_used() -> None:
    ok = {"signals": 50, "trades": 10, "average_r": 0.1, "without_best_5": 0.01}
    assert worth(CFG, RuleTest(**ok)) == ""
    assert "only 9 trades" in worth(CFG, RuleTest(**(ok | {"trades": 9})))
    assert "lost" in worth(CFG, RuleTest(**(ok | {"average_r": 0.0})))
    assert "only 0" in worth(CFG, RuleTest(signals=0, trades=0))
    assert "five best" in worth(CFG, RuleTest(**(ok | {"without_best_5": 0.0})))
    # With the halving cycle it has to be better than the same strategy without it.
    good = RuleTest(**ok)
    assert worth(CFG, good, RuleTest(**(ok | {"average_r": 0.09}))) == ""
    assert "did not help" in worth(CFG, good, good)
    assert worth(CFG, good, RuleTest(signals=0, trades=0)) == ""


# --------------------------------------------------------------- the strategist
@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> dict[Any, Any]:
    """The same candles are analysed once per test. Empty it when candles change."""
    done: dict[Any, Any] = {}
    real = analyses

    def once(m: Any, c: Any, symbols: Any, a: datetime, b: datetime, *h: Any, **k: Any) -> Any:
        key = (symbols, a, b)
        if key not in done:
            done[key] = real(m, c, symbols, a, b, *h, **k)
        return done[key]

    monkeypatch.setattr(history, "analyses", once)
    return done


def written(rules: Sequence[Rule], summary: str = "synthetic") -> dict[str, Any]:
    return {"summary": summary, "strategies": [r.model_dump(mode="json") for r in rules]}


NOTES = {"bull": ["b"], "bear": ["c"], "sideways": ["d"]}


def mind(conn: sqlite3.Connection, script: Any, c: AppConfig = CFG, now: Any = None) -> Mind:
    async def sleep(_: float) -> None: ...

    return Mind(c, Scripted(script), CommitteeRepository(conn), now or (lambda: LAST), sleep)


def test_strategies_are_written_tested_and_improved(
    db: str, conn: sqlite3.Connection, quick: dict[Any, Any]
) -> None:
    sets = [both(), both("4H")[:4]]
    m = mind(conn, lambda r: NOTES if r.role is TrialRole.READER else written(sets.pop(0)))
    trial = register(TrialRepository(conn), CFG, LAST - 3 * HOUR)
    book = asyncio.run(design(m, here, db, CFG, trial, 1))
    TrialRepository(conn).add_playbook(book)
    assert TrialRepository(conn).playbook(trial.trial_id) == book

    asked: list[AiRequest] = m.provider.requests  # type: ignore[union-attr]
    roles = [r.role for r in asked]
    assert roles == [TrialRole.READER] * 2 + [TrialRole.STRATEGIST] * 2
    # Each coin was read with its own candles, up to the unseen part and not further.
    p = Periods.until(LAST, CFG)
    assert (book.design_from, book.design_until, book.unseen_until) == (p.design, p.unseen, LAST)
    assert LAST - p.unseen == timedelta(days=14, hours=12)
    for s, r in zip((BTC, ETH), asked, strict=False):
        assert f"{s} 4H" in r.shared
        assert r.shared == history_text(db, CFG, s, p.read, p.unseen)
    # The second round got the results of the first, which are of the design part alone.
    told = asked[3].task
    assert "EARLIER SETS" in told and "EARLIER SETS" not in asked[2].task
    every = "".join(r.shared + r.task + r.system for r in asked)
    unseen = book.unseen_together
    assert not unseen.trades or f"{unseen.net_pnl:.3f}" not in every
    day = p.unseen
    while day < LAST:
        day += DAY
        assert f"{day:%Y-%m-%d}" not in every
    # Kept or not is decided by the design part.
    for x in book.rules:
        assert x.kept == (not worth(CFG, x.design))
    # What the other round tried is kept for next time.
    assert {x.rule.chart for x in (*book.rules, *book.tried)} == {Chart.H1, Chart.H4}
    assert all(x.unseen is None for x in book.tried)
    assert book.rounds == 2 and book.observations[ETH][Trend.BEAR] == ("c",)


def test_the_unseen_candles_change_no_question(
    db: str, conn: sqlite3.Connection, quick: dict[Any, Any]
) -> None:
    def run() -> list[tuple[str, str]]:
        m = mind(conn, lambda r: NOTES if r.role is TrialRole.READER else written(both()))
        trial = register(TrialRepository(conn), CFG, LAST - 3 * HOUR)
        asyncio.run(design(m, here, db, CFG, trial, 1))
        return [(r.shared, r.task) for r in m.provider.requests]  # type: ignore[union-attr]

    before = run()
    conn.execute(
        "UPDATE candles SET open='150', close='150', high='190', low='90' WHERE open_time_ms >= ?",
        (int(Periods.until(LAST, CFG).unseen.timestamp()) * 1000,),
    )
    quick.clear()
    assert run() == before


def test_a_strategy_code_cannot_read_is_refused_and_told() -> None:
    raw = written([rule("good"), rule("good"), rule("bad")])
    raw["strategies"][2]["conditions"][0]["left"] = "macd(12)"
    raw["strategies"].append(raw["strategies"][0] | {"name": "Too Near!", "stop_atr": 0.1})
    raw["strategies"].append(raw["strategies"][0] | {"name": "Big  Name"})
    good, refused = rules_of(prompts.DesignReply.model_validate_json(json.dumps(raw)))
    assert [r.name for r in good] == ["good", "big-name"]
    assert len(refused) == 3
    assert any("macd(12)" in x for x in refused) and any("stop_atr" in x for x in refused)
    raw["strategies"] = raw["strategies"][2:3]
    with pytest.raises(UnusableAnswerError, match="no strategy can be read"):
        rules_of(prompts.DesignReply.model_validate_json(json.dumps(raw)))


def test_no_usable_strategies_is_no_playbook(db: str, conn: sqlite3.Connection) -> None:
    trial = register(TrialRepository(conn), CFG, LAST)
    m = mind(conn, lambda r: NOTES if r.role is TrialRole.READER else "no JSON")
    with pytest.raises(NoAnswerError):
        asyncio.run(design(m, here, db, CFG, trial, 1))
    m = mind(conn, lambda r: "no JSON")
    with pytest.raises(NoAnswerError, match="only 0 of 2 coins"):
        asyncio.run(design(m, here, db, CFG, trial, 1))


# -------------------------------------------------------------------- the trader
def book_of(
    trial_id: str, rules: Sequence[Rule], made: datetime, number: int = 1, method: int = METHOD
) -> Playbook:
    t = RuleTest(signals=30, trades=20, average_r=0.2, win_rate=0.5)
    return Playbook(
        playbook_id=f"trial-design-{number}", trial_id=trial_id, number=number, made_at=made,
        method=method,
        model="scripted", coins=(BTC, ETH), design_from=made - 60 * DAY,
        design_until=made - 20 * DAY, unseen_until=made, rounds=1, chosen_round=1,
        summary="synthetic", observations={}, design_together=t, unseen_together=t,
        rules=tuple(Judged(rule=r, design=t, unseen=t, kept=True, why="x") for r in rules),
    )  # fmt: skip


def trade(symbol: str = ETH, side: str = "LONG", follow: str | None = None) -> dict[str, Any]:
    return {
        "symbol": symbol, "direction": side, "strategy": follow, "confidence": 60,
        "reason": "synthetic reason", "wrong_if": "synthetic",
    }  # fmt: skip


def chooses(*trades: dict[str, Any], reject: Sequence[str] = ()) -> Any:
    def script(r: AiRequest) -> Any:
        if r.role is TrialRole.READER:
            return NOTES
        if r.role is TrialRole.STRATEGIST:
            return written(both("4H", often=True))
        if r.role is TrialRole.TRADER:
            return {"view": "synthetic view", "trades": list(trades)}
        asked = json.loads(r.task.split("THE TRADES (JSON)\n")[1])
        return {
            "verdicts": [
                {"symbol": x["symbol"], "reason": "because",
                 "verdict": "REJECT" if x["symbol"] in reject else "ACCEPT"}
                for x in asked
            ]
        }  # fmt: skip

    return script


T = LAST - 6 * HOUR


def ask(
    db: str, conn: sqlite3.Connection, script: Any, offered: Sequence[Any] = (), **kw: Any
) -> tuple[TrialDecision, Mind]:
    shown = live_text(db, CFG, (BTC, ETH), (), T)
    assert {c.symbol for c in shown.coins} == {BTC, ETH}
    m = mind(conn, script, kw.pop("c", CFG), kw.pop("now", lambda: T + 2 * timedelta(minutes=1)))
    book = book_of("trial-x", both(), T - DAY)
    why = AskedBecause.SIGNAL if offered else AskedBecause.LOOK
    return asyncio.run(decide(m, m.cfg, book, why, T, offered, shown, "MY ACCOUNT")), m


def test_the_question_holds_no_candle_after_the_moment(db: str, conn: sqlite3.Connection) -> None:
    with_later = live_text(db, CFG, (BTC, ETH), (), T)
    forget_after(conn, T)
    assert live_text(db, CFG, (BTC, ETH), (), T) == with_later
    assert with_later.text.count("CANDLES") == 1
    for name in ("4H", "1H", "30M", "5M"):
        assert f"{ETH} {name}. First candle opens" in with_later.text
    last = MarketRepository(conn).get_candles(ETH, Timeframe.M5, T - M5, T)[-1]
    assert next(c for c in with_later.coins if c.symbol == ETH).close == last.close


def test_a_coin_with_missing_candles_or_unknown_news_is_not_shown(
    db: str, conn: sqlite3.Connection
) -> None:
    conn.execute(
        "DELETE FROM candles WHERE symbol=? AND timeframe='30' AND open_time_ms >= ?",
        (ETH, int((T - HOUR).timestamp()) * 1000),
    )
    shown = live_text(db, CFG, (BTC, ETH), (), T)
    assert [c.symbol for c in shown.coins] == [BTC]
    assert "ETHUSDT: candles are missing" in shown.text
    conn.execute("DROP TRIGGER IF EXISTS event_fetches_no_delete")
    conn.execute("DELETE FROM event_fetches")
    assert live_text(db, CFG, (BTC, ETH), (), T).coins == ()


def test_an_own_trade_gets_its_stop_from_code(db: str, conn: sqlite3.Connection) -> None:
    d, m = ask(db, conn, chooses(trade()))
    assert d.outcome is TrialOutcome.TRADE and d.view == "synthetic view"
    (p,) = d.wanted
    eth = next(c for c in live_text(db, CFG, (BTC, ETH), (), T).coins if c.symbol == ETH)
    assert float(p.stop_distance) == pytest.approx(2 * eth.atr)
    assert (d.as_of, d.answered_at, d.enters_at) == (T, T + timedelta(minutes=2), T + M5)
    first, second = m.provider.requests  # type: ignore[union-attr]
    assert (first.role, second.role) == (TrialRole.TRADER, TrialRole.SECOND_READER)
    assert first.shared == second.shared and "MY ACCOUNT" in first.shared
    assert "stop" not in json.dumps(first.schema)  # there is nothing to fill in about it


def test_a_followed_signal_keeps_the_stop_of_its_strategy(
    db: str, conn: sqlite3.Connection, spoken: dict[str, Any]
) -> None:
    x = next(x for v in spoken.values() for x in v if x.signal.symbol == ETH)
    offer = x.model_copy(update={"signal": x.signal.model_copy(update={"as_of": T})})
    name, side = x.signal.strategy_id.removeprefix("ai:"), x.signal.action.value
    d, _ = ask(db, conn, chooses(trade(side=side, follow=name)), [offer])
    assert x.signal.risk is not None
    assert d.wanted[0].stop_distance == x.signal.risk.stop_distance
    assert d.offered == (offer,)
    # The other direction, or a strategy that said nothing, is an answer to another question.
    other = "SHORT" if side == "LONG" else "LONG"
    for wrong in (trade(side=other, follow=name), trade(BTC, side, name), trade(follow="nothing")):
        d, _ = ask(db, conn, chooses(wrong), [offer])
        assert d.outcome is TrialOutcome.UNAVAILABLE and not d.picks


@pytest.mark.parametrize(
    "trades",
    [
        [trade("SOLUSDT")],
        [trade(), trade(side="SHORT")],
        [trade(BTC), trade(), trade("SOLUSDT")],
        [trade() | {"confidence": 101}],
        [trade() | {"direction": "NO_TRADE"}],
        [trade() | {"leverage": 20}],
        [trade() | {"stop_loss": 1}],
    ],
)
def test_an_answer_that_does_not_fit_is_no_trade(
    db: str, conn: sqlite3.Connection, trades: list[dict[str, Any]]
) -> None:
    d, _ = ask(db, conn, chooses(*trades))
    assert d.outcome is TrialOutcome.UNAVAILABLE
    assert d.picks == () and d.problems


def test_the_second_reader_can_refuse(db: str, conn: sqlite3.Connection) -> None:
    d, _ = ask(db, conn, chooses(trade(), trade(BTC), reject=[ETH]))
    assert d.outcome is TrialOutcome.TRADE and [p.symbol for p in d.wanted] == [BTC]
    d, _ = ask(db, conn, chooses(trade(), reject=[ETH]))
    assert d.outcome is TrialOutcome.REJECTED and d.picks[0].rejected == "because"
    d, m = ask(db, conn, chooses())
    assert d.outcome is TrialOutcome.NO_TRADE
    assert len(m.provider.requests) == 1  # type: ignore[union-attr]


def test_without_the_second_reader_there_is_no_trade(db: str, conn: sqlite3.Connection) -> None:
    normal = chooses(trade())

    def script(r: AiRequest) -> Any:
        return {"verdicts": []} if r.role is TrialRole.SECOND_READER else normal(r)

    d, _ = ask(db, conn, script)
    assert d.outcome is TrialOutcome.UNAVAILABLE and d.picks == ()


def test_an_ai_that_is_down_late_or_out_of_budget_trades_nothing(
    db: str, conn: sqlite3.Connection
) -> None:
    def down(_: AiRequest) -> Any:
        raise ProviderError("synthetic outage", retryable=False)

    d, _ = ask(db, conn, down)
    assert d.outcome is TrialOutcome.UNAVAILABLE and "synthetic outage" in d.problems[0]
    d, _ = ask(db, conn, chooses(trade()), now=lambda: T + timedelta(minutes=11))
    assert (d.outcome, d.problems) == (TrialOutcome.UNAVAILABLE, ("the answer came too late",))
    poor = changed(trial={"monthly_budget_usd": Decimal(0)})
    d, m = ask(db, conn, chooses(trade()), c=poor)
    assert d.outcome is TrialOutcome.UNAVAILABLE and "budget" in d.problems[0]
    assert m.provider.requests == []  # type: ignore[union-attr]


def test_the_entry_is_the_first_close_after_the_answer() -> None:
    assert next_close(T) == T + M5  # a price at the very moment of the answer was already past
    assert next_close(T + timedelta(minutes=4, seconds=59)) == T + M5
    assert next_close(T + M5) == T + 2 * M5


def test_an_entry_gets_the_shared_checks(db: str, conn: sqlite3.Connection) -> None:
    d, _ = ask(db, conn, chooses(trade()))
    (e,) = entries(db, CFG, d)
    assert e.signal.as_of == d.enters_at and e.signal.strategy_id == "ai:own"
    p = d.wanted[0]

    def with_(**over: Any) -> TrialDecision:
        return d.model_copy(update={"picks": (p.model_copy(update=over),)})

    far = with_(price=p.price - 5 * p.stop_distance)
    (e,) = entries(db, CFG, far)
    assert not e.passed and any("never chase" in x for x in e.signal.evidence)
    gone = with_(price=p.price + 2 * p.stop_distance)
    (e,) = entries(db, CFG, gone)
    assert not e.passed and any("beyond the stop" in x for x in e.signal.evidence)
    forget_after(conn, T)
    (e,) = entries(db, CFG, d)
    assert not e.passed and "missing" in e.signal.evidence[0]


# ------------------------------------------------------------------ the whole loop
@pytest.fixture(scope="module")
def known(world: Path) -> dict[Any, Any]:
    first = LAST - 70 * DAY
    with closing(connect(str(world))) as c:
        return analyses(MarketRepository(c), CFG, (BTC, ETH), first, LAST, smc=False)


@pytest.fixture
def looped(monkeypatch: pytest.MonkeyPatch, known: dict[Any, Any]) -> None:
    """The candles are analysed once for all these tests. What a rule says at a close does not
    depend on later candles (``test_live_and_test_give_the_same_signal``)."""

    def analyses(m: Any, c: Any, symbols: Any, *_: Any, **__: Any) -> Any:
        return {k: v for k, v in known.items() if k[0] in (BTC, *symbols)}

    monkeypatch.setattr(history, "analyses", analyses)


@dataclass
class Desk:
    """The runner on a clock that the test moves; candles appear when they have closed."""

    db: str
    conn: sqlite3.Connection
    script: Any
    now: datetime
    c: AppConfig = CFG
    beats: list[dict[str, Any]] = field(default_factory=list)
    loaded: list[datetime] = field(default_factory=list)
    ai: bool = True
    fresh: bool = True  # False: another program on the same database, after a restart

    def __post_init__(self) -> None:
        self.provider = Scripted(self.script)
        self.repo = TrialRepository(self.conn)
        self.later = forget_after(self.conn, self.now) if self.fresh else []

        async def history(start: datetime, tell: Any) -> bool:
            self.loaded.append(start)
            tell("loading")
            return True

        async def funding(_: datetime) -> bool:
            return True

        async def sleep(_: float) -> None: ...

        self.runner = TrialRunner(
            self.c, self.conn, self.db,
            lambda: (self.provider, "") if self.ai else (None, "switched off"),
            history, funding, lambda name, **d: self.beats.append({"name": name, **d}),
            (BTC, ETH), lambda: self.now, here, sleep,
        )  # fmt: skip

    def at(self, t: datetime) -> None:
        self.now = t
        ms = int(t.timestamp()) * 1000
        left: list[tuple[Any, ...]] = []
        arrived: list[tuple[Any, ...]] = []
        for r in self.later:
            step = int(Timeframe(r[1]).duration.total_seconds()) * 1000
            (arrived if r[3] + step <= ms else left).append(r)
        if arrived:
            bring_back(self.conn, arrived)
        self.later = left
        self.work()

    def work(self) -> None:
        """One round; strategies that are written next to it are waited for, and used by the
        round after it."""

        async def once() -> None:
            await self.runner.work()
            if self.runner.writing is not None and not self.runner.writing.done():
                await self.runner.writing
                await self.runner.work()

        asyncio.run(once())

    @property
    def decisions(self) -> list[TrialDecision]:
        t = self.repo.newest()
        return self.repo.decisions(t.trial_id) if t else []

    def follow(self, start: datetime, hours: int) -> None:
        """At every 4H close from ``start`` on: once at the close, once for the entry."""
        for h in range(0, hours + 1, 4):
            self.at(start + h * HOUR + minutes(1))
            self.at(start + h * HOUR + minutes(6))


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


def ready(db: str, conn: sqlite3.Connection, script: Any, start: datetime, **kw: Any) -> Desk:
    """With strategies already written, just before ``start``."""
    d = Desk(db, conn, script, start - minutes(1), **kw)
    t = register(d.repo, d.c, d.now)
    d.repo.add_playbook(book_of(t.trial_id, both("4H", often=True), d.now))
    return d


@pytest.mark.usefixtures("looped")
def test_from_no_strategies_to_a_closed_trade(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 40 * HOUR  # 20:00: a moment to look
    d = Desk(db, conn, chooses(trade()), start - minutes(20))
    d.at(d.now)
    trial = d.repo.newest()
    assert trial is not None and (book := d.repo.playbook(trial.trial_id)) is not None
    assert d.loaded == [Periods.until(d.now, CFG).read]
    assert book.number == 1 and d.decisions == []
    d.follow(start, 24)
    traded = [x for x in d.decisions if x.outcome is TrialOutcome.TRADE]
    assert traded and d.repo.waiting(trial.trial_id) == []
    assert all(x.as_of == floor(x.as_of, minutes(30)) for x in d.decisions)
    assert all(x.offered or x.as_of.hour % 4 == 0 for x in d.decisions)
    ai, rules = (d.repo.result(trial.trial_id, s) for s in (Side.AI, Side.RULES))
    assert ai is not None and rules is not None
    assert ai.result.starting_balance == rules.result.starting_balance == Decimal(2000)
    made = [(x.symbol, x.opened_at) for x in ai.trades]
    made += [(x.symbol, x.opened_at) for x in ai.open_positions]
    assert made and {s for s, _ in made} == {ETH}
    # Every trade was opened after its answer, never at the close of the question.
    enters = {x.enters_at for x in traded}
    assert all(any(e <= t <= e + M5 for e in enters) for _, t in made)
    assert ai.trades  # one of them closed
    # Nothing of it exists outside its own tables.
    assert PaperRepository(conn).account() is None
    for table in ("committee_decisions", "strategy_status", "coin_scans", "decision_records"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    # A restart changes no result.
    assert measure(db, CFG, d.now) == measure(db, CFG, d.now)


@pytest.mark.usefixtures("looped")
def test_the_risk_limits_are_those_of_the_paper_account(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 40 * HOUR
    d = ready(db, conn, chooses(trade(), trade(BTC)), start)
    d.follow(start, 24)
    trial, risk = d.repo.newest(), CFG.risk
    assert trial is not None
    for side in (Side.AI, Side.RULES):
        r = d.repo.result(trial.trial_id, side)
        assert r is not None
        periods = [(x.opened_at, x.closed_at) for x in r.trades]
        periods += [(x.opened_at, LAST) for x in r.open_positions]
        assert len(periods) >= risk.max_simultaneous_positions
        days: dict[Any, int] = {}
        for t, _ in periods:
            assert sum(a <= t < b for a, b in periods) <= risk.max_simultaneous_positions
            day = t.astimezone(ZoneInfo(CFG.reporting.timezone)).date()
            days[day] = days.get(day, 0) + 1
        assert max(days.values()) <= risk.max_new_trades_per_day
        assert all(p.leverage <= risk.max_leverage for p in r.open_positions)


@pytest.mark.usefixtures("looped")
def test_moments_without_an_answer_count_on_neither_account(
    db: str, conn: sqlite3.Connection
) -> None:
    start = LAST - 40 * HOUR
    d = ready(db, conn, chooses(), start, ai=False)
    d.follow(start, 12)
    assert any(x.offered for x in d.decisions)
    assert {x.outcome for x in d.decisions} == {TrialOutcome.UNAVAILABLE}
    assert d.provider.requests == []
    trial = d.repo.newest()
    assert trial is not None
    r = d.repo.result(trial.trial_id, Side.RULES)
    assert r is not None and (r.trades, r.open_positions) == ((), ())


@pytest.mark.usefixtures("looped")
def test_the_strategies_without_the_ai_trade_when_the_ai_does_not(
    db: str, conn: sqlite3.Connection
) -> None:
    start = LAST - 40 * HOUR
    d = ready(db, conn, chooses(), start)
    d.follow(start, 12)
    trial = d.repo.newest()
    assert trial is not None
    ai, rules = (d.repo.result(trial.trial_id, s) for s in (Side.AI, Side.RULES))
    assert ai is not None and rules is not None
    assert (ai.trades, ai.open_positions) == ((), ())
    assert [*rules.trades, *rules.open_positions]


@pytest.mark.usefixtures("looped")
def test_a_moment_is_asked_once_and_never_late(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 40 * HOUR
    d = ready(db, conn, chooses(), start)
    d.at(start + minutes(1))
    d.at(start + minutes(2))
    assert len(d.decisions) == 1
    # A missing candle is waited for, but not for ever.
    late = start + 4 * HOUR
    d.at(late - minutes(29))
    before = len(d.decisions)
    d.later = [
        r for r in d.later if not (r[0] == BTC and r[1] == "5" and r[3] < late.timestamp() * 1000)
    ]
    d.at(late + minutes(1))
    d.at(late + minutes(6))
    d.at(late + minutes(12))
    assert len(d.decisions) == before
    assert "candles are missing" in d.beats[-1]["problem"]
    # After a restart in the middle of things the past is not decided again.
    again = Desk(db, conn, chooses(), d.now, fresh=False)
    again.work()
    assert again.provider.requests == []


@pytest.mark.usefixtures("looped")
def test_the_most_questions_of_a_day(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 36 * HOUR  # 00:00
    d = ready(db, conn, chooses(), start, c=changed(trial={"max_decisions_per_day": 1}))
    d.follow(start, 8)
    assert len(d.provider.requests) == 1
    d.at(start + DAY - minutes(1))
    d.at(start + DAY + minutes(1))
    assert len(d.provider.requests) == 2


@pytest.mark.usefixtures("looped")
def test_a_failed_design_waits_and_a_day_has_two(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 30 * HOUR  # 06:00
    d = Desk(db, conn, lambda _: "no JSON", start)
    d.at(start + minutes(1))
    n = len(d.provider.requests)
    assert n > 0 and "coins could be read" in d.beats[-1]["problem"]
    d.at(start + minutes(5))
    assert len(d.provider.requests) == n
    d.at(start + 6 * HOUR + minutes(2))
    assert len(d.provider.requests) == 2 * n
    d.at(start + 12 * HOUR + minutes(4))
    assert len(d.provider.requests) == 2 * n
    assert d.beats[-1]["doing"] == "no strategies yet"


@pytest.mark.usefixtures("looped")
def test_strategies_are_written_again_after_some_days(db: str, conn: sqlite3.Connection) -> None:
    start = LAST - 3 * DAY
    c = changed(trial={"redesign_days": 2})
    d = ready(db, conn, chooses(), start, c=c)
    d.at(start + DAY)
    assert d.loaded == []
    d.at(start + 2 * DAY)
    trial = d.repo.newest()
    assert trial is not None
    book = d.repo.playbook(trial.trial_id)
    assert book is not None and book.number == 2 and len(d.loaded) == 1


@pytest.mark.usefixtures("looped")
def test_switched_off_or_with_a_coin_that_is_not_followed(
    db: str, conn: sqlite3.Connection
) -> None:
    d = Desk(db, conn, chooses(), LAST - DAY, c=changed(trial={"enabled": False}))
    d.work()
    d = Desk(db, conn, chooses(), LAST - 2 * DAY,
             c=changed(universe={"symbols": (BTC, ETH, "SOLUSDT")}))  # fmt: skip
    d.work()
    assert d.repo.newest() is None and d.provider.requests == []
    assert d.beats[-1]["doing"] == "stopped"


# ------------------------------------------------------------ what never happens
def test_other_limits_or_coins_are_another_trial(conn: sqlite3.Connection) -> None:
    repo = TrialRepository(conn)
    first = register(repo, CFG, LAST)
    assert register(repo, CFG, LAST + DAY) == first
    other = changed(risk={"max_margin_per_trade_pct": Decimal(10)})
    assert register(repo, other, LAST + DAY) != first
    assert wanted(CFG, LAST).rules_hash == first.rules_hash


def test_the_strategies_of_the_ai_are_not_in_the_catalogue() -> None:
    assert not [s for s in STRATEGIES if s.id.startswith("ai:")]


def test_what_was_written_cannot_be_changed(conn: sqlite3.Connection) -> None:
    repo = TrialRepository(conn)
    t = register(repo, CFG, LAST)
    repo.add_playbook(book_of(t.trial_id, both(), LAST))
    for table in ("trials", "trial_playbooks"):
        for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET payload='{{}}'"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql)


def test_the_trial_has_its_own_part_of_the_budget_and_its_own_count(
    db: str, conn: sqlite3.Connection
) -> None:
    repo = CommitteeRepository(conn)
    ask(db, conn, chooses(trade()))
    month = month_of(T)
    assert repo.trial_spent(month) == repo.spent(month) > 0
    assert repo.decisions_with_calls(T) == 0  # the committee keeps its own number of a day
    assert repo.last_call_ms(BTC) is None
    assert repo.trial_questions("decide-", T) == 1
    assert repo.trial_questions("design-", T) == 0


def test_the_trial_budget_is_inside_that_of_the_committee() -> None:
    raw = load_config().config
    assert raw.trial.monthly_budget_usd <= raw.committee.ai.monthly_budget_usd
    with pytest.raises(ValueError, match="budget"):
        changed(trial={"monthly_budget_usd": raw.committee.ai.monthly_budget_usd + 1})


def test_a_trade_that_failed_a_check_is_on_no_account(spoken: dict[str, Any]) -> None:
    x = next(x for v in spoken.values() for x in v)
    good = TrialEntry(decision_id="a", signal=x.signal, btc=x.btc)
    none = dict.fromkeys(("entry_price", "stop_loss", "risk", "setup_id"))
    gone = {**none, "take_profits": ()}
    refused = x.signal.model_copy(update={"action": SignalAction.NO_TRADE, **gone})
    bad = TrialEntry(decision_id="b", signal=refused, btc=None)
    assert [y.signal for y in account.said(Side.AI, [], [good, bad])] == [x.signal]


@pytest.mark.usefixtures("looped")
def test_no_question_while_the_account_is_full(db: str, conn: sqlite3.Connection) -> None:
    assert full(CFG, None, 0, LAST) == ""
    start = LAST - 40 * HOUR
    d = ready(db, conn, chooses(), start)
    d.at(start + minutes(1))
    trial = d.repo.newest()
    assert trial is not None
    r = d.repo.result(trial.trial_id, Side.AI)
    assert r is not None
    assert full(CFG, r, 0, d.now) == ""
    assert "positions" in full(CFG, r, CFG.risk.max_simultaneous_positions, d.now)


def test_a_new_text_needs_a_new_version() -> None:
    parts = [prompts.SYSTEM, prompts.READ, prompts.DESIGN, prompts.AGAIN,
             prompts.TRIED, prompts.DECIDE, prompts.SECOND, prompts.PRACTICE, manual(),
             json.dumps(prompts.DESIGN_SCHEMA)]  # fmt: skip
    found = hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]
    assert (prompts.PROMPT_VERSION, found) == ("trial-4", "4e3ce2a569d30039")


def test_the_questions_say_the_real_limits() -> None:
    text = prompts.design_task(CFG)
    assert "40% at 1.5 R, 30% at 2.5 R, 30% at 3.5 R" in text
    assert re.search(r"most 2 positions.*3 new trades", text)
    assert not re.search(r"\{\w+\}", text)
    assert {c.value for c in Chart} <= set(re.findall(r"30M|1H|4H", text))


def test_picks_are_paper_only() -> None:
    """There is no field with which the AI could size, lever or place anything."""
    names = set(prompts.TradeReply.model_fields) | set(Pick.model_fields)
    names |= set(prompts.PracticeReply.model_fields)
    assert not names & {"quantity", "leverage", "margin", "risk", "take_profits", "size"}
    assert runner.DESIGNS_A_DAY == 2
