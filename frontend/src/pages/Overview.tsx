import { useSection } from "../api";
import { Line } from "../charts";
import { words, sentence } from "../format";
import type { Market, Risk, System } from "../types";
import { Badge, N, Panel, T, Table, Tile, Tiles, Unknown, W } from "../ui";
import { DayRisk } from "./Trading";

export function Overview() {
  const market = useSection<Market>("market");
  const risk = useSection<Risk>("risk");
  const system = useSection<System>("system");
  return (
    <>
      <Panel title="Market" from={market} wide>
        {(d) => (
          <>
            <Tiles>
              <Tile label="BTC price" note={<><N v={d.btc.change_24h_pct} kind="pct" sign /> in 24 hours</>}>
                <N v={d.btc.last_price} kind="price" />
              </Tile>
              <Tile label="BTC regime (4H)"><W v={d.btc.regime} /></Tile>
              <Tile label="BTC influence on longs" note={`average of ${d.btc_influence.coins} coins, 50 = neutral`}>
                <N v={d.btc_influence.average_long_score} kind="score" />
              </Tile>
              <Tile label="Volatility (1H)" note="average candle range"><N v={d.btc.volatility_pct} kind="pct" /></Tile>
              <Tile label="Breadth" note={`${d.breadth.measured} coins measured over 24 hours`}>
                <N v={d.breadth.rising} kind="int" /> up, <N v={d.breadth.falling} kind="int" /> down
              </Tile>
              <Tile label="Funding rate BTC" note={<>next <T v={d.btc.next_funding_time} /></>}>
                <N v={d.btc.funding_rate} kind="rate" sign plain />
              </Tile>
              <Tile label="Open interest BTC"><N v={d.btc.open_interest} kind="int" /></Tile>
              <Tile label="Market data">
                <Badge tone={d.market_status === "LIVE" ? "good" : d.market_status === "NO DATA" ? "bad" : "warn"}>{words(d.market_status)}</Badge>
              </Tile>
            </Tiles>
            <Line title="BTC price, last 24 hours (USDT)" kind="price"
              points={d.btc_prices.map((p) => ({ at: p.at, v: p.price === null ? null : Number(p.price) }))} />
          </>
        )}
      </Panel>
      <Panel title="Account today" from={risk}>{(d) => <DayRisk d={d} />}</Panel>
      <Panel title="Can new positions be opened?" from={system}>
        {(d) => (
          <>
            <p className="verdict">
              {d.entries_allowed ? <Badge tone="good">The data allows it</Badge> : <Badge tone="bad">Blocked by a health check</Badge>}
            </p>
            <ul className="lines">
              {d.checks.filter((c) => d.blocking.includes(c.name)).map((c) => (
                <li key={c.name}><strong>{words(c.name)}</strong>: {c.detail}</li>
              ))}
            </ul>
            <p className="soft">{sentence(d.note)}.</p>
          </>
        )}
      </Panel>
      <Panel title="Coins" from={market} wide>
        {(d) => (
          <Table rows={d.coins} id={(c) => c.symbol} empty="No coins are configured" columns={[
            { name: "Coin", cell: (c) => c.symbol },
            { name: "Price", num: true, cell: (c) => <N v={c.last_price} kind="price" /> },
            { name: "24 hours", num: true, cell: (c) => <N v={c.change_24h_pct} kind="pct" sign /> },
            { name: "Turnover 24 h", num: true, cell: (c) => <N v={c.turnover_24h} kind="int" /> },
            { name: "Funding rate", num: true, cell: (c) => <N v={c.funding_rate} kind="rate" sign plain /> },
            { name: "Open interest", num: true, cell: (c) => <N v={c.open_interest} kind="int" /> },
            { name: "Spread", num: true, cell: (c) => <N v={c.spread_bps} kind="bps" /> },
            { name: "Order book", cell: (c) => <W v={c.microstructure} /> },
            { name: "Received", cell: (c) => c.at ? <>{c.current ? null : <Badge tone="bad">old</Badge>} <T v={c.at} style="time" /></> : <Unknown /> },
          ]} />
        )}
      </Panel>
    </>
  );
}
