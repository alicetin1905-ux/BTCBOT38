"""Run the API: ``python -m btcbot.api`` (binds to 127.0.0.1 by default)."""

from __future__ import annotations

import os

import uvicorn

from btcbot.api.app import create_app


def main() -> None:
    host = os.environ.get("BTCBOT_HOST", "127.0.0.1")
    port = int(os.environ.get("BTCBOT_PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
