"""Structured logs: one JSON object per line on standard error.

Values of fields that look like a key, token or password are never written.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, datetime

_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
}
_SECRET = re.compile(r"(api[_-]?key|secret|token|password|authorization)", re.IGNORECASE)
_IN_TEXT = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|"
    r"(?:api[_-]?key|secret|token|password|authorization)[\"']?\s*[=:]\s*[\"']?[^\s\"',&]+)",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    return _IN_TEXT.sub("[hidden]", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body: dict[str, object] = {
            "at": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for k, v in vars(record).items():
            if k not in _STANDARD and not k.startswith("_"):
                body[k] = "[hidden]" if _SECRET.search(k) else redact(str(v))
        if record.exc_info:
            body["error"] = redact(self.formatException(record.exc_info))
        return json.dumps(body, ensure_ascii=False)


def setup(level: str | None = None) -> None:
    """``BTCBOT_LOG_LEVEL`` sets the level; INFO without it."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(
        level=(level or os.environ.get("BTCBOT_LOG_LEVEL", "INFO")).upper(),
        handlers=[handler],
        force=True,
    )
    for noisy in ("httpx2", "httpcore2", "websockets"):  # they log complete addresses
        logging.getLogger(noisy).setLevel(logging.WARNING)
