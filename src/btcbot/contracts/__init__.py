"""Typed data contracts — the interfaces between every module."""

from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    LiquidityLevel,
    MarketRegime,
    MarketStructure,
    MicrostructureAssessment,
    StructureEvent,
    StructureZone,
    SwingPoint,
)
from btcbot.contracts.committee import AgentAssessment, CommitteeDecision
from btcbot.contracts.events import NewsEvent
from btcbot.contracts.market import (
    Candle,
    DataQualityEvent,
    FundingRate,
    Instrument,
    LongShortRatio,
    OpenInterest,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
    Ticker,
)
from btcbot.contracts.research import BacktestResult, StrategyVersion
from btcbot.contracts.trading import (
    AccountSnapshot,
    PaperOrder,
    PaperPosition,
    RiskApproval,
    StateTransition,
    StrategySignal,
    TradeProposal,
)

__all__ = [
    "AccountSnapshot",
    "AgentAssessment",
    "BTCInfluenceAssessment",
    "BacktestResult",
    "Candle",
    "CommitteeDecision",
    "DataQualityEvent",
    "FundingRate",
    "Instrument",
    "LiquidityLevel",
    "LongShortRatio",
    "MarketRegime",
    "MarketStructure",
    "MicrostructureAssessment",
    "NewsEvent",
    "OpenInterest",
    "OrderBookSnapshot",
    "OrderBookUpdate",
    "PaperOrder",
    "PaperPosition",
    "PublicTrade",
    "RiskApproval",
    "StateTransition",
    "StrategySignal",
    "StrategyVersion",
    "StructureEvent",
    "StructureZone",
    "SwingPoint",
    "Ticker",
    "TradeProposal",
]
