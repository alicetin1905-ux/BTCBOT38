"""The AI reads the candles and writes its strategies; code tests them on every stored candle.

The newest part of the candles stays out of every question. The final strategies are tested on it
once, for the dashboard: the AI never sees that result in the same design. Keeping or dropping a
strategy is decided by the design part alone, so the unseen part stays an honest check.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError

from btcbot.committee.requests import UnusableAnswerError
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import TrialRole, canonical_json
from btcbot.contracts.trial import Condition, Playbook, Rule, RuleTest, TestedRule, Trend, Trial
from btcbot.core.time import floor
from btcbot.trial.history import Said, said, tested, worth
from btcbot.trial.language import LanguageError, read_rule
from btcbot.trial.material import history_text
from btcbot.trial.mind import DESIGN, Mind, NoAnswerError, new_id
from btcbot.trial.prompts import (
    AGAIN,
    DESIGN_SCHEMA,
    MOST_RULES,
    READ,
    READ_SCHEMA,
    DesignReply,
    ReadReply,
    design_task,
)

log = logging.getLogger("btcbot.trial")
DAY = timedelta(days=1)
Apart = Callable[..., Awaitable[Any]]
Observations = dict[str, dict[Trend, tuple[str, ...]]]


@dataclass(frozen=True)
class Periods:
    """``read``: the first candle. Decisions need candles before them, so the design part of a
    test starts later than that."""

    read: datetime
    design: datetime
    unseen: datetime
    end: datetime

    @staticmethod
    def until(now: datetime, cfg: AppConfig) -> Periods:
        end = floor(now, timedelta(hours=4))
        read = floor(end - timedelta(days=cfg.trial.history_days), DAY)
        return Periods(
            read=read,
            design=read + timedelta(days=cfg.backtest.context_days),
            unseen=floor(end - timedelta(days=cfg.trial.unseen_days), DAY),
            end=end,
        )


@dataclass(frozen=True)
class Draft:
    """One set of the AI, tested on the design part."""

    summary: str
    rules: tuple[Rule, ...]
    refused: tuple[str, ...]  # strategies that code cannot read
    signals: Said
    alone: Mapping[str, RuleTest]
    all: RuleTest

    @property
    def merit(self) -> float:
        """Average result, weighed by how often it was measured."""
        return (self.all.average_r or 0.0) * math.sqrt(self.all.trades)


def rules_of(r: DesignReply) -> tuple[tuple[Rule, ...], tuple[str, ...]]:
    """The strategies code can read, and why it cannot read the others."""
    good: dict[str, Rule] = {}
    refused = []
    for x in r.strategies:
        name = re.sub(r"[^a-z0-9]+", "-", x.name.lower()).strip("-")[:40].strip("-")
        try:
            rule = Rule(
                name=name,
                trend=x.trend,
                direction=x.direction,
                chart=x.chart,
                conditions=tuple(
                    Condition(left=c.left, op=c.op, right=c.right) for c in x.conditions
                ),
                stop_atr=x.stop_atr,
                idea=x.idea,
            )
            read_rule(rule)
        except ValidationError as e:
            first = e.errors(include_url=False, include_input=False)[0]
            where = ".".join(str(v) for v in first["loc"])
            refused.append(f"{x.name}: {where}: {first['msg']}")
        except LanguageError as e:
            refused.append(str(e))
        else:
            if name in good:
                refused.append(f"{name}: the name is used twice")
            elif len(good) == MOST_RULES:
                refused.append(f"{name}: more than {MOST_RULES} strategies")
            else:
                good[name] = rule
    if not good:
        raise UnusableAnswerError("no strategy can be read: " + "; ".join(refused)[:400])
    return tuple(good.values()), tuple(refused)


def _figures(t: RuleTest) -> dict[str, Any]:
    return {
        k: round(v, 3) if isinstance(v, float) else v for k, v in t.model_dump(mode="json").items()
    }


def _draft(d: Draft, cfg: AppConfig) -> dict[str, Any]:
    """What the AI reads back. Only the design part exists in a draft."""
    return {
        "strategies": [
            r.model_dump(mode="json")
            | {"result": _figures(d.alone[r.name]), "verdict": worth(cfg, d.alone[r.name]) or "ok"}
            for r in d.rules
        ],
        "the_ok_ones_together_on_one_account": _figures(d.all),
        "code_could_not_read": d.refused,
    }


def _merge(parts: Sequence[Said]) -> Said:
    """Signals of groups of coins, per rule, in order of time and coin."""
    out: Said = {}
    for part in parts:
        for k, v in part.items():
            out.setdefault(k, []).extend(v)
    return {k: sorted(v, key=lambda x: (x.signal.as_of, x.signal.symbol)) for k, v in out.items()}


def groups(symbols: Sequence[str], n: int) -> list[tuple[str, ...]]:
    return [g for k in range(n) if (g := tuple(symbols[k::n]))]


async def signals(
    apart: Apart,
    db: str,
    cfg: AppConfig,
    rules: Sequence[Rule],
    number: int,
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
    live: bool = False,
    jobs: int = 2,
) -> Said:
    parts = await asyncio.gather(
        *(apart(said, db, cfg, rules, number, g, start, end, live) for g in groups(symbols, jobs))
    )
    merged = _merge(parts)
    return {r.name: merged.get(r.name, []) for r in rules}


async def design(
    mind: Mind,
    apart: Apart,
    db: str,
    cfg: AppConfig,
    trial: Trial,
    number: int,
    say: Callable[[str], None] = lambda _: None,
) -> Playbook:
    """Raises ``NoAnswerError`` without a usable set of strategies."""
    about, p = new_id(DESIGN), Periods.until(mind.clock(), cfg)
    if why := mind.closed(len(trial.symbols) + cfg.trial.rounds):
        raise NoAnswerError(why)
    say("reading the candles of every coin")
    seen = await _read(mind, apart, db, cfg, trial, about, p)
    material = "WHAT YOU SAW IN THE CANDLES, per coin and trend (JSON)\n" + canonical_json(seen)
    drafts: list[Draft] = []
    for n in range(1, cfg.trial.rounds + 1):
        say(f"writing strategies, round {n} of {cfg.trial.rounds}")
        task = design_task(cfg)
        if drafts:
            earlier = [_draft(d, cfg) for d in drafts]
            task += f"\n\n{AGAIN}\nEARLIER SETS, oldest first (JSON)\n{canonical_json(earlier)}"
        try:
            summary, rules, refused = await mind.ask(
                about,
                TrialRole.STRATEGIST,
                material,
                task,
                DESIGN_SCHEMA,
                DesignReply,
                lambda r: (r.summary, *rules_of(r)),
            )
        except NoAnswerError as e:
            if not drafts:
                raise
            log.warning("no better strategies", extra={"round": n, "why": str(e)})
            break
        say(f"testing strategies on the stored candles, round {n} of {cfg.trial.rounds}")
        found = await signals(apart, db, cfg, rules, number, trial.symbols, p.design, p.end)
        # The tape of this test ends where the unseen part begins.
        alone, all_ = await apart(tested, db, cfg, found, None, trial.symbols, p.design, p.unseen)
        drafts.append(Draft(summary, rules, refused, found, alone, all_))
    best = max(drafts, key=lambda d: d.merit)
    say("testing the strategies on the newest candles")
    kept = [r.name for r in best.rules if not worth(cfg, best.alone[r.name])]
    new, new_all = await apart(tested, db, cfg, best.signals, kept, trial.symbols, p.unseen, p.end)
    return Playbook(
        playbook_id=about,
        trial_id=trial.trial_id,
        number=number,
        made_at=mind.clock(),
        model=mind.model,
        coins=trial.symbols,
        design_from=p.design,
        design_until=p.unseen,
        unseen_until=p.end,
        rounds=len(drafts),
        chosen_round=drafts.index(best) + 1,
        summary=best.summary,
        observations=seen,
        rules=tuple(
            TestedRule(
                rule=r,
                design=best.alone[r.name],
                unseen=new[r.name],
                kept=r.name in kept,
                why=worth(cfg, best.alone[r.name]) or "it earned more than it lost in the test",
            )
            for r in best.rules
        ),
        design_together=best.all,
        unseen_together=new_all,
    )


async def _read(
    mind: Mind,
    apart: Apart,
    db: str,
    cfg: AppConfig,
    trial: Trial,
    about: str,
    p: Periods,
) -> Observations:
    """One question per coin with its candles, none of them from the unseen part."""

    async def one(symbol: str) -> dict[Trend, tuple[str, ...]] | None:
        text = await apart(history_text, db, cfg, symbol, p.read, p.unseen)
        if not text:
            return None
        try:
            return await mind.ask(
                about,
                TrialRole.READER,
                text,
                READ,
                READ_SCHEMA,
                ReadReply,
                lambda r: {
                    Trend.BULL: tuple(r.bull),
                    Trend.BEAR: tuple(r.bear),
                    Trend.SIDEWAYS: tuple(r.sideways),
                },
                symbol,
            )
        except NoAnswerError as e:
            log.warning("a coin was not read", extra={"symbol": symbol, "why": str(e)})
            return None

    found = await asyncio.gather(*(one(s) for s in trial.symbols))
    seen = {s: x for s, x in zip(trial.symbols, found, strict=True) if x is not None}
    if len(seen) * 2 < len(trial.symbols):
        raise NoAnswerError(f"only {len(seen)} of {len(trial.symbols)} coins could be read")
    return seen
