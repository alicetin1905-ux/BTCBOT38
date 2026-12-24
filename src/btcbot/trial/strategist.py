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
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from pydantic import ValidationError

from btcbot.committee.requests import UnusableAnswerError
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import TrialRole, canonical_json
from btcbot.contracts.trial import (
    METHOD,
    Condition,
    Playbook,
    Rule,
    RuleTest,
    TestedRule,
    Trend,
    Trial,
)
from btcbot.core.time import floor
from btcbot.trial.history import Said, figures, play, said, together, worth, years
from btcbot.trial.language import LanguageError, read_rule, without_clusters, without_cycle
from btcbot.trial.material import history_text
from btcbot.trial.mind import DESIGN, Mind, NoAnswerError, new_id
from btcbot.trial.prompts import (
    AGAIN,
    DESIGN_SCHEMA,
    READ,
    READ_SCHEMA,
    TRIED,
    DesignReply,
    ReadReply,
    design_task,
    most_rules,
)

log = logging.getLogger("btcbot.trial")
DAY = timedelta(days=1)
MOST_LESSONS = 30
#: The same strategy without one part of it. No name of a strategy can end like these.
TWINS: Mapping[str, Callable[[Rule], Rule | None]] = {
    " without the cycle": without_cycle,
    " without the clusters": without_clusters,
}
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
        read = datetime.combine(cfg.trial.history_from, time(), UTC)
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
    rules: tuple[Rule, ...]  # what it wrote now, then what stays from before
    new: int  # how many of them it wrote now
    refused: tuple[str, ...]  # strategies that code cannot read
    signals: Said
    alone: Mapping[str, RuleTest]
    without_cycle: Mapping[str, RuleTest]
    without_clusters: Mapping[str, RuleTest]
    verdict: Mapping[str, str]  # why a strategy is not used; empty if it is
    all: RuleTest

    @property
    def kept(self) -> list[str]:
        return [r.name for r in self.rules if not self.verdict[r.name]]

    def tested(self, r: Rule, unseen: RuleTest | None = None) -> TestedRule:
        why = self.verdict[r.name]
        return TestedRule(
            rule=r,
            design=self.alone[r.name],
            unseen=unseen,
            without_cycle=self.without_cycle.get(r.name),
            without_clusters=self.without_clusters.get(r.name),
            kept=not why,
            why=why or "it earned more than it lost, also without its five best trades",
        )

    @property
    def merit(self) -> float:
        """Average result, weighed by how often it was measured."""
        return (self.all.average_r or 0.0) * math.sqrt(self.all.trades)


def rules_of(
    r: DesignReply, wanted: Sequence[Trend] = tuple(Trend), taken: Collection[str] = ()
) -> tuple[tuple[Rule, ...], tuple[str, ...]]:
    """The strategies code can read, and why it cannot read the others. ``taken``: names of
    strategies that stay."""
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
            if x.trend not in wanted:
                refused.append(f"{name}: no strategy for {x.trend.value} was asked")
            elif name in good or name in taken:
                refused.append(f"{name}: the name is used twice")
            elif len(good) == most_rules(wanted):
                refused.append(f"{name}: more than {most_rules(wanted)} strategies")
            else:
                good[name] = rule
    if not good:
        raise UnusableAnswerError("no strategy can be read: " + "; ".join(refused)[:400])
    return tuple(good.values()), tuple(refused)


def _figures(t: RuleTest) -> dict[str, Any]:
    raw = t.model_dump(mode="json", exclude={"years"})
    return {k: round(v, 3) if isinstance(v, float) else v for k, v in raw.items()} | {
        "average_r_and_trades_per_year": {
            y.year: [None if y.average_r is None else round(y.average_r, 2), y.trades]
            for y in t.years
        }
    }


def _draft(d: Draft) -> dict[str, Any]:
    """What the AI reads back. Only the design part exists in a draft."""
    rows = []
    for r in d.rules[: d.new]:
        row = r.model_dump(mode="json") | {"result": _figures(d.alone[r.name])}
        if r.name in d.without_cycle:
            row["average_r_without_the_cycle"] = d.without_cycle[r.name].average_r
        if r.name in d.without_clusters:
            row["average_r_without_the_estimated_liquidations"] = d.without_clusters[
                r.name
            ].average_r
        rows.append(row | {"verdict": d.verdict[r.name] or "ok"})
    return {
        "strategies": rows,
        "all_ok_strategies_together": _figures(d.all),
        "code_could_not_read": d.refused,
    }


def _key(r: Rule) -> tuple[Any, ...]:
    return r.trend, r.direction, r.chart, r.stop_atr, frozenset(r.conditions)


def lessons(
    books: Sequence[Playbook], wanted: Sequence[Trend] = tuple(Trend)
) -> tuple[list[dict[str, Any]], int]:
    """What was tried before for these trends, newest first, and how many different strategies
    were tried in total. Of the newest candles it says nothing: those results are not for the AI.
    ``books``: newest first."""
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for b in books:
        for x in (*b.rules, *b.tried):
            r, t = x.rule, x.design
            seen.setdefault(
                _key(r),
                {
                    "trend": r.trend.value,
                    "direction": r.direction.value,
                    "chart": r.chart.value,
                    "conditions": [f"{c.left} {c.op.value} {c.right}" for c in r.conditions],
                    "stop_atr": r.stop_atr,
                    "candles_since": f"{b.design_from:%Y-%m}",
                    "trades": t.trades,
                    "average_r": None if t.average_r is None else round(t.average_r, 2),
                    "verdict": "used" if x.kept else x.why,
                },
            )
    rows = [x for k, x in seen.items() if k[0] in wanted]
    return rows[:MOST_LESSONS], len(seen)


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
    """Per calendar year, so that no process needs the candles of all years at once. Within
    one year the coins are divided."""
    parts = years(start, end)
    coins = groups(symbols, jobs if len(parts) == 1 else 1)
    found = await asyncio.gather(
        *(
            apart(said, db, cfg, rules, number, g, a, b, live)
            for a, b in reversed(parts)  # the newest years have the most coins
            for g in coins
        )
    )
    merged = _merge(found)
    return {r.name: merged.get(r.name, []) for r in rules}


async def accounts(
    apart: Apart,
    db: str,
    cfg: AppConfig,
    signals: Said,
    symbols: Sequence[str],
    parts: Sequence[tuple[datetime, datetime]],
) -> dict[str, RuleTest]:
    """Each list of signals on accounts of its own. No candle after the last part is used."""
    end = parts[-1][1]
    found = await asyncio.gather(
        *(
            apart(
                play,
                db,
                cfg,
                {k: [x for x in v if a <= x.signal.as_of < b] for k, v in signals.items()},
                symbols,
                (a, b),
                end,
            )
            for a, b in reversed(parts)
        )
    )
    return {k: figures([x[k] for x in reversed(found)]) for k in signals}


async def _try(
    apart: Apart,
    db: str,
    cfg: AppConfig,
    symbols: Sequence[str],
    number: int,
    p: Periods,
    written: tuple[str, tuple[Rule, ...], tuple[str, ...]],
    stay: Sequence[Rule],
) -> Draft:
    """The test of one set: every strategy alone, those with the halving cycle or the estimated
    liquidations also without them, and then the good ones on one account. The tape ends where the
    unseen part begins."""
    summary, new, refused = written
    rules = (*new, *stay)
    twins = {
        kind: {
            r.name: x.model_copy(update={"name": r.name + kind})
            for r in rules
            if (x := part(r)) is not None
        }
        for kind, part in TWINS.items()
    }
    every = [*rules, *(x for of in twins.values() for x in of.values())]
    found = await signals(apart, db, cfg, every, number, symbols, p.design, p.end)
    parts = years(p.design, p.unseen)
    results = await accounts(apart, db, cfg, found, symbols, parts)
    cycle, clusters = ({name: results[x.name] for name, x in of.items()} for of in twins.values())
    verdict = {
        r.name: worth(cfg, results[r.name], cycle.get(r.name), clusters.get(r.name)) for r in rules
    }
    mine = {r.name: found[r.name] for r in rules}
    kept = together({k: v for k, v in mine.items() if not verdict[k]})
    all_ = (await accounts(apart, db, cfg, {"all": kept}, symbols, parts))["all"]
    alone = {r.name: results[r.name] for r in rules}
    return Draft(summary, rules, len(new), refused, mine, alone, cycle, clusters, verdict, all_)


async def design(
    mind: Mind,
    apart: Apart,
    db: str,
    cfg: AppConfig,
    trial: Trial,
    number: int,
    say: Callable[[str], None] = lambda _: None,
    books: Sequence[Playbook] = (),
    again: bool = False,
) -> Playbook:
    """Raises ``NoAnswerError`` without a usable set of strategies. ``books``: the earlier ones,
    newest first. ``again``: only for the trends that have no strategy now; the others stay, and
    the candles are not read again."""
    about, p = new_id(DESIGN), Periods.until(mind.clock(), cfg)
    before = books[0] if again else None
    wanted = before.without if before else tuple(Trend)
    stay = before.kept if before else ()
    if why := mind.closed((0 if before else len(trial.symbols)) + cfg.trial.rounds):
        raise NoAnswerError(why)
    if before:
        seen = before.observations
    else:
        say("reading the candles of every coin")
        seen = await _read(mind, apart, db, cfg, trial, about, p)
    material = "WHAT YOU SAW IN THE CANDLES, per coin and trend (JSON)\n" + canonical_json(seen)
    rows, count = lessons(books, wanted)
    drafts: list[Draft] = []
    for n in range(1, cfg.trial.rounds + 1):
        say(f"writing strategies, round {n} of {cfg.trial.rounds}")
        task = design_task(cfg, wanted)
        if rows:
            task += (
                f"\n\n{TRIED.format(count=count)}\nTRIED BEFORE, newest first (JSON)\n"
                f"{canonical_json(rows)}"
            )
        if drafts:
            earlier = [_draft(d) for d in drafts]
            task += f"\n\n{AGAIN}\nEARLIER SETS, oldest first (JSON)\n{canonical_json(earlier)}"
        try:
            written = await mind.ask(
                about,
                TrialRole.STRATEGIST,
                material,
                task,
                DESIGN_SCHEMA,
                DesignReply,
                lambda r: (r.summary, *rules_of(r, wanted, [x.name for x in stay])),
            )
        except NoAnswerError as e:
            if not drafts:
                raise
            log.warning("no better strategies", extra={"round": n, "why": str(e)})
            break
        say(f"testing strategies on the stored candles, round {n} of {cfg.trial.rounds}")
        drafts.append(await _try(apart, db, cfg, trial.symbols, number, p, written, stay))
    best = max(drafts, key=lambda d: d.merit)
    say("testing the strategies on the newest candles")
    last = best.signals | {"": together({k: best.signals[k] for k in best.kept})}
    unseen = await accounts(apart, db, cfg, last, trial.symbols, [(p.unseen, p.end)])
    now = mind.clock()
    return Playbook(
        playbook_id=about,
        trial_id=trial.trial_id,
        number=number,
        method=METHOD,
        made_at=now,
        full_at=before.all_written if before else now,
        asked_for=wanted,
        model=mind.model,
        coins=trial.symbols,
        design_from=p.design,
        design_until=p.unseen,
        unseen_until=p.end,
        rounds=len(drafts),
        chosen_round=drafts.index(best) + 1,
        summary=best.summary,
        observations=seen,
        rules=tuple(best.tested(r, unseen[r.name]) for r in best.rules),
        tried=tuple(d.tested(r) for d in drafts if d is not best for r in d.rules[: d.new]),
        design_together=best.all,
        unseen_together=unseen[""],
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
