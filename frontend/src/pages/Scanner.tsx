import { useState } from "react";
import { useSection } from "../api";
import { sentence } from "../format";
import type { ScanRow, Scanner as Data } from "../types";
import { Badge, Choice, Facts, Lines, N, Panel, Side, T, Table, type Tone, W } from "../ui";

export function Scanner() {
  const scan = useSection<Data>("scanner");
  const [only, setOnly] = useState("ALL");
  const [coin, setCoin] = useState<string | null>(null);
  return (
    <Panel title="Autonomous scanner" from={scan} wide>
      {(d) => {
        const rows = d.rows.filter((r) => only === "ALL" || r.decision === only);
        const open = d.rows.find((r) => r.symbol === coin);
        return (
          <>
            <Choice label="Decision" value={only} onChange={setOnly} options={[
              ["ALL", `All ${d.rows.length}`], ["LONG", `LONG ${d.counts.LONG}`],
              ["SHORT", `SHORT ${d.counts.SHORT}`], ["NO_TRADE", `NO TRADE ${d.counts.NO_TRADE}`],
            ]} />
            <Table rows={rows} id={(r) => r.symbol} pick={(r) => setCoin(r.symbol === coin ? null : r.symbol)} picked={coin}
              empty="No coin has this decision now" columns={[
                { name: "Coin", cell: (r) => r.symbol },
                { name: "Decision", cell: (r) => <Side v={r.decision} /> },
                { name: "Signal", title: "What the strategies see, approved or not", cell: (r) => r.signal ? <Side v={r.signal} /> : "none" },
                { name: "Strategy", cell: (r) => r.strategies.join(", ") || "none" },
                { name: "Setup quality", num: true, title: "Score of the AI committee, 0 to 100", cell: (r) => r.setup_quality === null ? <span className="soft">not judged</span> : <N v={r.setup_quality} kind="score" /> },
                { name: "Entry", num: true, cell: (r) => <Level r={r} v={r.entry} /> },
                { name: "Stop", num: true, cell: (r) => <Level r={r} v={r.stop_loss} /> },
                { name: "TP1", num: true, cell: (r) => <Level r={r} v={r.take_profits[0]} /> },
                { name: "TP2", num: true, cell: (r) => <Level r={r} v={r.take_profits[1]} /> },
                { name: "TP3", num: true, cell: (r) => <Level r={r} v={r.take_profits[2]} /> },
                { name: "Risk to stop", num: true, title: "Distance to the stop-loss in percent of the price", cell: (r) => r.signal ? <N v={r.stop_distance_pct} kind="pct" /> : <span className="soft">–</span> },
                { name: "BTC influence", num: true, cell: (r) => <N v={r.btc_influence} kind="score" /> },
                { name: "Order book", cell: (r) => <W v={r.microstructure} /> },
                { name: "Event risk", cell: (r) => <W v={r.event_restriction} /> },
              ]} />
            {open ? <Why r={open} /> : <p className="soft">Choose a coin to see why. Order: {d.ranking}</p>}
            <h3>What became of the last candidates</h3>
            <Table rows={d.candidates} id={(c) => c.symbol + c.at}
              empty="No candidate yet: only a signal of an approved strategy becomes one" columns={[
                { name: "Time", cell: (c) => <T v={c.at} /> },
                { name: "Coin", cell: (c) => c.symbol },
                { name: "Strategy", cell: (c) => c.strategies.join(", ") },
                { name: "Ended at", cell: (c) => <Stage v={c.stage} /> },
                { name: "Why", cell: (c) => c.reasons.map(sentence).join("; ") },
              ]} />
          </>
        );
      }}
    </Panel>
  );
}

const STAGES: Record<string, [Tone, string]> = {
  NOT_ASKED: ["plain", "before the committee"], UNANSWERED: ["warn", "no usable AI answer"],
  COMMITTEE: ["plain", "the committee"], REFUSED: ["plain", "supervisor or Risk Engine"],
  PLACED: ["good", "paper order"], ERROR: ["bad", "an error, no trade"],
};
function Stage({ v }: { v: string }) {
  const [tone, text] = STAGES[v] ?? ["plain", v];
  return <Badge tone={tone}>{text}</Badge>;
}

/** Without a signal there is no level; that is not missing data. */
const Level = ({ r, v }: { r: ScanRow; v: string | null | undefined }) =>
  r.signal ? <N v={v} kind="price" /> : <span className="soft" title="No signal, so no level">–</span>;

function Why({ r }: { r: ScanRow }) {
  return (
    <div className="detail" data-detail={r.symbol}>
      <h3>{r.symbol}: {r.decision === "NO_TRADE" ? "why no trade" : "why this candidate"}</h3>
      <Lines items={r.reasons.map(sentence)} none="Nothing stands in the way of a committee meeting" />
      <Facts rows={[
        ["Judged at", <><T v={r.at} />{r.current ? null : <Badge tone="bad">old</Badge>}</>],
        ["Price then", <N v={r.price} kind="price" />],
        ["Regime (4H)", <W v={r.regime} />],
        ["BTC stance", <W v={r.btc_stance} />],
        ["Event score", <N v={r.event_score} kind="score" />],
        ...(r.signal ? [
          ["Costs, both ways", <N v={r.cost_r} kind="r" />] as [string, React.ReactNode],
          ["First target after costs", <N v={r.net_reward_r} kind="r" />] as [string, React.ReactNode],
        ] : []),
      ]} />
    </div>
  );
}
