"""FastAPI application factory: the dashboard and everything it shows. Read-only.

No address changes anything: the database is opened read-only, and there is no login because
the program only listens on this computer (see OPERATIONS.md before changing that).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

import btcbot
from btcbot.api.sections import VIEWS, Sections, reading
from btcbot.api.stream import Stream
from btcbot.btc_influence.engine import BTC
from btcbot.config import LoadedConfig, load_config
from btcbot.config.models import AppConfig
from btcbot.core.time import utc_now
from btcbot.execution import report
from btcbot.reporting.render import html
from btcbot.reporting.views import Source, as_json, committee_detail, position_detail
from btcbot.storage.db import connect_read_only
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import Registry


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
    conn = connect_read_only(db)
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


STATIC = Path(__file__).resolve().parent / "static"
LOCAL = ("127.0.0.1", "localhost", "[::1]")
#: Only our own files may run, and nothing may be sent anywhere else.
PAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:;"
    " connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none';"
    " frame-ancestors 'self'"
)
REPORT_POLICY = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"


def create_app(
    loaded: LoadedConfig | None = None,
    db: Path | None = None,
    hosts: Sequence[str] = LOCAL,
    static: Path = STATIC,
    clock: Callable[[], datetime] = utc_now,
) -> FastAPI:
    # Fail fast: an invalid configuration prevents the app from starting.
    cfg = loaded or load_config()
    path = db or Path(cfg.config.data.db_path)
    app = FastAPI(
        title="BTCBOT38 Trading Intelligence API",
        version=btcbot.__version__,
        description="PAPER TRADING ONLY — no live order placement exists in this system.",
    )
    app.state.config = cfg
    sections = Sections(cfg.config, path, clock)
    stream = Stream(sections)
    # Without this a web page elsewhere could read the API under a name of its own.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(hosts))

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path not in ("/docs", "/redoc"):  # these load their page from elsewhere
            response.headers.setdefault("Content-Security-Policy", PAGE_POLICY)
        if request.url.path.startswith(("/api/", "/health")):
            response.headers["Cache-Control"] = "no-store"
        else:  # the files keep their names, so a browser has to ask whether they changed
            response.headers["Cache-Control"] = "no-cache"
        return response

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
            "database_present": path.is_file(),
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
        with reading(path) as conn:
            return report.account(conn, cfg.config)

    @app.get("/api/v1/positions")
    def positions() -> dict[str, Any]:
        with reading(path) as conn:
            return report.positions(conn)

    # ------------------------------------------------------- the dashboard
    @app.get("/api/v1/dashboard")
    def overview() -> dict[str, Any]:
        """Which sections there are, and which version of each."""
        return {
            "coins": cfg.config.universe.symbols,
            "timezone": cfg.config.reporting.timezone,
            "versions": sections.versions(),
        }

    @app.get("/api/v1/dashboard/{section}")
    def section(section: str, symbol: str = BTC) -> JSONResponse:
        if section not in VIEWS:
            raise HTTPException(404, f"no section {section!r}")
        if symbol not in cfg.config.universe.symbols:
            raise HTTPException(404, f"{symbol!r} is not in the configured universe")
        body = sections.answer(section, symbol)
        return JSONResponse(body, 500 if body["status"] == "ERROR" else 200)

    @app.get("/api/v1/committee/{decision_id}")
    def decision(decision_id: str) -> dict[str, Any]:
        with reading(path) as conn:
            found = committee_detail(Source(conn, cfg.config, clock()), decision_id)
        return _found(found, "decision")

    @app.get("/api/v1/positions/{position_id}")
    def position(position_id: str) -> dict[str, Any]:
        with reading(path) as conn:
            found = position_detail(Source(conn, cfg.config, clock()), position_id)
        return _found(found, "position")

    @app.get("/api/v1/reports/{report_id}")
    def stored_report(report_id: str) -> dict[str, Any]:
        with reading(path) as conn:
            found = LiveRepository(conn).report(report_id)
        return _found(found.model_dump(mode="json") if found else None, "report")

    @app.get("/api/v1/reports/{report_id}/page")
    def report_page(report_id: str) -> HTMLResponse:
        with reading(path) as conn:
            found = LiveRepository(conn).report(report_id)
        if found is None:
            raise HTTPException(404, "no such report")
        return HTMLResponse(html(found), headers={"Content-Security-Policy": REPORT_POLICY})

    @app.websocket("/api/v1/stream")
    async def changes(ws: WebSocket) -> None:
        await stream.serve(ws)

    if (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="dashboard")
    return app


def _found(body: dict[str, Any] | None, what: str) -> dict[str, Any]:
    if body is None:
        raise HTTPException(404, f"no such {what}")
    answer = as_json(body)
    assert isinstance(answer, dict)
    return answer
