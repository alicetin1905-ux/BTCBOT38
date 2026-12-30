# BTCBOT38 — Autonomous Crypto Trading Intelligence Platform

> **PAPER TRADING ONLY.** This system has no live order placement, accepts no exchange
> credentials, and contains no code path that can submit a real order. That is enforced
> by tests, not only stated here.

Goal: a modular, evidence-driven system that scans Bybit USDT perpetuals, decides
LONG / SHORT / **NO TRADE** through deterministic quant analysis plus a five-agent AI
committee, sizes positions with an independent Risk Engine, executes simulated trades,
and reports transparently.

## Current status
**Phase 1 of 13 is complete** (architecture, typed contracts, central config, minimal API,
guard tests). **Phase 2 of 13 (market data) is complete**: the system runs on Bybit's
public WebSocket and trade archives. REST code exists but is not used, because Bybit REST is
geo-blocked from the development environment. **Phase 3 of 13 (quant analysis and market
structure) is complete**: indicators, swings, BOS/CHoCH, SMC zones and a regime classifier,
all point-in-time and verified free of lookahead. **Phase 4 of 13 (BTC market influence) is
complete**: BTC bias, shocks, correlation and an influence score, as context only. **Phase 5
of 13 (microstructure and liquidity) is complete**: a synchronised local order book, trade
flow and CVD, walls, execution quality, breakout / pullback confirmation, and recording with
replay. **Phase 6 of 13 (news and events) is complete**: four official calendars and six
official press feeds, deduplication, verification, a risk score and block windows around major
releases. By choice there is no crypto news and no exchange announcement feed.
**Phase 7 of 13 (AI committee) is complete**: five agents, four rounds, a veto that nobody can overrule. The real
AI model has answered every kind of question. It uses the Claude subscription of the user through Claude Code.
**Phase 8 of 13 (strategies and tournament) is complete**: four strategies with one interface,
compared on the same data with separate journals. **No strategy is validated or approved, so the
system answers NO TRADE.**
**Phase 9 of 13 (risk, portfolio and paper execution) is complete**: a Risk Engine that decides every
size, a simulated account with a daily loss lock, simulated orders, and recovery after a restart.
**No paper trade is possible yet**: no strategy is approved. Bybit's contract specifications are loaded
where its REST service answers (D-029). Nothing can place a real order.
**Phase 10 of 13 (backtesting and validation) is complete**: a simulation over four years with the same Risk
Engine and paper engine. **The result is negative: no strategy shows an advantage after costs.** Two are
rejected, two have too few trades. Figures: [TEST_REPORT.md](TEST_REPORT.md).
**Phase 11 of 13 (memory, supervisor and controlled learning) is complete**: every decision is kept with what
was known at that moment, an independent supervisor can stop a trade or lower its risk, and a challenger tests
new ideas as new versions. It never changes a strategy, a setting or a limit by itself.
**Phase 12 of 13 (dashboard, reports and operations) is complete**: a process that follows the market and judges
every coin after each 5 minutes, a dashboard with live updates, 18 health checks that block new entries when
something is wrong, daily, weekly and monthly reports in Brussels time, and Docker.
**Phase 13 of 13 (integration and certification) is complete**: one loop from the market to a paper trade and its
record, tested with every fault of the specification, and a risk audit. **It can trade on paper, and it does not,
because no strategy is approved.** The search for a better strategy: [RESEARCH_LOG.md](RESEARCH_LOG.md).
Two rejected strategies are followed on live prices without any trade, to see what they do on prices nobody has seen.
**AI trial:** an AI reads the candles since 2020, writes its own strategies for rising, falling and sideways markets, and trades them with paper money on an
account apart. It also sees real liquidations and estimated liquidation clusters. It is an experiment without a result so far, and it cannot approve anything.
On a practice account next to it the AI must choose a trade every four hours, also in doubt: to see it work, not to earn.
On a Mac a launcher can start everything after login and install new versions by itself, and your phone can show the dashboard through Tailscale ([OPERATIONS.md](OPERATIONS.md)).
What is built, tested, proven and not proven:
[CERTIFICATION_REPORT.md](CERTIFICATION_REPORT.md).
See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for authoritative progress.

## Quick start
```bash
uv sync
uv run pytest -q
uv run python -m btcbot.orchestrator    # follow the market (leave it running)
uv run python -m btcbot.api             # the dashboard: http://127.0.0.1:8000
docker compose up -d --build            # or both of them in Docker, see OPERATIONS.md
uv run python -m btcbot.data probe                      # REST / WS / archive reachability
uv run python -m btcbot.data backfill-archive --days 3  # BTCUSDT candles from public archives
uv run python -m btcbot.data live --seconds 60          # live WS ingest with staleness checks
uv run python -m btcbot.regime --db data/btcbot.sqlite analyse --timeframe 240  # structure + regime
uv run python -m btcbot.btc_influence --db data/btcbot.sqlite assess --symbol ETHUSDT  # BTC context
uv run python -m btcbot.microstructure live --seconds 90  # order book, trade flow, liquidity (live)
uv run python -m btcbot.events --db data/btcbot.sqlite poll    # read the official calendars and feeds
uv run python -m btcbot.events --db data/btcbot.sqlite assess  # event risk and block windows
uv run python -m btcbot.committee --db data/btcbot.sqlite snapshot  # what the AI agents would see
uv run python -m btcbot.tournament --db data/btcbot.sqlite signals   # what each strategy says, and why
uv run python -m btcbot.tournament --db data/btcbot.sqlite replay    # all strategies on stored history
uv run python -m btcbot.backtest --help                              # simulation over years, with validation
uv run python -m btcbot.memory --help                                # decisions, alternatives, similar setups
uv run python -m btcbot.challenger --help                            # weaknesses, proposals, experiments
uv run python -m btcbot.watchdog                                     # health: may new positions be opened?
uv run python -m btcbot.reporting --help                             # daily, weekly and monthly reports
```

## Documentation
| Doc | Content |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | System design, dependency map, DB design, data strategy |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Phase status, audit, roadmap, session log |
| [RISK_SPECIFICATION.md](RISK_SPECIFICATION.md) | Limits, sizing formulas, daily lock |
| [DATA_DICTIONARY.md](DATA_DICTIONARY.md) | Every contract and its invariants |
| [API_DOCUMENTATION.md](API_DOCUMENTATION.md) | Endpoints of the dashboard |
| [BACKTEST_SPECIFICATION.md](BACKTEST_SPECIFICATION.md) | Data, simulation, validation and limits for passing |
| [TEST_REPORT.md](TEST_REPORT.md) | Test results |
| [DECISION_LOG.md](DECISION_LOG.md) | Technical decisions and open questions |
| [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) | What does not work or is assumed |
| [OPERATIONS.md](OPERATIONS.md) | Setup, running, config changes |
| [CHANGELOG.md](CHANGELOG.md) | Version history |
