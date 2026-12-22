# CERTIFICATION REPORT

Final report of Phase 13, 2026-12-22, version 0.13.0.

**Conclusion.** The platform works as one system on simulated money, and its risk rules hold under attack. **No
strategy has shown an advantage: the two with enough trades lose money after costs, and the other two have too few
trades to judge.** So the system answers NO TRADE, and that is the correct answer on this evidence. No paper trade has
been made on live data. Nothing here suggests that it will earn money.

## 1. Four different claims
Technical completion says nothing about profit. This table keeps the four apart.

| | Technically implemented | Functionally tested | Statistically validated | Observed in paper trading |
|---|---|---|---|---|
| Market data, order book, news | Yes | Yes, and on live streams | Not applicable | Data only: runs of minutes |
| Analysis, regime, BTC influence | Yes | Yes, and on real candles | **No.** The settings are unproven starting values | No |
| AI committee and supervisor | Yes | With scripted answers, and every kind of question once with the real model (2026-12-22, after the certification) | **No.** Their answers cannot be tested on the past | No |
| Strategies trend and breakout | Yes | Yes | **Tested and rejected** | No |
| Strategies sweep and momentum | Yes | Yes | **Undecided:** 2 and 33 trades, 100 needed | No |
| Risk Engine, account, paper engine | Yes | Yes, and recalculated independently | Not applicable | No |
| Trading loop | Yes | Yes, in an invented market from raw exchange messages to the report | Not applicable | No candidate has occurred on live data |
| Memory, challenger, dashboard, reports | Yes | Yes | One experiment: undecided | Dashboard on live data; no trades to show |

## 2. Architecture
One process writes, the dashboard only reads. The order is fixed in code and a test checks that no part imports a part
above it:

market data → analysis → regime → BTC influence → order book → news → strategies → AI committee → supervisor → Risk
Engine → paper engine → memory → reports

- The strategies come before the committee, not after it: the committee judges a candidate and cannot invent one (D-081).
- The Risk Engine decides alone about every size. No AI answer, strategy or button can pass it.
- There is no code for real orders and no place for exchange keys. A test searches for both.
- Every decision can be traced to a data snapshot, strategy and prompt version, model, settings and time.

## 3. Modules
| Module | Phase | Status | Open point |
|---|---:|---|---|
| Foundation, contracts, settings | 1 | COMPLETE | |
| Market data | 2 | COMPLETE | Bybit's REST service refuses this development environment, so those parts were tested with documented examples only |
| Analysis and regime | 3 | COMPLETE | Settings unproven |
| BTC influence | 4 | COMPLETE | BTC dominance is not used: no source chosen (D-036) |
| Order book and trade flow | 5 | COMPLETE | Settings unproven |
| News and calendars | 6 | COMPLETE | Official sources only; no exchange announcements |
| AI committee | 7 | COMPLETE | Checked with the real model on the owner's computer, after the certification |
| Strategies and tournament | 8 | COMPLETE | None approved |
| Risk, account, paper execution | 9 | COMPLETE | Needs Bybit's contract specifications for a real paper trade |
| Backtest and validation | 10 | COMPLETE | No funding rates of the past |
| Memory, supervisor, challenger | 11 | COMPLETE | Supervisor: one review by the real model, of an invented trade |
| Dashboard and reports | 12 | COMPLETE | |
| Trading loop and certification | 13 | COMPLETE | |

## 4. Test results
| Check | Result |
|---|---|
| Automated tests on Python 3.13 and 3.12 | 1790 passed on each |
| Frontend tests | 15 passed |
| ruff, mypy --strict | clean |
| Planted mistakes in the new parts | 60 planted. The first round missed 13, which led to new tests; now all 60 are found |
| Complete chain | Raw exchange messages go in; a closed trade, its record in the memory and its line in the report come out |
| Live run | Ten coins on Bybit's public stream for 5 min 45 s: 71,377 messages, no disconnect, 20 judgements, no candidate, no question to a model. New entries were blocked all the time, correctly: the test database had holes in its candles. In a separate technical check three **invented** positions were followed for 4 minutes on real trades, with one forced interruption: all 5 exits agree with the trades received. That is not a paper trading result |

### Failure injection
Each fault is caused in the running program, not in a part of it.

| Fault | What happens | Recovery |
|---|---|---|
| REST failure | Trading goes on without it. New entries stop only when contract specifications are older than 7 days | By itself |
| WebSocket interruption | A waiting entry is cancelled. An open position is kept; the missed time is judged with 5M bars, in doubt against the account | By itself |
| Missing candles | No new entry, and no question to the model | After repair |
| Database failure while deciding | No trade, and no half order | Next candidate |
| Database failure with an open position | The step is tried again until it is stored; no price is skipped | By itself |
| Invalid AI answer (nonsense, silence, invented facts) | No trade | The same setup may be asked again |
| Missing news | No new entry | When the calendars are read again |
| Unstable order book, also during the meeting | No new entry | When it is stable |
| Sudden move during the meeting | No trade if the price passed the stop or ran away | Next candidate |
| Duplicate signal | Judged once, entered at most once | Not needed |
| Restart with an open position | The position goes on; a stop that was passed while off is carried out at the price that was there | By itself |

## 5. Risk audit
Two independent checks. The first is a hostile market: random jumps, gaps and losing streaks, with an engine that asks
for a trade at every chance. The second recalculates every rule from the stored orders, fills and ledger, without using
any code of the Risk Engine or the paper engine: `python -m btcbot.reporting audit`.

| Rule | Result |
|---|---|
| At most 3 new trades a day (Brussels time) | Held |
| At most 2 positions at the same time, one per coin | Held |
| Leverage of at most 5x | Held |
| Margin of at most 20% of the equity | Held |
| Risk per trade of at most 5%, and 5 / 2.5 / 1.25 / 0% by tier | Held |
| No new trade after 15% loss in a day | Held, also when prices jump past the limit |
| No averaging down | Held: a position never grows |
| No martingale | Held: risk is always measured from the equity of that moment |
| Stop-loss never wider | Held |
| Ledger, trades and account agree | Held |
| No live trading | Held: neither code nor settings for it exist |

The audit finds planted violations of each kind. **15% is a limit for new trades, not a guarantee:** a jump past the
stops of two open positions can lose more. In the hostile market the worst day lost 30%.

## 6. Historical results
The complete process was run again with the code of this version: 2022-03-15 to 2026-06-24, BTC, ETH, SOL and XRP,
1,799,424 moments, start balance 2,000 USDT, fees and slippage included, without the AI committee.
Every result and all 1,970 stored trades are equal to those of Phase 10 (run `bt-729dbeeb1b43eddd6545`; the new one is
`bt-1a990f270dfa9d22ba50`). An independent recalculation of every trade found no difference. The run was made with build
0.12.0; the files that changed after it are not used by the study.

### Overall, drawdown, costs and sample size
R is the amount risked on a trade: −0.17 R means that a trade loses 17% of its risk on average.

| Strategy | Trades | Average result (95% interval) | Before costs | Costs | Net | Largest drawdown |
|---|---:|---|---:|---:|---:|---:|
| trend | 874 | −0.17 R (−0.26 to −0.08) | −136 | 1,396 | −1,533 USDT | 84% |
| breakout | 113 | −0.17 R (−0.38 to +0.04) | +79 | 293 | −214 USDT | 19% |
| momentum | 33 | −0.29 R (−0.76 to +0.19) | −251 | 87 | −338 USDT | 19% |
| sweep | 2 | too few | +57 | 6 | +51 USDT | 2% |
| All four on one account | 948 | −0.17 R (−0.25 to −0.08) | −149 | 1,434 | −1,583 USDT | 87% |

### Validation
| | trend | breakout | momentum, sweep |
|---|---|---|---|
| Walk-forward | Fails: −0.16 R in the test windows; 31% of them positive | Fails: −0.19 R; 41% positive | Too few trades |
| Monte Carlo (5,000 histories, costs up to twice as high) | Fails: ends with a loss in 99.5% of them; halves the account in 97.8% | Fails: ends with a loss in 95.8% | Too few trades |
| Stability | None of 12 neighbouring settings makes money | None of 10 does | Too few trades |
| Costs × 1.5 | −0.23 R | −0.27 R | Too few trades |
| Regimes | Loses in a rising trend (−0.20 R); −0.13 R in a falling one | +0.24 R in a rising trend (36 trades, interval includes zero); −0.40 R in a range | Too few trades |
| **Out of sample** | **Not run** | **Not run** | **Not run** |
| Verdict | **Rejected** | **Rejected** | **Undecided** |

The final test period, from 2026-06-24, opens once per strategy version and only after every other stage passed. No
version got that far, so there is no out-of-sample result. Opening it anyway would use it up for a strategy that has
already failed.

## 7. Paper trading results
**None.** There is no approved strategy, so no candidate, no order and no trade on live data. Any figure here would be
invented.

Recommended once a strategy is approved: **at least 60 calendar days of continuous paper trading** before a serious
evaluation, and at least 100 trades. Sixty days are not proof of profitability. With three trades a day at most,
and far fewer in practice, 100 trades can take much longer.

## 8. Unavailable data
| Data | Effect |
|---|---|
| Bybit's contract specifications (REST) | Every paper trade is refused without them; they are never guessed (D-029) |
| Funding rates of the past (REST) | Counted as missing; an unfavourable rate was tested and changes no verdict |
| Order books, trade flow and news of the past | The value of those checks is unknown |
| Answers of the AI committee on the past | Its value can only be seen in paper trading |
| BTC dominance; exchange announcements | Not used |
| Coins that disappeared | The history holds coins that are large today, which flatters results |

## 9. Remaining technical risks
- The real model has been used in three meetings on one stored situation. In other situations its answers may be slower, in another form, or too often unusable. All of those
  mean NO TRADE, so the risk is no trades, not bad ones.
- The longest live run lasted minutes. Memory use, log size and database growth over weeks are unknown.
- The committee uses a personal subscription, whose limits are shared and can change. The Docker image has no login for
  it: with an approved strategy the market process has to run outside Docker, or with an API key.
- After an interruption within a 5M bar a stop can be counted as hit although it was not. That is the careful side.
- Fills are a model. Real fills in a fast market can be worse.
- One computer, one process: while it is off, stops are not followed. On paper that is harmless.
- All details: [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).

## 10. Next steps
1. On the owner's computer: the check with the real model and the check whether Bybit's REST service answers there
   (OPERATIONS.md). This finishes Phase 7 and decides D-029.
   *Done later that day: REST answers there (D-029 closed), and the real model answered every kind of question
   (`python -m tests.real_model`, TEST_REPORT.md).*
2. Let the market process run there for a few weeks. It costs nothing, tests stability, and keeps news and
   one order-book measurement a minute, which no archive offers.
3. Look for a better strategy with the challenger: one idea at a time, as a new version, through every stage. Every
   attempt counts and demands stronger proof.
4. Only when a version passes everything and a person approves it: 60 days of paper trading.
5. Real money is not part of this system, and nothing in these results is a reason to consider it.
