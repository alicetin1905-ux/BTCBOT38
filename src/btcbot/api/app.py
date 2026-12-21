"""FastAPI application factory.

Phase 1 exposes only health and read-only configuration. Dashboard data
endpoints are added by later phases; none are stubbed with fake values.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

import btcbot
from btcbot.config import LoadedConfig, load_config
from btcbot.core.time import utc_now


def create_app(loaded: LoadedConfig | None = None) -> FastAPI:
    # Fail fast: an invalid configuration prevents the app from starting.
    cfg = loaded or load_config()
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

    return app
