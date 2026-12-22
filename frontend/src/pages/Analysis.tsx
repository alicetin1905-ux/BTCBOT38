import { type ReactNode, useState } from "react";
import { useInfo, useSection } from "../api";
import { Depth, Line } from "../charts";
import { TIMEFRAMES, format, listed, words, sentence } from "../format";
import type { Btc, Frame, Liquidity, OrderFlow, Structure, Zone } from "../types";
import { Badge, Choice, Facts, Lines, N, Panel, T, Table, Tile, Tiles, W } from "../ui";

export function Analysis() {
  const { coins } = useInfo();
  const [coin, setCoin] = useState(coins[0] ?? "BTCUSDT");
  return (
    <>
      <div className="wide"><Choice label="Coin" value={coin} onChange={setCoin} options={coins.map((c) => [c, c.replace(/USDT$/, "")])} /></div>
      <StructurePanel coin={coin} />
      <LiquidityPanel coin={coin} />
      <FlowPanel coin={coin} />
      <BtcPanel coin={coin} />
    </>
  );
}

const frames = <F,>(x: Record<string, F> | undefined): [string, F][] =>
  Object.entries(x ?? {}).sort((a, b) => Number(b[0]) - Number(a[0]));

const zoneColumns = [
  { name: "Kind", cell: (z: Zone) => words(z.kind) },
  { name: "From", num: true, cell: (z: Zone) => <N v={z.low} kind="price" /> },
  { name: "To", num: true, cell: (z: Zone) => <N v={z.high} kind="price" /> },
  { name: "Distance", num: true, cell: (z: Zone) => <N v={z.distance_pct} kind="pct" sign plain /> },
  { name: "Favours", cell: (z: Zone) => words(z.favours) },
];

function StructurePanel({ coin }: { coin: string }) {
  const from = useSection<Structure>("structure", coin);
  return (
    <Panel title={`Market structure ${coin}`} from={from} wide>
      {(d) => (
        <Table rows={frames(d.timeframes)} id={([k]) => k} empty="No timeframe can be used now" columns={[
          { name: "Timeframe", cell: ([k]) => TIMEFRAMES[k] ?? k },
          { name: "Closed at", cell: ([, f]) => <T v={f.last_bar_closed_at} /> },
          { name: "Close", num: true, cell: ([, f]) => <N v={f.close} kind="price" /> },
          { name: "Trend", cell: ([, f]) => <W v={f.trend} /> },
          { name: "Regime", cell: ([, f]) => <Regime f={f} /> },
          { name: "Last breaks", cell: ([, f]) => <Lines items={listed(f.valid_structure_events_oldest_first).slice(-2).map((e) => `${e.type} ${words(e.direction).toLowerCase()} at ${format(e.level, "price")}`)} /> },
          { name: "Last swings", cell: ([, f]) => listed(f.swings_oldest_first).slice(-3).map((s) => `${s.label ?? words(s.kind)} ${format(s.price, "price")}`).join(", ") || "none" },
          { name: "Nearest zones", cell: ([, f]) => <Lines items={listed(f.nearest_zones).slice(0, 2).map((z) => `${words(z.kind)} ${format(z.low, "price")} to ${format(z.high, "price")}`)} /> },
          { name: "RSI", num: true, cell: ([, f]) => <N v={f.indicators.rsi} kind="score" /> },
          { name: "ATR", num: true, cell: ([, f]) => <N v={f.indicators.atr_pct} kind="share" /> },
        ]} />
      )}
    </Panel>
  );
}

function Regime({ f }: { f: Frame }) {
  if (!f.regime?.primary) return <span className="unknown" title={listed(f.regime?.unavailable).join("; ")}>not known</span>;
  const also = listed(f.regime.secondary);
  return <>{words(f.regime.primary)}{also.length ? <span className="soft"> with {also.map(words).join(", ").toLowerCase()}</span> : null}</>;
}

function LiquidityPanel({ coin }: { coin: string }) {
  const from = useSection<Liquidity>("liquidity", coin);
  return (
    <Panel title="Liquidity" from={from}>
      {(d) => {
        const b = d.book;
        return (
          <>
            {b ? (
              <>
                <Tiles>
                  <Tile label="Spread"><N v={b.spread_bps} kind="bps" /></Tile>
                  {b.execution.map((e) => (
                    <Tile key={e.side} label={`${words(e.side)} for ${format(e.notional_usdt, "int")} USDT`} note={e.adequate ? "all limits met" : e.reasons.join("; ")}>
                      <N v={e.total_cost_bps} kind="bps" />
                    </Tile>
                  ))}
                </Tiles>
                {b.bid_depth_usdt && b.ask_depth_usdt ? <Depth bids={b.bid_depth_usdt} asks={b.ask_depth_usdt} /> : null}
                <h3>Large orders that rest</h3>
                <Table rows={b.walls} id={(_, i) => String(i)} empty="None now" most={6} columns={[
                  { name: "Side", cell: (w) => words(w.side) },
                  { name: "Price", num: true, cell: (w) => <N v={w.price} kind="price" /> },
                  { name: "USDT", num: true, cell: (w) => <N v={w.notional_usdt} kind="int" /> },
                  { name: "Age", num: true, cell: (w) => <><N v={w.age_seconds} kind="int" /> s</> },
                  { name: "State", cell: (w) => <W v={w.status} /> },
                ]} />
              </>
            ) : null}
            <h3>Nearest liquidity levels</h3>
            {frames(d.levels).filter(([, f]) => listed(f.nearest).length > 0).map(([k, f]) => (
              <Table key={k} caption={TIMEFRAMES[k] ?? k} rows={listed(f.nearest)} id={(_, i) => String(i)} empty="" columns={zoneColumns} />
            ))}
            {frames(d.levels).every(([, f]) => listed(f.nearest).length === 0) ? <p className="empty">No active level was found</p> : null}
          </>
        );
      }}
    </Panel>
  );
}

function FlowPanel({ coin }: { coin: string }) {
  const from = useSection<OrderFlow>("orderflow", coin);
  return (
    <Panel title="Order flow" from={from}>
      {(d) => {
        const c = d.current;
        if (!c) return null;
        const line = (k: "imbalance" | "spread_bps" | "open_interest") =>
          (d.history ?? []).map((h) => ({ at: h.at, v: h[k] === null ? null : Number(h[k]) }));
        return (
          <>
            <Tiles>
              <Tile label="State"><W v={c.state} /></Tile>
              <Tile label="Quality" note="0 to 100"><N v={c.quality_score} kind="score" /></Tile>
              <Tile label="Imbalance" note="-1 sellers, +1 buyers"><N v={c.imbalance} sign plain /></Tile>
              <Tile label="Volume delta (USDT)"><N v={c.cvd} kind="int" sign plain /></Tile>
              <Tile label="Bought per sold"><N v={c.buy_sell_ratio} /></Tile>
              <Tile label="Order book">{c.book_synchronised ? <Badge tone="good">In step</Badge> : <Badge tone="bad">Out of step</Badge>}</Tile>
            </Tiles>
            {c.reject_recommended ? <p className="missing">Trading this coin now is advised against.</p> : null}
            <Line title="Imbalance per minute, last 6 hours" kind="num" points={line("imbalance")} height={140} zero />
            <Line title="Spread per minute (bps)" kind="bps" points={line("spread_bps")} height={140} />
            <Line title="Open interest per minute" kind="int" points={line("open_interest")} height={140} />
            <details><summary>Reasons</summary><Lines items={c.reasons} /></details>
          </>
        );
      }}
    </Panel>
  );
}

function BtcPanel({ coin }: { coin: string }) {
  const from = useSection<Btc>("btc", coin);
  return (
    <Panel title="BTC influence" from={from} wide>
      {(d) => (
        <>
          <p className="soft">{sentence(d.meaning)}.</p>
          <div className="columns">
            <Table rows={d.coins} id={(r) => r.symbol} picked={coin} empty="No coin was judged yet" columns={[
              { name: "Coin", cell: (r) => r.symbol },
              { name: "For longs", num: true, cell: (r) => <N v={r.score.LONG} kind="score" /> },
              { name: "", cell: (r) => <W v={r.stance.LONG} /> },
              { name: "For shorts", num: true, cell: (r) => <N v={r.score.SHORT} kind="score" /> },
              { name: " ", cell: (r) => <W v={r.stance.SHORT} /> },
              { name: "Judged", cell: (r) => <>{r.current ? null : <Badge tone="bad">old</Badge>} <T v={r.at} style="time" /></> },
            ]} />
            <div>
              {coin === "BTCUSDT" ? <p className="empty">BTC has no influence on itself. Choose another coin.</p>
                : Object.entries(d.detail ?? {}).map(([side, x]) => (
                  <div key={side}>
                    <h3>{coin} {side}: {words(x.stance)}</h3>
                    <Facts rows={[
                      ["Score", <N v={x.score} kind="score" />],
                      ["Correlation", <><N v={x.correlation} /> <span className="soft">over {x.correlation_sample_size} bars</span></>],
                      ["BTC shock", x.btc_shock_detected ? <Badge tone="bad">Yes</Badge> : "no"],
                      ...Object.entries(x.features).slice(0, 6).map(([k, v]): [string, ReactNode] => [words(k), <N v={v} />]),
                    ]} />
                    <Lines items={listed(x.reasons)} />
                    {listed(x.unavailable_inputs).length ? <details><summary>Not available</summary><Lines items={listed(x.unavailable_inputs)} /></details> : null}
                  </div>
                ))}
            </div>
          </div>
        </>
      )}
    </Panel>
  );
}
