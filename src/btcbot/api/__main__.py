"""Run the dashboard: ``python -m btcbot.api`` and open http://127.0.0.1:8000.

BTCBOT_HOST (127.0.0.1), BTCBOT_PORT (8000), BTCBOT_DB (the configured database),
BTCBOT_ALLOWED_HOSTS (extra names in the address bar, comma separated), BTCBOT_LOG_LEVEL.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import uvicorn

from btcbot.api.app import LOCAL, create_app
from btcbot.core.logs import setup


def main() -> None:
    setup()
    host = os.environ.get("BTCBOT_HOST", "127.0.0.1")
    port = int(os.environ.get("BTCBOT_PORT", "8000"))
    more = [h.strip() for h in os.environ.get("BTCBOT_ALLOWED_HOSTS", "").split(",") if h.strip()]
    db = os.environ.get("BTCBOT_DB")
    app = create_app(db=Path(db) if db else None, hosts=(*LOCAL, *more))
    if host not in LOCAL:
        logging.getLogger("btcbot.api").warning(
            "listening outside this computer: there is no login", extra={"host": host}
        )
    uvicorn.run(app, host=host, port=port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
