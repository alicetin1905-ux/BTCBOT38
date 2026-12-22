from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from btcbot.config.loader import DEFAULT_CONFIG_PATH

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may ever use the Claude login of the computer it runs on."""
    monkeypatch.setattr("btcbot.committee.claude_code_provider.find_binary", lambda: None)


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
        "setup_id": "setup-1",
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


# ------------------------------------------------------------ Phase 2 fixtures
import json  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="session")
def ws_recorded() -> list[dict[str, Any]]:
    """Real Bybit public WS messages recorded 2026-12-21 (ETHUSDT)."""
    lines = (FIXTURES / "bybit_ws_recorded.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def ws_pick(messages: list[dict[str, Any]], prefix: str, kind: str | None = None) -> list[Any]:
    return [
        m
        for m in messages
        if str(m.get("topic", "")).startswith(prefix) and (kind is None or m.get("type") == kind)
    ]


@pytest.fixture(scope="session")
def rest_docs() -> dict[str, Any]:
    result: dict[str, Any] = json.loads((FIXTURES / "bybit_rest_doc_examples.json").read_text())
    return result
