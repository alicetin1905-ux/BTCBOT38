"""From a candidate to a simulated trade, in one fixed order. PAPER ONLY.

candidate -> room and health -> committee -> a second look at the market -> supervisor ->
Risk Engine -> paper engine -> trade memory

* One candidate at a time. A candidate that had to wait too long is refused by the committee.
* What the Risk Engine would refuse anyway is not sent to the committee.
* The market moved on during the meeting: regime, BTC, events and order book are taken again.
* Every candidate leaves a record that says where it ended and why.
* Whatever breaks: there is no trade, and open positions are followed as before.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from btcbot.backtest.market import Tape
from btcbot.btc_influence.engine import BTC
from btcbot.committee.engine import Committee
from btcbot.committee.gather import event_risk, gather_inputs
from btcbot.committee.provider import AiProvider, ProviderError
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    LiveStress,
    MicrostructureAssessment,
    RegimeLabel,
)
from btcbot.contracts.committee import CommitteeOutcome, MarketSnapshot
from btcbot.contracts.common import Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.market import Instrument
from btcbot.contracts.memory import Alternative, Analogues, Outcome
from btcbot.contracts.operations import (
    CandidateOutcome,
    CandidateStage,
    Heartbeat,
    SystemHealth,
)
from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.trading import StrategySignal
from btcbot.core.time import utc_now
from btcbot.execution.engine import PaperEngine
from btcbot.execution.proposals import propose
from btcbot.memory.alternatives import measure
from btcbot.memory.collect import PAPER, collect, features, results
from btcbot.memory.similar import similar
from btcbot.quant.series import Bars
from btcbot.regime.classifier import classify
from btcbot.risk.engine import Evidence
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect_read_only
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.supervisor.engine import Supervisor
from btcbot.supervisor.rules import Case
from btcbot.watchdog.checks import examine

log = logging.getLogger("btcbot.desk")
Stage = CandidateStage
#: Outcomes after which the committee may see the same setup again.
_NO_ANSWER = frozenset(
    {CommitteeOutcome.BLOCKED, CommitteeOutcome.UNAVAILABLE, CommitteeOutcome.INCOMPLETE}
)


# ------------------------------------------------------ the second look
@dataclass(frozen=True)
class Seen:
    """The market after the meeting, and what is known about earlier setups like this one."""

    regime: RegimeLabel | None
    btc: BTCInfluenceAssessment | None
    events: EventRiskAssessment | None
    hourly: Mapping[str, Bars]
    analogues: Analogues | None
    status: StrategyStatus | None


def look_again(
    db: str,
    cfg: AppConfig,
    snapshot: MarketSnapshot,
    signal: StrategySignal,
    at: datetime,
    btc_live: LiveStress | None,
    others: tuple[str, ...],
) -> Seen:
    """For a separate process: it reads and calculates, and writes nothing."""
    d, tf = Direction(signal.action.value), cfg.timeframes.regime
    with closing(connect_read_only(db)) as conn:
        inputs, _ = gather_inputs(conn, cfg, signal.symbol, at, None, btc_live)
        a, regime = inputs.analyses.get(tf), None
        if a is not None and (n := a.bars.closed_by(at)):
            found = classify(a, n - 1, cfg.regime).regime
            regime = found.primary if found else None
        market, hourly = MarketRepository(conn), {}
        first = at - timedelta(hours=2 * cfg.portfolio.correlation_hours)
        for s in {signal.symbol, BTC, *others}:
            if bars := market.get_candles(s, Timeframe.H1, first, at):
                hourly[s] = Bars.from_candles(bars)
        memory, analogues = MemoryRepository(conn), None
        if regime is not None:
            analogues = similar(
                features(snapshot, cfg, d, signal.strategy_id),
                regime,
                (signal.strategy_id, signal.strategy_version),
                d,
                at,
                memory.records(at, signal.strategy_id),
                memory.outcomes(at, Alternative.AS_SIGNALLED),
                cfg,
            )
        history = StrategyRepository(conn).status_history(
            signal.strategy_id, signal.strategy_version
        )
        return Seen(
            regime=regime,
            btc=inputs.btc.get(d),
            events=inputs.events,
            hourly=hourly,
            analogues=analogues,
            status=history[0][0] if history else None,
        )


def alternatives(db: str, cfg: AppConfig, now: datetime) -> list[Outcome]:
    """For a separate process: what would have happened otherwise, as far as it is known now."""
    with closing(connect_read_only(db)) as conn:
        memory = MemoryRepository(conn)
        mine = [r for r in memory.records(now) if r.source == PAPER]
        if not mine:
            return []
        return list(measure(mine, memory.has, Tape(MarketRepository(conn), cfg, now), cfg))


Look = Callable[
    [MarketSnapshot, StrategySignal, datetime, LiveStress | None, tuple[str, ...]],
    Awaitable[Seen],
]


# --------------------------------------------------------------- the loop
class Trader:
    def __init__(
        self,
        cfg: AppConfig,
        conn: sqlite3.Connection,
        paper: PaperEngine,
        *,
        look: Look,
        book: Callable[[str, datetime], MicrostructureAssessment],
        stress: Callable[[datetime], LiveStress | None],
        open_provider: Callable[[], AiProvider],
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._cfg, self._conn, self._paper, self._clock = cfg, conn, paper, clock
        self._look, self._book, self._stress = look, book, stress
        self._open, self._sleep = open_provider, sleep
        self._provider: AiProvider | None = None
        self._views, self._market = LiveRepository(conn), MarketRepository(conn)
        self._calls, self._memory = CommitteeRepository(conn), MemoryRepository(conn)
        self._one = asyncio.Lock()
        self._tasks: set[asyncio.Task[CandidateOutcome]] = set()
        self.started, self.deciding = clock(), ""
        self.counts = dict.fromkeys(Stage, 0)

    # ------------------------------------------------------------ candidates
    def offer(self, snapshot: MarketSnapshot) -> None:
        """Called by the market scan for a snapshot with candidates. Does not wait."""
        task = asyncio.create_task(self.consider(snapshot))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def consider(self, s: MarketSnapshot) -> CandidateOutcome:
        """Never raises: a failure is an outcome."""
        async with self._one:
            self.deciding = s.symbol
            stage, ids = Stage.ERROR, dict[str, str]()
            why: tuple[str, ...] = ("the program stopped",)
            try:
                stage, why, ids = await self._consider(s)
            except Exception as e:
                log.exception("a candidate failed", extra={"symbol": s.symbol})
                why = (f"{type(e).__name__}: {e}"[:300],)
            finally:
                self.deciding = ""
            out = CandidateOutcome(
                symbol=s.symbol,
                as_of=s.as_of,
                finished_at=max(self._clock(), s.as_of),
                snapshot_id=s.snapshot_id,
                strategies=tuple(c.strategy_id for c in s.candidates),
                setups=tuple(c.setup_id or "unknown" for c in s.candidates),
                stage=stage,
                reasons=why,
                decision_id=ids.get("decision"),
                proposal_id=ids.get("proposal"),
            )
            self.counts[stage] += 1
            log.info(
                "candidate judged",
                extra={"symbol": s.symbol, "stage": stage.value, "why": "; ".join(why)[:300]},
            )
            try:
                self._views.add_candidate(out)
                self.remember()
            except Exception:
                log.exception("the record of a candidate failed", extra={"symbol": s.symbol})
            return out

    async def _consider(self, s: MarketSnapshot) -> tuple[Stage, tuple[str, ...], dict[str, str]]:
        now = self._clock()
        if why := self._not_now(s, now):
            return Stage.NOT_ASKED, why, {}
        provider, missing = self._ai()
        d = await Committee(
            self._cfg.committee,
            provider,
            self._calls,
            self._clock,
            self._sleep,
            why_no_provider=missing,
        ).decide(s)
        ids = {"decision": d.decision_id}
        if d.outcome is not CommitteeOutcome.CANDIDATE:
            stage = Stage.UNANSWERED if d.outcome in _NO_ANSWER else Stage.COMMITTEE
            return stage, (f"{d.outcome.value}: {d.rationale}"[:500],), ids
        signal = next(
            c for c in s.candidates if c.strategy_id == d.strategy_id and c.action is d.final_action
        )
        assert signal.setup_id is not None
        if self._views.judged(s.symbol, signal.setup_id):
            return Stage.REFUSED, ("this setup was judged before",), ids

        others = {p.symbol for p in self._paper.positions} | {o.symbol for o in self._paper.pending}
        now = self._clock()
        seen = await self._look(s, signal, now, self._stress(now), tuple(sorted(others)))
        i = self._instrument(s.symbol)
        if i is None:  # it was there before the meeting
            return Stage.REFUSED, ("the contract specifications are unknown",), ids
        at = self._clock()
        book = self._book(s.symbol, at)
        if moved := self._moved(signal, book.mid_price):
            return Stage.REFUSED, (moved,), ids
        p = propose(
            signal, i, at, decision=d, events=seen.events, btc=seen.btc, microstructure=book
        )
        ids["proposal"] = p.proposal_id
        review = await Supervisor(
            self._cfg,
            provider,
            self._calls,
            self._memory,
            why_no_provider=missing,
            clock=self._clock,
            sleep=self._sleep,
        ).review(
            Case(p, s, d, seen.analogues, seen.regime, seen.btc, book, seen.events, seen.status)
        )
        at = self._clock()
        slippage = self._book(s.symbol, at).est_slippage_bps
        a = self._paper.submit(
            p,
            Evidence(
                instrument=i,
                decision=d,
                events=event_risk(self._conn, self._cfg, s.symbol, at),  # news during the review
                btc=seen.btc,
                regime=seen.regime,
                hourly=seen.hourly,
                slippage_bps=None if slippage is None else Decimal(str(slippage)),
                review=review,
                system=self.health(at),
            ),
            at,
        )
        if not a.approved:
            return Stage.REFUSED, a.rejection_reasons, ids
        size = f"{a.quantity} {s.symbol} {p.direction.value}, {a.risk_pct_applied}% risk"
        return Stage.PLACED, (f"{size}, limited by the {a.limited_by}",), ids

    def _not_now(self, s: MarketSnapshot, now: datetime) -> tuple[str, ...]:
        """Reasons that no meeting can take away. The Risk Engine checks them again."""
        why = [f"{c.name}: {c.detail}"[:300] for c in self.health(now).blocking]
        why += self._paper.no_room(s.symbol, now)
        i = self._instrument(s.symbol)
        oldest = now - timedelta(days=self._cfg.paper.max_instrument_age_days)
        if i is None:
            why.append("the contract specifications are unknown")
        elif not i.is_trading or i.retrieved_at < oldest:
            why.append("the contract is not tradable, or its specifications are too old")
        if all(self._views.judged(s.symbol, c.setup_id or "") for c in s.candidates):
            why.append("this setup was judged before")
        return tuple(why)

    def _moved(self, c: StrategySignal, price: Decimal | None) -> str:
        """Whether the setup is still there after the meeting. An unknown price is not judged
        here: without an order book the supervisor and the Risk Engine refuse."""
        if price is None:
            return ""
        assert c.entry_price is not None
        assert c.stop_loss is not None
        s = 1 if c.action is SignalAction.LONG else -1
        risk = abs(c.entry_price - c.stop_loss)
        if s * (price - c.stop_loss) <= 0:
            return f"during the meeting the price went beyond the stop: {price}"
        if s * (price - c.entry_price) > self._cfg.strategies.common.max_entry_drift_r * risk:
            return f"during the meeting the price moved away from the entry: {price}"
        return ""

    def _instrument(self, symbol: str) -> Instrument | None:
        return self._market.latest_instruments().get(symbol)

    def health(self, now: datetime) -> SystemHealth:
        return examine(self._conn, self._cfg, now)

    def _ai(self) -> tuple[AiProvider | None, str]:
        """Opened at the first candidate that needs it: without candidates there is no model."""
        if self._provider is None:
            try:
                self._provider = self._open()
            except ProviderError as e:
                return None, str(e)
        return self._provider, ""

    # ------------------------------------------------------------ afterwards
    def remember(self) -> None:
        """Decisions that are new, and results that are final."""
        with self._views.together():
            collect(self._conn, self._memory, self._cfg)
            results(self._conn, self._memory)

    def add_outcomes(self, found: list[Outcome]) -> int:
        with self._views.together():
            return sum(self._memory.add_outcome(o) for o in found)

    def beat(self, holes: int) -> None:
        self._views.beat(
            Heartbeat(
                component="trading",
                at=self._clock(),
                started_at=self.started,
                details={
                    "mode": "PAPER",
                    "open_positions": len(self._paper.positions),
                    "pending_entries": len(self._paper.pending),
                    "deciding": self.deciding or None,
                    "interruptions": holes,
                    **{f"candidates_{k.value.lower()}": n for k, n in self.counts.items()},
                },
            )
        )

    async def close(self) -> None:
        """Stop deciding. What was not placed is not placed."""
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        aclose = getattr(self._provider, "aclose", None)
        if aclose is not None:
            await aclose()
