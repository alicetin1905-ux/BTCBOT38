import { useState } from "react";
import { useSection } from "../api";
import { getZone, words } from "../format";
import type { Reports as Data } from "../types";
import { Badge, Choice, Panel, T, Table } from "../ui";

export function Reports() {
  const from = useSection<Data>("reports");
  const [kind, setKind] = useState("ALL");
  const [picked, pick] = useState<string | null>(null);
  const rows = from.answer?.data?.reports ?? [];
  const open = rows.find((r) => r.report_id === picked);
  return (
    <>
      <Panel title="Reports" from={from} wide>
        {(d) => (
          <>
            <p className="soft">Days, weeks and months in {getZone()}. A finished period gets one final report, which is never changed.</p>
            <Choice label="Kind" value={kind} onChange={setKind} options={[["ALL", "All"], ["DAILY", "Daily"], ["WEEKLY", "Weekly"], ["MONTHLY", "Monthly"]]} />
            <Table rows={d.reports.filter((r) => kind === "ALL" || r.kind === kind)} id={(r) => r.report_id} picked={picked} most={12}
              pick={(r) => pick(r.report_id)} empty="No report of this kind yet" columns={[
                { name: "Period", cell: (r) => r.label },
                { name: "Kind", cell: (r) => words(r.kind) },
                { name: "State", cell: (r) => r.final ? <Badge tone="good">Final</Badge> : <Badge>So far</Badge> },
                { name: "Made", cell: (r) => <T v={r.generated_at} style="full" /> },
                { name: "Data", cell: (r) => <a href={`/api/v1/reports/${r.report_id}`} target="_blank" rel="noreferrer">JSON</a> },
              ]} />
          </>
        )}
      </Panel>
      {open ? (
        <section className="panel wide">
          <header>
            <h2>{words(open.kind)} report {open.label}</h2>
            <a href={`/api/v1/reports/${open.report_id}/page`} target="_blank" rel="noreferrer">Open on its own page</a>
          </header>
          <iframe title={`${words(open.kind)} report ${open.label}`} sandbox="" src={`/api/v1/reports/${open.report_id}/page`} />
        </section>
      ) : null}
    </>
  );
}
