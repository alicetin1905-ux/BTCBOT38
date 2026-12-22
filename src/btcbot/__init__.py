"""BTCBOT38 — autonomous crypto trading intelligence platform.

PAPER TRADING ONLY. This package contains no live order placement, no private
exchange API client and no code path capable of submitting real orders.
"""

__version__ = "0.10.0"

#: Hard architectural invariant. There is deliberately no switch to change this.
PAPER_TRADING_ONLY: bool = True
