"""Phase 12: the dashboard files in the package belong to the sources in ``frontend/``."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

import btcbot
from btcbot.api.app import STATIC, create_app

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


def test_the_bundle_was_built_from_these_sources() -> None:
    """Fails after a change in ``frontend/`` without ``npm run build``."""
    files = [p.relative_to(FRONTEND).as_posix() for p in (FRONTEND / "src").rglob("*")
             if p.is_file() and ".test." not in p.name]  # fmt: skip
    h = hashlib.sha256()
    for f in sorted([*files, "index.html", "package-lock.json", "vite.config.ts"]):
        h.update(f"{f}\n".encode() + (FRONTEND / f).read_bytes() + b"\n")
    assert (STATIC / "sources.sha256").read_text().strip() == h.hexdigest()


def test_the_page_loads_only_its_own_files() -> None:
    c = TestClient(create_app(), base_url="http://127.0.0.1")
    page = c.get("/")
    assert page.status_code == 200
    links = re.findall(r'(?:src|href)="([^"]+)"', page.text)
    assert "/app.js" in links
    assert "/app.css" in links
    for link in links:
        assert link.startswith(("/", "data:")), link
        assert link.startswith("data:") or c.get(link).status_code == 200
    assert "<script>" not in page.text  # the policy of the page would refuse it
    assert page.headers["cache-control"] == "no-cache"
    assert "url(" not in (STATIC / "app.css").read_text().replace("url(data:", "")


def test_the_screens_say_paper_trading_only() -> None:
    assert "PAPER TRADING ONLY" in (STATIC / "app.js").read_text(encoding="utf-8")


def test_no_market_value_is_written_in_the_screens() -> None:
    """Coins come from the backend, and there is no made-up example of anything."""
    for p in (FRONTEND / "src").rglob("*.ts*"):
        if ".test." not in p.name:
            text = p.read_text(encoding="utf-8")
            assert not re.search(r"\b(?!BTC)[A-Z]{3,5}USDT\b", text), p
            assert not re.search(r"\b(mock|dummy|placeholder|lorem|Math\.random)\b", text, re.I), p


def test_the_versions_agree() -> None:
    own = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert own == btcbot.__version__
    assert json.loads((FRONTEND / "package.json").read_text())["version"] == own
    assert json.loads((FRONTEND / "package-lock.json").read_text())["version"] == own
