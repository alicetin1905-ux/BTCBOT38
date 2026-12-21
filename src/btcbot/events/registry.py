"""Adapters that exist in code, by source id.

Empty until the user has chosen the sources (DECISION_LOG D-048). Enabling an id
that has no adapter is a configuration error, not a silent gap.
"""

from __future__ import annotations

from btcbot.config.models import EventConfig
from btcbot.events.service import EventSource

ADAPTERS: dict[str, EventSource] = {}


def enabled_sources(cfg: EventConfig) -> list[EventSource]:
    unknown = sorted(set(cfg.enabled_sources) - ADAPTERS.keys())
    if unknown:
        raise ValueError(f"no adapter for event source(s): {', '.join(unknown)}")
    return [ADAPTERS[s] for s in cfg.enabled_sources]
