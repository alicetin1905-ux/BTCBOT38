import { useSection } from "../api";
import { words, sentence } from "../format";
import type { Events as Data } from "../types";
import { Badge, Lines, N, Panel, T, Table, W } from "../ui";

/** Titles come from other sites: shown as text, and only web addresses become links. */
const Source = ({ url, children }: { url: string; children: string }) =>
  /^https?:\/\//i.test(url) ? <a href={url} target="_blank" rel="noreferrer noopener">{children}</a> : <>{children}</>;

export function Events() {
  const from = useSection<Data>("events");
  return (
    <>
      <Panel title="Event risk per coin" from={from} wide>
        {(d) => (
          <Table rows={d.assessments} id={(a) => a.symbol} empty="Not judged" columns={[
            { name: "Coin", cell: (a) => a.symbol },
            { name: "Score", num: true, cell: (a) => <N v={a.score} kind="score" /> },
            { name: "Restriction", cell: (a) => <W v={a.restriction} /> },
            { name: "New positions", cell: (a) => a.entries_allowed ? <Badge tone="good">Allowed</Badge> : <Badge tone="bad">Blocked</Badge> },
            { name: "Next block", cell: (a) => a.next_block_at ? <T v={a.next_block_at} /> : "none planned" },
            { name: "Why", cell: (a) => <Lines items={a.reasons} /> },
          ]} />
        )}
      </Panel>
      <Panel title="News, last 7 days" from={{ ...from, answer: quiet(from.answer) }}>
        {(d) => (
          <>
            <Table rows={d.news} id={(_, i) => String(i)} most={15} empty="No news was received" columns={[
              { name: "Published", cell: (e) => <T v={e.published_at} /> },
              { name: "Title", cell: (e) => <Source url={e.url}>{e.title}</Source> },
              { name: "Source", cell: (e) => e.source },
              { name: "Verified", cell: (e) => words(e.verification) },
            ]} />
            <p className="soft">{sentence(d.note)}.</p>
          </>
        )}
      </Panel>
      <div className="stack">
      <Panel title="Agenda, next 7 days" from={{ ...from, answer: quiet(from.answer) }}>
        {(d) => (
          <Table rows={d.agenda} id={(_, i) => String(i)} empty="Nothing planned that the sources know of" columns={[
            { name: "Time", cell: (e) => <T v={e.start} /> },
            { name: "Event", cell: (e) => <Source url={e.url}>{e.title}</Source> },
            { name: "Kind", cell: (e) => words(e.macro_kind ?? e.category) },
            { name: "Source", cell: (e) => e.source },
          ]} />
        )}
      </Panel>
      <Panel title="Sources" from={{ ...from, answer: quiet(from.answer) }}>
        {(d) => (
          <Table rows={d.sources} id={(s) => s.source_id} empty="No source is switched on" columns={[
            { name: "Source", cell: (s) => s.name },
            { name: "State", cell: (s) => <Badge tone={s.state === "OK" ? "good" : "bad"}>{words(s.state)}</Badge> },
            { name: "Last read", cell: (s) => s.last_success_at ? <T v={s.last_success_at} /> : "never" },
            { name: "Detail", cell: (s) => s.detail || "" },
          ]} />
        )}
      </Panel>
      </div>
    </>
  );
}

/** The first panel already names what is missing. */
const quiet = <A extends { missing: string[] } | null>(a: A): A => (a ? { ...a, missing: [] } : a);
