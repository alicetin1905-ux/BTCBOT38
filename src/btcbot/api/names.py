"""Under which names the dashboard may be opened.

This computer always, and the names in a small file next to the database that
``scripts/phone.py`` writes. It is read at every request, so a change needs no restart.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

NAMES_FILE = "dashboard_names.txt"
_PART = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_NAME = re.compile(rf"{_PART}(\.{_PART})*")  # so no "*", which would allow every name


def read_names(file: Path) -> list[str]:
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    return [n for n in (x.strip().lower() for x in lines) if _NAME.fullmatch(n)]


class KnownNames(TrustedHostMiddleware):
    """Without this a web page elsewhere could read the API under a name of its own."""

    def __init__(self, app: ASGIApp, always: Sequence[str], file: Path) -> None:
        super().__init__(app, allowed_hosts=list(always))
        self._always, self._file = list(always), file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.allowed_hosts = [*self._always, *read_names(self._file)]
        await super().__call__(scope, receive, send)
