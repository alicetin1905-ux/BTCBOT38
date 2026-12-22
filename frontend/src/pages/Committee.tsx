import { useState } from "react";
import { useOne, useSection } from "../api";
import { words } from "../format";
import type { Assessment, Committee as Data, Decision } from "../types";
import { Badge, Facts, Lines, N, Panel, Side, T, Table, W } from "../ui";

export function Committee() {
  const from = useSection<Data>("committee");
  const [picked, pick] = useState<string | null>(null);
  const latest = from.answer?.data?.latest ?? null;
  const old = picked && picked !== latest?.decision_id ? picked : null;
  const other = useOne<Decision>(old ? `/api/v1/committee/${old}` : null);
  const shown = old ? other.data : latest;
  return (
    <>
      <Panel title="AI committee" from={from} wide>
        {(d) => (
          <>
            <Table rows={d.decisions} id={(r) => r.decision_id} picked={shown?.decision_id} most={8}
              pick={(r) => pick(r.decision_id)} empty="No meeting has been held" columns={[
                { name: "Time", cell: (r) => <T v={r.as_of} /> },
                { name: "Coin", cell: (r) => r.symbol },
                { name: "Outcome", cell: (r) => <W v={r.outcome} /> },
                { name: "Final recommendation", cell: (r) => <Side v={r.final_action} /> },
                { name: "Score", num: true, cell: (r) => <Score v={r.final_score} /> },
                { name: "Veto", cell: (r) => r.risk_veto ? <Badge tone="bad">Vetoed</Badge> : "no" },
                { name: "Disagreements", num: true, cell: (r) => r.disagreements },
              ]} />
            {d.score_meaning ? <p className="soft">The score is {d.score_meaning}.</p> : null}
            {other.failed ? <p className="problem" role="alert">{other.failed}</p> : null}
          </>
        )}
      </Panel>
      {shown ? <Meeting d={shown} /> : null}
    </>
  );
}

/** A veto or a missing agent ends a meeting without a score. */
const Score = ({ v }: { v: number | null }) => v === null ? <span className="soft">no score</span> : <N v={v} kind="score" />;

const ROLES = ["HEAD_TRADER", "TREND", "LIQUIDITY_SMC", "MOMENTUM_VOLUME", "RISK_CONTRARIAN"];

function Meeting({ d }: { d: Decision }) {
  const of = (list: Assessment[], role: string) => list.find((a) => a.agent_role === role);
  return (
    <>
      <section className="panel wide" data-decision={d.decision_id}>
        <header><h2>{d.symbol}, <T v={d.as_of} /></h2>{d.research ? <Badge>Research only</Badge> : null}</header>
        <p>{d.rationale}</p>
        <Facts rows={[
          ["Outcome", <W v={d.outcome} />],
          ["Final recommendation", <Side v={d.final_action} />],
          ["Final score", <Score v={d.final_score} />],
          ["Needed", <><N v={d.reject_below} kind="score" />, high quality from <N v={d.high_quality_at} kind="score" /></>],
          ["Risk veto", d.risk_veto ? <Badge tone="bad">Vetoed</Badge> : <Badge>No veto</Badge>],
          ["Strategy", d.strategy_id ?? "none chosen"],
          ["Did not answer", d.missing_agents.map(words).join(", ") || "everyone answered"],
        ]} />
        <h3>Disagreements</h3>
        <Lines items={d.disagreements} none="The agents agreed" />
        {d.blockers.length ? <><h3>Reasons not to meet</h3><Lines items={d.blockers} /></> : null}
      </section>
      <section className="panel wide">
        <header><h2>The five agents</h2></header>
        <div className="agents">
          {ROLES.map((role) => <Agent key={role} role={role} first={of(d.initial, role)} last={of(d.revised, role)} />)}
        </div>
      </section>
      <section className="panel wide">
        <header><h2>Debate</h2></header>
        {d.debate.length === 0 ? <p className="empty">There was no debate</p> : (
          <ol className="debate">
            {d.debate.map((e, i) => (
              <li key={i}>
                <strong>{words(e.from_role)}</strong> to {e.to_role ? words(e.to_role) : "everyone"}: {e.argument}
                <Evidence ok={e.evidence} not={e.rejected_evidence} />
              </li>
            ))}
          </ol>
        )}
      </section>
    </>
  );
}

function Agent({ role, first, last }: { role: string; first?: Assessment; last?: Assessment }) {
  const a = last ?? first;
  if (!a) return <article data-role={role}><h3>{words(role)}</h3><p className="empty">Gave no valid answer</p></article>;
  return (
    <article data-role={role}>
      <h3>{words(role)}</h3>
      <p>
        <Side v={a.direction} /> <N v={a.score} kind="score" />
        {a.veto ? <> <Badge tone="bad">Veto</Badge></> : null}
      </p>
      {first && last && (first.direction !== last.direction || first.score !== last.score)
        ? <p className="soft">Before the debate: {words(first.direction)} <N v={first.score} kind="score" /></p> : null}
      {a.veto_reason ? <p>{a.veto_reason}</p> : null}
      <p>{a.recommendation}</p>
      <Facts rows={[["Confidence", <N v={a.confidence} kind="score" />], ["Wrong if", a.invalidation ?? "not given"]]} />
      <h4>Evidence</h4><Evidence ok={a.evidence} not={a.rejected_evidence} />
      <h4>Against</h4><Lines items={a.contradictions} none="nothing named" />
      {a.missing_data.length ? <><h4>Missing</h4><Lines items={a.missing_data} /></> : null}
    </article>
  );
}

const Evidence = ({ ok, not }: { ok: string[]; not: string[] }) => (
  <>
    <Lines items={ok} none="none" />
    {not.length ? <details><summary>{not.length} claims did not match the data and do not count</summary><Lines items={not} /></details> : null}
  </>
);
