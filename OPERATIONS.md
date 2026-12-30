# OPERATIONS

## Requirements
Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/). No exchange credentials are needed,
and none are accepted.

## Setup
```bash
uv sync                      # creates .venv from uv.lock (includes dev tools)
```

## Quality gates (run before every commit)
```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy
cd frontend && npm ci && npm test && npm run build     # only after a change in frontend/ (Node 22)
```
`npm run build` writes the dashboard into `src/btcbot/api/static`; commit it with the sources. A test fails when the
two do not belong together. `frontend/e2e/check.mjs` compares every number on every screen with the API in a real
browser; how to start it is in the file.

## Run the system
Load the history once. The archive has a day from the next one on, so start with 65 days until yesterday:
```bash
for s in BTCUSDT ETHUSDT SOLUSDT; do    # every coin of [universe] in config/default.toml
  uv run python -m btcbot.data backfill-archive --symbol $s --days 65 --jobs 3
done
```
Where `probe` says that REST is `ok`, this is much faster and gives the same candles (compared for 19 days of BTC on
2026-12-22: every price and volume equal):
```bash
for s in BTCUSDT ETHUSDT SOLUSDT; do    # every coin of [universe]
  for t in 5 15 30 60 240 D; do
    uv run python -m btcbot.data backfill-rest --symbol $s --timeframe $t --days 65
  done
done
```
Then two programs, each in its own terminal:
```bash
uv run python -m btcbot.orchestrator            # follows the market and trades on paper; Ctrl-C to stop
uv run python -m btcbot.api                     # the dashboard: http://127.0.0.1:8000
```
Both can be stopped and started at any moment; nothing stored is lost. Run one orchestrator per database.

**When does it trade on paper?** Only when a strategy is approved (`btcbot.tournament`), every required health check is
good, and Bybit's contract specifications are known. None of the strategies is approved, so it only watches. The first
start opens the simulated account with 2,000 USDT. The page "Scanner" shows what became of every candidate.

**After a stop with an open position** just start it again: the missed time is judged with 5M bars, and the position
goes on. An entry that was still waiting is cancelled.

### Watching without trades
The market process follows the strategies in `[watch]` on live prices and writes down what each trade would have earned.
**Nothing is traded, also not on paper**, and a rejected strategy stays rejected. The page "Strategies" shows it under
"Watching without trades"; the rules are in RESEARCH_LOG.md.
- It starts by itself with the market process, and is brought up to date at every start and every hour after it.
- After a stop it catches up from the candles. A missing candle is waited for, 48 hours at most, and then counted.
- Changing a limit, cost or setting of the strategy starts a new watch from zero.
- `strategies = []` in `[watch]` stops it. What was stored stays.

### The AI trial
An experiment with paper money: the AI reads the candles, writes its own strategies for BULL, BEAR and SIDEWAYS, and trades them on
**an account of its own of 2,000 USDT**. Everything is on the page "AI trial"; the rules are in RESEARCH_LOG.md.
- It starts by itself with the market process, if the AI works (`python -m btcbot.committee check`). The first time it loads all
  candles since 2020 over REST (some hours, about 1.5 GB; have 5 GB free) and then writes and tests strategies, which can take one to three hours. The page says what it is doing.
  After an interruption it goes on where it was. If there are strategies already, the trial keeps deciding with them meanwhile.
- It decides at a signal of its strategies and every four hours. Every week it writes all strategies again. A trend without a strategy is tried again after `retry_days`.
- If the AI does not answer, the page says why and nothing is traded. After a failed design it tries again six hours later, twice a day at most; after a lost connection a quarter of an hour later.
- Leave the computer on. A moment that was missed is not decided afterwards; open trades are calculated from the candles.
- **Practice account** on the same page: every four hours the AI must choose the best trade of that moment, also in doubt, with 2,000 USDT of its own. For learning; expect a loss.
  "Stopped by a check" means that the trade was not made, for example because Bitcoin moved against it. With two open trades or three new ones that day it is not asked.
  `practice = false` in `[trial]` stops it, and the rest goes on.
- **Liquidations** on the same page: the real ones on Bybit, kept while the program runs ("unknown" or "heard 41%" means that it was not listening), and the estimated clusters, which
  are not a fact. The first time it also loads the open interest since 2020, some ten minutes more. After some days the page says whether the estimate agrees with the real ones.
- `enabled = false` in `[trial]` stops it. What was stored stays. Another limit, cost or coin list starts from zero.

### On a Mac: start and update by itself
Once, with both programs stopped (Control-C in both windows), in the folder of the program:
```bash
git pull && uv sync && uv run python scripts/launcher.py install
```
It says when both programs work; then every Terminal window can be closed. From then on:
- It starts after you log in. After a restart of the computer somebody has to log in first, unless automatic login is on (not possible with FileVault).
- A program that stops is started again. **Do not start the programs by hand any more**; a second market process is refused.
- Every ten minutes it looks at the branch `main`. A new version is installed and gets ten minutes to run well, else the version before it comes back, with its database. It is tried once
  more an hour later. If only texts or tests changed, nothing is restarted. Everybody who can merge into `main` decides what runs here: keep that to yourself.
- It does not update if files of the program were changed on the computer, such as `config/default.toml`. `status` says so.
- A restart while the AI is writing strategies begins that work again.

```bash
uv run python scripts/launcher.py status       # version, both programs, last updates and problems
uv run python scripts/launcher.py uninstall    # stops everything; the data stay
```
The logs are in `~/Library/Logs/BTCBOT` (`launcher.log`, `market.log`, `dashboard.log`). After a change of the launcher itself, `install` again.

### The dashboard on your phone
Through Tailscale, a private network between your own devices. The dashboard is not on the internet, and it can only be looked at.
1. Install [Tailscale](https://tailscale.com/download) on the computer and on the phone, and log in on both with the same account.
2. On the computer, in the folder of the program:
```bash
uv run --no-sync python scripts/phone.py on        # shows the address for the phone
uv run --no-sync python scripts/phone.py status
uv run --no-sync python scripts/phone.py off
```
- The programs keep running, nothing has to be restarted. After a restart of the computer it goes on by itself; the computer has to be on.
- **There is no login.** Every device in your Tailscale network can see the dashboard, so do not invite others into it, and never use `tailscale funnel`, which opens it to everybody.
- The address starts with `http`. Tailscale encrypts the traffic itself; `https` would put the name of the computer in a public register.
- Something that Tailscale already shows at that address is left alone.

### Update to a new version by hand
Not needed with the launcher. Stop both programs with Control-C, and then in the folder of the program:
```bash
git pull
uv sync
```
Start both again. The database is brought up to date by the market process, so start that one first.

### With Docker
```bash
docker compose up -d --build
docker compose run --rm market python -m btcbot.data backfill-archive --symbol BTCUSDT --days 65   # per coin
docker compose ps                               # both must say "healthy"
docker compose logs -f market
docker compose down                             # the data stay in the volume; "down -v" deletes them
```
The image has no login for the AI committee. That matters only when a strategy is approved: then run the market process
outside Docker, or use an API key. Without an answer of the model there is simply no trade.

### Is it healthy?
```bash
uv run python -m btcbot.watchdog                # exit code 0: new positions would be allowed
uv run python -m btcbot.watchdog --integrity    # also reads the whole database file
```
The page "System" shows the same. New entries are blocked while a required check fails or cannot be done; open
positions are always kept. The block ends by itself when the data are good again.

| Message | What to do |
|---|---|
| the market process or the trading loop has been silent | Start `btcbot.orchestrator`; look at its log |
| open positions are not being followed | Look at the connection; the page "System" shows silent streams |
| missing 5M bars | Wait for the repair (every hour; without REST the next day), or run `backfill-archive` |
| calendar not up to date | Read the log of "news and calendars"; the OMB schedule needs yearly work (below) |
| exchange time differs | Set the clock of the computer |
| ledger and position differ | Stop, keep a copy of the database, and find the cause before anything else |

### Backup
```bash
uv run python -m btcbot.storage backup backups/btcbot-2026-12-22.sqlite
docker compose exec market python -m btcbot.storage backup /app/data/backup/2026-12-22.sqlite
docker compose cp market:/app/data/backup/2026-12-22.sqlite .
```
Safe while everything runs. The copy is checked and never overwrites a file. To restore: stop both programs, put the
copy at `data/btcbot.sqlite`, and remove `btcbot.sqlite-wal` and `btcbot.sqlite-shm` next to it.

### Reports
A finished day, week or month gets one final report, made by the orchestrator as soon as its candles are complete, and
after 12 hours at the latest. `python -m btcbot.reporting due|list|make|export`; `make daily` shows the day so far.

### Risk audit
```bash
uv run python -m btcbot.reporting audit         # exit code 1: a rule was broken
```
Recalculates the risk rules from everything the paper account did. Run it once a week while it trades. If a rule is
broken: stop the orchestrator, keep a copy of the database, and find the cause first.

### Settings
| Variable | Default | Purpose |
|---|---|---|
| `BTCBOT_CONFIG` | `config/default.toml` | Which config file to load (selects a file; it cannot override values) |
| `BTCBOT_HOST` | `127.0.0.1` | Bind address of the dashboard. **There is no login**: leave it |
| `BTCBOT_PORT` | `8000` | Port, also of `compose.yaml` |
| `BTCBOT_DB` | `data.db_path` | Database of the dashboard |
| `BTCBOT_ALLOWED_HOSTS` | none | Other names for this computer in the address bar, comma separated. `scripts/phone.py` keeps its own in `dashboard_names.txt` next to the database |
| `BTCBOT_LOG_LEVEL` | `INFO` | Logs are JSON lines on stderr; secrets are hidden |
| `BTCBOT_ANTHROPIC_API_KEY` | none | Only for `provider = "anthropic"`. The default uses the login of Claude Code (Phase 7) |

If the configuration is invalid or contradictory, the process exits at startup with a
`ConfigError` describing the problem.

## Changing configuration
1. Edit the TOML file and bump `config_version`.
2. For any `[risk]` change, add a DECISION_LOG.md entry and get explicit user approval.
3. Run the quality gates. Restart. Check the new `config_fingerprint` on `/health`.

## Checking Bybit reachability on a new host
```bash
uv run python -m btcbot.data probe     # REST, WebSocket and archive in one go
curl -s -o /dev/null -w "%{http_code}\n" https://api.bybit.com/v5/market/time   # expect 200
```
A `403` with a CloudFront geo message means REST is blocked from that host (see
KNOWN_LIMITATIONS.md). The client never retries a 403: Bybit treats repeated
forbidden requests as abuse and can ban the IP for about 30 minutes.

## Market data CLI (Phase 2)
All commands print JSON. The database defaults to `data.db_path` (`data/btcbot.sqlite`);
override it with `--db PATH` (before the command name). Migrations run automatically.

| Command | What it does | Needs |
|---|---|---|
| `probe` | Checks REST, WebSocket and archive reachability | network |
| `discover` | Fetches all linear USDT perpetual instruments; reports new symbols and metadata changes | REST |
| `backfill-archive --symbol S --days N [--end YYYY-MM-DD] [--timeframes 5,15,30,60,240,D] [--jobs 3]` | Streams N completed UTC days of trades from public.bybit.com, builds 5M bars and resamples | archive |
| `backfill-monthly --symbol S --start YYYY-MM --end YYYY-MM` | Bybit's monthly 5M export, until January 2025; resamples | archive |
| `backfill-funding --symbol S --days N` | Funding rates | REST |
| `backfill-rest --symbol S --timeframe TF --days N` | Fetches klines via REST (confirmed bars only) | REST |
| `live --symbols A,B --timeframes 5 [--depth 50] [--seconds 60] [--force-reconnect-after S]` | Runs the live WebSocket service; prints message counts, reconnects and an `entries_allowed` timeline | WebSocket |
| `quality [--limit 20]` | Shows the newest data-quality events | — |

Examples:
```bash
uv run python -m btcbot.data backfill-archive --symbol BTCUSDT --days 30
uv run python -m btcbot.data live --symbols BTCUSDT,ETHUSDT --seconds 120 --force-reconnect-after 60
uv run python -m btcbot.data quality --limit 50
```

Notes:
- Re-running a backfill is safe: identical bars count as duplicates. A bar that differs from
  the stored one is recorded as `REVISION_CONFLICT` and the stored bar is **kept**.
  Investigate before deleting anything.
- Archive throughput measured in the dev environment: about 14.5 s and 70–90 MB per
  BTCUSDT day (≈ 30 GB and ≈ 1.5 h per year of BTCUSDT). Plan bandwidth before a long backfill.
- A REST failure from `discover`/`backfill-rest` is recorded as a quality event
  (`ACCESS_BLOCKED` CRITICAL for 403, `API_ERROR` WARNING otherwise) before the command
  exits with code 2.
- `btcbot.data live` shows the latest order-book **snapshot** with its age. It is not the
  current book; that one is kept by `btcbot.microstructure` (below).

## Analysis CLI (Phase 3)
`python -m btcbot.regime --db PATH <command>` reads stored candles (read-only) and prints JSON.

| Command | What it does |
|---|---|
| `analyse [--symbol BTCUSDT] [--timeframe 240] [--at ISO-8601]` | Totals per structure type, plus a snapshot at the last close (or `--at`): indicators, trend, regime with reasons, latest swings, valid events, nearest S/R, active zones |
| `verify [--symbol BTCUSDT] [--timeframe 240] [--points 60]` | Lookahead check: analyses the first *k* bars at ~`points` cut-offs (plus every segment start) and compares with the full analysis viewed at the same time; also checks determinism. Exit code 1 on any mismatch |

Notes:
- Run `backfill-archive` first. The regime needs 113 bars of warm-up (ATR 14 plus a
  100-bar ATR% window): about 19 days of 4H bars (measured on real data). EMA 200 needs
  200 bars (≈ 34 days of 4H); until then it is simply absent from the output.
- `--at` must carry a UTC offset, e.g. `2026-12-20T12:00:00+00:00`.
- Analysis parameters are in `[quant]` / `[regime]`. They are unvalidated (D-033); change
  them only with a DECISION_LOG entry.

## BTC influence CLI (Phase 4)
`python -m btcbot.btc_influence --db PATH <command>` reads stored candles and prints JSON.
It needs BTCUSDT on 5M / 15M / 1H / 4H, and 1H for the target and ETHUSDT.

| Command | What it does |
|---|---|
| `assess [--symbol ETHUSDT] [--direction LONG] [--at ISO-8601]` | One assessment with score, stance, evidence, unavailable inputs and reasons |
| `scan [--symbol] [--hours 168] [--step-minutes 60]` | Count of stances per direction over a period |
| `shocks [--limit 20]` | BTC shock triggers in the stored 5M history |
| `verify [--symbol] [--hours 336] [--points 20]` | Lookahead check of the assessments. Exit code 1 on any mismatch |

`UNAVAILABLE` usually means too little history (about 19 days of 4H bars are needed), a
missing timeframe, or a gap within the last 24 hours of 5M bars. The reasons say which.

## Microstructure CLI (Phase 5)
`python -m btcbot.microstructure <command>`. Public data only; prints JSON.

| Command | What it does |
|---|---|
| `live [--symbols BTCUSDT] [--seconds 90] [--notional 2000] [--record FILE] [--force-reconnect-after N] [--db PATH]` | Follows order book, trades and liquidations, assesses every second, and compares the best prices with the ticker stream. With `--record` it stores the raw messages and then checks that a replay gives the same assessments (`replay_mismatches` must be 0) |
| `replay --file FILE [--symbols] [--notional] [--at ISO-8601] [--step 1]` | Assessments from a recording, at one moment or over the whole file |

Notes:
- **Warm-up:** 60 s of uninterrupted book and trades before any state, 300 s before CVD,
  acceleration, exhaustion, liquidation spikes and entry confirmation. Every reconnect or
  lost message starts this again. The reasons say what is missing.
- `--notional` defaults to the largest position the risk limits allow (2,000 USDT).
- `--record` never overwrites a file. Measured size: about 1.5 MB per minute for six
  symbols in an active market (≈ 2 GB per day). Nothing rotates or deletes recordings.
- `book_desyncs` above 0 means messages were lost; the service resubscribed by itself. A
  steadily rising number points to a network problem, or to Bybit changing the update-id
  rule (D-041).
- `best_price_vs_ticker_stream` normally shows some `differs`: the two streams are not
  stamped alike.

## Event CLI (Phase 6)
`python -m btcbot.events --db PATH <command>`. Public sources only; prints JSON.

| Command | What it does |
|---|---|
| `poll` | Reads every enabled source that is due, once. Exit code 1 if one failed |
| `sources` | Health of the enabled sources |
| `agenda [--from YYYY-MM-DD] [--days 7]` | Scheduled events per Brussels calendar day |
| `assess [--symbol BTCUSDT] [--at ISO-8601]` | Event risk, restriction, next block and unknowns |

Notes:
- Run `poll` every 10 minutes, for example with cron; it reads only what is due. Without a
  successful news reading for an hour, `assess` returns `entries_allowed: false`.
- **Every autumn:** OMB publishes the schedule for the next year. Transcribe its five rows into
  `events/adapters.py` as a second `OmbSchedule` with the SHA-256 of the document, and enable it.
- "The official schedule has changed" means the document must be read again: compare the dates,
  then update them together with the hash.
- "Unknown meeting date" or "no single time": the page has a new form. Read the page itself.
- A source that refuses (401 / 403 / 451) is left alone for a day; 429 waits as long as asked.
  Both survive a restart. Do not work around a refusal.
- An unreadable entry makes a whole calendar count as failed, on purpose.

## Committee CLI (Phase 7)
`python -m btcbot.committee --db PATH <command>`. Prints JSON.

| Command | What it does | Cost |
|---|---|---|
| `snapshot [--symbol S] [--at T] [--save FILE]` | What the agents would see, and what blocks a trade | none |
| `decide [--symbol S] [--at T] [--file FILE] [--research]` | One meeting. Stored data has no live order book, so this needs `--research` and never gives a trade | part of the subscription limit |
| `check` | Whether the AI can be used on this computer; asks it nothing | none |
| `spend` | Used and left this UTC month, and how it is billed | none |
| `show [ID]` | A stored decision with usage and problems (default: the newest) | none |
| `verify [ID]` | Runs a stored decision again from the record; exit code 1 if it differs | none |

**The login (default, `provider = "claude-code"`).** The committee uses Claude Code with your own
Claude subscription (D-070). You log in once, in the browser; the bot never sees the login.
Without it there is no committee and no trade; everything else works.
- **Leave usage credits off** (Claude: Settings > Usage). With credits on, Claude continues at a
  price per use once the limit is reached. The bot stops at 80% of the limit and at the first
  report of paid extra usage, but switching it off is the only certain lock.
- The limits per five hours and per week are shared with your own use of Claude.
- Use it only for yourself and never share the login or a token made with `claude setup-token`.

**Check with the real model.** On a Mac, in Terminal, with the bot installed in `~/BTCBOT38`.
Close Terminal and open it again after installing Claude Code.
```bash
curl -fsSL https://claude.ai/install.sh | bash
claude auth login
```
Choose the account with the subscription. Then:
```bash
cd ~/BTCBOT38
uv run python -m btcbot.committee --db data/real-model.sqlite check
uv run python -m tests.real_model --db data/real-model.sqlite > data/real-model.json
```
`check` must say `"ready": true`. The second command holds all four rounds of a meeting on a stored
real situation, also after a veto, and one supervisor review of an invented trade. It takes a few
minutes and ends with `PASSED` or `NOT PASSED`. Nothing can lead to a trade, and the running bot is
not touched: this is a separate database. The result does not contain the login. The same situation
can be asked again after `min_minutes_between_decisions`, or with a new `--db` file.

One normal meeting: `decide --research --file tests/fixtures/committee/ethusdt_2026-12-21T0000Z.json`.
It ends after the first round when an agent uses its veto. Look at `usage` (`status`, `problems`,
tokens) and `subscription_used`.

**With an API key instead** (`provider = "anthropic"`, billed per use): create a key in the Claude
Console and set `BTCBOT_ANTHROPIC_API_KEY` in the environment of the process, for example with
`read -rs BTCBOT_ANTHROPIC_API_KEY && export BTCBOT_ANTHROPIC_API_KEY`. Never put it in a file of
this repository, a log or a chat. Also set a monthly spend limit of 20 USD in the Console.

**The budget** is 20 USD per UTC calendar month (`monthly_budget_usd`); a higher value is refused.
With the subscription it is not money but the value of the questions at list price. The ledger is
in the database: a new or second database starts at zero.

**Another model:** set `model`, or one agent under `[committee.ai.role_models]`, and add its
prices. Prices are not read automatically: compare them with the provider's price page when it
changes them.

## Tournament CLI (Phase 8)
`python -m btcbot.tournament --db PATH <command>`. Prints JSON. Nothing here places an order.

| Command | What it does |
|---|---|
| `strategies` | The strategies, where they may operate, their status and passed stages |
| `signals [--symbol S] [--at T]` | What each strategy says about one moment, with the reasons, and which signals may go to the committee |
| `replay [--symbols …] [--start T] [--end T] [--jobs N]` | All strategies on stored candles, with journals and ablation. Stores the run |
| `leaderboard [--run ID]` | A stored result (default: the newest) |
| `journal STRATEGY [--run ID]` | The trades of one strategy |
| `approve STRATEGY VERSION --by NAME` | Approve by hand after all 8 stages. Asks to type the version again. Needs evidence from the backtest and from paper trading |

- `replay` needs candles of BTCUSDT and of each coin: run `backfill-archive` first. The first 19
  days only warm up the indicators. Three coins over 60 days take about half a minute.
- "none: not enough trades" is not an error: below 100 trades there is no ranking.
- After changing a setting in `[strategies]`, `[pullback]`, `[costs]` or an analysis section, raise
  the `version` of every strategy it affects. The register refuses other parameters under an old
  version number.
- "not reproducible" means that the same inputs gave another result. Do not delete the stored run;
  find the cause first.

## Paper account CLI (Phase 9)
`python -m btcbot.execution [--db PATH] <command>`. Prints JSON. Simulated money only.

| Command | What it does |
|---|---|
| `open` | Opens the simulated account with the configured balance, once per database |
| `status` | Balance, equity, margin, trading day, lock, positions and pending entries |
| `history ID` | Every state change of one trade, with time, actor and reason |

- There is no command to reset an account, unlock a day or change a position. For a new start use a new
  database file; the old one stays as it was.
- After a crash or restart nothing has to be done: the engine continues from the database.
- "the account was changed by another process": two programs use the same account. Stop one of them.
- "every trade refused: the contract specifications are unknown" means that Bybit's REST service did not
  answer yet: run `python -m btcbot.data --db data/btcbot.sqlite discover`.

## Backtest CLI (Phase 10)
`python -m btcbot.backtest --db PATH [--jobs 3] <command>`. Prints JSON; progress goes to the error output.
Reads stored candles only.

| Command | What it does |
|---|---|
| `audit --symbols … --start T --end T` | Bars, gaps, sources and funding rates per coin |
| `run --symbols … --start T --end T [--cache DIR] [--out DIR]` | The complete study: signals, 59 accounts, verdicts, report. The last 180 days before `--end` stay closed |
| `leakage --symbols … --start T --end T [--moments 12]` | Calculates decisions and trades again without later candles. Exit code 1 if anything changes |
| `holdout STRATEGY [--run ID]` | The final test, once per version. Refuses until every other stage has passed |
| `record [--run ID]` | Hands PASS and FAIL to the strategy register. **One FAIL rejects that version for good** |
| `report [--run ID] [--out DIR]` | Writes the HTML page and CSV files again |

Preparing five years of history (per coin; BTCUSDT is always needed):
```bash
DB=data/history.sqlite
uv run python -m btcbot.data --db $DB backfill-monthly --symbol BTCUSDT --start 2022-01 --end 2025-01
uv run python -m btcbot.data --db $DB backfill-archive --symbol BTCUSDT --days 123 --end 2024-04-01
uv run python -m btcbot.data --db $DB backfill-archive --symbol BTCUSDT --days 690 --end 2026-12-20
uv run python -m btcbot.data --db $DB backfill-funding --symbol BTCUSDT --days 1800   # only where REST works
uv run python -m btcbot.backtest --db $DB run --symbols BTCUSDT ETHUSDT SOLUSDT XRPUSDT \
  --start 2022-03-15T00:00:00Z --end 2026-12-21T00:00:00Z --cache data/signals
```
- The trade files of 800 days take 15 to 30 minutes per coin and tens of GB of traffic. Nothing of it is kept but candles.
- The first day of `run` needs 60 days of candles before it.
- With `--cache` a stopped run continues with the parts that were ready. Changed code, settings or data
  never use an old part.
- A report is a single file without links to the internet. `data/` is not in git.
- "is stored with another result": the same inputs gave another answer. Find the cause before anything else.

## Memory CLI (Phase 11)
`python -m btcbot.memory --db PATH <command>`. Prints JSON. Records and results are never changed.

| Command | What it does |
|---|---|
| `collect` | Remembers the decisions of the paper account and what became of them. Safe to repeat |
| `study [--run ID] [--cache DIR]` | Remembers the decisions of a stored backtest. Refuses if the trades do not come out identical |
| `report [--strategy S] [--version V] [--at T]` | Good decisions and good results apart, refused trades, alternatives, calibration, as known at `T` |
| `similar RECORD` | Comparable earlier setups, as known at that decision |
| `show RECORD` | One decision with everything it was based on |

## Challenger CLI (Phase 11)
`python -m btcbot.challenger --db PATH <command>`.

| Command | What it does |
|---|---|
| `ideas [--run ID]` | Weaknesses in a stored backtest and proposals. Run `memory study` first to include alternatives |
| `propose FILE` | Stores a proposal of a person: JSON with `author`, `strategy_id`, `base_version`, `kind`, `hypothesis`, `evidence`, and `changes` or `exclude` |
| `test PROPOSAL [--cache DIR] [--jobs 3]` | The complete validation as a new version. **Counts as an attempt, also when stopped** |
| `final EXPERIMENT` | The final test, once, only after every other stage passed |
| `list` | All proposals and experiments, also the failed ones |

Example of a proposal:
```json
{"author": "owner", "strategy_id": "trend", "base_version": "1.0.0", "kind": "PARAMETER",
 "hypothesis": "A longer look back finds pullbacks that started earlier, at a better price.",
 "evidence": ["see TEST_REPORT.md, Phase 10"], "changes": {"trend.touch_bars": 6}}
```
Using a version that passed: put its settings and version number in `config/default.toml`, let it pass paper
trading, and approve it with `python -m btcbot.tournament approve`. A change in `[strategies.common]`
changes every strategy; those versions then lose their validity until they are tested again too.
