"""Runs the AI trial next to everything else. It only writes its own tables: never the paper
account, a proposal or the status of a strategy. PAPER ONLY.

One round after another: strategies (new or older than ``redesign_days``), then the trades that wait
for their first close, then a decision when a candle closed, then both accounts. Calculations run
in processes of their own, which end after each round so that their memory is free again.
"""

from __future__ import annotations

import asyncio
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
from btcbot.contracts.trial import AskedBecause, Playbook, Side, Trial, TrialOutcome
from btcbot.contracts.watching import WatchedSignal, WatchResult
from btcbot.core.time import floor, utc_now
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.trial.account import account_text, full, measure, register
from btcbot.trial.history import entries, together
from btcbot.trial.material import live_text
from btcbot.trial.mind import DECIDE, DESIGN, Mind, NoAnswerError
from btcbot.trial.strategist import Apart, Periods, design, signals
from btcbot.trial.trader import decide, not_asked

log = logging.getLogger("btcbot.trial")
M5, M30, H4 = Timeframe.M5.duration, Timeframe.M30.duration, Timeframe.H4.duration
JOBS = 2
DESIGNS_A_DAY = 2
AGAIN = timedelta(hours=6)  # after a design that failed
PATIENCE = timedelta(minutes=4)  # for the candles of a close; later there is no decision
MEASURE = timedelta(minutes=5)
FUNDING = timedelta(hours=1)
Ai = Callable[[], tuple[AiProvider | None, str]]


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


class TrialRunner:
    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        db: str,
        ai: Ai,
        history: Callable[[datetime], Awaitable[bool]],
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
        self._own = Apartment()
        self._apart: Apart = apart or self._own
        self._repo, self._market = TrialRepository(conn), MarketRepository(conn)
        self._calls = CommitteeRepository(conn)
        self._done = floor(clock(), M30)  # the first decision follows the next close
        self._not_before: datetime | None = None
        self._measured: datetime | None = None
        self._paid: datetime | None = None
        self._why = ""

    # ------------------------------------------------------------------ state
    def _say(self, doing: str, book: Playbook | None = None) -> None:
        self._beat(
            "ai trial",
            doing=doing,
            strategies=len(book.kept) if book else 0,
            playbook=book.number if book else 0,
            problem=self._why or None,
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
            book = self._repo.playbook(trial.trial_id)
            if self._old(book):
                book = await self._design(trial, book)
            if book is not None:
                await self._enter(trial)
                await self._decide(trial, book)
                await self._measure(trial)
            self._say("waiting for the next close" if book else "no strategies yet", book)
        finally:
            self._own.close()

    # ------------------------------------------------------------- strategies
    def _old(self, book: Playbook | None) -> bool:
        now = self._clock()
        if self._not_before is not None and now < self._not_before:
            return False
        return book is None or now - book.made_at >= timedelta(days=self.cfg.trial.redesign_days)

    async def _design(self, trial: Trial, book: Playbook | None) -> Playbook | None:
        """A new playbook, or the one there was. After a failure it waits some hours."""
        now = self._clock()
        self._not_before = now + AGAIN
        if self._calls.trial_questions(DESIGN, now) >= DESIGNS_A_DAY:
            return book
        mind = self._mind()
        if why := mind.closed(len(trial.symbols) + self.cfg.trial.rounds):
            self._why = why
            log.warning("no new strategies of the AI", extra={"why": why})
            return book
        self._say("loading the candles of the past", book)
        if not await self._history(Periods.until(now, self.cfg).read):
            log.warning("the AI trial uses the candles that are there: REST does not work")
        try:
            made = await design(
                mind,
                self._apart,
                self._db,
                self.cfg,
                trial,
                book.number + 1 if book else 1,
                lambda doing: self._say(doing, book),
            )
        except NoAnswerError as e:
            self._why = str(e)
            log.warning("no new strategies of the AI", extra={"why": str(e)})
            return book
        self._repo.add_playbook(made)
        self._not_before, self._why = None, ""
        self._done = max(self._done, floor(self._clock(), M30))
        log.info(
            "the AI wrote strategies",
            extra={"number": made.number, "kept": ", ".join(r.name for r in made.kept)},
        )
        return made

    # ---------------------------------------------------------------- entries
    def _there(self, symbols: Sequence[str], t: datetime) -> bool:
        """Every candle that closed in the four hours until ``t`` is stored."""
        return complete(self._market, self.cfg, symbols, t - H4, t, self._clock())[0] >= t

    async def _enter(self, trial: Trial) -> None:
        for d in self._repo.waiting(trial.trial_id):
            coins = [p.symbol for p in d.wanted]
            if self._clock() >= d.enters_at and self._there(coins, d.enters_at):
                found = await self._apart(entries, self._db, self.cfg, d)
                self._repo.add_entries(d, found)
                self._measured = None
                for e in found:
                    log.info(
                        "a trade of the AI trial",
                        extra={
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
        self._say("deciding", book)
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
