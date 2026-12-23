"""Phase 13: the platform as one system, and what it does when a part of it fails.

The market is invented (``whole_helpers``). Everything between the raw exchange messages and
the report is the real program, except the model that answers for the committee.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from btcbot.btc_influence.engine import BTC
from btcbot.committee.provider import AiRequest, ProviderError
from btcbot.contracts.committee import CallStage, CommitteeOutcome
from btcbot.contracts.common import Timeframe
from btcbot.contracts.memory import DecisionKind, Gate
from btcbot.contracts.operations import CandidateStage, PeriodKind
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.supervision import SupervisorVerdict
from btcbot.contracts.trading import PaperPosition, TradeState
from btcbot.core.time import local_date, to_epoch_ms
from btcbot.execution.engine import PaperEngine
from btcbot.orchestrator.desk import open_paper
from btcbot.reporting.audit import audit
from btcbot.reporting.make import make
from btcbot.reporting.periods import period_of
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect, connect_read_only
from tests.whole_helpers import CLOSE, COINS, ETH, M5, SEC, D, World, meeting

Stage = CandidateStage


@dataclass(frozen=True)
class Opened:
    """A database with one open position, and the moment at which the program stopped."""

    path: Path
    at: datetime
    position: PaperPosition

    def world(self, folder: Path, start: datetime | None = None, **kw: Any) -> World:
        path = Path(shutil.copy(self.path, folder / "restarted.sqlite"))
        w = World(folder, path=path, start=start or self.at, **kw)
        w.price[BTC] = self.position.entry_price.quantize(D("0.01"))
        return w


@pytest.fixture(scope="module")
def opened(tmp_path_factory: pytest.TempPathFactory) -> Opened:
    folder = tmp_path_factory.mktemp("opened")

    async def go() -> Opened:
        w = World(folder)
        p = await w.until_open()
        return Opened(w.copy(folder / "opened.sqlite"), w.now, p)

    return asyncio.run(go())


def nothing(paper: PaperEngine) -> bool:
    return not paper.pending and not paper.positions


def steps(w: World, p: PaperPosition) -> list[str]:
    return [t.to_state.value for t in w.account.transitions(p.position_id)]


# --------------------------------------------------------------- the chain
def test_from_exchange_messages_to_the_report(tmp_path: Path) -> None:
    """Market data, quant, regime, BTC influence, microstructure, news, committee, strategy,
    supervisor, Risk Engine, paper execution, memory and report, for two coins."""

    async def go() -> World:
        w = World(tmp_path, coins=COINS)
        await w.until_judged()
        assert w.memory.records(w.now + SEC)  # remembered at once, not at the next round
        for _ in range(3):
            await w.second()
        await w.run(12)
        return w

    w = asyncio.run(go())
    first, second = reversed(w.views.candidates())
    assert (first.stage, first.symbol) == (Stage.PLACED, BTC)
    assert second.symbol == ETH
    # One after the other, and the second is judged with the first one in the account.
    asked = [r[0] for r in w.conn.execute("SELECT decision_id FROM ai_calls ORDER BY rowid")]
    assert len([a for a, b in itertools.pairwise(asked) if a != b]) <= 1
    assert second.stage is Stage.REFUSED
    assert any("the same bet as BTCUSDT" in x for x in second.reasons)

    # The committee saw every part of the analysis, at one moment.
    repo = CommitteeRepository(w.conn)
    s = repo.snapshot(first.snapshot_id)
    assert s is not None
    assert s.as_of == CLOSE + SEC
    assert s.blockers == ()
    for part in ("timeframes.240.regime.primary", "btc_influence", "event_risk", "microstructure"):
        value: Any = json.loads(s.payload)
        for key in part.split("."):
            value = value[key]
        assert value, part
    assert first.decision_id is not None
    found = repo.decision(first.decision_id)
    assert found is not None
    d = found[0]
    assert d.outcome is CommitteeOutcome.CANDIDATE
    stages = Counter(c.stage for c in repo.calls(first.decision_id))
    assert stages == {
        CallStage.INITIAL: 5, CallStage.CHALLENGE: 5, CallStage.REVISED: 4,
        CallStage.FINAL: 1, CallStage.REVIEW: 1,
    }  # fmt: skip

    # The proposal carries what every part said, and the Risk Engine checked all of it.
    assert first.proposal_id is not None
    p = w.account.proposal(first.proposal_id)
    assert p is not None
    assert (p.snapshot_id, p.committee_decision_id) == (s.snapshot_id, d.decision_id)
    assert (p.strategy_id, p.without) == ("momentum", ())
    stored = w.account.approval(first.proposal_id)
    assert stored is not None
    a, context = stored
    assert a.approved
    assert a.waived == ()
    assert all(a.checks.values())
    assert {"system_healthy", "supervisor", "committee", "events_allow", "btc_allows"} <= set(
        a.checks
    )
    assert context  # the account and the market it was judged with
    review = w.memory.review(p.proposal_id)
    assert review is not None
    # The model approved. The fixed rules lower the risk, because BTC itself is at risk.
    assert review.verdict is SupervisorVerdict.REDUCE_RISK
    assert a.risk_pct_applied < w.cfg.risk.risk_per_trade_pct

    # On to the first target, through a day of reports, to the last one.
    pos = next(x for x in w.paper.positions if x.symbol == BTC)
    assert pos.entry_price > p.entry_price  # a buyer pays the spread and the slippage
    assert pos.take_profits
    asyncio.run(w.run(60, pos.take_profits[0] + 1))
    asyncio.run(w.run(10))
    after = next(x for x in w.paper.positions if x.symbol == BTC)
    assert (pos.initial_quantity, after.open_quantity) == (D("1.83"), D("1.10"))  # 40% closed
    assert after.current_stop_loss >= pos.entry_price
    asyncio.run(w.run(60, pos.take_profits[2] + 1))
    asyncio.run(w.run(10))
    assert not w.paper.positions
    assert w.paper.equity > 2000
    assert steps(w, pos)[-1] == "CLOSED"

    w.trader.remember()
    known = {r.subject: r for r in w.memory.records(w.now)}
    assert known[p.proposal_id].committee_score == d.final_score
    outcome = w.memory.outcomes(w.now, None)
    assert outcome[known[p.proposal_id].record_id].net_r > 0
    period = period_of(PeriodKind.DAILY, local_date(CLOSE, "Europe/Brussels"), "Europe/Brussels")
    r = make(w.conn, w.cfg, period, w.now)
    assert r.model_dump_json()
    # The risk rules, recalculated from what is stored.
    assert {f.rule: f.broken for f in audit(w.conn, w.cfg) if f.state != "OK"} == {}


# ------------------------------------------------------- failure injection
def test_a_restart_with_an_open_position(tmp_path: Path, opened: Opened) -> None:
    """The new process knows the position, follows it from its last price and loses nothing."""
    old = opened.position
    w = opened.world(tmp_path, start=opened.at + timedelta(seconds=90))
    assert w.paper.positions == (old,)

    async def go() -> None:
        await w.run(30)

    asyncio.run(go())
    p = w.paper.positions[0]
    assert p.current_stop_loss == old.current_stop_loss
    assert p.initial_quantity == old.initial_quantity
    mark = w.paper.mark(BTC)
    assert mark is not None
    assert w.now - mark[1] < timedelta(seconds=10)
    assert w.follower.holes == 1  # the 90 seconds are known to be missed
    asyncio.run(w.run(20, old.current_stop_loss - 1))
    assert not w.paper.positions
    assert steps(w, old)[-1] == "CLOSED"


def test_the_stop_was_passed_while_the_program_was_off(tmp_path: Path, opened: Opened) -> None:
    """The first price after the stop decides, not the price of the stop."""
    old = opened.position
    w = opened.world(tmp_path, start=opened.at + timedelta(seconds=90))
    w.price[BTC] = old.current_stop_loss - 5
    asyncio.run(w.run(30))
    assert not w.paper.positions
    closed = w.account.fills(old.position_id)[-1]
    assert closed.price < old.current_stop_loss


def test_a_waiting_entry_does_not_survive_a_restart(tmp_path: Path) -> None:
    async def go() -> World:
        w = World(tmp_path)
        out = await w.until_judged()
        assert out.stage is Stage.PLACED
        assert len(w.paper.pending) == 1
        return w

    w = asyncio.run(go())
    again = connect(w.copy(tmp_path / "copy.sqlite"))
    paper = open_paper(w.cfg, again, w.now + SEC)
    assert paper is not None
    assert nothing(paper)


def test_an_interrupted_websocket(tmp_path: Path, opened: Opened) -> None:
    """The time without trades is known. What happened in it is taken from the candle."""
    old = opened.position
    w = opened.world(tmp_path)

    async def go() -> None:
        await w.run(20)
        w.cut()
        await w.run(40)
        assert w.entry_rule(BTC, w.now) is None  # no new entries in the dark
        assert w.trader.health(w.now).blocking
        assert w.paper.positions[0].current_stop_loss == old.current_stop_loss
        # The price touched the stop and came back before the connection did.
        w.bar[(BTC, Timeframe.M5)][2] = old.current_stop_loss - 2
        w.back()
        await w.run(20)

    asyncio.run(go())
    assert w.follower.holes == 2  # the restart, and the lost connection
    assert not w.paper.positions
    assert steps(w, old)[-1] == "CLOSED"


def test_a_waiting_entry_is_cancelled_when_the_trades_stop(tmp_path: Path) -> None:
    async def go() -> World:
        w = World(tmp_path)
        assert (await w.until_judged()).stage is Stage.PLACED
        w.cut()
        await w.run(3)
        return w

    w = asyncio.run(go())
    assert nothing(w.paper)
    order = w.account.orders()[-1]
    assert order.reason == "the trades of this coin were interrupted"


@pytest.mark.parametrize("works", [True, False])
def test_a_rest_failure_after_a_long_stop(tmp_path: Path, opened: Opened, works: bool) -> None:
    """REST can bring the bars of a long stop. Without it the time stays a counted hole."""
    old, asked = opened.position, []
    start = opened.at + timedelta(minutes=16)

    async def fetch(symbol: str, a: datetime, b: datetime) -> None:
        asked.append((symbol, a, b))
        if not works:
            raise OSError("REST is not reachable")
        low = old.current_stop_loss - 3
        bars = w.market.get_candles(BTC, Timeframe.M5, a - 4 * M5, a)[-1:]
        w.market.upsert_candles(
            [
                bars[0].model_copy(
                    update={
                        "open_time": t, "open": old.entry_price, "high": old.entry_price + 1,
                        "low": low, "close": old.entry_price, "source_ts": t + M5,
                        "ingest_ts": w.now,
                    }
                )
                for t in [a + k * M5 for k in range((b - a) // M5)]
            ]
        )  # fmt: skip

    w = opened.world(tmp_path, start=start, fetch=fetch)
    asyncio.run(w.run(60))
    assert [x[0] for x in asked] == [BTC]
    assert w.follower.holes == 1
    if works:  # the bars show that the stop was hit
        assert not w.paper.positions
    else:
        p = w.paper.positions[0]
        assert p.data_gaps > 0
        assert p.current_stop_loss == old.current_stop_loss
        asyncio.run(w.run(20, old.current_stop_loss - 1))
        assert not w.paper.positions


def holes(w: World) -> None:
    first = to_epoch_ms(CLOSE - timedelta(days=3))
    w.tampered = True
    w.conn.execute(
        "DELETE FROM candles WHERE timeframe='5' AND open_time_ms BETWEEN ? AND ?",
        (first, first + 3_600_000),
    )


def no_news(w: World) -> None:
    w.tampered = True
    w.news = lambda: None  # type: ignore[method-assign]


def no_book(w: World) -> None:
    w.silent |= {f"orderbook.200.{BTC}"}


def no_specifications(w: World) -> None:
    w.conn.execute("DELETE FROM instruments")


@pytest.mark.parametrize(
    ("fault", "why"),
    [
        (holes, "candles: "),
        (no_news, "event"),
        (no_book, "order book"),
        (no_specifications, "the contract specifications are unknown"),
    ],
    ids=["missing candles", "missing news", "no order book", "no specifications"],
)
def test_without_its_information_nothing_is_asked_or_opened(
    tmp_path: Path, fault: Callable[[World], None], why: str
) -> None:
    async def go() -> World:
        w = World(tmp_path)
        fault(w)
        await w.to_the_close()
        await w.run(6)
        return w

    w = asyncio.run(go())
    assert w.views.newest_scans()[BTC].as_of > CLOSE  # the breakout itself was judged
    said = [*w.views.newest_scans()[BTC].blockers]
    for x in w.views.candidates():
        assert x.stage is Stage.NOT_ASKED
        said += x.reasons
    assert any(why in x for x in said), said
    assert w.provider.requests == []  # type: ignore[attr-defined]
    assert w.account.proposals() == []


def garbage(request: AiRequest) -> Any:
    return {"nonsense": True}


def silent(request: AiRequest) -> Any:
    raise ProviderError("the model does not answer")


def liar(request: AiRequest) -> Any:
    body = meeting(request)
    if "evidence" in body:
        body["evidence"] = [{"ref": "timeframes.4H.close", "value": "1", "claim": "invented"}]
    return body


@pytest.mark.parametrize("script", [garbage, silent, liar])
def test_an_invalid_answer_of_the_model(tmp_path: Path, script: Any) -> None:
    async def go() -> World:
        w = World(tmp_path, script)
        await w.until_judged()
        await w.run(5)
        return w

    w = asyncio.run(go())
    out = w.views.candidates()[0]
    assert out.stage is Stage.UNANSWERED
    assert out.reasons[0].startswith("INCOMPLETE")
    assert out.proposal_id is None
    assert w.account.proposals() == []


def test_a_supervisor_that_says_no(tmp_path: Path) -> None:
    def no(request: AiRequest) -> Any:
        over = {"verdict": "REJECT"} if request.stage is CallStage.REVIEW else {}
        return meeting(request, **over)

    async def go() -> World:
        w = World(tmp_path, no)
        await w.until_judged()
        await w.run(5)
        return w

    w = asyncio.run(go())
    out = w.views.candidates()[0]
    assert out.stage is Stage.REFUSED
    assert out.proposal_id is not None
    assert w.account.state(out.proposal_id) is TradeState.REJECTED
    assert w.paper.positions == ()


def during(event: Callable[[World], Any]) -> Callable[[Path], World]:
    """Something happens to the market while the committee is in its meeting."""

    def play(folder: Path) -> World:
        async def go() -> World:
            w = World(folder)

            async def also() -> None:
                w.also = None
                await event(w)

            w.also = also
            await w.until_judged()
            await w.run(12)
            return w

        return asyncio.run(go())

    return play


def test_an_unstable_order_book_during_the_meeting(tmp_path: Path) -> None:
    async def thin(w: World) -> None:
        w.depth = ("0.02", "0.02")
        await w.run(5)

    w = during(thin)(tmp_path)
    out = w.views.candidates()[0]
    assert out.stage is Stage.REFUSED
    assert "order book" in out.reasons[0]
    assert nothing(w.paper)


@pytest.mark.parametrize(
    ("factor", "why"), [("0.985", "beyond the stop"), ("1.01", "moved away from the entry")]
)
def test_a_sudden_move_during_the_meeting(tmp_path: Path, factor: str, why: str) -> None:
    async def jump(w: World) -> None:
        await w.run(20, w.price[BTC] * D(factor))

    w = during(jump)(tmp_path)
    out = w.views.candidates()[-1]
    assert out.stage is Stage.REFUSED
    assert why in out.reasons[0]
    assert w.account.proposals() == []
    calls = {r.stage for r in w.provider.requests}  # type: ignore[attr-defined]
    assert CallStage.REVIEW not in calls  # no need to ask
    (r,) = w.memory.records(w.now + SEC)
    assert (r.kind, r.stopped_by) == (DecisionKind.REJECTED, Gate.TRADING_LOOP)
    assert (r.strategy_id, r.reasons) == ("momentum", out.reasons)


def test_a_crash_right_after_the_approval(tmp_path: Path) -> None:
    async def go() -> World:
        w = World(tmp_path)
        assert (await w.until_judged()).stage is Stage.PLACED
        w.price[BTC] *= D("0.985")
        await w.run(10)
        return w

    w = asyncio.run(go())
    assert nothing(w.paper)
    assert w.account.orders()[-1].reason == "opened beyond the stop"


def test_the_database_fails_during_a_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go() -> World:
        w = World(tmp_path)
        real = w.paper.submit
        monkeypatch.setattr(w.paper, "submit", broken)
        await w.until_judged()
        monkeypatch.setattr(w.paper, "submit", real)
        await w.run(5)
        return w

    def broken(*_: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    w = asyncio.run(go())
    out = w.views.candidates()[0]
    assert (out.stage, out.reasons) == (Stage.ERROR, ("OperationalError: disk I/O error",))
    assert nothing(w.paper)


def test_the_database_fails_while_a_position_is_open(tmp_path: Path, opened: Opened) -> None:
    """No price is skipped: the steps wait until the database works again."""
    old = opened.position
    w = opened.world(tmp_path)

    async def go() -> None:
        await w.run(15)
        before = w.paper.mark(BTC)
        with closing(connect(w.path)) as other:  # another program locks it
            w.conn.execute("PRAGMA busy_timeout=1")
            other.execute("BEGIN IMMEDIATE")
            for _ in range(20):
                w.now += SEC
                if _ == 10:
                    w.price[BTC] = old.current_stop_loss - 1  # only during the failure
                if _ == 14:
                    w.price[BTC] = old.entry_price
                w.follower.on_trades([])
                w._send_trades(BTC)
                w.follower.tick(w.now)
            other.execute("ROLLBACK")
        assert w.paper.mark(BTC) == before
        assert len(w.paper.positions) == 1
        await w.run(10)

    asyncio.run(go())
    assert not w.paper.positions
    assert steps(w, old)[-1] == "CLOSED"


def test_a_signal_is_judged_once(tmp_path: Path, opened: Opened) -> None:
    """The same setup after the same close, offered again: no second meeting or trade."""
    w = opened.world(tmp_path)
    first = w.views.candidates()[0]
    s = CommitteeRepository(w.conn).snapshot(first.snapshot_id)
    assert s is not None

    async def go() -> None:
        w.news()
        await w.run(5)
        w.trader.offer(s)
        w.trader.offer(s)
        await w.run(5)

    asyncio.run(go())
    again = w.views.candidates()[:2]
    assert [x.stage for x in again] == [Stage.NOT_ASKED] * 2
    assert all("this setup was judged before" in x.reasons for x in again)
    assert w.provider.requests == []  # type: ignore[attr-defined]
    assert len(w.paper.positions) == 1


def test_without_room_nothing_is_asked(tmp_path: Path, opened: Opened) -> None:
    """Another setup of a coin that has a position already."""
    w = opened.world(tmp_path)
    s = CommitteeRepository(w.conn).snapshot(w.views.candidates()[0].snapshot_id)
    assert s is not None
    other = s.model_copy(
        update={"candidates": (s.candidates[0].model_copy(update={"setup_id": "another"}),)}
    )
    w.news()
    asyncio.run(w.run(5))
    out = asyncio.run(w.trader.consider(other))
    assert out.stage is Stage.NOT_ASKED
    assert "BTCUSDT already has a position or a pending entry" in out.reasons
    assert w.provider.requests == []  # type: ignore[attr-defined]


def test_a_review_that_takes_time(tmp_path: Path) -> None:
    """The Risk Engine judges with the time after the review, not before it."""

    def slow(request: AiRequest) -> Any:
        if request.stage is CallStage.REVIEW:
            w.now += 3 * SEC
        return meeting(request)

    w = World(tmp_path, slow)
    out = asyncio.run(w.until_judged())
    assert out.stage is Stage.PLACED, out


def test_a_study_account_never_trades_live(tmp_path: Path) -> None:
    w = World(tmp_path)
    path = tmp_path / "study.sqlite"
    conn = connect(path)
    PaperEngine.open_account(conn, w.cfg, AccountKind.STUDY, w.now)
    assert open_paper(w.cfg, conn, w.now) is None
    with closing(connect_read_only(path)) as c:
        assert c.execute("SELECT count(*) FROM paper_orders").fetchone()[0] == 0
