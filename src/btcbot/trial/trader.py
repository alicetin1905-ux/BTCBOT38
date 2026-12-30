"""The AI decides on its own trades, at a close. Two questions at most: what it wants, and a second
reader that looks for the mistake. Every way of not getting an answer means no trade.

``practise``: one question for the practice account, on which a trade is always chosen."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from btcbot.committee.requests import UnusableAnswerError
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import TrialRole, canonical_json
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.trial import (
    AskedBecause,
    Pick,
    Playbook,
    TrialDecision,
    TrialOutcome,
)
from btcbot.contracts.watching import WatchedSignal
from btcbot.core.time import floor
from btcbot.trial.material import Coin, Shown
from btcbot.trial.mind import DECIDE, PRACTICE, Mind, NoAnswerError, new_id
from btcbot.trial.prompts import DECIDE as DECIDE_TASK
from btcbot.trial.prompts import (
    SECOND,
    DecideReply,
    PracticeReply,
    SecondReply,
    decide_schema,
    practice_schema,
    practice_task,
    second_schema,
)
from btcbot.trial.rules import rule_id

M5 = Timeframe.M5.duration
QUESTIONS = 2


def next_close(t: datetime) -> datetime:
    """The first 5M close after ``t``: the first price at which the answer can be used."""
    return floor(t, M5) + M5


def own_stop(cfg: AppConfig, coin: Coin) -> Decimal:
    return Decimal(str(round(cfg.trial.own_stop_atr * coin.atr, 12)))


def picks_of(
    r: DecideReply, coins: Mapping[str, Coin], offered: Sequence[WatchedSignal], cfg: AppConfig
) -> tuple[str, tuple[Pick, ...]]:
    """The trades of the answer with a stop distance from code. A trade that does not fit what
    was shown makes the whole answer unusable: it was not about this question."""
    signals = {(x.signal.symbol, x.signal.strategy_id): x.signal for x in offered}
    out: dict[str, Pick] = {}
    if len(r.trades) > cfg.trial.max_picks:
        raise UnusableAnswerError(f"{len(r.trades)} trades, at most {cfg.trial.max_picks}")
    for x in r.trades:
        coin = coins.get(x.symbol)
        if coin is None:
            raise UnusableAnswerError(f"{x.symbol[:20]} was not shown")
        if x.symbol in out:
            raise UnusableAnswerError(f"{x.symbol} twice")
        distance = own_stop(cfg, coin)
        if x.strategy is not None:
            s = signals.get((x.symbol, rule_id(x.strategy)))
            if s is None or s.action is not SignalAction(x.direction.value) or s.risk is None:
                raise UnusableAnswerError(
                    f"{x.strategy[:40]} gave no {x.direction.value} signal on {x.symbol}"
                )
            distance = s.risk.stop_distance
        out[x.symbol] = Pick(
            symbol=x.symbol,
            direction=x.direction,
            rule=x.strategy,
            price=coin.close,
            stop_distance=distance,
            confidence=x.confidence,
            reason=x.reason,
            wrong_if=x.wrong_if,
        )
    return r.view, tuple(out.values())


def _verdicts(r: SecondReply, picks: Sequence[Pick]) -> tuple[Pick, ...]:
    said = {v.symbol: v for v in r.verdicts}
    if len(said) != len(r.verdicts) or set(said) != {p.symbol for p in picks}:
        raise UnusableAnswerError("one verdict for every trade")
    return tuple(
        p.model_copy(update={"rejected": said[p.symbol].reason})
        if said[p.symbol].verdict == "REJECT"
        else p
        for p in picks
    )


def _signals(offered: Sequence[WatchedSignal]) -> str:
    rows = [
        {
            "symbol": x.signal.symbol,
            "strategy": x.signal.strategy_id.removeprefix(rule_id("")),
            "direction": x.signal.action.value,
        }
        for x in offered
    ]
    return canonical_json(rows) if rows else "none at this moment"


def not_asked(
    playbook: Playbook,
    now: datetime,
    t: datetime,
    offered: Sequence[WatchedSignal],
    outcome: TrialOutcome,
    why: str,
    kind: str = DECIDE,
) -> TrialDecision:
    """A moment at which the AI got no question."""
    now = max(now, t)
    return TrialDecision(
        decision_id=new_id(kind),
        trial_id=playbook.trial_id,
        playbook_id=playbook.playbook_id,
        because=AskedBecause.SIGNAL if offered else AskedBecause.LOOK,
        as_of=t,
        answered_at=now,
        enters_at=next_close(now),
        coins=playbook.coins,
        offered=tuple(offered),
        outcome=outcome,
        problems=(why,),
    )


async def decide(
    mind: Mind,
    cfg: AppConfig,
    playbook: Playbook,
    because: AskedBecause,
    t: datetime,
    offered: Sequence[WatchedSignal],
    shown: Shown,
    account: str,
) -> TrialDecision:
    """Never raises for the AI: without a usable answer the decision says why."""
    about = new_id(DECIDE)

    def made(outcome: TrialOutcome, **more: Any) -> TrialDecision:
        now = max(mind.clock(), t)
        return TrialDecision(
            decision_id=about,
            trial_id=playbook.trial_id,
            playbook_id=playbook.playbook_id,
            because=because,
            as_of=t,
            answered_at=now,
            enters_at=next_close(now),
            coins=tuple(c.symbol for c in shown.coins) or playbook.coins,
            offered=tuple(offered),
            outcome=outcome,
            **more,
        )

    coins = {c.symbol: c for c in shown.coins}
    if not coins:
        return made(TrialOutcome.UNAVAILABLE, problems=("no coin may be traded now",))
    if why := mind.closed(QUESTIONS):
        return made(TrialOutcome.UNAVAILABLE, problems=(why,))
    usable = [x for x in offered if x.signal.symbol in coins]
    names = sorted({x.signal.strategy_id.removeprefix(rule_id("")) for x in usable})
    material = f"{account}\n\nSIGNALS OF YOUR STRATEGIES NOW\n{_signals(usable)}\n\n{shown.text}"
    try:
        view, picks = await mind.ask(
            about,
            TrialRole.TRADER,
            material,
            DECIDE_TASK.format(picks=cfg.trial.max_picks),
            decide_schema(list(coins), names),
            DecideReply,
            lambda r: picks_of(r, coins, usable, cfg),
        )
        if picks:
            keys = {"symbol", "direction", "rule", "reason", "wrong_if"}
            asked = canonical_json([p.model_dump(mode="json", include=keys) for p in picks])
            picks = await mind.ask(
                about,
                TrialRole.SECOND_READER,
                material,
                f"{SECOND}\n\nTHE TRADES (JSON)\n{asked}",
                second_schema([p.symbol for p in picks]),
                SecondReply,
                lambda r: _verdicts(r, picks),
            )
    except NoAnswerError as e:
        return made(TrialOutcome.UNAVAILABLE, problems=(str(e),))
    if mind.clock() - t > timedelta(minutes=cfg.trial.max_answer_minutes):
        return made(TrialOutcome.UNAVAILABLE, problems=("the answer came too late",))
    outcome = TrialOutcome.NO_TRADE
    if picks:
        good = any(p.rejected is None for p in picks)
        outcome = TrialOutcome.TRADE if good else TrialOutcome.REJECTED
    return made(outcome, view=view, picks=picks)


async def practise(
    mind: Mind,
    cfg: AppConfig,
    playbook: Playbook,
    t: datetime,
    shown: Shown,
    account: str,
    taken: Collection[str],
) -> TrialDecision:
    """The best chance of this moment on the practice account (D-180): the AI cannot choose to
    wait. ``taken``: coins that are open or waiting there. No second reader, but the same checks
    and the same Risk Engine afterwards. Never raises for the AI."""
    about, coins = new_id(PRACTICE), {c.symbol: c for c in shown.coins if c.symbol not in taken}

    def made(outcome: TrialOutcome, **more: Any) -> TrialDecision:
        now = max(mind.clock(), t)
        return TrialDecision(
            decision_id=about,
            trial_id=playbook.trial_id,
            playbook_id=playbook.playbook_id,
            because=AskedBecause.LOOK,
            as_of=t,
            answered_at=now,
            enters_at=next_close(now),
            coins=tuple(coins) or playbook.coins,
            outcome=outcome,
            **more,
        )

    def chosen(r: PracticeReply) -> tuple[str, Pick]:
        coin = coins.get(r.symbol)
        if coin is None:
            raise UnusableAnswerError(f"{r.symbol[:20]} cannot be chosen")
        return r.view, Pick(
            symbol=r.symbol,
            direction=r.direction,
            rule=None,
            price=coin.close,
            stop_distance=own_stop(cfg, coin),
            confidence=r.confidence,
            reason=r.reason,
            wrong_if=r.wrong_if,
        )

    why = "" if coins else "no coin may be traded now"
    if why := why or mind.closed(1):
        return made(TrialOutcome.UNAVAILABLE, problems=(why,))
    try:
        view, pick = await mind.ask(
            about,
            TrialRole.PRACTICE,
            f"{account}\n\n{shown.text}",
            practice_task(cfg),
            practice_schema(list(coins)),
            PracticeReply,
            chosen,
        )
    except NoAnswerError as e:
        return made(TrialOutcome.UNAVAILABLE, problems=(str(e),))
    if mind.clock() - t > timedelta(minutes=cfg.trial.max_answer_minutes):
        return made(TrialOutcome.UNAVAILABLE, problems=("the answer came too late",))
    return made(TrialOutcome.TRADE, view=view, picks=(pick,))
