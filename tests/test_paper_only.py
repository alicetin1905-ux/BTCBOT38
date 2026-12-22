"""Paper-only guard: no live trading capability may exist in the codebase."""

from __future__ import annotations

import ast
import re
import socket
from pathlib import Path

import pytest
from pydantic import ValidationError

import btcbot
from btcbot.config.loader import ConfigError, parse_config
from tests.paper_helpers import Desk

ROOT = Path(__file__).resolve().parents[1]

# Private/trading Bybit endpoints, request signing and live-trading libraries.
FORBIDDEN = [
    r"/v5/order/",
    r"/v5/position/",
    r"/v5/account/",
    r"/v5/asset/",
    r"X-BAPI-SIGN",
    r"X-BAPI-API-KEY",
    r"api_secret",
    r"\bccxt\b",
    r"\bpybit\b",
    r"stream\.bybit\.com/v5/private",
]


def _source_files() -> list[Path]:
    files = [*list((ROOT / "src").rglob("*.py")), ROOT / "pyproject.toml"]
    files += list((ROOT / "config").glob("*.toml"))
    return files


@pytest.mark.parametrize("pattern", FORBIDDEN)
def test_no_live_trading_code(pattern: str) -> None:
    hits = [
        str(f.relative_to(ROOT))
        for f in _source_files()
        if re.search(pattern, f.read_text(encoding="utf-8"))
    ]
    assert not hits, f"forbidden live-trading pattern {pattern!r} found in {hits}"


def test_package_declares_paper_only() -> None:
    assert btcbot.PAPER_TRADING_ONLY is True


def test_config_rejects_live_mode(default_toml: str) -> None:
    with pytest.raises(ConfigError, match="mode"):
        parse_config(default_toml.replace('mode = "paper"', 'mode = "live"'))


def test_order_contracts_are_pinned_to_paper(valid_position_kwargs: dict[str, object]) -> None:
    from btcbot.contracts.trading import PaperPosition

    with pytest.raises(ValidationError):
        PaperPosition(**{**valid_position_kwargs, "execution_mode": "live"})


# ------------------------------------------------------- Phase 9: no way out
SIMULATION = ("account", "risk", "state", "execution")
OUTSIDE = {"httpx", "httpx2", "requests", "aiohttp", "urllib", "http", "socket", "ssl",
           "websockets", "anthropic", "subprocess"}  # fmt: skip


def _imports(package: str) -> set[str]:
    out = set()
    for f in (ROOT / "src/btcbot" / package).rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                out |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                out.add(node.module)
    return out


@pytest.mark.parametrize("package", SIMULATION)
def test_the_simulation_cannot_reach_the_network(package: str) -> None:
    found = _imports(package)
    assert found
    assert not {m for m in found if m.split(".")[0] in OUTSIDE}
    assert not {m for m in found if m.startswith("btcbot.data")}  # the exchange client


def test_a_complete_trade_opens_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the simulation tried to use the network")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    k = Desk()
    k.submit()
    k.bar(100, 100, 100, 100)
    k.bar(98, 98, 98, 98)
    assert len(k.repo.fills()) == 2


def test_every_stored_order_and_position_says_paper() -> None:
    k = Desk()
    k.submit()
    k.bar(100, 100, 100, 100)
    sql = "SELECT payload FROM paper_orders UNION ALL SELECT payload FROM paper_positions"
    rows = [r[0] for r in k.conn.execute(sql)]
    assert len(rows) == 5
    assert all('"execution_mode":"paper"' in r for r in rows)
