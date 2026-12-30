"""Runs the AI trial next to everything else. It only writes its own tables: never the paper
account, a proposal or the status of a strategy. PAPER ONLY.

One round after another: the trades that wait for their first close, then a decision when a candle
closed, then the choice for the practice account (D-180), then the accounts. New strategies are
written next to that, because loading and testing every candle since 2020 takes hours: until they
are there, the old ones count. Calculations run in processes of their own, which end after each
piece of work so that their memory is free again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from multiprocessing import get_context
from typing import Any

from btcbot.backtest.watch import complete
from btcbot.committee.provider import AiProvider
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.trial import METHOD, AskedBecause, Playbook, Side, Trial, TrialOutcome
from btcbot.contracts.watching import WatchedSignal, WatchResult
from btcbot.core.time import floor, utc_now
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.live_repo import AGREEMENT, LIQUIDATIONS, PLAN, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.trial import liquidations
from btcbot.trial.account import account_text, full, measure, practice_text, register
from btcbot.trial.history import entries, together
from btcbot.trial.material import live_text
from btcbot.trial.mind import DECIDE, DESIGN, PRACTICE, Mind, NoAnswerError
from btcbot.trial.plan import plan
from btcbot.trial.strategist import Apart, Periods, design, signals
from btcbot.trial.trader import decide, not_asked, practise

log = logging.getLogger("btcbot.trial")
M5, M30, H4 = Timeframe.M5.duration, Timeframe.M30.duration, Timeframe.H4.duration
JOBS = 2
DESIGNS_A_DAY = 2
AGAIN = timedelta(hours=6)  # after a design that failed
SOON = timedelta(minutes=15)  # after something else that failed, such as the connection
PATIENCE = timedelta(minutes=4)  # for the candles of a close; later there is no decision
MEASURE = timedelta(minutes=5)
FUNDING = timedelta(hours=1)
Ai = Callable[[], tuple[AiProvider | None, str]]
Tell = Callable[[str], None]


class Apartment:
    """Processes that exist only while there is work."""

    def __init__(self) -> None:
        self._pool: ProcessPoolExecutor | None = None

    async def __call__(self, work: Callable[..., Any], *with_: Any) -> Any:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(JOBS, mp_context=get_context("spawn"))
        return await asyncio.get_running_loop().run_in_executor(self._pool, work, *with_)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def stop(self) -> None:
        """Also what is being calculated now; else the program waits for it when it stops."""
        running = list((self._pool._processes or {}).values()) if self._pool else []
        self.close()
        for p in running:
            p.terminate()


class TrialRunner:
    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        db: str,
        ai: Ai,
        history: Callable[[datetime, Tell], Awaitable[bool]],
        funding: Callable[[datetime], Awaitable[bool]],
        beat: Callable[..., None],
        symbols: Sequence[str],
        clock: Callable[[], datetime] = utc_now,
        apart: Apart | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.cfg, self._db, self._ai, self._clock, self._sleep = cfg, db, ai, clock, sleep
        self._history, self._funding, self._beat = history, funding, beat
        self._followed = set(symbols)
        self._own, self._study = Apartment(), Apartment()
        self._apart: Apart = apart or self._own
        self._apart_study: Apart = apart or self._study
        self.writing: asyncio.Task[None] | None = None
        self._repo, self._market = TrialRepository(conn), MarketRepository(conn)
        self._practice = TrialRepository(conn, practice=True)
        self._calls, self._views = CommitteeRepository(conn), LiveRepository(conn)
        self._done = floor(clock(), M30)  # the first decision follows the next close
        self._look: datetime | None = None  # a fixed moment, not chosen for the practice yet
        self._not_before: datetime | None = None
        self._measured: datetime | None = None
        self._paid: datetime | None = None
        self._compared: datetime | None = None
        self._why = self._why_not_written = ""
        self._doing, self._step = "", ""
        self._book: Playbook | None = None

    # ------------------------------------------------------------------ state
    def _say(self, doing: str | None = None, step: str | None = None) -> None:
        """``doing``: of the trading; ``step``: of the writing of strategies next to it."""
        self._doing = self._doing if doing is None else doing
        self._step = self._step if step is None else step
        self._beat(
            "ai trial",
            doing="; ".join(x for x in (self._doing, self._step) if x),
            strategies=len(self._book.kept) if self._book else 0,
            playbook=self._book.number if self._book else 0,
            problem="; ".join(x for x in (self._why_not_written, self._why) if x) or None,
        )

    def _mind(self) -> Mind:
        provider, why = self._ai()
        return Mind(self.cfg, provider, self._calls, self._clock, self._sleep, why)

    # -------------------------------------------------------------- one round
    async def work(self) -> None:
        cfg = self.cfg
        if not cfg.trial.enabled:
            return
        if not set(cfg.universe.symbols) <= self._followed:
            self._why = "not every coin of the trial is followed"
            self._say("stopped")
            return
        try:
            trial = register(self._repo, cfg, self._clock())
            self._book = book = self._repo.playbook(trial.trial_id)
            if self.writing is None or self.writing.done():
                self._start_writing(trial)
            if book is not None:
                await self._enter(trial)
                await self._decide(trial, book)
                await self._practise(trial, book)
                await self._measure(trial)
            self._say("waiting for the next close" if book else "no strategies yet")
        finally:
            self._own.close()

    async def close(self) -> None:
        """Stops the writing of strategies. What was not finished starts again next time."""
        if self.writing is not None and not self.writing.done():
            self.writing.cancel()
            self._study.stop()
            await asyncio.wait([self.writing], timeout=5)
        self._own.stop()

    # ------------------------------------------------------------- strategies
    def _due(self) -> str:
        """``all``: every trend is written; ``again``: only those without a strategy."""
        now, book = self._clock(), self._book
        if self._not_before is not None and now < self._not_before:
            return ""
        days = self.cfg.trial
        if book is None or book.method < METHOD:
            return "all"
        if now - book.all_written >= timedelta(days=days.redesign_days):
            return "all"
        if book.without and now - book.made_at >= timedelta(days=days.retry_days):
            return "again"
        return ""

    def _start_writing(self, trial: Trial) -> None:
        now, due = self._clock(), self._due()
        if not due:
            return
        self._not_before = now + AGAIN  # after a failure it waits some hours
        if self._calls.trial_questions(DESIGN, now) >= DESIGNS_A_DAY:
            return
        self.writing = asyncio.create_task(self._write(trial, due == "again"))

    async def _write(self, trial: Trial, again: bool) -> None:
        def tell(step: str) -> None:
            self._say(step=f"new strategies: {step}")

        try:
            made = await self._design(trial, again, tell)
            self._not_before, self._why_not_written = None, ""
            if self._book is None:  # the first decision follows the next close
                self._done = max(self._done, floor(self._clock(), M30))
            log.info(
                "the AI wrote strategies",
                extra={"number": made.number, "kept": ", ".join(r.name for r in made.kept)},
            )
        except NoAnswerError as e:
            self._why_not_written = str(e)
            log.warning("no new strategies of the AI", extra={"why": str(e)})
        except Exception as e:
            self._why_not_written = f"no new strategies: {type(e).__name__}"
            self._not_before = self._clock() + SOON  # what was loaded is kept
            log.exception("writing strategies failed")
        finally:
            self._study.close()
            self._say(step="")

    async def _design(self, trial: Trial, again: bool, tell: Tell) -> Playbook:
        cfg, mind = self.cfg, self._mind()
        if why := mind.closed((0 if again else len(trial.symbols)) + cfg.trial.rounds):
            raise NoAnswerError(why)
        tell("loading the candles of the past")
        if not await self._history(Periods.until(self._clock(), cfg).read, tell):
            log.warning("the AI trial uses the candles that are there: REST does not work")
        books = self._repo.playbooks(trial.trial_id)
        number = books[0].number + 1 if books else 1
        made = await design(
            mind, self._apart_study, self._db, cfg, trial, number, tell, books, again
        )
        self._repo.add_playbook(made)
        return made

    # ---------------------------------------------------------------- entries
    def _there(self, symbols: Sequence[str], t: datetime) -> bool:
        """Every candle that closed in the four hours until ``t`` is stored."""
        return complete(self._market, self.cfg, symbols, t - H4, t, self._clock())[0] >= t

    async def _enter(self, trial: Trial) -> None:
        for repo, d in [
            (r, d) for r in (self._repo, self._practice) for d in r.waiting(trial.trial_id)
        ]:
            coins = [p.symbol for p in d.wanted]
            if self._clock() >= d.enters_at and self._there(coins, d.enters_at):
                found = await self._apart(entries, self._db, self.cfg, d)
                repo.add_entries(d, found)
                self._measured = None
                for e in found:
                    log.info(
                        "a trade of the AI trial",
                        extra={
                            "practice": repo is self._practice,
                            "symbol": e.signal.symbol,
                            "action": e.signal.action.value,
                            "why": "; ".join(e.signal.evidence)[:300],
                        },
                    )

    # --------------------------------------------------------------- decision
    async def _decide(self, trial: Trial, book: Playbook) -> None:
        cfg, now = self.cfg, self._clock()
        t = floor(now, M30)
        if t <= self._done:
            return
        if not self._there(trial.symbols, t):
            if now - t > PATIENCE:
                self._done = t
                self._why = f"candles are missing at {t:%H:%M} UTC"
                log.warning("no decision of the AI: candles are missing", extra={"close": t})
            return
        self._done = t
        look = t == floor(t, timedelta(hours=cfg.trial.look_hours))
        self._look = t if look and cfg.trial.practice else None
        offered: list[WatchedSignal] = []
        rules = [r for r in book.kept if t == floor(t, r.chart.timeframe.duration)]
        if rules:
            by_rule = await signals(
                self._apart, self._db, cfg, rules, book.number, trial.symbols, t - M5, t, live=True
            )
            offered = together(by_rule)
        if not offered and not look:
            return
        result = self._repo.result(trial.trial_id, Side.AI)
        waiting = sum(len(d.wanted) for d in self._repo.waiting(trial.trial_id))
        why, outcome = full(cfg, result, waiting, now), TrialOutcome.FULL
        if not why and self._calls.trial_questions(DECIDE, now) >= cfg.trial.max_decisions_per_day:
            why, outcome = "the most questions of a day are asked", TrialOutcome.UNAVAILABLE
        if why:
            if offered:
                self._repo.add_decision(not_asked(book, self._clock(), t, offered, outcome, why))
            return
        self._say("deciding")
        first = [x.signal.symbol for x in offered]
        shown = await self._apart(live_text, self._db, cfg, trial.symbols, first, t)
        d = await decide(
            self._mind(),
            cfg,
            book,
            AskedBecause.SIGNAL if offered else AskedBecause.LOOK,
            t,
            offered,
            shown,
            account_text(result, book, self._repo.decisions(trial.trial_id, 6)),
        )
        self._repo.add_decision(d)
        self._why = "; ".join(d.problems)
        log.info(
            "the AI decided",
            extra={
                "outcome": d.outcome.value,
                "trades": ", ".join(f"{p.symbol} {p.direction.value}" for p in d.wanted),
                "why": self._why or None,
            },
        )

    async def _practise(self, trial: Trial, book: Playbook) -> None:
        """After the strict decision, which goes first and knows nothing of this one."""
        cfg, t, self._look = self.cfg, self._look, None
        if t is None:
            return
        result = self._repo.result(trial.trial_id, Side.PRACTICE)
        waiting = [p.symbol for d in self._practice.waiting(trial.trial_id) for p in d.wanted]
        if why := full(cfg, result, len(waiting), self._clock()):
            self._practice.add_decision(
                not_asked(book, self._clock(), t, (), TrialOutcome.FULL, why, PRACTICE)
            )
            return
        self._say("choosing for the practice account")
        shown = await self._apart(live_text, self._db, cfg, trial.symbols, (), t)
        taken = {*waiting, *(p.symbol for p in result.open_positions)} if result else {*waiting}
        last = self._practice.decisions(trial.trial_id, 6)
        d = await practise(self._mind(), cfg, book, t, shown, practice_text(result, last), taken)
        self._practice.add_decision(d)
        log.info(
            "the AI chose for the practice account",
            extra={
                "outcome": d.outcome.value,
                "trades": ", ".join(f"{p.symbol} {p.direction.value}" for p in d.wanted),
                "why": "; ".join(d.problems) or None,
            },
        )

    # --------------------------------------------------------------- accounts
    async def _measure(self, trial: Trial) -> None:
        now = self._clock()
        if self._measured is not None and now - self._measured < MEASURE:
            return
        self._measured = now
        if self._paid is None or now - self._paid >= FUNDING:
            self._paid = now
            try:
                await self._funding(trial.started_at)
            except Exception:  # what is not known is counted in the result
                log.exception("funding for the AI trial failed")
        results: dict[Side, WatchResult] = await self._apart(measure, self._db, self.cfg, now)
        for side, r in results.items():
            self._repo.put_result(trial.trial_id, side, r)
        try:
            await self._show_plan(trial, results.get(Side.AI), now)
        except Exception:  # only something to look at: no decision depends on it
            log.exception("the plan for the dashboard failed")
        try:
            await self._show_liquidations(trial, now)
        except Exception:  # only something to look at: no decision depends on it
            log.exception("the liquidations for the dashboard failed")

    async def _show_plan(self, trial: Trial, r: WatchResult | None, now: datetime) -> None:
        """For the dashboard only: how close each strategy is to a signal."""
        book = self._book
        if book is None:
            return
        found = await self._apart(plan, self._db, self.cfg, book.kept, trial.symbols, now)
        waiting = sum(len(d.wanted) for d in self._repo.waiting(trial.trial_id))
        found |= {"playbook_id": book.playbook_id, "full": full(self.cfg, r, waiting, now)}
        self._views.put(PLAN, "", now, json.dumps(found))

    async def _show_liquidations(self, trial: Trial, now: datetime) -> None:
        """For the dashboard only. The comparison with what was really liquidated once an hour."""
        found = await self._apart(liquidations.state, self._db, self.cfg, trial.symbols, now)
        self._views.put(LIQUIDATIONS, "", now, json.dumps(found))
        if self._compared is None or now - self._compared >= timedelta(hours=1):
            self._compared = now
            found = await self._apart(liquidations.agreement, self._db, trial.symbols, now)
            self._views.put(AGREEMENT, "", now, json.dumps(found))
