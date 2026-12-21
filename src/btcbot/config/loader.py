"""Load, validate and fingerprint the central configuration.

There are intentionally no environment-variable overrides for risk values:
a risk change must be an explicit, reviewed edit of the config file.
``BTCBOT_CONFIG`` only selects *which* file is loaded.
"""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from btcbot.config.models import AppConfig

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "default.toml"
CONFIG_ENV_VAR = "BTCBOT_CONFIG"


class ConfigError(RuntimeError):
    """The configuration is missing, malformed or contradictory."""


@dataclass(frozen=True)
class LoadedConfig:
    config: AppConfig
    path: Path
    fingerprint: str  # sha256 of the canonical validated config (reproducibility)


def fingerprint(config: AppConfig) -> str:
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def parse_config(text: str) -> AppConfig:
    try:
        raw = tomllib.loads(text, parse_float=Decimal)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"malformed TOML: {exc}") from exc
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"invalid configuration:\n{exc}") from exc


def load_config(path: Path | None = None) -> LoadedConfig:
    resolved = path or Path(os.environ.get(CONFIG_ENV_VAR, DEFAULT_CONFIG_PATH))
    if not resolved.is_file():
        raise ConfigError(f"configuration file not found: {resolved}")
    config = parse_config(resolved.read_text(encoding="utf-8"))
    return LoadedConfig(config=config, path=resolved, fingerprint=fingerprint(config))
