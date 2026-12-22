import { useSection } from "../api";
import { words, sentence } from "../format";
import type { System as Data } from "../types";
import { Badge, N, Panel, T, Table, type Tone } from "../ui";

export const HEALTH: Record<string, Tone> = { OK: "good", WARNING: "warn", FAILED: "bad", UNKNOWN: "bad" };

export function System() {
  const from = useSection<Data>("system");
  return (
    <>
      <Panel title="System reliability" from={from} wide>
        {(d) => (
          <>
            <p className="verdict">
              {d.entries_allowed ? <Badge tone="good">New positions allowed</Badge> : <Badge tone="bad">New positions blocked</Badge>}
              <span className="soft"> {sentence(d.note)}.</span>
            </p>
            <Table rows={d.checks} id={(c) => c.name} empty="No checks" columns={[
              { name: "Check", cell: (c) => words(c.name) },
              { name: "State", cell: (c) => <Badge tone={HEALTH[c.state] ?? "bad"}>{words(c.state)}</Badge> },
              { name: "Blocks new positions", cell: (c) => d.blocking.includes(c.name) ? <strong>yes</strong> : c.required ? "if it fails" : "never" },
              { name: "What was found", cell: (c) => c.detail },
            ]} />
          </>
        )}
      </Panel>
      <Panel title="Running parts" from={from}>
        {(d) => (
          <>
            <Table rows={d.heartbeats} id={(b) => b.component} empty="Nothing has reported itself yet" columns={[
              { name: "Part", cell: (b) => words(b.component) },
              { name: "Last sign", cell: (b) => <T v={b.at} style="time" /> },
              { name: "Running since", cell: (b) => <T v={b.started_at} /> },
              { name: "Details", cell: (b) => Object.entries(b.details).map(([k, v]) => `${words(k)}: ${v === null ? "not known" : v === true ? "yes" : v === false ? "no" : v}`).join(", ") },
            ]} />
            <p className="soft">Database: <N v={d.database_mb} kind="int" /> MB</p>
          </>
        )}
      </Panel>
      <Panel title="Changes in the last 24 hours" from={from}>
        {(d) => (
          <Table rows={d.changes} id={(_, i) => String(i)} empty="No check changed its state" most={12} columns={[
            { name: "Time", cell: (c) => <T v={c.at} /> },
            { name: "Check", cell: (c) => words(c.name) },
            { name: "Became", cell: (c) => <Badge tone={HEALTH[c.state] ?? "bad"}>{words(c.state)}</Badge> },
            { name: "Why", cell: (c) => c.detail },
          ]} />
        )}
      </Panel>
      <Panel title="Data problems on record" from={from} wide>
        {(d) => (
          <Table rows={d.problems} id={(_, i) => String(i)} empty="None were recorded" most={12} columns={[
            { name: "Found", cell: (p) => <T v={p.detected_at} /> },
            { name: "Kind", cell: (p) => words(p.kind) },
            { name: "Severity", cell: (p) => <Badge tone={p.severity === "CRITICAL" ? "bad" : p.severity === "WARNING" ? "warn" : "plain"}>{words(p.severity)}</Badge> },
            { name: "About", cell: (p) => [p.symbol, p.timeframe, p.stream].filter(Boolean).join(" ") || "everything" },
            { name: "Detail", cell: (p) => <span className="long">{p.details}</span> },
          ]} />
        )}
      </Panel>
    </>
  );
}
