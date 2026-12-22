# The dashboard and the market process. PAPER TRADING ONLY: there is no code for real orders.
FROM ghcr.io/astral-sh/uv:0.11.32-python3.13-trixie-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never PATH="/app/.venv/bin:$PATH"

# The dependencies first: they change less often than the program.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY config ./config
COPY src ./src
RUN uv sync --frozen --no-dev --no-cache

RUN useradd --uid 10001 --no-create-home btcbot && mkdir data && chown btcbot data
USER btcbot
VOLUME /app/data

CMD ["python", "-m", "btcbot.api"]
