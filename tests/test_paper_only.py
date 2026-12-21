"""Paper-only guard: no live trading capability may exist in the codebase."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

import btcbot
from btcbot.config.loader import ConfigError, parse_config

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
