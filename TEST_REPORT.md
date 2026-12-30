# TEST REPORT

## The practice account — 2026-12-30

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2224 passed on each. The first complete run had one failure: a test of the health check named database version 13; corrected and run again |
| ruff, mypy --strict, `npm test` and build | clean |
| The strict trial does not change | Its questions, decisions and both accounts are the same with and without the practice account |
| Real browser | Every number on every screen is in the API; light, dark and phone; nothing too wide |
| Real candles of four coins, 40 days | About 6 of 10 choices pass the shared checks. By lot: about one trade a day, -0.21 R per trade (RESEARCH_LOG.md) |
| Planted mistakes | 22 of 22 found, three of them after stronger tests |

**Not verified:** the answers of the real model to this question, and migration 0014 on the owner's computer.

## The dashboard on a phone — 2026-12-25

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2204 passed on each |
| ruff, mypy --strict | clean |
| Real Tailscale 1.106.8 on Linux, with a control server of its own and two devices | The dashboard opens on the other device, with live updates and in a phone browser; other names are refused; it is back by itself after a restart of Tailscale; `off` closes it |
| Planted mistakes | 16 of 16 found, the last one after a stronger test |

**Not verified:** the Tailscale app on a Mac and on a phone, and logging in at the real service.

## What the AI is waiting for — 2026-12-25

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2185 passed on each |
| ruff, mypy --strict, `npm test` and build | clean |
| Equal to the bot | At five closes, for ten strategies on two coins: a strategy that has everything according to the view is never refused for its trend or conditions, and the reverse |
| Planted mistakes | 14 of 15 found. The other one changes nothing: later candles are not read at all |
| Real browser | Every number on every screen is in the API; light, dark and phone; nothing too wide |
| Real candles of four coins | Plausible values for a 4H breakout. The strategies in that check were written by hand |

**Found on the owner's computer:** the first loading of all history from Bybit's REST stopped at XRPUSDT, 2021: one candle contradicts itself. BTCUSDT, ETHUSDT and SOLUSDT were complete,
with open interest from 2020 and 2021 on. Fixed (D-178) and tested with such candles inside a page, at its end and at the end of all pages.

**Not verified:** the loading of the other seven coins, and the view on the owner's computer with the real strategies of the AI.

## Launcher for a Mac — 2026-12-24

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2167 passed on each |
| ruff, mypy --strict | clean |
| Behaviour, with real processes, a real git repository and a real database | Restart after a crash, longer pauses, a silent process, an update, an update of texts only, a version that ends, is silent or cannot be installed (taken back with its database, two tries), an interrupted update, changed files, no connection |
| The real programs on Linux, with live prices | From the version of 23 December to that of 24 December, database 12 to 13: 26 seconds until it was called good. Then a version broken on purpose, with a new table: both programs of the good version ran again 5 seconds after it was offered, and the table was gone. No process was left after the stop |
| Tools on the owner's computer | Present: `launchctl`, `pgrep`, `cp`, git, uv, Python 3.13 |

**Not verified:** `install`, `uninstall` and the start at login on a real Mac.

## AI trial, liquidations — 2026-12-24

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2151 passed on each |
| ruff, mypy --strict, tsc, frontend tests | clean, 15 passed |
| The estimate against a slow second calculation, written position by position | The same levels and shares at three moments |
| Nothing from the future | With all later values replaced or removed, every level stays the same to the last digit. Live, with 15 days of data, equals the test with 60 days |
| Unknown is not zero | No listening, a lost message, a refused subscription, a broken connection and a sleeping computer each end the time that was heard (tests) |
| The comparison with real liquidations | Finds an estimate that is right (above 0.9), one that is noise (under 0.1), and one that only follows the size of the move (under 0.1, while the plain correlation is above 0.7). All synthetic |
| Real stream of Bybit, 100 seconds, ten coins | One real liquidation came (a short in LINKUSDT, 759 USDT) and was stored with its side and value. This also showed that a day heard for 3% said "0": under 10% it is "unknown" now |
| Planted mistakes | 26: 23 found at once. Two were missed (a window of 15 days; a cluster on the wrong side of the price) and each got a test. One changes nothing: later candles that are loaded are never used |
| Real open interest and candles of Binance (four coins, 2022 to 2026) | An estimate exists for 98% of all hours; half of the rest are the first two weeks. Seven seconds per coin for every hour of 4.5 years |
| Same data, whole design in real separate processes, **answers from a script** | One round with four strategies and five twins: 13 minutes, beside the test suites. The scripted strategies say nothing about the AI |
| Size of a question | Reading one coin over five years: 52 to 58 kB, the limit is 90 kB |
| Browser, light, dark and phone width | No error, nothing beyond the screen |

**Not verified:** open interest from the real exchange (its REST service is blocked on the development machine; tested with a stand-in and by its documentation), and any answer of the real model to the new questions. Whether the estimate agrees with real liquidations is not known.

## AI trial, second version of the design — 2026-12-23

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2121 passed on each |
| ruff, mypy --strict, tsc | clean |
| Phases of the halving cycle | A halving taken out of the list changes nothing before its date (195 weeks compared). Every moment agrees with its phase, 2017 to 2033 |
| Signals per year or in one go, and with fewer calculations on the fast candles | The same on synthetic candles; the same numbers of signals on a year of real candles |
| The newest candles | Replaced by others: every figure and verdict of the design stays the same |
| Planted mistakes | 23: 20 found at once. Three were missed (tests that ran into the newest days, a missing result on those days, asking for years before a coin existed) and each got a test |
| Real candles (four coins, 2022 to 2026), real separate processes, **answers from a script** | One round with four strategies and one twin: 8 minutes on two busy cores. Then a retry of the two trends without a strategy, with the kept one tested again (same figures): 8 minutes. The scripted strategies say nothing about the AI |
| Memory | At most 0.75 GB per process, two processes, for any number of years |
| Size of a question | Reading one coin over five years: 52 to 58 kB; seven years stay under 80 kB. The limit is 90 kB |
| Rules of the running trial on the owner's computer | The same identity as before the change: its accounts go on |
| Stop during a calculation | The processes end at once; before, the program would wait for them |
| Browser, light and dark, phone width | No error, nothing beyond the screen |

**Not verified: any answer of the real model to the new questions, and loading seven years from the real exchange** (its REST service is blocked on the development
machine; the loading was tested with a stand-in). There is no result yet, and none is claimed.

## AI trial — 2026-12-23

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2086 passed on each |
| ruff, mypy --strict, tsc | clean |
| Same signals live and in the test of a strategy | Equal for every moment compared; a candle after the moment changes nothing |
| Planted mistakes | 18: 16 found at once. Two were missed (a refused trade on the account; a strategy that speaks between its own closes) and each got a test |
| Real candles (four coins, one year), real separate processes, **answers from a script** | Six strategies tested in 160 seconds. The signals, tests, decisions and accounts were stored; a decision and both accounts take about 25 seconds on a busy machine |
| Memory | Found here: it grew with every coin, to about 5 GB with ten. Now 0.75 GB per process for a year, two processes, however many coins |
| Size of a question | Reading one coin: 61 to 67 kB. A decision with four coins: 36 kB. The limit is 90 kB |
| News sources without data | No coin was shown and the AI was not asked, as it should be |
| Paper account, proposals, strategy status | Not touched by the trial (test) |
| Browser, light, dark and phone width | Every number on the new page is in the answer of the API |

**Not verified: any answer of the real model to these questions.** The scripted answers say nothing about how well the AI writes strategies or
trades. There is no result yet, and none is claimed.

## The ATLAS score on 2H — 2026-12-23

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 2000 passed on each (43 new) |
| ruff, mypy --strict | clean |
| Score, ATR, stop and reduction against the original JavaScript | No difference on 382 synthetic candles (kept as a test) and 5,364 stored candles of eight coins |
| Planted mistakes | 21 that change something: 18 found at once, 3 missed at first (a candle not yet closed, the line of the other side, one candle too many) and each got a test |
| `atlas 1.0.0`, 2020-06 to 2021-12, real engine | **Stopped**: 327 trades, −0.07 R; two of six neighbours positive |

Not verified: the score next to the live dashboard at the same moment.

## Watching without trades — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1957 passed on each (44 new) |
| ruff, mypy --strict, tsc | clean |
| Same signals as the study: four periods of two days from 2023 to 2025, four coins, judged in 5 parts | All 122 signals of both strategies at the same moments, coins and directions. The one compared in full differs by 0.00000001 in its stop, because the average of 60 days starts at another hour |
| Planted mistakes | 18 of 18 found. One was missed at first (a result that used candles after the last judged close) and got a test |
| Live streams, 95 seconds over a 5M close, database of the development machine | Three and a third days caught up in 97 seconds; it stopped at the first missing candle. The market scan of ten coins at the same time took 27 seconds, none skipped |
| Paper account, proposals, strategy status | Compared table by table before and after: unchanged |
| Browser, light, dark and phone width | Every number shown is in the answer of the API |

Not verified: a watch of days or weeks, and the funding rates over REST (blocked on the development machine; tested with an invented
answer). There is no result yet, and none is claimed.

## Research after Phase 13 — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1913 passed on each |
| ruff, mypy --strict | clean |
| `drift 1.0.0`, complete validation | **REJECTED**: 285 trades, +0.076 R, may be chance; drawdown 48% |
| `chandelier 1.0.0`, complete validation | **REJECTED**: 286 trades, +0.161 R, 0.00 R without one trade; drawdown 64% |
| `follow 1.0.0`, complete validation | **REJECTED**: 249 trades, −0.081 R; drawdown 54% |
| `superflip 1.0.0` | Stopped after 2020-2021: 215 trades, −0.10 R |

No strategy is approved. Rules, figures and the ideas that never reached the engine: [RESEARCH_LOG.md](RESEARCH_LOG.md).

## After 0.13.0 — the owner's computer (macOS) — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1803 passed on each (13 new since 0.13.0) |
| REST, WebSocket and archive (`probe`) | all three answer |
| History over REST | ten coins, six timeframes, 300,890 candles. 19 days of BTC equal to the public archive: every price and volume |
| Specifications | 842 contracts stored, after the fix |
| Restart | 10 missing bars filled within 15 seconds, after the fix; every blocking check OK two minutes after the start |
| First meeting with Claude Haiku 5.5, stored situation of 2026-12-21 | 5 questions, 5 usable answers at the first attempt, 85,361 input and 12,942 output tokens, about 18 seconds. 28 of 29 citations passed the evidence check. Result: veto on event risk, NO TRADE. A second meeting on it gave the same outcome |
| **Every kind of question** (`python -m tests.real_model`) | **PASSED.** 15 of 15 answers of the committee usable at the first attempt, four rounds in 66 seconds; the decision was rebuilt from the record. About 323,000 input and 55,000 output tokens. The 5-hour limit of the subscription went from 3% to 5%. Result: veto, NO TRADE |
| Supervisor, one review of an invented trade | Usable answer. Verdict REJECT: the prices of the trade do not belong to the market shown, which is true |

Seen in the debate: one agent had presented 4H values as 1H; four others corrected it with verified citations. After the
debate one agent changed its opinion to SHORT; the veto stayed. This says nothing about profit.

Found there and fixed, each with a test that fails without the fix:
- One contract with a one-character name ("4USDT") hid the specifications of all contracts.
- The first repair of candles ran before it was known whether REST works.
- **A market scan could disappear without a message.** The scan of 16:00 was missing. The inputs were computed a moment
  after the time they were asked for; a message in between made the engine refuse. Found by reading the dashboard. That
  this happened at 16:00 is inferred from the code and the stored data; the error text itself was not seen.

Not verified: the model in many different situations, a paper trade on live data, a run of days or weeks.

## Phase 13 — Integration and certification (0.13.0) — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1790 passed on each (79 new) |
| Frontend tests (vitest), tsc | 15 passed, clean |
| ruff, ruff format, mypy --strict | clean |
| Planted mistakes in trading loop, following, risk audit and checks | 60 planted. The first round missed 13, which led to new tests; now all 60 are found. One more turned out to be a superfluous line, which was removed |

### The complete chain
`tests/test_whole_system.py` runs the real program on an invented market. Raw exchange messages go in through the real
parser; two coins become candidates, pass committee and supervisor (scripted answers), Risk Engine and paper engine,
and end as closed trades in the memory and in the daily report. Ledger, account, dashboard and audit agree. Every fault
of §45 is caused in that running program; the results are in CERTIFICATION_REPORT.md, section 4.

### Risk audit
Five hostile markets with the real settings, up to 600 steps each, with proposals for every coin at every chance: no
rule broken. The recalculation finds every violation that was planted.

### Real data
- The complete historical study, calculated again from the stored candles (almost two hours): every result and all 1,970 trades equal to Phase 10; an independent recalculation of every trade finds no difference
- 106 signals of the study (25 momentum, 40 trend, 40 breakout, 1 sweep) were asked again as the live scan does, 5 to 200 seconds after the close: action, prices, targets, setup and regime are the same in all 106
- Ten coins on Bybit's public stream for 5 min 45 s: 71,377 messages, no disconnect, 20 judgements, no candidate, no question to a model. New entries were blocked all the time, correctly: the test database had holes in its candles. In a separate technical check three **invented** positions were followed for 4 minutes on real trades, with one forced interruption: all 5 exits agree with the trades received. That is not a paper trading result

### Found and fixed
- **The momentum strategy could never give a signal live**, only in a replay (D-131). A part of the breakout strategy
  that is used in studies only had the same fault.
- A price that passed the stop during the meeting of the committee was still approved by the Risk Engine. The paper
  engine stopped it at the fill; now the loop does before that (D-133).
- The first trade ever was refused, because the trading day of a new account had not started.
- If the connection broke twice in a short time, prices between the two breaks were lost. One of them could have been
  at the stop.
- An open position could go 12 minutes without a price before the watchdog noticed; now 60 seconds.
- A candidate that was refused because the market had changed during the meeting was missing in the trade memory.

Not verified: a real model in the loop, a paper trade on live data, a run of days or weeks.

## Phase 12 — Dashboard, reports and operations (0.12.0) — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1711 passed on each (145 new) |
| Frontend tests (vitest), tsc | 15 passed, clean |
| ruff, ruff format, mypy --strict | clean |
| 79 planted mistakes in market process, watchdog, reports and API | all caught. The first round missed 15, which led to new tests |
| Browser check: ten screens, light, dark and 390 px wide | Every number shown is in an answer of the API; no error, nothing too wide, nothing loaded from elsewhere |

### Live runs on Bybit's public streams
| Run | Messages | Disconnects | Parse errors | Result |
|---|---:|---:|---:|---|
| 12 minutes, ten coins | 131,357 | 0 | 0 | 30 bars stored; ten coins judged after both closes, no failure |
| 200 seconds, after changes | 36,763 | 0 | 0 | Health failed at the start and recovered by itself |
| 5.5 minutes, final version | 57,601 | 0 | 0 | 10 bars stored; ten coins judged; every live check recovered. Missing history kept new entries blocked, as intended |

REST is blocked here (D-028), so contract specifications and quick repair were not available; the health page says so.

### Docker (Linux x86-64)
Image built from `Dockerfile` and started with `compose.yaml`: both containers healthy, live data on the dashboard, not
root, another host name refused. After `down` and `up` all rows were still there. The market process stopped within a
second with exit code 0, and a backup from the running container was complete. For the test only, the certificate and
proxy of this development environment were added from outside the project.

### Load
Twenty windows opening at once: 18 s before, 1.3 s after calculating one section at a time (D-123).

### Found and fixed
- A stream that fell silent stopped the storing of the last state, because the event was written inside another
  transaction: the moment when it matters most.
- The watchdog did not notice a price beyond the stop of an open position (D-125), nor a heartbeat from the future.
- A price from the future counted as current.
- Two lucky trades put a strategy above one with 874 trades in the ranking.
- A final report could be made while yesterday's candles were still on their way.
- The size of the database was rounded in the browser instead of the backend.

Not verified in that phase: running for days, other browsers than Chromium, Docker on a Mac.

## Phase 11 — Memory, supervisor and controlled learning (0.11.0) — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1566 passed on each (191 new) |
| ruff, ruff format, mypy --strict | clean |
| 129 planted mistakes in supervisor, Risk Engine, memory, alternatives, similar setups, calibration and challenger | 128 caught. The other one changes nothing: it only skips needless work. The first round missed 15 others, which led to new tests |

### The study of Phase 10 in the memory
All four strategies on their own account, 2022-03-15 to 2026-06-24, on a copy of the study database.

| Strategy | Decisions | Trades | Refused |
|---|---:|---:|---:|
| breakout 1.0.0 | 115 | 113 | 2 |
| trend 1.0.0 | 1,700 | 875 | 825 |
| sweep 1.0.0 | 2 | 2 | 0 |
| momentum 1.0.0 | 33 | 33 | 0 |

- 1,022 closed trades: identical to the stored journal, otherwise nothing is stored. One trend trade was still open.
- 16,635 results of alternatives. No result uses a price later than 2026-06-23 22:20 UTC; the final test period
  starts on the 24th and stays closed.
- The same trade followed on its own differs less than 0.02 R on average from the account, with the same sign
  in every case.
- **Similar setups:** 43 decisions asked twice, with and without all later records: 43 times the same answer.
  35 had enough comparable setups, 8 did not and gave no average.
- **What it says:** no alternative (other pullback, stop, targets, direction, or no trade) is shown to be
  better or worse for breakout or trend. Sweep and momentum have too few trades. Of the 827 refused trades, the 826 that could
  be followed would have added 27.5 R in total, 386 of them a win; that is no evidence against the limits, since
  it is not corrected for their overlap. Nothing is calibrated: no trade has a committee score yet.

### One real experiment
The rules of the challenger found that breakout earned 79 USDT before costs and lost 214 after them, and proposed
to refuse trades with costs above 0.15 R instead of 0.30 R. Tested as `breakout 1.0.1` (run
`bt-d5ec8a65bf594bd7ce01`, attempt 2, 97.5% confidence, same period, coins and limits):

| Version | Trades | Average result per trade (95% interval) | Net | Costs ×1.5 | Verdict |
|---|---:|---|---:|---:|---|
| 1.0.0 | 113 | −0.17 R (−0.38 to +0.04) | −214 USDT | | Fails |
| 1.0.1 | 27 | +0.04 R, too few trades to judge | +15 USDT | −41 USDT | **Inconclusive** |

Fewer trades lose less, but 27 trades in four years show no advantage, and with dearer costs the result is a
loss. The register has 1.0.1 as RESEARCH without evidence. Version 1.0.0, the configuration and the final test
period are untouched. The run is on a copy, not in the owner's database; the look still counts (D-115).

### Found and fixed
- The question to the supervisor's model could not be made for a real proposal (prices are decimals).
- A refusal without a reason was accepted as a record.
- A committee candidate with fewer than three targets stopped the import into the memory.
- A candidate without a single verified fact could stop the supervisor with an error; it is now NO_TRADE.
- The same weakness was reported several times under other names.

Not verified: a review by a real model, and whether supervisor, memory or challenger improve anything.

## Phase 10 — Backtesting and statistical validation (0.10.0) — 2026-12-22

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1375 passed on each (106 new) |
| ruff, ruff format, mypy --strict | clean |
| 132 planted mistakes in signals, simulation, costs, figures, statistics, verdicts, final test and data | 131 caught. The other one changes nothing: the paper engine refuses a repeated setup itself. The first round missed about 30, which led to 11 new tests and stricter existing ones |

### The full run
2022-03-15 to 2026-06-24, BTC, ETH, SOL and XRP, 1,799,424 moments, start balance 2,000 USDT, no AI committee.
Report: [results/phase10-backtest.html](results/phase10-backtest.html). Run `bt-729dbeeb1b43eddd6545`, code of
commit `cdef035`; the limits for passing were committed before it (`f88ccdb`).

| Strategy | Trades | Average result per trade (95% interval) | Before costs | Costs | Net | Largest drawdown | Verdict |
|---|---:|---|---:|---:|---:|---:|---|
| breakout 1.0.0 | 113 | −0.17 R (−0.38 to +0.04) | +79 | 293 | −214 USDT | 19% | **Fails** 5 of 6 stages |
| trend 1.0.0 | 874 | −0.17 R (−0.26 to −0.08) | −136 | 1,396 | −1,533 USDT | 85% | **Fails** 5 of 6 stages |
| sweep 1.0.0 | 2 | too few | +57 | 6 | +51 USDT | 2% | Inconclusive: too few trades |
| momentum 1.0.0 | 33 | −0.29 R (−0.76 to +0.19) | −251 | 87 | −338 USDT | 19% | Inconclusive: too few trades |
| All four on one account | 948 | −0.17 R (−0.25 to −0.08) | −149 | 1,434 | −1,583 USDT | 87% | Not approved |

**None of the four strategies shows an advantage. Two are rejected, two cannot be judged.**
- The trend strategy makes nothing even before costs. Fees and slippage turn that into a loss.
- It loses in every one of its 12 neighbouring settings, and breakout in all of its 10. Other settings of the
  same idea do not save it.
- Limit entries, dearer costs and unfavourable funding do not change any verdict.
- The final test period (from 2026-06-24) was **not opened**, for any strategy. It is still unused.
- No setting was changed after seeing this (D-105).

### Data
| | BTC | ETH | SOL | XRP |
|---|---:|---:|---:|---:|
| 5M candles from 2022-01-01 to 2026-12-20 | 522,720 | 522,720 | 522,720 | 522,720 |
| Missing | 0 | 0 | 0 | 0 |

50,794 candles exist in both sources: 50,791 are identical. The other three are the last, unfinished candle of
a file that stops halfway; the code leaves those out. Funding rates: none, REST is blocked.

### Checks on the full run
- **Independent recalculation** with a separate script without any code of the bot: 1,970 trades (948 of them on
  the shared account). Order of time, entry price, size, risk, number of positions, trades per day and account
  totals: no difference. For the 1,174 trades that closed on the stop only, moment, price, gap, fee, slippage and
  result were calculated again from the raw candles: no difference.
- **Repeated** with another number of processes and four of the 27 signal parts calculated again from nothing:
  identical to the stored run, every trade and every daily balance.
- **Leakage** on three periods: 36 moments, 18 of them with a signal: no decision changes; 38 trades: the same when later candles do not exist.
- A strategy that looks ahead on purpose is found by the same check (a test).

### Found and fixed
- Names in the report were not made safe for HTML.
- Evidence of several stages of one run could not be stored.
- The final test printed progress into its own output.
- The last candle of a monthly file can be unfinished and was stored.
- The axis of a small drawdown repeated its numbers.

Not verified: real funding rates, the value of the AI committee and of the order-flow checks (no history),
official contract specifications of the past, and coins outside these four.

## Phase 9 — Risk, account and paper execution (0.9.0) — 2026-12-21

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1269 passed on each (232 new) |
| ruff, ruff format, mypy --strict | clean |
| 169 planted mistakes in risk, account, state, execution, storage | all caught. The first round missed 24, mostly in the last check before a fill; that led to 27 more tests |

The results per acceptance criterion (§41) are in IMPLEMENTATION_PLAN.md, Phase 9. After every step in
every test the stored state is compared with the memory, the ledger with the wallet, and the fills with the
orders and positions.

Outside the test suite, on 60 days of real Bybit candles with **made-up contract specifications**:
- 35 signals, each in its own account: the same exits as the signal replay; largest difference 0.000005 R.
- One account with all limits: 19 trades, 16 refusals. A restart after every bar with activity gives the
  same database.

Found and fixed:
- An old BTC assessment was accepted; only event risk was checked for age.
- A query style that Python 3.14 will refuse.
- Two checks that could never matter were removed instead of kept untested.

Not verified: real contract specifications, live market data as input, real funding rates, a decision of
a real AI committee, and any profitability.

## Phase 8 — Strategies and tournament (0.8.0) — 2026-12-21

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 1037 passed on each (220 new) |
| ruff, ruff format, mypy --strict | clean |
| 105 planted mistakes in strategies, replay, figures, governance | 105 caught. The first round missed 20, which led to 25 more tests |

| Acceptance criterion (§40) | Tests |
|---|---|
| Identical input data | One id for all; every input changes it; frames are read-only and end at the last closed bar; a longer history changes nothing, structures included |
| Reproducible outputs | Same run twice; six kinds of changed input give another id; another result under the same id is refused; recorded values per strategy version |
| Consistent execution costs | Same signal, four strategies, same result; fees and slippage on every fill |
| Independent accounting | Alone and together gives the same journal; journals cannot be swapped when stored |
| Minimum sample size | 99 and 100 trades; per market regime too |
| Strategy isolation | A strategy that crashes every time; no shared position |
| No automatic promotion | A perfect stored record; each missing stage; a failed stage; no person; other parameters; changed or deleted records |

Also tested: each of the four strategies LONG and mirrored SHORT through the real analysis, every
condition one by one, 9 price paths in both directions, gaps, funding, and the pullback definition.

On real data (60 days of Bybit candles of BTC, ETH and SOL until 2026-12-21):
- 39 moments, 24 of them with a signal: the same signals from a history that ends there. 0 differences.
- Two replays: identical. Results are in IMPLEMENTATION_PLAN.md; they prove nothing about profit.

Found and fixed:
- The sweep rule looked for equal lows in the wrong state and could hardly ever fire.
- 31 trades counted as "enough" per regime while the same 31 were "not enough" in total. A part is
  now never conclusive while the whole is not.
- Migrations with triggers were cut in the wrong place.
- A suspicion that costs refuse many breakouts did not hold: 2 of 7 complete setups. Most breakouts
  end earlier, on volume or on the pullback.

Not verified: a signal with a real live order book (tests use a made-up one), a LONG or a sweep
signal on real candles, and any profitability.

## Phase 7 — Own Claude subscription (0.7.1) — 2026-12-21

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 817 passed on each (36 new) |
| ruff, ruff format, mypy --strict | clean |
| 30 planted mistakes in the new provider | 30 caught. The first round missed 2, which led to stricter tests |

**No AI model has answered.** The real Claude Code 2.1.354 was run against a stand-in server on
the same machine, with a made-up login. That shows what it sends and prints, not what a model says.
- A full meeting of 15 questions: what arrived at the server equals what is stored in the
  database, plus one fixed line and a version header. `verify` rebuilt the decision.
- Limit reached, temporary refusal, wrong login, refused, cut off and wrong format: each ended in
  NO_TRADE with the right reason. A reached limit is not retried.
- No process was left behind.

Found and fixed:
- `@path` in a text made Claude Code insert that file into the question, also without tools. A
  headline could have sent a file of the user to the AI. Closed in two ways (D-071).
- Claude Code added the folder, the operating system and the date to every question. Switched off.

Not verified: a real answer, real limit reports, use of a Pro limit, and anything on a Mac.

## Phase 7 — AI trading committee — 2026-12-21

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 781 passed on each |
| ruff, ruff format, mypy --strict | clean |
| Planted mistakes in the committee, ledger and contracts | 39 of 41 caught in the end. The other two were in redundant code, which was removed |

**All answers in these tests are scripted. No AI model has answered and nothing was spent.**

| Acceptance criterion (§39) | Tests |
|---|---|
| Independent execution | The five first questions contain nothing of the others and run in parallel; one identical snapshot; no tools |
| Invalid outputs | 16 kinds of bad answer in two rounds, 5 ways of not finishing, another model than ordered |
| Missing responses | Every role in every round; time-outs, provider faults, overall deadline |
| Contradictory assessments | A SHORT 95 lowers a LONG; both views and every change are kept |
| Risk veto | First and second round; nobody is asked afterwards; needs a reason |
| Head Trader restrictions | Unknown strategy, forbidden or mismatched direction, extra fields; alone he reaches 15 points |
| Deterministic inputs | Same data gives the same id; later candles change nothing; every missing input blocks |
| Reconstruction | Five kinds of decision rebuilt from the record; five kinds of tampering noticed |

Also tested: budget (spent, unsettled, parallel requests, new month), limits per day and symbol,
and the Claude adapter against simulated HTTP answers, including that no personal or project
name is sent.

On real data (60 days of Bybit candles until 2026-12-21, ETHUSDT):
- The snapshot is about 28 kB. BTC, ETH and SOL at another moment: 28 to 29 kB.
- A full meeting with long scripted answers sends 706 kB in 15 questions, the longest 65 kB of
  90 kB allowed. It can cost at most 0.16 USD without retries.

Found and fixed:
- With talkative agents the last question came to 76 of 90 kB, before order book and news were
  added. Beyond the limit, fourteen paid questions would have been wasted. The Head Trader now
  gets the first round as conclusions only.
- The SDK sends the key as `Authorization: Bearer`, not as `x-api-key`.
- In a rehearsal with a deliberately wrong key, the real service refused all five requests (HTTP
  401) without cost, and the key was in neither the output nor the database. It also showed that
  `verify` reported a false difference: failures were listed in order of arrival. Fixed, with a
  test that fails on the old code.
- The written steps failed in a clean copy because the folder `data` did not exist. Fixed.

Not verified: any answer of a real model, real token use, cost and duration (needs a key).

## Phase 6b — Official event sources — 2026-12-21

| Check | Result |
|---|---|
| `pytest` on Python 3.13 and 3.12 | 610 passed on each |
| ruff, ruff format, mypy --strict | clean |
| 28 planted mistakes in the adapters and the coverage rule | 28 caught. The first round missed 5 of 25, which led to new tests |

Live, 2026-12-21 21:26 UTC, all ten sources in under 2 s:
- 430 items read, none rejected. A second run straight after it sent no request.
- OMB against BEA: GDP and PCE agree on all 24 dates of 2027. All 60 transcribed dates equal the
  text extracted from the document. CPI, PPI and jobs dates of 2027 have no second source yet.
- 2026-12-23 14:30 Brussels (GDP and PCE), computed with the live data: CAUTION from 10:30,
  entries blocked at 14:01, 14:30 and 14:44, allowed again at 15:01, no restriction at 16:31.
- Without network: ten failures logged, BLOCK_NEW_ENTRIES, and no repeated requests on restart.

Found and fixed while verifying:
- The FOMC page lists 26–27 October 2027 like any other meeting, but the Fed release of
  2026-11-12 says it brings no policy decision. The adapter would have invented one (D-059).
- After three days without any reading entries were still allowed (D-056).
- Two releases in one calendar cell were read as one.

Not tested on recorded responses: ECB, Bank of England, Bank of Japan and Bitcoin Core (D-061).

## Phase 6a — Event engine (no source connected) — 2026-12-21

### Automated checks
| Check | Result |
|---|---|
| Tests, Py 3.13.18 and 3.12.3 | **566 passed**, 0 failed |
| ruff check / format | clean (108 files) |
| mypy --strict | clean (96 files) |

### New tests (134, `test_events.py`)
Timestamps; duplicates, revisions and contradicting titles; origins and verification; block
windows to the minute; Brussels times in the weeks when US and EU clocks differ, and the
25-hour day; stale and republished news; source health, refusal, rate limit, back-off,
restart, redirects; social media; critical events and release; venue outage; no direction
(contracts, code scan, good and bad news give the same result); truncation; reactions;
RSS, Atom and iCalendar; configuration and CLI. All reports in these tests are synthetic.

### Checks on real data (outside the test suite)
| Check | Result |
|---|---|
| Real files from the source research: 9 RSS feeds, 957 items; BEA calendar, 170 entries | all read, 0 rejected, 0 unreadable |
| Market reaction around 5 real release times (FOMC 2×, jobs, CPI, PPI) on BTC and ETH, stored 5M candles | equal to a separate recomputation (1e-9), and unchanged when later candles are removed |
| 24 planted mistakes in the code | 22 caught. One led to a new test. The other changes nothing: a second check covers it |
| Speed | 8,000 reports, one assessment round: 2.1 s (12.1 s before indexing by time) |

### Defects found and fixed before commit
1. **False critical alarms.** Harmless posts on real project blogs were CRITICAL because the
   summary said "exploit". That would have stopped all trading (D-055).
2. Grouping reports took quadratic time.

### Not verified
- **No live source.** Polling, failures and recovery were tested with simulated responses only.
- Reaction times are official release times; no adapter supplied them.
- Whether the similarity thresholds group real news well: no real news set was collected.
- Whether the score or the windows improve results.


## Phase 5 — Microstructure and liquidity intelligence — 2026-12-21

### Automated checks
| Check | Result |
|---|---|
| Tests, Py 3.13.18 and 3.12.3 | **432 passed**, 0 failed |
| ruff check / format | clean (94 files) |
| mypy --strict | clean (82 files) |

### New tests (90)
| File | Tests | Covers |
|---|---:|---|
| `test_microstructure.py` | 86 | every book integrity rule; service reset; **real recorded book** vs the independent best-price topic at the same `seq`; loss of each single real message detected; gap → resubscribe → recovery; malformed / out-of-order messages; spread, depth, imbalance, slippage, CVD, ratios, acceleration, trade sizes and liquidity turnover **by hand**; cost never falls with size; each execution limit; size beyond the visible book; real CVD vs an independent sum; window coverage; exhaustion; wall fates, refill, migration, leaving the visible range; suspicious vs re-quoting; pressure states; depth collapse and spread blow-out → unstable → rejected; stale, delayed, silent and quiet streams; liquidation spike; candle evidence point-in-time; confirmation score by hand, both directions, pullback rules, missing inputs; **missing history** before / inside / after a recording; **truncation**; damaged files; CLI; no route from candles to books |
| `test_btc_influence.py` (+3) | 35 | live factors add a shock and never remove one; one factor is not enough; missing, old, future or wrong-symbol input |
| `test_ingest_live.py` (+1) | 19 | a silent liquidation stream does not block entries |

### Live verification (public Bybit WebSocket)
| Check | Result |
|---|---|
| Book vs independent topics at the same `seq` (ETHUSDT) | top 50 of the 200-level book equals the 50-level book **395 / 395**; best prices and sizes equal `orderbook.1` **145 / 145** |
| Continuity | 43,782 order-book messages over five runs: 0 desyncs, 0 parse errors |
| 8-minute run, 6 symbols | 60,583 recorded messages; 2,694 assessments, **0 replay mismatches** |
| Forced disconnect, 200 s and 190 s runs | `DATA_UNAVAILABLE` until the warm-up was complete again, then normal states; 965 assessments, 0 replay mismatches |
| Recomputation from the raw file by separate code | spread, depth, imbalance, slippage both sides, CVD, ratio, acceleration, delta and price move at 21 moments on BTC, LTC and HYPE: largest relative error 6e-11 (rounding) |
| Lookahead on real data | ETHUSDT, later messages removed: **0 mismatches in 5** |
| Liquidations | HYPEUSDT 5-minute total equals a separate connection (5,386.42 USDT) |
| Ticker stream | best prices equal in 93% of comparisons in the 8-minute run; the rest is timing between two streams |

How often things happened in the 8-minute run (a description, **not evidence of value**):
LIQUIDITY_UNSTABLE 0% (BTC, SOL, LTC), 2% (SUI), 6–7% (ETH), 16% (HYPE) of the seconds.

### Defects found and fixed before commit
1. **"Suspicious" was always on** for BTCUSDT: re-quoted orders counted as cancellations (D-044).
2. **Confirmation in both directions.** With identical, assumed candle evidence on the 8-minute
   recording, LONG was confirmed 854 times and SHORT 629 times. Pressure must now lean in the
   trade direction; no moment confirms both any more (D-046).
3. **Depth share** against the top 20 levels rejected orders that cost about 1 bps (D-043).
4. A migration within one 0.5 s sample was missed; found while reviewing the first version.
5. The average price on a single level carried a 1e-24 rounding error.

### Not verified
- **Lost messages in live operation:** none occurred. Gap recovery is proven by removing real
  messages and with synthetic gaps; live, only a forced disconnect was tested.
- **Slippage against real fills:** impossible in a paper-only system.
- **A real liquidation spike** did not occur; the rule is tested with synthetic events.
- **Entry confirmation with real candles and real order flow together** (KNOWN_LIMITATIONS.md).
- Whether any signal has predictive value.

## Phase 4 — BTC market influence engine — 2026-12-21

### Automated checks
| Check | Result |
|---|---|
| Tests, Py 3.13.18 and 3.12.3 | **342 passed**, 0 failed; 3 runs on each |
| ruff check / format | clean (82 files) |
| mypy --strict | clean (70 files) |

### New tests (38)
| File | Tests | Covers |
|---|---:|---|
| `test_btc_influence.py` | 32 | synchronised joins with bars missing in either series, time-bounded windows, later-starting series; correlation and beta vs Python's `statistics`; zero variance; minimum sample; relative strength and ETH/BTC vs manual values; calm data, spike, cooldown, direction, two-factor shocks, lookback; score formula, stance, confirmation and rejection rules over all four symbols; fail-safe coupling; context does not move the score; missing / stale / unwarmed / gapped BTC data; shock in context; no import of money modules; **lookahead truncation**; CLI |
| `test_contracts_analysis.py` (+2) | 14 | UNAVAILABLE needs confirmation; rejection only when adverse; no approval / size / leverage field |
| `test_config.py` (+4) | 41 | weights sum to 1, sample size vs window, threshold order |

### Real-data verification (60 days of Bybit archive: BTCUSDT, ETHUSDT, SOLUSDT)
| Check | Result |
|---|---|
| Data | ETHUSDT and SOLUSDT backfilled 2026-10-22 to 2026-12-20: 60/60 days ok each |
| Lookahead | BTCUSDT and ETHUSDT assessments at 41 times over 30 days, both directions: **0 mismatches in 164** |
| Correlation, beta, relative strength | Recomputed from raw database rows with Python's `statistics`: **exact match**. ETHUSDT ρ 0.885, β 1.053; SOLUSDT ρ 0.840, β 0.905 (168 samples each) |
| Shocks | 16,989 evaluable 5M bars: 205 trigger bars in 85 episodes; active 4.5% of the time |
| Stances, ETHUSDT, 1,001 hourly points, LONG | SUPPORTIVE 133, NEUTRAL 291, OPPOSING 523 (430 with rejection), HIGH_RISK 42 (25 with rejection), UNAVAILABLE 12 (warm-up) |

These numbers describe the rules' behaviour. **They say nothing about profitability.**

### Defects found and fixed before commit
1. A config edit removed the `[reporting]` header; the config tests caught it.
2. `shocks --limit 0` printed every event, and a database without BTC 5M data crashed with
   a `KeyError`. Both fixed and tested.
3. The first synthetic market only trended up, so the rule test never saw NEUTRAL. The
   market now rises, moves sideways and falls, and the test asserts that every stance occurs.

### Not verified
- No live run: the engine was only run on stored candles.
- No integration with consumers: they do not exist yet.

## Phase 3 — Quant analysis and market structure — 2026-12-21

### Automated checks
| Check | Command | Result |
|---|---|---|
| Unit + guard tests (Py 3.13.18) | `uv run pytest -q` | **304 passed**, 0 failed (≈3.5 s); 3 runs, identical |
| Unit + guard tests (Py 3.12.3) | `uv run --python 3.12 --isolated pytest -q` | **304 passed**; 3 runs, identical |
| Lint / format | `uv run ruff check .` / `uv run ruff format --check .` | clean (74 files) |
| Types | `uv run mypy` (strict; src + tests + scripts) | clean (62 files) |
| Layering | `tests/test_architecture.py` | clean. It caught the analysis CLI in `quant` importing `regime`; the CLI moved to `btcbot.regime` |

### New tests (89)
| File | Tests | Covers |
|---|---:|---|
| `test_quant_indicators.py` | 22 | SMA/EMA/RSI/ATR/MACD/Bollinger/momentum/volatility/relative volume/volume acceleration/body ratio vs **independent plain-Python references**; exact warm-up NaN counts per indicator; empty / short input, n = 1, invalid periods, NaN input rejected; flat prices (RSI 50, ATR 0, %b undefined); zero volume (VWAP, relative volume and acceleration undefined, never ∞); volatility spike (exact Wilder update); VWAP anchor, reset and fail-closed partial day; series validation; **gap splits the series and restarts warm-up**; prefix invariance; determinism |
| `test_quant_structure.py` | 58 | swing confirmed only after R closed bars (`confirmed_at` exact); equal-high plateau; swings vs **brute force** (3 parameter sets, gapped series); label rule; BOS → CHoCH → BOS sequence with protected-swing invalidation; exhaustion vs rule; S/R rule; consolidation → breakout → invalidation; previous-day H/L; intraday H/L; FVG scenario and vs brute force; displacement vs brute force; BSL + sweep (stop run); equal highs + pool; order block needs displacement; premium/discount midpoint; flat prices → no structure; **gap invalidates everything active and the next segment equals a standalone analysis**; **lookahead truncation** at 26 cut-offs (day boundaries, gap edges) incl. `MarketStructure` and regime, plus dense truncation on 3 more walks; determinism; regime warm-up, bull/bear, flat (mid-rank), high volatility + expansion; warm-up length = 113 bars |
| `test_contracts_analysis.py` (+3) | 12 | `StructureEvent` / `StructureZone` validators, `as_of`, `valid_at`; `MarketStructure` rejects a future invalidation |
| `test_config.py` (+6) | 37 | contradictory `[quant]` / `[regime]` values rejected (EMA order, MACD order, swing window, body ratio, percentile order, contraction ratio) |

### Real-data verification (BTCUSDT, 60 days of Bybit archive)
Data: `backfill-archive --symbol BTCUSDT --days 60 --end 2026-12-20` → 2026-10-22 to
2026-12-20, every day complete (0 skipped bars, 0 conflicts).

| Check | Method | Result |
|---|---|---|
| Lookahead (truncation) | `python -m btcbot.regime verify --timeframe TF --points 60` for D, 240, 60, 30, 15, 5 (60–17,280 bars) | **0 mismatches** at 60–61 cut-offs per timeframe; deterministic |
| Lookahead across gaps | DB copy with 16 real 5M bars (1, 3 and 12 in a row) and one 1H bar deleted | 5M: 4 segments, 85 cut-offs, **0 mismatches**; 1H: 2 segments, 87 cut-offs, **0 mismatches** |
| Gap reset on real data | every zone/level detected before a gap is invalidated by the first bar after it | **0 survivors**; RSI undefined for 14 bars after each gap |
| Indicators vs references on real data | SMA 20, EMA 50/200, RSI 14, ATR 14 vs the plain-Python references (4H, 1H, 5M) | **all agree** (relative tolerance 1e-9) |
| Regime warm-up | first regime on real 4H | bar 113 (≈ 19 days), as documented |
| Speed | full analysis | 5M 17,280 bars ≈ 2.5 s; 4H 360 bars 0.02 s |
| Sample output | `analyse --timeframe 240` at 2026-12-21 00:00 UTC | trend BULLISH (HH/HL swings), regime RANGE + LOW_VOLATILITY with the reason "EMA fast vs slow −122.85, momentum −0.0173". This is a description of state, **not** a forecast or a signal |

### Defects found during Phase 3 (fixed before commit)
1. **Quadratic runtime.** Every bar re-checked every zone ever detected, including
   invalidated ones: 5M took 14.2 s for 17,280 bars (1.7 s for 5,760). Active subsets are now
   tracked separately: 2.5 s, with identical results (truncation re-verified).
2. **Closure bug (B023).** Order-block invalidation lambdas captured a loop variable, so two
   breaks in one bar would have shared one invalidation level. Fixed with bound factories.
3. **Flat-market volatility label.** With a "≤" percentile, equal ATR% values ranked at
   100 and a flat market would be labelled HIGH_VOLATILITY. Now mid-rank (D-032), tested.
4. **Layering violation.** The analysis CLI was in `quant` and imported `regime`; moved
   (D-035).

Test-side corrections (the code was right, the expectation was wrong): Wilder ATR absorbs
a spike at 1/n weight; the S/R zone width bound is 2× tolerance; box and gap indices in two
fixtures; a staircase with 1-bar pullbacks forms no 3-bar swings.

### Not verified
- Indicator values were not compared with an external charting platform. Only our own
  independent references were used.
- Real data covers BTCUSDT only. Other symbols use the same code path but were not run.
- **No predictive value is claimed or measured.** That belongs to Phases 8–10.

## Phase 2 — Market data engine — 2026-12-21

### Automated checks
| Check | Command | Result |
|---|---|---|
| Unit + guard tests (Py 3.13.18) | `uv run pytest -q` | **215 passed**, 0 failed, 0 warnings (≈1.6 s) |
| Unit + guard tests (Py 3.12.3) | `uv run --python 3.12 --isolated pytest -q` | **215 passed** |
| Lint / format | `uv run ruff check .` / `uv run ruff format --check .` | clean (61 files) |
| Types | `uv run mypy` (strict; src + tests + scripts) | clean (49 files) |

Network is never used by the test suite. REST behaviour is tested with `httpx2.MockTransport`
against Bybit's **official documentation examples** and the real geo-block body
(`tests/fixtures/bybit_rest_doc_examples.json`). WS parsing is tested with **real recorded
messages** (`tests/fixtures/bybit_ws_recorded.jsonl`, recorded 2026-12-21). WS recovery is
tested with scripted fake sockets.

### New tests (95)
| File | Tests | Covers |
|---|---:|---|
| `test_bybit_parse.py` | 15 | REST klines newest-first → ascending, confirmation by server time, unsupported interval, instruments (non-linear filtered, optional min notional), funding, OI, long/short, ticker snapshot+delta, order book snapshot/delta, trades, malformed input → ParseError |
| `test_quality.py` | 8 | gap detection incl. edges, duplicates, out-of-order, stream order guard, freshness (never-received = stale, unknown kind raises) |
| `test_storage.py` | 12 | migrations (atomic, recorded, unknown version refused), candle insert/duplicate/**conflict keeps original**, unconfirmed rejected, source preference, Decimal round-trip, instruments/funding/OI/long-short idempotency, quality events |
| `test_rest_client.py` | 13 | path allow-list (private paths refused before sending), **403 geo/ban never retried**, retries for 429/5xx/10006/10016/timeouts with backoff, other retCodes raise, malformed JSON, rate limiter, pagination (klines/funding backwards, OI/instruments cursor) |
| `test_ws_client.py` | 11 | private URL refused, batch subscribe, subscribe failure → CRITICAL event, receive timeout → reconnect + resubscribe, server close, connect failures back off, **backoff resets after a healthy connection**, forced reconnect, ping, **prompt stop**, **dead connection whose close never returns cannot hang reconnection** |
| `test_archive_resample.py` | 12 | ms timestamps without float, **Bybit kline convention** (open = previous close, H/L include it, empty window = flat zero-volume bar), tie order, no carry-in → leading bars skipped, bad rows rejected, format change fails loudly, gzip streaming/errors, exact resampling, partially covered and **incomplete windows skipped** |
| `test_ingest_live.py` | 18 | ingest events, gap vs last stored bar, older backfill not a gap, missing ranges, REST gap recovery, archive backfill (missing day, **carry-in across days / from store / from previous file**, idempotent re-run), metadata change, live routing with recorded messages, confirmed-only persistence, out-of-order/malformed dropped, reconnect clears snapshot state and **resets message ordering**, missing snapshot → one resubscription, REST failure → quality event, CLI records an access block |
| `test_config.py` (+6) | 31 | `[data]` URLs restricted to Bybit public hosts/paths |

### Live verification against real Bybit (this environment)
| Check | Method | Result |
|---|---|---|
| Reachability | `python -m btcbot.data probe` | WS **OK**; archive **OK**; REST **403 geo-block**, classified `geo_block` |
| Live market updates | `live --symbols BTCUSDT,ETHUSDT,SOLUSDT --seconds 150` (final code) | 29,411 messages (tickers 4,315, klines 401, order book 20,606, trades 4,089); **0 parse errors, 0 out-of-order, 0 resyncs**; entries never blocked |
| WS recovery | same run, forced disconnect at 60 s | reconnected + resubscribed (connects 2, disconnects 1); data resumed; DISCONNECT and RECONNECT events recorded; ticker/book/ordering state reset |
| Confirmed bar persistence | `live` run across a 5M boundary (final code) | 3 confirmed `bybit.ws` bars stored (BTCUSDT, ETHUSDT, SOLUSDT at the same open time); forming bars not stored; 0 parse errors |
| Reconnect stress | 6 symbols, forced disconnect every 15 s for 100 s (final code) | 6 disconnects → 6 reconnects, 29,266 messages, **0 parse errors, 0 out-of-order**, all 6 tickers live, entries blocked 2 s in total |
| Stale data | live run with the first connection frozen after 20 s (real data, harness wraps the socket; final code) | t=0.5 s fail-closed (nothing received); 1.5 s fresh; **30.1 s order book stale (10 s limit) → entries blocked**, CRITICAL STALE events; 50.0 s receive timeout → DISCONNECT; 56.0 s reconnected; 56.6 s fresh → entries allowed |
| Archive backfill | `backfill-archive --symbol BTCUSDT --days 9 --end 2026-12-20` (fresh DB) | 31.1 M trades in 176 s; 463 bars/day (5M…D); M5 2,592/2,592, M15 864, M30 432, H1 216, H4 54, D1 9: **0 gaps, 0 issues**; every 5M open = previous close |
| Idempotency | same 2-day backfill run twice | 2nd run: inserted 0, duplicates 828, conflicts 0 |
| Revision protection | re-ingest a day over bars built by the earlier (wrong) convention | 223 `REVISION_CONFLICT` events, stored bars **kept**, 240 identical bars = duplicates |
| Archive vs Bybit klines (convention) | live trades aggregated to 1M vs confirmed `kline.1` on the same connection, 10 symbols, 10 min | **65/65 bars exact on O, H, L, C, V**, including 12 no-trade minutes (flat bars, volume 0) |
| Archive vs Bybit MT4 export | `scripts/verify_archive_vs_mt4.py` (production backfill path) | BTCUSDT 2024-11-01, ETHUSDT 2024-06-15, SOLUSDT 2023-03-10: **72/72 hours exact on all five fields** |
| REST failure handling | `discover`, `backfill-rest` | fail in ≈0.7 s (no retries), exit code 2, `ACCESS_BLOCKED` CRITICAL event recorded |

### Defects found by live verification (fixed before commit)
1. **Archive candle convention.** The first implementation used the first trade as the open
   and emitted no bar for windows without trades. The live cross-check showed close/volume
   exact but the open wrong in 13/21 bars. Bybit opens a bar at the previous close, includes
   that in high/low, and emits flat zero-volume bars. Fixed (D-019); regression tests added.
2. **Resample from incomplete windows.** A higher-timeframe bar was built even when some of its
   5M bars were missing. It now requires every sub-bar.
3. **WS reconnect could hang on close.** On a dead connection `close()` never completed, so
   recovery stalled indefinitely. Close is now bounded and drains incoming frames; regression
   test fails without the fix.
4. **Shutdown waited for close timeout.** The library pauses socket reads when its queue is
   full, so the close handshake reply could not be read. Fixed by draining during close.
5. **Misleading live output.** The CLI printed the last order-book snapshot as if it were the
   current book (it can be minutes old; deltas are not applied before Phase 5). Renamed to
   `last_book_snapshot` and printed with its age.
6. **REST blocks were not logged.** They are now recorded as `ACCESS_BLOCKED` events.
7. **Snapshot dropped after reconnect.** The per-stream order guard was not reset on reconnect.
   A new connection's snapshot can carry an older exchange timestamp than the old
   connection's last delta, so it was dropped as out-of-order and every later delta failed
   ("delta before any snapshot", 299 in a 60 s run). The guard now resets on reconnect. A
   stream that loses its snapshot anyway requests one resubscription instead of staying broken.
8. **Backoff escalated across healthy connections.** The retry counter only reset on a clean
   return, so each drop of a working connection waited longer (1, 2, 4 … 32 s); in the stress
   run the 6th reconnect never happened in time. It now resets after any connection that
   delivered data.

### Not verified live here
REST endpoints (instrument discovery, REST klines, funding / OI / long-short history, REST gap
recovery) are blocked by the geo-block. They are tested only against documented formats and
must be run live on a host where REST works (see IMPLEMENTATION_PLAN.md).

## Phase 1 baseline — 2026-12-21

Repository state before Phase 1: empty. There were no pre-existing tests and no
pre-existing failures.

| Check | Command | Result |
|---|---|---|
| Unit + guard tests (Py 3.13.18) | `uv run pytest -q` | **120 passed**, 0 failed, 0 warnings |
| Unit + guard tests (Py 3.12.3) | same, in a separate 3.12 env | **120 passed** |
| Lint | `uv run ruff check .` | clean |
| Format | `uv run ruff format --check .` | clean |
| Types | `uv run mypy` (strict, pydantic plugin; src + tests) | clean (26 files) |
| Runtime | `python -m btcbot.api` + curl | `/health` 200 paper-only; `/api/v1/config` 200 with derived values; POST → 405 |
| Runtime (negative) | start with `mode = "live"` config | process refuses to start (ConfigError on `execution.mode`) |

### Test inventory
| File | Tests | Covers |
|---|---:|---|
| `test_time.py` | 10 | naive rejection, epoch ms (sample from live Bybit message), Brussels 23h/24h/25h days, UTC→Brussels date boundary |
| `test_contracts_market.py` | 24 | OHLC invariants, grid alignment, float/NaN/naive/epoch-int rejection, no synthetic source, immutability, JSON round-trip, order-book sorting/crossing, ticker, instrument |
| `test_contracts_analysis.py` | 9 | swing confirmation, **lookahead rejection**, liquidity zones, microstructure sync rule, BTC opposition rule, news has no direction, social-media corroboration |
| `test_contracts_trading.py` | 30 | brackets LONG/SHORT, signals, risk approval invariants, **no stop widening**, **no averaging down**, orders, state table completeness/reachability, illegal transitions, **risk approval unavoidable before entry**, equity identity, committee veto/snapshot/weights, strategy approval governance, backtest accounting identities |
| `test_config.py` | 25 | spec values loaded exactly, Decimal parsing, margin-cap interaction, fingerprint, 19 invalid/contradictory configs rejected, malformed/missing file, env selection |
| `test_architecture.py` | 5 | every package registered, layering, AI cannot import money modules, acyclic imports |
| `test_paper_only.py` | 13 | no private endpoints/signing/live libs in source, live mode rejected, positions pinned to paper |
| `test_api.py` | 4 | health, config endpoint, no mutating routes, refuses to start with invalid config |

### Not tested yet (no code exists for these)
Indicators, strategies, committee, risk engine sizing, execution, trade persistence,
backtests, dashboard. They belong to Phases 3–13.
