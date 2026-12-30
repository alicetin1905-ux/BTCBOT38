import { type ReactNode, useState } from "react";
import { useSection } from "../api";
import { sentence, words } from "../format";
import type { AiTrial as Data, CoinLiquidations, PlanRow, RuleTest, TrialChoice, WrittenRule } from "../types";
import { Badge, Facts, Lines, N, Panel, Side, T, Table, Tile, Tiles, type Tone } from "../ui";
import { Span } from "./Strategies";

const WHO: Record<string, string> = { AI: "The AI decides", RULES: "Its strategies without the AI", PRACTICE: "Practice: it must choose" };
const OUTCOME: Record<string, [Tone, string]> = {
  TRADE: ["good", "Trade"], NO_TRADE: ["plain", "No trade"], REJECTED: ["warn", "Refused by the second reader"],
  FULL: ["plain", "Not asked, account full"], UNAVAILABLE: ["bad", "No answer"],
};
/** A trade that a check stopped before the entry was never made. */
const verdict = (c: TrialChoice): [Tone, string] => {
  const wanted = c.picks.filter((p) => !p.rejected);
  if (wanted.length && wanted.every((p) => p.check.startsWith("not entered"))) return ["warn", "Stopped by a check"];
  return OUTCOME[c.outcome] ?? ["plain", words(c.outcome)];
};
const by = (id: string) => id === "ai:own" ? "own judgement" : id.replace(/^ai:/, "");

export function AiTrial() {
  const from = useSection<Data>("ai-trial");
  return (
    <>
      <Panel title="AI trial" from={from} wide>{(d) => <Accounts d={d} />}</Panel>
      <Panel title="What it is waiting for" from={from} wide>{(d) => <Plan d={d} />}</Panel>
      <Panel title="What the AI decided" from={from} wide>{(d) => <Choices rows={d.decisions} caption="Every moment it was asked, newest first" />}</Panel>
      <Panel title="Practice account: always a choice" from={from} wide>{(d) => <Practice d={d} />}</Panel>
      <Panel title="Liquidations" from={from} wide>{(d) => <Liquidations d={d} />}</Panel>
      <Panel title="The strategies it wrote" from={from} wide>{(d) => d.playbook ? <Book b={d.playbook} /> : <p className="empty">None yet</p>}</Panel>
    </>
  );
}

function Accounts({ d }: { d: Data }) {
  const trades = d.accounts.flatMap((a) => a.trades.map((t) => ({ ...t, side: a.side })))
    .sort((a, b) => b.closed_at.localeCompare(a.closed_at));
  const open = d.accounts.flatMap((a) => a.open.map((p) => ({ ...p, side: a.side })));
  return (
    <>
      <p>{sentence(d.note)}.</p>
      <Tiles>
        <Tile label="Now">{d.enabled ? d.doing ? sentence(d.doing) : "Not running" : "Switched off"}</Tile>
        <Tile label="Since"><T v={d.trial?.started_at} style="full" /></Tile>
        {d.accounts.map((a) => (
          <Tile key={a.side} label={WHO[a.side] ?? a.side} note={<>started with <N v={a.start} kind="usdt" /> USDT, <T v={a.since} style="full" /></>}>
            {a.balance ? <><N v={a.balance} kind="usdt" /> USDT</> : <span className="soft">nothing calculated yet</span>}
          </Tile>
        ))}
      </Tiles>
      {d.problem ? <p className="problem">{sentence(d.problem)}</p> : null}
      <Table caption="Every account since its own start" rows={d.accounts} id={(a) => a.side} empty="No account yet" columns={[
        { name: "Account", cell: (a) => WHO[a.side] ?? a.side },
        { name: "Since", cell: (a) => <T v={a.since} style="full" /> },
        { name: "Calculated until", cell: (a) => a.until ? <T v={a.until} style="full" /> : "not yet" },
        { name: "Closed trades", num: true, cell: (a) => <><N v={a.result?.trades ?? 0} kind="int" /> of {d.needed_trades}</> },
        { name: "Conclusion", cell: (a) => a.result?.enough ? "enough trades to compare" : <span className="soft">too early</span> },
        { name: "Average", num: true, cell: (a) => a.result?.trades ? <N v={a.result.expectancy_r} kind="r" sign /> : <span className="soft">no trades</span> },
        { name: "95% interval", num: true, cell: (a) => <Span low={a.result?.expectancy_low} high={a.result?.expectancy_high} /> },
        { name: "Win rate", num: true, cell: (a) => a.result?.trades ? <N v={a.result.win_rate} kind="share" /> : <span className="soft">no trades</span> },
        { name: "Drawdown", num: true, cell: (a) => a.result ? <N v={a.result.max_drawdown_pct} kind="pct" /> : <span className="soft">not yet</span> },
        { name: "Result", num: true, cell: (a) => a.result ? <N v={a.result.net_pnl} kind="usdt" sign /> : <span className="soft">not yet</span> },
      ]} />
      <h4>Open</h4>
      <Table rows={open} id={(p) => `${p.side} ${p.position_id}`} empty="Nothing open" columns={[
        { name: "Account", cell: (p) => WHO[p.side] ?? p.side },
        { name: "Coin", cell: (p) => p.symbol },
        { name: "Direction", cell: (p) => <Side v={p.direction} /> },
        { name: "Strategy", cell: (p) => by(p.strategy_id) },
        { name: "Since", cell: (p) => <T v={p.opened_at} style="full" /> },
        { name: "Entry", num: true, cell: (p) => <N v={p.entry_price} kind="price" /> },
        { name: "Stop now", num: true, cell: (p) => <N v={p.current_stop_loss} kind="price" /> },
      ]} />
      <h4>Closed, newest first</h4>
      <Table rows={trades} id={(t) => `${t.side} ${t.position_id}`} most={10} empty="No closed trade yet" columns={[
        { name: "Account", cell: (t) => WHO[t.side] ?? t.side },
        { name: "Coin", cell: (t) => t.symbol },
        { name: "Direction", cell: (t) => <Side v={t.direction} /> },
        { name: "Strategy", cell: (t) => by(t.strategy_id) },
        { name: "Opened", cell: (t) => <T v={t.opened_at} style="full" /> },
        { name: "Closed", cell: (t) => <T v={t.closed_at} style="full" /> },
        { name: "Exit", cell: (t) => t.exits.map(words).join(", ") },
        { name: "Result", num: true, cell: (t) => <N v={t.net_r} kind="r" sign /> },
        { name: "USDT", num: true, cell: (t) => <N v={t.net_pnl} kind="usdt" sign /> },
      ]} />
    </>
  );
}

const missing = (r: PlanRow) => [
  ...(r.trend === r.wanted_trend ? [] : [`the trend must be ${words(r.wanted_trend).toLowerCase()}`]),
  ...r.conditions.filter((c) => !c.holds).map((c) => c.text),
  ...(r.conditions.length ? [] : ["candles are missing"]),
];

function Plan({ d }: { d: Data }) {
  const [picked, pick] = useState<string | null>(null);
  const p = d.plan;
  if (!p) return <p className="empty">{d.playbook ? "Not calculated in the last 15 minutes" : "No strategies yet"}</p>;
  const id = (r: PlanRow) => `${r.strategy} ${r.symbol}`;
  const x = p.rows.find((r) => id(r) === picked) ?? p.rows[0];
  return (
    <>
      <p>
        The AI looks at the market again at <T v={p.next_look} style="full" />, or earlier when a strategy gives a signal. It then decides
        itself: it can ignore a signal, or trade on its own judgement. What it will choose is not known before that.
      </p>
      {p.full ? <p className="problem">It cannot open a trade now: {p.full}.</p> : null}
      {[...new Set(Object.values(p.closed_coins))].map((why) => (
        <p key={why} className="problem">{Object.keys(p.closed_coins).filter((c) => p.closed_coins[c] === why).join(", ")}: {why}.</p>
      ))}
      <Table caption="How close each strategy is to a signal, closest first" rows={p.rows} id={id} most={10} picked={x ? id(x) : null}
        pick={(r) => pick(id(r))} empty="It has no strategy, so it only trades on its own judgement" columns={[
          { name: "Coin", cell: (r) => r.symbol },
          { name: "Strategy", cell: (r) => r.strategy },
          { name: "Direction", cell: (r) => <Side v={r.direction} /> },
          { name: "True now", num: true, cell: (r) => <><N v={r.true} kind="int" /> of <N v={r.of} kind="int" /></> },
          { name: "Still missing", cell: (r) => missing(r).join("; ") || <Badge tone="good">Nothing, if it closes like this</Badge> },
          { name: "Its candle closes", cell: (r) => <><T v={r.closes_at} /> <span className="soft">({r.chart})</span></> },
        ]} />
      {x ? <Row r={x} /> : null}
      <p className="soft">
        Calculated at <T v={p.as_of} style="full" />, as if the open candle closed at that moment. Only the real close counts. The volume of an open
        candle still grows, so a volume condition often becomes true late. After a signal come the checks of news, Bitcoin and risk.
      </p>
    </>
  );
}

const Truth = ({ v }: { v: boolean | null }) =>
  v === null ? <Unknown /> : v ? <Badge tone="good">Yes</Badge> : <Badge>No</Badge>;

function Row({ r }: { r: PlanRow }) {
  return (
    <div className="detail" data-detail={`${r.strategy} ${r.symbol}`}>
      <h3>{r.symbol}, {r.strategy}</h3>
      <Facts rows={[
        ["Price", <N v={r.price} kind="price" />],
        ["Trend", <>{r.trend ? words(r.trend) : <Unknown />}, it needs {words(r.wanted_trend).toLowerCase()} <Truth v={r.trend === null ? null : r.trend === r.wanted_trend} /></>],
      ]} />
      <Table caption="Its conditions" rows={r.conditions} id={(c) => c.text} empty="Candles are missing, so nothing can be calculated" columns={[
        { name: "Condition", cell: (c) => <code>{c.text}</code> },
        { name: "Left side", num: true, cell: (c) => <N v={c.left} kind={c.is_price ? "price" : "num"} /> },
        { name: "Right side", num: true, cell: (c) => <N v={c.right} kind={c.is_price ? "price" : "num"} /> },
        { name: "Difference", num: true, cell: (c) => c.away_pct === null ? <span className="soft">no price</span> : <N v={c.away_pct} kind="pct" sign plain /> },
        { name: "True now", cell: (c) => <><Truth v={c.holds} />{c.too_late ? <span className="soft"> crossed earlier already</span> : null}</> },
      ]} />
    </div>
  );
}

function Practice({ d }: { d: Data }) {
  if (!d.practice.enabled && !d.practice.decisions.length) return <p className="empty">Switched off</p>;
  return (
    <>
      <p>
        Every four hours the AI has to name the best trade of that moment here, also when it is in doubt. It has its own <N v={d.accounts[0]?.start} kind="usdt" /> USDT
        of paper money, with the same checks, stops, targets and limits. There is no second reader. The strict account above knows nothing of it.
      </p>
      <p className="soft">This is for learning. Nothing says that these choices earn money, so expect a loss sooner than a profit.</p>
      {d.practice.enabled ? null : <p className="problem">Switched off: no new choices.</p>}
      <Choices rows={d.practice.decisions} caption="Every choice for the practice account, newest first" />
    </>
  );
}

function Choices({ rows, caption }: { rows: TrialChoice[]; caption: string }) {
  const [picked, pick] = useState<string | null>(null);
  const x = rows.find((c) => c.decision_id === picked) ?? rows[0];
  return (
    <>
      <Table caption={caption} rows={rows} id={(c) => c.decision_id} most={12} picked={x?.decision_id ?? null}
        pick={(c) => pick(c.decision_id)} empty="The AI was not asked yet" columns={[
          { name: "Moment", cell: (c) => <T v={c.as_of} style="full" /> },
          { name: "Why asked", cell: (c) => c.because === "SIGNAL" ? "signal of a strategy" : "fixed moment" },
          { name: "Decision", cell: (c) => { const [tone, text] = verdict(c); return <Badge tone={tone}>{text}</Badge>; } },
          { name: "Trades", cell: (c) => c.picks.length ? c.picks.map((p) => `${p.symbol} ${p.direction}`).join(", ") : <span className="soft">none</span> },
        ]} />
      {x ? <Choice c={x} /> : null}
    </>
  );
}

function Choice({ c }: { c: TrialChoice }) {
  return (
    <div className="detail" data-detail={c.decision_id}>
      <h3><T v={c.as_of} style="full" /></h3>
      {c.view ? <p>{c.view}</p> : null}
      {c.problems.length ? <p className="problem">{sentence(c.problems.join("; "))}</p> : null}
      {c.picks.map((p) => (
        <Facts key={p.symbol} rows={[
          ["Trade", <><strong>{p.symbol}</strong> <Side v={p.direction} />, {p.rule ? `strategy ${p.rule}` : "own judgement"}, confidence {p.confidence} of 100</>],
          ["Why", p.reason],
          ["Wrong if", p.wrong_if],
          ...(p.rejected ? [["Second reader", p.rejected] as [string, string]] : []),
          ["What became of it", sentence(p.check)],
        ]} />
      ))}
      <Facts rows={[
        ...(c.signals.length || c.because === "SIGNAL" ? [["Signals of its strategies", <Lines items={c.signals.map((s) => s.replace("ai:", ""))} />] as [string, ReactNode]] : []),
        ["Coins shown", c.coins.join(", ")],
      ]} />
    </div>
  );
}

const Unknown = () => <span className="soft">unknown</span>;

function Heard({ c, hours, side }: { c: CoinLiquidations; hours: number; side: "longs_usdt" | "shorts_usdt" }) {
  const x = c.real?.[`last_${hours}h`];
  return x ? <><N v={x[side]} kind="int" />{x.heard_pct == null ? null : <span className="soft"> (heard {x.heard_pct}%)</span>}</> : <Unknown />;
}

function Nearest({ at }: { at: number[] | undefined }) {
  return at ? <><N v={at[0]} kind="price" /> <span className="soft">(<N v={at[1]} kind="pct" sign plain />)</span></> : <span className="soft">none</span>;
}

function Liquidations({ d }: { d: Data }) {
  const x = d.liquidations, check = d.liquidations_check;
  if (!x) return <p className="empty">Nothing calculated yet</p>;
  const rows = Object.entries(x.coins).map(([symbol, c]) => ({ symbol, c }));
  return (
    <>
      <Table caption="Really liquidated on Bybit, in USDT, as far as the bot was listening" rows={rows} id={(r) => r.symbol} empty="No coin" columns={[
        { name: "Coin", cell: (r) => r.symbol },
        { name: "Longs, 4 hours", num: true, cell: (r) => <Heard c={r.c} hours={4} side="longs_usdt" /> },
        { name: "Shorts, 4 hours", num: true, cell: (r) => <Heard c={r.c} hours={4} side="shorts_usdt" /> },
        { name: "Longs, 24 hours", num: true, cell: (r) => <Heard c={r.c} hours={24} side="longs_usdt" /> },
        { name: "Shorts, 24 hours", num: true, cell: (r) => <Heard c={r.c} hours={24} side="shorts_usdt" /> },
      ]} />
      <Table caption={`Estimate: the largest cluster at most ${x.reach_pct}% away`} rows={rows} id={(r) => r.symbol} empty="No coin" columns={[
        { name: "Coin", cell: (r) => r.symbol },
        { name: "Price", num: true, cell: (r) => <N v={r.c.close} kind="price" /> },
        { name: "Longs, below", num: true, cell: (r) => r.c.estimated ? <Nearest at={r.c.estimated.longs_below[0]} /> : <Unknown /> },
        { name: "Shorts, above", num: true, cell: (r) => r.c.estimated ? <Nearest at={r.c.estimated.shorts_above[0]} /> : <Unknown /> },
      ]} />
      <p className="soft">The estimate comes from open interest and assumed leverages of 5, 10, 25 and 50 times. It is not a fact.</p>
      {check ? (
        <Facts rows={[
          ["Does the estimate agree with what was really liquidated?", sentence(check.verdict)],
          ["Compared", <><N v={check.hours} kind="int" /> of {check.needed_hours} hours needed{check.agreement == null ? null : <>, agreement {check.agreement.toFixed(2)} (0 = none, 1 = complete)</>}</>],
        ]} />
      ) : null}
    </>
  );
}

const Test = ({ t }: { t: RuleTest | null }) => t
  ? t.trades ? <><N v={t.average_r} kind="r" sign /> in {t.trades} trades</> : <span className="soft">no trades</span>
  : <span className="soft">not tested</span>;

function Book({ b }: { b: NonNullable<Data["playbook"]> }) {
  const [picked, pick] = useState<string | null>(null);
  const x = b.rules.find((r) => r.rule.name === picked) ?? b.rules[0];
  return (
    <>
      <p>
        Set {b.number}, written <T v={b.made_at} style="full" />, round {b.chosen_round} of {b.rounds}
        {b.asked_for.length && b.asked_for.length < 3 ? <>, new for {b.asked_for.map(words).join(" and ")} only</> : null}. {b.summary}
      </p>
      {b.without.length ? <p className="soft">No strategy passed the test for {b.without.map(words).join(" and ")}. It tries again the next day.</p> : null}
      <Table caption="Average result per trade on stored candles, after costs" rows={b.rules} id={(r) => r.rule.name} picked={x?.rule.name ?? null}
        pick={(r) => pick(r.rule.name)} empty="No strategy" columns={[
          { name: "Strategy", cell: (r) => r.rule.name },
          { name: "Trend", cell: (r) => words(r.rule.trend) },
          { name: "Direction", cell: (r) => <Side v={r.rule.direction} /> },
          { name: "Chart", cell: (r) => r.rule.chart },
          { name: "Candles it studied", num: true, cell: (r) => <Test t={r.design} /> },
          { name: "Newer candles it did not see", num: true, cell: (r) => <Test t={r.unseen} /> },
          { name: "Used", cell: (r) => r.kept ? <Badge tone="good">Yes</Badge> : <Badge>No</Badge> },
        ]} />
      {x ? <One r={x} /> : null}
      <Facts rows={[
        ["Studied", <><T v={b.design_from} style="full" /> to <T v={b.design_until} style="full" />, the used strategies together: <Test t={b.design_together} /></>],
        ["Not seen", <>until <T v={b.unseen_until} style="full" />, the used strategies together: <Test t={b.unseen_together} /></>],
      ]} />
      <p className="soft">{b.tried_in_total} different strategies were tried in this trial. The more are tried, the easier one passes by luck.</p>
      <p className="soft">A good result on stored candles proves little: the AI may remember old prices, and it chose what fitted them. Only the accounts above count.</p>
      <details>
        <summary>What it saw in the candles, per coin</summary>
        {Object.entries(b.observations).map(([coin, seen]) => (
          <div key={coin}>
            <h4>{coin}</h4>
            <Facts rows={Object.entries(seen).map(([trend, lines]) => [words(trend), <Lines items={lines} />])} />
          </div>
        ))}
      </details>
    </>
  );
}

const cycle = (c: { left: string; op: string; right: string }) => c.left === "cycle_up"
  ? c.op === "above" ? "the halving cycle is in its rising phase" : "the halving cycle is in its falling phase" : null;

function One({ r: { rule, why, design, without_cycle, without_clusters } }: { r: WrittenRule }) {
  return (
    <div className="detail" data-detail={rule.name}>
      <h3>{rule.name}</h3>
      <p>{rule.idea}</p>
      <Facts rows={[
        ["Enters when", <Lines items={rule.conditions.map((c) => cycle(c) ?? <code>{c.left} {c.op.replace("_", " ")} {c.right}</code>)} />],
        ["Stop", <>{rule.stop_atr} × ATR of the {rule.chart} chart</>],
        ["Verdict of the test", sentence(why)],
        ["Without its five best trades", design.without_best_5 == null ? <span className="soft">too few trades</span> : <N v={design.without_best_5} kind="r" sign />],
        ...(without_cycle ? [["The same without the halving cycle", <Test t={without_cycle} />] as [string, ReactNode]] : []),
        ...(without_clusters ? [["The same without the estimated liquidations", <Test t={without_clusters} />] as [string, ReactNode]] : []),
      ]} />
      {design.years.length ? (
        <Table caption="Per year, each on an account of its own" rows={design.years} id={(y) => String(y.year)} empty="No year" columns={[
          { name: "Year", cell: (y) => y.year },
          { name: "Trades", num: true, cell: (y) => <N v={y.trades} kind="int" /> },
          { name: "Average", num: true, cell: (y) => y.trades ? <N v={y.average_r} kind="r" sign /> : <span className="soft">no trades</span> },
        ]} />
      ) : null}
    </div>
  );
}
