import { useState } from "react";
import { useSection } from "../api";
import { words, sentence } from "../format";
import type { Strategies as Data, Strategy } from "../types";
import { Badge, Facts, Lines, N, Panel, T, Table, type Tone } from "../ui";

const STATUS: Record<string, Tone> = { APPROVED: "good", REJECTED: "bad" };
const OUTCOME: Record<string, Tone> = { PASS: "good", FAIL: "bad", INCONCLUSIVE: "warn" };

export function Strategies() {
  const from = useSection<Data>("strategies");
  const [picked, pick] = useState<string | null>(null);
  const key = (s: Strategy) => `${s.strategy_id} ${s.version}`;
  return (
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
                { name: "Status", cell: (x) => x.status ? <Badge tone={STATUS[x.status] ?? "plain"}>{words(x.status)}</Badge> : "not tested yet" },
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
          ) : <p className="empty">Not validated yet</p>}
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
