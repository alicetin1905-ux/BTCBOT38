import { type ReactNode, useState } from "react";
import { type Kind, NOT_KNOWN, type Raw, format, when, words, sentence } from "./format";
import type { Answer, Status } from "./store";

/** A number from the backend. The raw value stays in the page, unrounded. ``plain``: a sign
 * without a judgement, such as a funding rate. */
export function N({ v, kind = "num", sign = false, plain = false }: { v: Raw; kind?: Kind; sign?: boolean; plain?: boolean }) {
  const text = format(v, kind, sign);
  if (text === NOT_KNOWN) return <Unknown />;
  const tone = sign && !plain ? (/^-/.test(text) ? " down" : /^\+/.test(text) ? " up" : "") : "";
  return <data value={String(v)} className={`n${tone}`}>{text}</data>;
}

export const Unknown = ({ why }: { why?: string }) => (
  <span className="unknown" title={why ?? "The backend has no value for this"}>{NOT_KNOWN}</span>
);

export const T = ({ v, style }: { v: string | null | undefined; style?: "time" | "short" | "full" }) =>
  v ? <time dateTime={v}>{when(v, style)}</time> : <Unknown />;

export const W = ({ v }: { v: string | null | undefined }) => (v ? <>{words(v)}</> : <Unknown />);

export type Tone = "good" | "warn" | "bad" | "plain";
const SIGN: Record<Tone, string> = { good: "✓", warn: "!", bad: "×", plain: "–" };

/** State is never colour alone: a sign and a word go with it. */
export const Badge = ({ tone = "plain", children }: { tone?: Tone; children: ReactNode }) => (
  <span className={`badge ${tone}`}><i aria-hidden="true">{SIGN[tone]}</i>{children}</span>
);

export const Side = ({ v }: { v: string | null | undefined }) =>
  v ? <strong className="side">{v === "NO_TRADE" ? "NO TRADE" : v}</strong> : <Unknown />;

export function Tile({ label, children, note }: { label: string; children: ReactNode; note?: ReactNode }) {
  return (
    <div className="tile">
      <dt>{label}</dt>
      <dd>{children}</dd>
      {note ? <dd className="soft">{note}</dd> : null}
    </div>
  );
}

export const Tiles = ({ children }: { children: ReactNode }) => <dl className="tiles">{children}</dl>;

/** Label and value, one under the other. */
export const Facts = ({ rows }: { rows: [string, ReactNode][] }) => (
  <dl className="facts">
    {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}
  </dl>
);

export interface Column<R> {
  name: string;
  cell: (r: R) => ReactNode;
  num?: boolean;
  title?: string;
}

export function Table<R>({ rows, columns, id, empty, pick, picked, caption, most }: {
  rows: R[];
  columns: Column<R>[];
  id: (r: R, i: number) => string;
  empty: string;
  pick?: (r: R) => void;
  picked?: string | null;
  caption?: string;
  most?: number;
}) {
  const [all, showAll] = useState(false);
  if (rows.length === 0) return <p className="empty">{empty}</p>;
  const shown = most && !all ? rows.slice(0, most) : rows;
  return (
    <>
      <div className="scroll" tabIndex={0} role="group" aria-label={caption}>
        <table>
          {caption ? <caption>{caption}</caption> : null}
          <thead>
            <tr>{columns.map((c) => <th key={c.name} className={c.num ? "num" : ""} title={c.title} scope="col">{c.name}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map((r, i) => {
              const key = id(r, i);
              return (
                <tr key={key} data-id={key} className={key === picked ? "picked" : ""}>
                  {columns.map((c, n) => (
                    <td key={c.name} className={c.num ? "num" : ""}>
                      {pick && n === 0
                        ? <button className="link" aria-pressed={key === picked} onClick={() => pick(r)}>{c.cell(r)}</button>
                        : c.cell(r)}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {shown.length < rows.length ? <button onClick={() => showAll(true)}>Show all {rows.length}</button> : null}
    </>
  );
}

const LABEL = {
  OK: null,
  PARTIAL: ["warn", "Incomplete"],
  STALE: ["bad", "Out of date"],
  EMPTY: ["plain", "Nothing yet"],
  ERROR: ["bad", "Error"],
} as const;

export function Panel<T>({ title, from, children, wide }: {
  title: string;
  from: { answer: Answer<T> | null; failed: string | null };
  children: (d: T) => ReactNode;
  wide?: boolean;
}) {
  const a = from.answer;
  const label = a ? LABEL[a.status] : null;
  return (
    <section className={`panel${wide ? " wide" : ""}`} data-section={a?.section} data-status={a?.status}>
      <header>
        <h2>{title}</h2>
        {label ? <Badge tone={label[0]}>{label[1]}</Badge> : null}
        {a?.as_of ? <span className="soft asof">data of <T v={a.as_of} style="time" /></span> : null}
      </header>
      {from.failed ? (
        <p className="problem" role="alert">
          Could not refresh: {from.failed}.{a ? <> Shown is the answer of <T v={a.generated_at} style="time" />.</> : null}
        </p>
      ) : null}
      {a && a.missing.length > 0 ? <Missing items={a.missing} status={a.status} /> : null}
      {a ? (a.data !== null ? children(a.data) : null) : from.failed ? null : <p className="empty">Loading</p>}
    </section>
  );
}

function Missing({ items, status }: { items: string[]; status: Status }) {
  if (status === "EMPTY") return <p className="empty">{sentence(items[0] ?? "")}{items.length > 1 ? `, and ${items.length - 1} more` : ""}</p>;
  if (status === "ERROR") return <p className="problem" role="alert">This part failed: {items.join("; ")}</p>;
  if (items.length <= 2) return <p className="missing">Not complete: {items.join("; ")}</p>;
  return (
    <details className="missing">
      <summary>{items.length} things are missing</summary>
      <ul>{items.map((m, i) => <li key={i}>{m}</li>)}</ul>
    </details>
  );
}

export const Lines = ({ items, none = "none" }: { items: ReactNode[]; none?: string }) =>
  items.length ? <ul className="lines">{items.map((x, i) => <li key={i}>{x}</li>)}</ul> : <span className="soft">{none}</span>;

export function Choice({ label, options, value, onChange }: {
  label: string; options: [string, string][]; value: string; onChange: (v: string) => void;
}) {
  return (
    <div className="choice" role="group" aria-label={label}>
      {options.map(([v, text]) => <button key={v} aria-pressed={v === value} onClick={() => onChange(v)}>{text}</button>)}
    </div>
  );
}
