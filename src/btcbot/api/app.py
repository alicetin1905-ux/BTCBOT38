"""FastAPI application factory.

Read-only: health, configuration, the strategy tournament and the simulated account. Dashboard data
endpoints are added by later phases; none are stubbed with fake values.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import FastAPI

import btcbot
from btcbot.config import LoadedConfig, load_config
from btcbot.config.models import AppConfig
from btcbot.core.time import utc_now
from btcbot.execution import report
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import Registry


def _read_only(db: Path) -> sqlite3.Connection:
    """Without a database file: an empty one in memory, so every answer is "nothing yet"."""
    if db.is_file():
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _tournament(cfg: AppConfig, db: Path) -> dict[str, Any]:
    """Versions, status and the newest replay. Without a database there is nothing yet."""
    out: dict[str, Any] = {
        "note": "a signal replay is not a backtest and proves no profitability",
        "strategies": [
            {
                "strategy_id": s.id,
                "version": s.version,
                "title": s.title,
                "permitted_regimes": s.parameters()["regimes"],
                "status": None,
                "stages": {},
                "may_give_candidates": False,
            }
            for s in (cls(cfg) for cls in STRATEGIES)
        ],
        "latest_run": None,
    }
    if not db.is_file():
        return out
    conn = _read_only(db)
    try:
        repo = StrategyRepository(conn)
        registry = Registry(repo)
        for row, cls in zip(out["strategies"], STRATEGIES, strict=True):
            v = registry.get(row["strategy_id"], row["version"])
            if v is not None:
                row["status"] = v.status.value
                row["stages"] = {r.stage.value: r.passed for r in v.stage_results}
                row["may_give_candidates"] = registry.active(cls(cfg))
        newest = repo.run_ids(1)
        run = repo.run(newest[0][0]) if newest else None
        out["latest_run"] = run.model_dump(mode="json") if run else None
    except sqlite3.OperationalError:  # a database from before Phase 8
        pass
    finally:
        conn.close()
    return out


def create_app(loaded: LoadedConfig | None = None, db: Path | None = None) -> FastAPI:
    # Fail fast: an invalid configuration prevents the app from starting.
    cfg = loaded or load_config()
    path = db or Path(cfg.config.data.db_path)
    app = FastAPI(
        title="BTCBOT38 Trading Intelligence API",
        version=btcbot.__version__,
        description="PAPER TRADING ONLY — no live order placement exists in this system.",
    )
    app.state.config = cfg

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": btcbot.__version__,
            "execution_mode": cfg.config.execution.mode,
            "paper_trading_only": btcbot.PAPER_TRADING_ONLY,
            "live_trading_available": False,
            "config_version": cfg.config.config_version,
            "config_fingerprint": cfg.fingerprint,
            "server_time_utc": utc_now().isoformat(),
        }

    @app.get("/api/v1/config")
    def config() -> dict[str, Any]:
        risk = cfg.config.risk
        return {
            "config_fingerprint": cfg.fingerprint,
            "config": cfg.config.model_dump(mode="json"),
            "derived": {
                "max_notional_pct_of_equity": str(risk.max_notional_pct),
                "min_stop_pct_for_full_risk": str(risk.min_stop_pct_for_full_risk),
            },
        }

    @app.get("/api/v1/tournament")
    def tournament() -> dict[str, Any]:
        return _tournament(cfg.config, path)

    @app.get("/api/v1/account")
    def account() -> dict[str, Any]:
        with closing(_read_only(path)) as conn:
            return report.account(conn, cfg.config)

    @app.get("/api/v1/positions")
    def positions() -> dict[str, Any]:
        with closing(_read_only(path)) as conn:
            return report.positions(conn)

    return app
