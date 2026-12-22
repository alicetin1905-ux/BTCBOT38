import { type PointerEvent, useId, useLayoutEffect, useRef, useState } from "react";
import { type Kind, format, when } from "./format";

export interface Point {
  at: string;
  label?: string;
  v: number | null; // null = not measured: the line stops there
}

/** About four round numbers that enclose the values. */
export function ticks(low: number, high: number): number[] {
  const span = high > low ? high - low : Math.abs(high) * 0.1 || 1; // a flat line has no span
  const raw = span / 4;
  const size = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * size).find((s) => s >= raw * (1 - 1e-9)) ?? raw;
  const first = Math.floor(low / step + 1e-9);
  const last = Math.max(Math.ceil(high / step - 1e-9), first + 1);
  return Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(12)));
}

function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, set] = useState(640);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const see = new ResizeObserver(() => set(Math.max(240, el.clientWidth)));
    see.observe(el);
    set(Math.max(240, el.clientWidth));
    return () => see.disconnect();
  }, []);
  return [ref, width];
}

/** One measure over time. One series, so the title names it and there is no legend. */
export function Line({ title, points, kind, height = 200, zero = false, limit }: {
  title: string; points: Point[]; kind: Kind; height?: number; zero?: boolean;
  limit?: { v: number; name: string };
}) {
  const [box, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const name = useId();
  const known = points.filter((p): p is Point & { v: number } => p.v !== null);
  if (known.length < 2) {
    return (
      <figure className="chart">
        <figcaption>{title}</figcaption>
        <p className="empty">{known.length === 0 ? "Not measured yet" : "One measurement so far: a line needs two"}</p>
      </figure>
    );
  }
  const values = known.map((p) => p.v).concat(limit ? [limit.v] : [], zero ? [0] : []);
  const marks = ticks(Math.min(...values), Math.max(...values));
  const [low, high] = [marks[0] as number, marks[marks.length - 1] as number];
  const text = marks.map((t) => format(String(t), kind === "usdt" || kind === "bps" ? "num" : kind));
  const left = Math.max(...text.map((t) => t.length)) * 7 + 12;
  const [right, top, foot] = [12, 10, 22];
  const start = Date.parse((points[0] as Point).at);
  const span = Math.max(1, Date.parse((points[points.length - 1] as Point).at) - start);
  const x = (p: Point) => left + ((Date.parse(p.at) - start) / span) * (width - left - right);
  const y = (v: number) => top + ((high - v) / (high - low)) * (height - top - foot);

  let path = "";
  let pen = false;
  const lonely: (Point & { v: number })[] = [];
  points.forEach((p, i) => {
    if (p.v === null) return void (pen = false);
    path += `${pen ? "L" : "M"}${x(p).toFixed(1)},${y(p.v).toFixed(1)}`;
    if (!pen && (points[i + 1]?.v ?? null) === null) lonely.push(p as Point & { v: number });
    pen = true;
  });

  const move = (e: PointerEvent<SVGSVGElement>) => {
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
    let best = 0;
    points.forEach((p, i) => {
      if (Math.abs(x(p) - px) < Math.abs(x(points[best] as Point) - px)) best = i;
    });
    setAt(best);
  };
  const here = at !== null ? points[at] : undefined;
  const says = (p: Point) => (p.v === null ? "not measured" : format(String(p.v), kind));
  const label = (p: Point) => p.label ?? when(p.at);
  const step = Math.max(1, Math.ceil(points.length / Math.max(2, Math.floor((width - left) / 110))));

  return (
    <figure className="chart">
      <figcaption id={name}>{title}</figcaption>
      <div ref={box} className="plot">
        <svg
          width={width} height={height} role="img" aria-labelledby={name} tabIndex={0}
          onPointerMove={move} onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)}
          onKeyDown={(e) => {
            const go = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
            if (go === undefined) return;
            e.preventDefault();
            setAt(Math.min(points.length - 1, Math.max(0, (at ?? points.length - 1) + (at === null ? 0 : go))));
          }}
        >
          {marks.map((t, i) => (
            <g key={t}>
              <line className="grid" x1={left} x2={width - right} y1={y(t)} y2={y(t)} />
              <text x={left - 8} y={y(t) + 4} textAnchor="end">{text[i]}</text>
            </g>
          ))}
          {points.map((p, i) =>
            i % step === 0 && x(p) < width - 60
              ? <text key={p.at} x={x(p)} y={height - 6}>{p.label ?? when(p.at, "time").slice(0, 5)}</text>
              : null,
          )}
          {limit ? (
            <>
              <line className="limit" x1={left} x2={width - right} y1={y(limit.v)} y2={y(limit.v)} />
              <text x={width - right} y={y(limit.v) - 6} textAnchor="end">{limit.name}</text>
            </>
          ) : null}
          <path className="line" d={path} />
          {lonely.map((p) => <circle key={p.at} className="dot" cx={x(p)} cy={y(p.v)} r={4} />)}
          {here ? <line className="cross" x1={x(here)} x2={x(here)} y1={top} y2={height - foot} /> : null}
          {here && here.v !== null ? <circle className="dot" cx={x(here)} cy={y(here.v)} r={4} /> : null}
        </svg>
        {here ? (
          <div className="tip" role="status" style={x(here) > width / 2 ? { right: width - x(here) + 10 } : { left: x(here) + 10 }}>
            <strong>{says(here)}</strong> <span>{label(here)}</span>
          </div>
        ) : null}
      </div>
      <details>
        <summary>Show as table</summary>
        <div className="scroll short"><table>
          <thead><tr><th scope="col">Time</th><th scope="col" className="num">{title}</th></tr></thead>
          <tbody>{points.map((p) => <tr key={p.at}><td>{label(p)}</td><td className="num">{says(p)}</td></tr>)}</tbody>
        </table></div>
      </details>
    </figure>
  );
}

/** How much of a limit is used. The colour says how serious, the words say how much. */
export function Meter({ label, used, limit, kind }: { label: string; used: string; limit: string; kind: Kind }) {
  const share = Number(limit) > 0 ? Math.min(1, Math.max(0, Number(used) / Number(limit))) : 1;
  const tone = share >= 0.8 ? "bad" : share >= 0.5 ? "warn" : "";
  return (
    <div className="meter">
      <div>
        <span>{label}</span>
        <span><data value={used}>{format(used, kind)}</data> of <data value={limit}>{format(limit, kind)}</data></span>
      </div>
      <div className={`track ${tone}`} role="meter" aria-label={label} aria-valuemin={0}
        aria-valuemax={Number(limit)} aria-valuenow={Number(used)}>
        <i style={{ width: `${share * 100}%` }} />
      </div>
    </div>
  );
}

/** Resting orders within the first 5, 10 and 20 price levels, both sides. */
export function Depth({ bids, asks }: { bids: Record<string, string>; asks: Record<string, string> }) {
  const levels = Object.keys(bids).sort((a, b) => Number(a) - Number(b));
  const most = Math.max(...levels.flatMap((l) => [Number(bids[l]), Number(asks[l] ?? 0)]), 1);
  const bar = (side: string, v: string | undefined) => (
    <div className="row" title={`${side}: ${format(v, "usdt")} USDT`}>
      <i className={side} style={{ width: `${(Number(v ?? 0) / most) * 70}%` }} />
      <data value={v ?? ""}>{format(v, "int")}</data>
    </div>
  );
  return (
    <figure className="chart depth">
      <figcaption>Resting orders in USDT</figcaption>
      <p className="legend"><span><i className="bids" />Bids</span><span><i className="asks" />Asks</span></p>
      {levels.map((l) => (
        <div className="group" key={l}><span>{l} levels</span><div>{bar("bids", bids[l])}{bar("asks", asks[l])}</div></div>
      ))}
    </figure>
  );
}

export interface Interval { name: string; mid: number | null; low: number | null; high: number | null; n: number; verdict: string }

/** A difference with its uncertainty. An interval over zero proves nothing. */
export function Intervals({ title, rows }: { title: string; rows: Interval[] }) {
  const [box, width] = useWidth();
  const known = rows.filter((r) => r.mid !== null && r.low !== null && r.high !== null);
  if (known.length === 0) return null;
  const marks = ticks(Math.min(0, ...known.map((r) => r.low as number)), Math.max(0, ...known.map((r) => r.high as number)));
  const [low, high] = [marks[0] as number, marks[marks.length - 1] as number];
  const left = Math.min(180, width * 0.38);
  const x = (v: number) => left + ((v - low) / (high - low)) * (width - left - 16);
  const tall = known.length * 26 + 28;
  return (
    <figure className="chart">
      <figcaption>{title}</figcaption>
      <div ref={box} className="plot">
        <svg width={width} height={tall} role="img" aria-label={title}>
          {marks.map((t) => (
            <g key={t}>
              <line className={t === 0 ? "axis" : "grid"} x1={x(t)} x2={x(t)} y1={4} y2={tall - 22} />
              <text x={x(t)} y={tall - 6} textAnchor="middle">{format(String(t), "num", true)}</text>
            </g>
          ))}
          {known.map((r, i) => (
            <g key={r.name}>
              <title>{`${r.name}: ${format(r.mid, "r", true)} (${format(r.low, "r", true)} to ${format(r.high, "r", true)}), ${r.n} trades`}</title>
              <rect className="hit" x={0} y={i * 26 + 4} width={width} height={26} />
              <text x={left - 12} y={i * 26 + 21} textAnchor="end">{r.name}</text>
              <line className="line" x1={x(r.low as number)} x2={x(r.high as number)} y1={i * 26 + 17} y2={i * 26 + 17} />
              <circle className="dot" cx={x(r.mid as number)} cy={i * 26 + 17} r={4.5} />
            </g>
          ))}
        </svg>
      </div>
    </figure>
  );
}

