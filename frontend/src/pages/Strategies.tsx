import { useState } from "react";
import { useSection } from "../api";
import { words, sentence } from "../format";
import type { Strategies as Data, Strategy, Watching as WatchData } from "../types";
import { Badge, Facts, Lines, N, Panel, T, Table, type Tone } from "../ui";

const STATUS: Record<string, Tone> = { APPROVED: "good", REJECTED: "bad" };
const OUTCOME: Record<string, Tone> = { PASS: "good", FAIL: "bad", INCONCLUSIVE: "warn" };

export function Strategies() {
  const from = useSection<Data>("strategies");
  const watching = useSection<WatchData>("watching");
  const [picked, pick] = useState<string | null>(null);
  const key = (s: Strategy) => `${s.strategy_id} ${s.version}`;
  return (
    <>
    <Panel title="Strategy tournament" from={from} wide>
      {(d) => {
        const s = d.strategies.find((x) => key(x) === picked) ?? d.strategies[0];
        return (
          <>
            {d.study ? (
              <p>Study {d.study.run_id}: {d.study.symbols.join(", ")}, <T v={d.study.period_start} style="full" /> to <T v={d.study.period_end} style="full" />. {sentence(d.note)}.</p>
            ) : null}
            <Table caption="Results of the study on stored history" rows={d.strategies} id={key} picked={s ? key(s) : null} pick={(x) => pick(key(x))}
              empty="No strategy is registered" columns={[
                { name: "Strategy", cell: (x) => `${x.title} ${x.version}` },
                { name: "Status", cell: (x) => x.status ? <Badge tone={STATUS[x.status] ?? "plain"}>{words(x.status)}</Badge> : <span className="soft">no result stored here</span> },
                { name: "Trades", num: true, cell: (x) => <N v={x.study?.trades} kind="int" /> },
                { name: "Expectancy", num: true, cell: (x) => <N v={x.study?.expectancy_r} kind="r" sign /> },
                { name: "95% interval", num: true, cell: (x) => <Span low={x.study?.expectancy_low} high={x.study?.expectancy_high} /> },
                { name: "Profit factor", num: true, cell: (x) => <N v={x.study?.profit_factor} /> },
                { name: "Win rate", num: true, cell: (x) => <N v={x.study?.win_rate} kind="share" /> },
                { name: "Drawdown", num: true, cell: (x) => <N v={x.study?.max_drawdown_pct} kind="pct" /> },
                { name: "Net PnL", num: true, cell: (x) => <N v={x.study?.net_pnl} kind="usdt" sign /> },
              ]} />
            {s ? <One s={s} /> : null}
            {d.study ? <details><summary>Limits of this study</summary><Lines items={d.study.limitations.map(sentence)} /></details> : null}
          </>
        );
      }}
    </Panel>
    <Panel title="Watching without trades" from={watching} wide>{(d) => <Watching d={d} />}</Panel>
    </>
  );
}

function Watching({ d: { note, watched: all } }: { d: WatchData }) {
  const trades = all.flatMap((w) => w.trades.map((t) => ({ ...t, by: w.title })))
    .sort((a, b) => b.closed_at.localeCompare(a.closed_at));
  const open = all.flatMap((w) => w.open.map((p) => ({ ...p, by: w.title })));
  return (
    <>
      <p>{sentence(note)}.</p>
      <Table caption="What the watched strategies would have done since the start" rows={all} id={(w) => w.strategy_id} empty="" columns={[
        { name: "Strategy", cell: (w) => `${w.title} ${w.version}` },
        { name: "Since", cell: (w) => <T v={w.started_at} style="full" /> },
        { name: "Judged until", cell: (w) => w.until ? <T v={w.until} style="full" /> : "not judged yet" },
        { name: "Closed trades", num: true, cell: (w) => w.result ? <><N v={w.result.trades} kind="int" /> of {w.needed_trades}</> : <span className="soft">not judged yet</span> },
        { name: "Conclusion", cell: (w) => w.result?.enough ? "enough trades to compare" : <span className="soft">too early</span> },
        { name: "Average", num: true, cell: (w) => w.result?.trades ? <N v={w.result.expectancy_r} kind="r" sign /> : <span className="soft">no trades</span> },
        { name: "95% interval", num: true, cell: (w) => <Span low={w.result?.expectancy_low} high={w.result?.expectancy_high} /> },
        { name: "Without best 5", num: true, cell: (w) => (w.result?.trades ?? 0) > 5 ? <N v={w.result?.average_without_best_5} kind="r" sign /> : <span className="soft">too few trades</span> },
        { name: "Drawdown", num: true, cell: (w) => <N v={w.result?.max_drawdown_pct} kind="pct" /> },
        { name: "Hypothetical result", num: true, cell: (w) => <N v={w.result?.net_pnl} kind="usdt" sign /> },
      ]} />
      <h4>Open in the calculation</h4>
      <Table rows={open} id={(p) => `${p.by} ${p.position_id}`} empty="Nothing open" columns={[
        { name: "Strategy", cell: (p) => p.by },
        { name: "Coin", cell: (p) => p.symbol },
        { name: "Direction", cell: (p) => p.direction },
        { name: "Since", cell: (p) => <T v={p.opened_at} style="full" /> },
        { name: "Entry", num: true, cell: (p) => <N v={p.entry_price} kind="price" /> },
        { name: "Stop now", num: true, cell: (p) => <N v={p.current_stop_loss} kind="price" /> },
      ]} />
      <h4>Closed in the calculation, newest first</h4>
      <Table rows={trades} id={(t) => `${t.by} ${t.position_id}`} most={10} empty="No closed trade yet" columns={[
        { name: "Strategy", cell: (t) => t.by },
        { name: "Coin", cell: (t) => t.symbol },
        { name: "Direction", cell: (t) => t.direction },
        { name: "Opened", cell: (t) => <T v={t.opened_at} style="full" /> },
        { name: "Closed", cell: (t) => <T v={t.closed_at} style="full" /> },
        { name: "Exit", cell: (t) => t.exits.map(words).join(", ") },
        { name: "Result", num: true, cell: (t) => <N v={t.net_r} kind="r" sign /> },
        { name: "Hypothetical", num: true, cell: (t) => <N v={t.net_pnl} kind="usdt" sign /> },
      ]} />
      <p className="soft">
        Not known and counted: {all.map((w) => `${w.title} ${w.missing_bars} candles, ${w.result?.missing_funding ?? 0} funding payments, ${w.errors} errors`).join("; ")}.
      </p>
    </>
  );
}

export const Span = ({ low, high }: { low: number | null | undefined; high: number | null | undefined }) =>
  low === null || low === undefined || high === null || high === undefined
    ? <span className="soft">too few trades</span>
    : <><N v={low} kind="r" sign /> to <N v={high} kind="r" sign /></>;

function One({ s }: { s: Strategy }) {
  const regimes = Object.entries(s.study?.regimes ?? {});
  const p = s.permitted_regimes;
  const names = (x: string[] | undefined) => (x ?? []).map(words).join(", ") || "none";
  return (
    <div className="detail" data-detail={s.strategy_id}>
      <h3>{s.title} {s.version}</h3>
      <p>{s.may_give_candidates ? "Approved: it may give the committee candidates." : "Not approved: its signals are only for observation."}</p>
      <div className="columns">
        <div>
          <h4>Validation</h4>
          {s.study ? (
            <Table rows={s.study.verdicts} id={(v) => v.stage} empty="Not validated" columns={[
              { name: "Stage", cell: (v) => words(v.stage) },
              { name: "Result", cell: (v) => <Badge tone={OUTCOME[v.outcome] ?? "plain"}>{words(v.outcome)}</Badge> },
              { name: "Why", cell: (v) => sentence(v.reason) },
            ]} />
          ) : <p className="empty">No validation is stored in this database. RESEARCH_LOG.md in the repository has the results of the studies</p>}
        </div>
        <div>
          <h4>Per regime, in the study</h4>
          <Table rows={regimes} id={([k]) => k} empty="No trades in the study" columns={[
            { name: "Regime", cell: ([k]) => words(k) },
            { name: "Trades", num: true, cell: ([, r]) => <N v={r.trades} kind="int" /> },
            { name: "Average", num: true, cell: ([, r]) => <N v={r.average_r} kind="r" sign /> },
            { name: "95% interval", num: true, cell: ([, r]) => <Span low={r.low} high={r.high} /> },
          ]} />
          <Facts rows={[["Long in", names(p.long)], ["Short in", names(p.short)], ["Never in", names(p.blocked)]]} />
          <h4>On the paper account</h4>
          <Facts rows={[
            ["Closed trades", <N v={s.paper.trades} kind="int" />],
            ["Net PnL", <N v={s.paper.net_pnl} kind="usdt" sign />],
            ["Average", s.paper.trades ? <N v={s.paper.average_r} kind="r" sign /> : <span className="soft">no trades</span>],
          ]} />
          <p className="soft">{s.paper.note}</p>
        </div>
      </div>
    </div>
  );
}
