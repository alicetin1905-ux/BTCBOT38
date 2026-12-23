"""The strategies that compete, in a fixed order."""

from __future__ import annotations

from btcbot.strategies.atlas import Atlas
from btcbot.strategies.base import Strategy
from btcbot.strategies.breakout import Breakout
from btcbot.strategies.chandelier import Chandelier
from btcbot.strategies.drift import Drift
from btcbot.strategies.follow import Follow
from btcbot.strategies.momentum import MomentumContinuation
from btcbot.strategies.superflip import SuperFlip
from btcbot.strategies.sweep import SweepReversal
from btcbot.strategies.trend import TrendFollowing

STRATEGIES: tuple[type[Strategy], ...] = (
    Breakout,
    TrendFollowing,
    SweepReversal,
    MomentumContinuation,
    Drift,
    SuperFlip,
    Chandelier,
    Follow,
    Atlas,
)
