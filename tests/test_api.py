from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from btcbot.api.app import create_app
from btcbot.config.loader import ConfigError, load_config


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), base_url="http://127.0.0.1")


def test_health_reports_paper_only(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["execution_mode"] == "paper"
    assert body["paper_trading_only"] is True
    assert body["live_trading_available"] is False
    assert body["config_fingerprint"] == load_config().fingerprint
    assert body["server_time_utc"].endswith("+00:00")


def test_config_endpoint_is_backend_sourced(client: TestClient) -> None:
    body = client.get("/api/v1/config").json()
    assert body["config"]["risk"]["max_leverage"] == "5.0"
    assert body["derived"]["min_stop_pct_for_full_risk"] == "5.00"


def test_no_mutating_endpoints(client: TestClient) -> None:
    for path in ("/health", "/api/v1/config"):
        assert client.post(path).status_code == 405


def test_app_refuses_to_start_with_invalid_config(tmp_path: Path, default_toml: str) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text(default_toml.replace('mode = "paper"', 'mode = "live"'))
    with pytest.raises(ConfigError):
        create_app(load_config(bad))
