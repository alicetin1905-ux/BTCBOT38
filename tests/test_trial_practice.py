"""The practice account (D-180): the AI has to choose a trade, and nothing else changes.

The answers of the AI are written by these tests; no real AI is ever asked."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
from collections.abc import Collection
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from btcbot.committee.provider import AiRequest, ProviderError
from btcbot.contracts.committee import TrialRole
from btcbot.contracts.trial import AskedBecause, Side, TrialDecision, TrialOutcome
from btcbot.storage.db import connect
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.trial import prompts
from btcbot.trial.account import measure, practice_text
from btcbot.trial.material import live_text
from btcbot.trial.mind import PRACTICE, Mind
from btcbot.trial.trader import next_close, not_asked, practise
from tests import test_trial as strict
from tests.backtest_helpers import ETH, M5
from tests.test_trial import (
    DAY,
    HOUR,
    LAST,
    Desk,
    book_of,
    both,
    changed,
    chooses,
    forget_after,
    mind,
    minutes,
    ready,
    trade,
)
from tests.test_watch import BTC

conn, known, looped, world = strict.conn, strict.known, strict.looped, strict.world
db = strict.db
CFG = changed(trial={"practice": True})
START = LAST - 40 * HOUR  # 20:00: a moment to look
T = LAST - 6 * HOUR


def best(symbol: str = ETH, side: str = "LONG", **over: Any) -> dict[str, Any]:
    base = {"view": "practice view", "symbol": symbol, "direction": side, "confidence": 30}
    return {**base, "reason": "the best of a dull lot", "wrong_if": "synthetic", **over}


def offered(r: AiRequest) -> list[str]:
    return list(r.schema["properties"]["symbol"]["enum"])


def with_practice(strict_: Any, answer: Any = None) -> Any:
    """``strict_`` answers the strict questions; for the practice the first coin it may choose."""

    def script(r: AiRequest) -> Any:
        if r.role is not TrialRole.PRACTICE:
            return strict_(r)
        return answer(r) if answer else best(offered(r)[0])

    return script


def practice(d: Desk) -> tuple[TrialRepository, str]:
    trial = d.repo.newest()
    assert trial is not None
    return TrialRepository(d.conn, practice=True), trial.trial_id


def choose(
    db: str, conn: sqlite3.Connection, script: Any, taken: Collection[str] = (), **kw: Any
) -> tuple[TrialDecision, Mind]:
    shown = live_text(db, CFG, (BTC, ETH), (), T)
    m = mind(conn, script, kw.pop("c", CFG), kw.pop("now", lambda: T + minutes(2)))
    book = book_of("trial-x", both(), T - DAY)
    return asyncio.run(practise(m, m.cfg, book, T, shown, "MY PRACTICE", taken)), m


# ------------------------------------------------------------------ one question
def test_one_question_is_one_trade_with_a_stop_from_code(db: str, conn: sqlite3.Connection) -> None:
    d, m = choose(db, conn, lambda r: best(ETH, "SHORT"))
    assert (d.outcome, d.because) == (TrialOutcome.TRADE, AskedBecause.LOOK)
    (p,) = d.wanted
    assert (p.symbol, p.direction.value, p.rule, p.confidence) == (ETH, "SHORT", None, 30)
    coin = next(c for c in live_text(db, CFG, (BTC, ETH), (), T).coins if c.symbol == ETH)
    assert float(p.stop_distance) == pytest.approx(CFG.trial.own_stop_atr * coin.atr)
    assert (p.price, d.enters_at) == (coin.close, next_close(d.answered_at))
    (asked,) = m.provider.requests  # type: ignore[union-attr]
    assert asked.role is TrialRole.PRACTICE  # and no second reader
    assert "MY PRACTICE" in asked.shared and "always, also when you are in doubt" in asked.task
    # No answer of the format is "no trade".
    assert set(asked.schema["required"]) == set(asked.schema["properties"]) == set(best())


def test_a_coin_that_is_open_there_cannot_be_chosen(db: str, conn: sqlite3.Connection) -> None:
    d, m = choose(db, conn, lambda r: best(ETH), taken={ETH})
    assert (d.outcome, d.picks, d.coins) == (TrialOutcome.UNAVAILABLE, (), (BTC,))
    assert "cannot be chosen" in d.problems[0]
    assert offered(m.provider.requests[0]) == [BTC]  # type: ignore[union-attr]
    d, m = choose(db, conn, lambda r: best(ETH), taken={BTC, ETH})
    assert (d.outcome, d.problems) == (TrialOutcome.UNAVAILABLE, ("no coin may be traded now",))
    assert m.provider.requests == []  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "answer",
    [best("DOGEUSDT"), best(side="WAIT"), best(confidence=101), best(reason=""),
     best(quantity=5), {"view": "I would rather wait."}, "no JSON"],
)  # fmt: skip
def test_an_answer_that_does_not_fit_is_no_trade(
    db: str, conn: sqlite3.Connection, answer: Any
) -> None:
    d, _ = choose(db, conn, lambda r: answer)
    assert (d.outcome, d.picks) == (TrialOutcome.UNAVAILABLE, ())


def test_an_ai_that_is_down_late_or_out_of_budget_chooses_nothing(
    db: str, conn: sqlite3.Connection
) -> None:
    def down(_: AiRequest) -> Any:
        raise ProviderError("synthetic outage", retryable=False)

    d, _ = choose(db, conn, down)
    assert (d.outcome, d.picks) == (TrialOutcome.UNAVAILABLE, ())
    assert "synthetic outage" in d.problems[0]
    d, _ = choose(db, conn, lambda r: best(), now=lambda: T + minutes(11))
    assert (d.outcome, d.problems) == (TrialOutcome.UNAVAILABLE, ("the answer came too late",))
    poor = changed(trial={"practice": True, "monthly_budget_usd": 0})
    d, m = choose(db, conn, lambda r: best(), c=poor)
    assert "budget" in d.problems[0] and m.provider.requests == []  # type: ignore[union-attr]


def test_the_question_says_the_real_stop_and_targets() -> None:
    text = prompts.practice_task(CFG)
    assert "2 times the ATR of the 1H" in text
    assert "40% at 1.5 R, 30% at 2.5 R, 30% at 3.5 R" in text
    assert "{" not in text


# ---------------------------------------------------------------- the whole loop
@pytest.mark.usefixtures("looped")
def test_it_trades_while_the_strict_account_waits(db: str, conn: sqlite3.Connection) -> None:
    d = ready(db, conn, with_practice(chooses()), START, c=CFG)
    d.follow(START, 24)
    repo, trial = practice(d)
    ai, chosen = (d.repo.result(trial, s) for s in (Side.AI, Side.PRACTICE))
    assert ai is not None and chosen is not None
    assert (ai.trades, ai.open_positions, d.repo.entries(trial)) == ((), (), [])
    assert chosen.result.starting_balance == Decimal(2000)
    # Its account starts with its own first question, not with the trial.
    assert ai.result.period_start < chosen.result.period_start == START
    made = [(x.symbol, x.opened_at) for x in chosen.trades]
    made += [(x.symbol, x.opened_at) for x in chosen.open_positions]
    assert made and {x.strategy_id for x in chosen.trades} <= {"ai:own"}
    # At the fixed moments only, once each, and never before its answer.
    asked = repo.decisions(trial)
    assert [x.as_of for x in reversed(asked)] == [START + 4 * h * HOUR for h in range(7)]
    enters = {(p.symbol, x.enters_at) for x in asked for p in x.wanted}
    assert all(any(s == c and e <= t <= e + M5 for c, e in enters) for s, t in made)
    # Every limit of the paper account.
    risk = CFG.risk
    periods = [(x.opened_at, x.closed_at) for x in chosen.trades]
    periods += [(x.opened_at, LAST) for x in chosen.open_positions]
    days: dict[Any, int] = {}
    for t, _ in periods:
        assert sum(a <= t < b for a, b in periods) <= risk.max_simultaneous_positions
        day = t.astimezone(ZoneInfo(CFG.reporting.timezone)).date()
        days[day] = days.get(day, 0) + 1
    assert max(days.values()) <= risk.max_new_trades_per_day
    assert all(p.leverage <= risk.max_leverage for p in chosen.open_positions)
    # A full account is not asked, and says so.
    full = [x for x in asked if x.outcome is TrialOutcome.FULL]
    assert full and all(x.problems and not x.picks for x in full)
    questions = [r for r in d.provider.requests if r.role is TrialRole.PRACTICE]
    assert len(questions) == len([x for x in asked if x.outcome is TrialOutcome.TRADE])
    # It sees its own earlier choices, and nothing of the strict account.
    assert "practice view" in questions[-1].shared
    assert not any("synthetic view" in q.shared for q in questions)
    # Nothing of it exists outside its own tables, and a restart changes no result.
    assert PaperRepository(conn).account() is None
    assert measure(db, CFG, d.now) == measure(db, CFG, d.now)


@pytest.mark.usefixtures("looped")
def test_the_strict_accounts_are_the_same_with_and_without_it(
    db: str, conn: sqlite3.Connection, tmp_path: Path
) -> None:
    def run(path: str, c: sqlite3.Connection, on: bool) -> tuple[Any, ...]:
        script = with_practice(chooses(trade()))
        d = ready(path, c, script, START, c=changed(trial={"practice": on}))
        d.follow(START, 8)
        t = d.repo.newest()
        assert t is not None
        sides = [d.repo.result(t.trial_id, s) for s in (Side.AI, Side.RULES)]
        asked = [(r.role, r.shared, r.task) for r in d.provider.requests]
        assert any(role is TrialRole.PRACTICE for role, *_ in asked) is on
        assert (d.repo.result(t.trial_id, Side.PRACTICE) is not None) is on
        said = [x.model_dump(exclude={"decision_id"}) for x in d.decisions]
        return (
            [r and (r.trades, r.open_positions, r.result.ending_balance) for r in sides],
            [x for x in asked if x[0] is not TrialRole.PRACTICE],
            said,
        )

    other = str(shutil.copy(db, tmp_path / "other.sqlite"))
    with_ = run(db, conn, True)
    with closing(connect(other)) as c:
        without = run(other, c, False)
    # The ids of decisions are random, so positions are compared without them.
    assert _plain(with_) == _plain(without)


def _plain(x: Any) -> Any:
    text = json.dumps(x, default=lambda v: v.model_dump() if hasattr(v, "model_dump") else str(v))
    return re.sub(r"[0-9a-f]{12,}", "id", text)


@pytest.mark.usefixtures("looped")
def test_it_is_not_asked_between_the_fixed_moments_or_after_a_restart(
    db: str, conn: sqlite3.Connection
) -> None:
    d = ready(db, conn, with_practice(chooses()), START, c=CFG)
    d.at(START + minutes(1))
    d.at(START + minutes(2))
    d.at(START + minutes(31))
    d.at(START + HOUR + minutes(1))
    repo, trial = practice(d)
    assert [x.as_of for x in repo.decisions(trial)] == [START]
    again = Desk(db, conn, with_practice(chooses()), d.now, CFG, fresh=False)
    again.work()
    assert again.provider.requests == []


@pytest.mark.usefixtures("looped")
def test_what_waits_counts_against_the_room(
    db: str, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two trades that were chosen but not checked yet: there is no room for a third."""
    d = ready(db, conn, with_practice(chooses()), START, c=CFG)
    d.at(START + minutes(1))
    repo, trial = practice(d)
    (first,) = repo.decisions(trial)
    assert repo.waiting(trial) == [first]

    async def later(*_: Any) -> None: ...

    monkeypatch.setattr(d.runner, "_enter", later)
    d.at(START + 4 * HOUR + minutes(1))
    asked = [r for r in d.provider.requests if r.role is TrialRole.PRACTICE]
    assert first.wanted[0].symbol not in offered(asked[-1])
    d.at(START + 8 * HOUR + minutes(1))
    assert [x.outcome for x in repo.decisions(trial)] == [
        TrialOutcome.FULL, TrialOutcome.TRADE, TrialOutcome.TRADE,
    ]  # fmt: skip


@pytest.mark.usefixtures("looped")
def test_without_the_ai_there_is_no_practice_trade(db: str, conn: sqlite3.Connection) -> None:
    d = ready(db, conn, with_practice(chooses()), START, c=CFG, ai=False)
    d.follow(START, 4)
    repo, trial = practice(d)
    assert {x.outcome for x in repo.decisions(trial)} == {TrialOutcome.UNAVAILABLE}
    r = d.repo.result(trial, Side.PRACTICE)
    assert r is not None and (r.trades, r.open_positions) == ((), ())


# ------------------------------------------------------------------- what is kept
def test_the_two_kinds_of_decisions_are_kept_apart_and_for_good(
    db: str, conn: sqlite3.Connection
) -> None:
    d = ready(db, conn, chooses(), START, c=CFG)
    repo, trial = practice(d)
    book = d.repo.playbook(trial)
    assert book is not None and repo.first_asked(trial) is None
    x = not_asked(book, T, T, (), TrialOutcome.FULL, "no room", PRACTICE)
    repo.add_decision(x)
    repo.add_decision(
        not_asked(book, T + HOUR, T + HOUR, (), TrialOutcome.FULL, "no room", PRACTICE)
    )
    assert x.because is AskedBecause.LOOK and "practice-" in x.decision_id
    assert repo.first_asked(trial) == T
    assert d.repo.decisions(trial) == [] and repo.counts(trial)["FULL"] == 2
    for sql in ("UPDATE practice_decisions SET outcome='TRADE'", "DELETE FROM practice_decisions"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):  # one per moment
        repo.add_decision(not_asked(book, T, T, (), TrialOutcome.FULL, "again", PRACTICE))


def test_its_question_shows_its_own_account_and_choices(db: str, conn: sqlite3.Connection) -> None:
    d, _ = choose(db, conn, lambda r: best())
    text = practice_text(None, [d])
    assert "PRACTICE ACCOUNT" in text and "the best of a dull lot" in text
    assert "STRATEGIES" not in text and "careful" not in text


def test_later_candles_are_not_in_the_question(db: str, conn: sqlite3.Connection) -> None:
    _, m = choose(db, conn, lambda r: best())
    before = m.provider.requests[0]  # type: ignore[union-attr]
    forget_after(conn, T)
    _, m = choose(db, conn, lambda r: best())
    after = m.provider.requests[0]  # type: ignore[union-attr]
    assert (before.shared, before.task) == (after.shared, after.task)
