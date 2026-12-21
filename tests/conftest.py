from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from btcbot.config.loader import DEFAULT_CONFIG_PATH

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def default_toml() -> str:
    return DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")


@pytest.fixture
def valid_position_kwargs() -> dict[str, object]:
    return {
        "position_id": "pos-1",
        "proposal_id": "prop-1",
        "strategy_id": "breakout",
        "strategy_version": "0.1.0",
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "state": "OPEN",
        "entry_price": Decimal("100"),
        "initial_stop_loss": Decimal("98"),
        "current_stop_loss": Decimal("98"),
        "take_profits": (Decimal("103"), Decimal("105"), Decimal("107")),
        "initial_quantity": Decimal("10"),
        "open_quantity": Decimal("10"),
        "leverage": Decimal("5"),
        "margin": Decimal("200"),
        "opened_at": T0,
    }
