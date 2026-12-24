"""Strategies of the AI as strategies of the bot, so that every shared check applies to them.

They are never in the catalogue: only the trial can make one, and nothing can approve it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.contracts.trial import Pick, Rule, Trend
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import StrategyContext
from btcbot.trial.clusters import Estimates
from btcbot.trial.language import read_rule


class _OfTheAI(Strategy):
    hypothesis = "written by the AI of the trial; not approved and not validated"
    uses = frozenset({Module.BTC_INFLUENCE, Module.EVENT_RISK})
    permitted = Permitted(
        long=frozenset(L), short=frozenset(L), blocked=frozenset({L.EVENT_DRIVEN})
    )
    exact_stop = True
    needs_room = False

    def _room(self, ctx: StrategyContext, d: Direction, entry: float, r: float) -> None:
        """Not looked for: the levels of the fast candles are not calculated for these."""

    def _setup(
        self, ctx: StrategyContext, d: Direction, key: str, distance: float, why: Sequence[str]
    ) -> Setup:
        """The stop at exactly ``distance`` from the last close: the common buffer is taken off."""
        f = ctx.frames[self.tf_trend]
        atr = value(f, "atr")
        buffer = float(self.common.stop_buffer_atr) * atr if atr else 0.0
        close = float(ctx.frames[self.tf_entry].last_close)
        return Setup(
            setup_id=key,
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=close - sign(d) * (distance - buffer),
            frame=f,
            invalidation=f"a trade {distance:g} beyond the entry",
            evidence=tuple(why),
        )


class RuleStrategy(_OfTheAI):
    """One rule of a playbook. It speaks only at the close of its own candle."""

    def __init__(
        self,
        cfg: AppConfig,
        rule: Rule,
        number: int,
        without: Collection[Module] = (),
        estimates: Mapping[str, Estimates] = MappingProxyType({}),
    ) -> None:
        """``estimates``: the estimated liquidations per coin; without one they are unknown."""
        super().__init__(cfg, without)
        self.rule, self._number, self._checks = rule, number, read_rule(rule)
        self._estimates = estimates

    @property
    def version(self) -> str:
        return str(self._number)

    @property
    def settings(self) -> dict[str, Any]:
        return self.rule.model_dump(mode="json")

    @property
    def max_stop_atr(self) -> float:
        return float("inf")  # checked in the rule itself, in ATR of its own candles

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        r = self.rule
        assert ctx.regime is not None
        if d is not r.direction:
            return f"this strategy is {r.direction.value} only"
        trend = Trend.of(ctx.regime.primary)
        if trend is not r.trend:
            return f"for {r.trend.value}, the market is {trend.value}"
        f = ctx.frames[r.chart.timeframe]
        if f.closed_at != ctx.closed_at:
            return f"no {r.chart.value} candle closed now"
        for c in self._checks:
            holds = c.holds(f, self._estimates.get(ctx.symbol))
            if holds is None:
                return f"not enough data for {c.text}"
            if not holds:
                return f"not true: {c.text}"
        atr = value(f, "atr")
        if atr is None:
            return "ATR undefined (warm-up)"
        why = [f"{trend.value}: {r.idea}"[:300], *(c.text for c in self._checks)]
        key = f"{self.id} {self.version} {ctx.symbol} {f.closed_at.isoformat()}"
        return self._setup(ctx, d, key, r.stop_atr * atr, why)


class PickStrategy(_OfTheAI):
    """One trade the AI chose, judged at the first close after its answer."""

    def __init__(
        self, cfg: AppConfig, pick: Pick, decision_id: str, without: Collection[Module] = ()
    ) -> None:
        super().__init__(cfg, without)
        self.pick, self._decision = pick, decision_id

    @property
    def version(self) -> str:
        return "1"

    @property
    def settings(self) -> dict[str, Any]:
        return self.pick.model_dump(mode="json")

    @property
    def max_stop_atr(self) -> float:
        return float("inf")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        p = self.pick
        if ctx.symbol != p.symbol or d is not p.direction:
            return "not the choice of the AI"
        moved = (ctx.frames[self.tf_entry].last_close - p.price) * int(sign(d))
        if moved <= -p.stop_distance:
            return "the price went beyond the stop before the entry"
        if moved > self.common.max_entry_drift_r * p.stop_distance:
            return "the price moved away before the entry: never chase"
        why = [f"the AI: {p.reason}"[:300], f"wrong if: {p.wrong_if}"[:300]]
        key = f"{self._decision} {p.symbol}"
        return self._setup(ctx, d, key, float(p.stop_distance), why)


def _named[S: _OfTheAI](kind: type[S], name: str, title: str) -> type[S]:
    """A class per strategy: the id of a strategy belongs to its class."""
    return type(kind.__name__, (kind,), {"id": name, "title": title})


def rule_strategy(
    cfg: AppConfig,
    rule: Rule,
    number: int,
    without: Collection[Module] = (),
    estimates: Mapping[str, Estimates] = MappingProxyType({}),
) -> RuleStrategy:
    made = _named(RuleStrategy, rule_id(rule.name), rule.name)
    return made(cfg, rule, number, without, estimates)


def pick_strategy(
    cfg: AppConfig, pick: Pick, decision_id: str, without: Collection[Module] = ()
) -> PickStrategy:
    made = _named(PickStrategy, rule_id(pick.rule) if pick.rule else OWN, "Choice of the AI")
    return made(cfg, pick, decision_id, without)


OWN = "ai:own"


def rule_id(name: str) -> str:
    return f"ai:{name}"
