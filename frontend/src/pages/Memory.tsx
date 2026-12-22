import { useSection } from "../api";
import { Intervals } from "../charts";
import { words, sentence } from "../format";
import type { Memory as Data, Supervisor } from "../types";
import { Badge, Facts, Lines, N, Panel, Side, T, Table, type Tone, W } from "../ui";

const VERDICT: Record<string, Tone> = { APPROVE: "good", REJECT: "bad" };

export function Memory() {
  const memory = useSection<Data>("memory");
  const supervisor = useSection<Supervisor>("supervisor");
  return (
    <>
      <Panel title="Trade supervisor" from={supervisor} wide>
        {(d) => (
          <Table rows={d.reviews} id={(r) => r.review_id} empty="It reviews a proposal before the Risk Engine does" most={10} columns={[
            { name: "Time", cell: (r) => <T v={r.completed_at} /> },
            { name: "Coin", cell: (r) => r.symbol },
            { name: "Side", cell: (r) => <Side v={r.direction} /> },
            { name: "Verdict", cell: (r) => <Badge tone={VERDICT[r.verdict] ?? "warn"}>{words(r.verdict)}</Badge> },
            { name: "Remarks", cell: (r) => <Lines none="no remarks" items={r.findings.filter((f) => f.verdict !== "APPROVE").map((f) => `${words(f.area)}: ${f.reason}`)} /> },
          ]} />
        )}
      </Panel>
      <Panel title="AI trade memory" from={memory} wide>
        {(d) => (
          <>
            <p className="soft">{sentence(d.note)}</p>
            <div className="columns">
              <div>
                <h3>Remembered decisions</h3>
                <Table rows={Object.entries(d.decisions)} id={([k]) => k} empty="None" columns={[
                  { name: "From", cell: ([k]) => k },
                  { name: "Decisions", num: true, cell: ([, n]) => <N v={n} kind="int" /> },
                ]} />
                <h3>Good decision or good result?</h3>
                <Table rows={Object.entries(d.process_and_result)} id={([k]) => k} empty="None" columns={[
                  { name: "Information at the decision", cell: ([k]) => words(k) },
                  { name: "Profit", num: true, cell: ([, r]) => <N v={r.profit} kind="int" /> },
                  { name: "Loss", num: true, cell: ([, r]) => <N v={r.loss} kind="int" /> },
                ]} />
              </div>
              <div>
                <h3>Refused trades, followed afterwards</h3>
                <p className="soft">Hypothetical: these trades were never made.</p>
                <Table rows={Object.entries(d.refused_trades)} id={([k]) => k} empty="No refused trade has a known outcome" columns={[
                  { name: "Refused by", cell: ([k]) => words(k) },
                  { name: "Trades", num: true, cell: ([, r]) => <N v={r.refused} kind="int" /> },
                  { name: "Would have won", num: true, cell: ([, r]) => <N v={r.would_have_won} kind="int" /> },
                  { name: "Together", num: true, cell: ([, r]) => <N v={r.sum_r} kind="r" sign /> },
                ]} />
                <h3>Is the committee score reliable?</h3>
                <Facts rows={[["Verdict", <W v={d.calibration.status} />], ["Scored trades", <N v={d.calibration.trades} kind="int" />]]} />
                <Lines items={d.calibration.reasons.map(sentence)} />
              </div>
            </div>
            <h3>What if it had been done differently?</h3>
            <p className="soft">Hypothetical, compared with the trade as signalled. An interval that contains zero shows no difference.</p>
            {Object.entries(d.alternatives).map(([strategy, rows]) => {
              const open = rows.some((r) => r.difference_r !== null);
              return (
                <div key={strategy}>
                  {open ? (
                    <Intervals title={`${strategy}: difference in R per trade, with 95% interval`}
                      rows={rows.map((r) => ({ name: words(r.alternative), mid: r.difference_r, low: r.low, high: r.high, n: r.trades, verdict: r.verdict }))} />
                  ) : null}
                  <details>
                    <summary>{strategy}: {open ? "show as table" : "too few trades to compare"}</summary>
                    <Table rows={rows} id={(r) => r.alternative} empty="Nothing to compare" columns={[
                      { name: "Alternative", cell: (r) => words(r.alternative) },
                      { name: "Trades", num: true, cell: (r) => <N v={r.trades} kind="int" /> },
                      { name: "Difference", num: true, cell: (r) => <N v={r.difference_r} kind="r" sign /> },
                      { name: "From", num: true, cell: (r) => <N v={r.low} kind="r" sign /> },
                      { name: "To", num: true, cell: (r) => <N v={r.high} kind="r" sign /> },
                      { name: "Verdict", cell: (r) => words(r.verdict) },
                    ]} />
                  </details>
                </div>
              );
            })}
            <h3>Proposed changes</h3>
            <p className="soft">A proposal changes nothing by itself. It has to pass every validation stage.</p>
            <Table rows={d.proposals} id={(p) => p.proposal_id} empty="No change was proposed" columns={[
              { name: "Made", cell: (p) => <T v={p.created_at} /> },
              { name: "Strategy", cell: (p) => `${p.strategy_id} ${p.base_version}` },
              { name: "Idea", cell: (p) => p.hypothesis },
              { name: "Evidence", cell: (p) => <Lines items={p.evidence} /> },
            ]} />
            <h3>Experiments</h3>
            <Table rows={d.experiments} id={(e) => e.experiment_id} empty="No experiment was run" columns={[
              { name: "Started", cell: (e) => <T v={e.started_at} /> },
              { name: "Strategy", cell: (e) => `${e.strategy_id} ${e.candidate_version}` },
              { name: "Conclusion", cell: (e) => e.conclusion ? words(e.conclusion) : "not finished" },
              { name: "Trades", num: true, cell: (e) => <N v={e.trades} kind="int" /> },
              { name: "Average", num: true, cell: (e) => <N v={e.average_r} kind="r" sign /> },
            ]} />
          </>
        )}
      </Panel>
    </>
  );
}
