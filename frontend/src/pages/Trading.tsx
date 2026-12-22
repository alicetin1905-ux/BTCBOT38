import { useState } from "react";
import { useOne, useSection } from "../api";
import { Line, Meter } from "../charts";
import { words, sentence } from "../format";
import type { Position, PositionDetail, Results, Risk, Trading as Data } from "../types";
import { Badge, Facts, N, Panel, Side, T, Table, Tile, Tiles, W } from "../ui";

export function Trading() {
  const from = useSection<Data>("trading");
  const risk = useSection<Risk>("risk");
  const [picked, pick] = useState<string | null>(null);
  const toggle = (p: Position) => pick(p.position_id === picked ? null : p.position_id);
  return (
    <>
      <Panel title="Open positions" from={from} wide>
        {(d) => (
          <>
            {d.kind === "STUDY" ? <p className="missing">This is a study account: its trades did not pass every check of live paper trading.</p> : null}
            <Table rows={d.open} id={(p) => p.position_id} pick={toggle} picked={picked} empty="No open positions" columns={[
              { name: "Coin", cell: (p) => p.symbol },
              { name: "Side", cell: (p) => <Side v={p.direction} /> },
              { name: "Strategy", cell: (p) => p.strategy_id },
              { name: "Size", num: true, cell: (p) => <N v={p.open_quantity} kind="price" /> },
              { name: "Entry", num: true, cell: (p) => <N v={p.entry_price} kind="price" /> },
              { name: "Last price", num: true, cell: (p) => <N v={p.last_price} kind="price" /> },
              { name: "Stop", num: true, cell: (p) => <N v={p.current_stop_loss} kind="price" /> },
              { name: "Targets", num: true, cell: (p) => <Targets v={p.take_profits} /> },
              { name: "Leverage", num: true, cell: (p) => <><N v={p.leverage} />x</> },
              { name: "Used margin", num: true, cell: (p) => <N v={p.margin} kind="usdt" /> },
              { name: "Unrealised", num: true, cell: (p) => <N v={p.unrealised_pnl} kind="usdt" sign /> },
              { name: "Realised", num: true, cell: (p) => <N v={p.realised_pnl} kind="usdt" sign /> },
              { name: "Fees", num: true, cell: (p) => <N v={p.fees_paid} kind="usdt" /> },
              { name: "Funding", num: true, cell: (p) => <N v={p.funding_paid} kind="usdt" /> },
              { name: "Remaining risk", num: true, cell: (p) => <N v={p.remaining_risk} kind="usdt" /> },
            ]} />
            {d.pending.length ? (
              <>
                <h3>Waiting entry orders</h3>
                <Table rows={d.pending} id={(o) => o.order_id} empty="" columns={[
                  { name: "Coin", cell: (o) => o.symbol },
                  { name: "Side", cell: (o) => <Side v={o.direction} /> },
                  { name: "Type", cell: (o) => words(o.order_type) },
                  { name: "Size", num: true, cell: (o) => <N v={o.quantity} kind="price" /> },
                  { name: "Limit", num: true, cell: (o) => o.limit_price ? <N v={o.limit_price} kind="price" /> : "at market" },
                  { name: "Stop", num: true, cell: (o) => <N v={o.stop_loss} kind="price" /> },
                  { name: "Targets", num: true, cell: (o) => <Targets v={o.take_profits} /> },
                  { name: "Risk", num: true, cell: (o) => <N v={o.risk} kind="usdt" /> },
                  { name: "Expires", cell: (o) => o.expires_at ? <T v={o.expires_at} /> : "does not expire" },
                ]} />
              </>
            ) : null}
          </>
        )}
      </Panel>
      {picked ? <OnePosition id={picked} version={from.answer?.version ?? ""} /> : null}
      <Panel title="Account and risk" from={risk} wide>{(d) => <AccountRisk d={d} />}</Panel>
      <Panel title="Closed positions" from={from} wide>
        {(d) => (
          <>
            {d.results ? <ResultTiles r={d.results} /> : null}
            <Table rows={d.closed} id={(p) => p.position_id} pick={toggle} picked={picked} empty="No position was closed yet" most={25} columns={[
              { name: "Coin", cell: (p) => p.symbol },
              { name: "Side", cell: (p) => <Side v={p.direction} /> },
              { name: "Strategy", cell: (p) => p.strategy_id },
              { name: "Opened", cell: (p) => <T v={p.opened_at} /> },
              { name: "Closed", cell: (p) => <T v={p.closed_at} /> },
              { name: "Entry", num: true, cell: (p) => <N v={p.entry_price} kind="price" /> },
              { name: "First stop", num: true, cell: (p) => <N v={p.initial_stop_loss} kind="price" /> },
              { name: "Fees", num: true, cell: (p) => <N v={p.fees_paid} kind="usdt" /> },
              { name: "Funding", num: true, cell: (p) => <N v={p.funding_paid} kind="usdt" /> },
              { name: "Net PnL", num: true, cell: (p) => <N v={p.net_pnl} kind="usdt" sign /> },
              { name: "Result", num: true, cell: (p) => <N v={p.net_r} kind="r" sign /> },
            ]} />
            {d.closed_total > d.closed.length ? <p className="soft">The newest {d.closed.length} of {d.closed_total}.</p> : null}
          </>
        )}
      </Panel>
    </>
  );
}

const Targets = ({ v }: { v: string[] }) => <>{v.map((t, i) => <span key={i}>{i ? " / " : ""}<N v={t} kind="price" /></span>)}</>;

const ResultTiles = ({ r }: { r: Results }) => r.trades === 0 ? null : (
  <>
    <Tiles>
      <Tile label="Closed trades" note={<><N v={r.winning_trades} kind="int" /> won, <N v={r.losing_trades} kind="int" /> lost</>}><N v={r.trades} kind="int" /></Tile>
      <Tile label="Net PnL"><N v={r.net_pnl} kind="usdt" sign /></Tile>
      <Tile label="Win rate"><N v={r.win_rate} kind="share" /></Tile>
      <Tile label="Expectancy per trade"><N v={r.expectancy} kind="usdt" sign /></Tile>
      <Tile label="Profit factor"><N v={r.profit_factor} /></Tile>
      <Tile label="Average result"><N v={r.average_r} kind="r" sign /></Tile>
    </Tiles>
    <p className="soft">{sentence(r.note)}.</p>
  </>
);

export function DayRisk({ d }: { d: Risk }) {
  if (!d.account || !d.day) return null;
  const { account: a, day } = d;
  return (
    <>
      <Tiles>
        <Tile label="Equity"><N v={a.equity} kind="usdt" /></Tile>
        <Tile label="PnL today"><N v={a.daily_pnl} kind="usdt" sign /></Tile>
        <Tile label="Active positions"><N v={a.open_positions} kind="int" /> of <N v={d.limits.max_simultaneous_positions} kind="int" /></Tile>
        <Tile label="Trades today"><N v={day.trades} kind="int" /> of <N v={d.limits.max_new_trades_per_day} kind="int" /></Tile>
      </Tiles>
      <Meter label="Daily loss limit used (USDT)" used={day.loss_used} limit={day.loss_limit} kind="usdt" />
      <p>{day.locked ? <Badge tone="bad">Risk lock on: {day.lock_reason ?? "daily loss limit"}</Badge> : <Badge tone="good">Risk lock off</Badge>}</p>
    </>
  );
}

function AccountRisk({ d }: { d: Risk }) {
  const l = d.limits;
  const limits = (
    <Facts rows={[
      ["Risk per trade", <N v={l.risk_per_trade_pct} kind="pct" />],
      ["Margin per trade", <>at most <N v={l.max_margin_per_trade_pct} kind="pct" /></>],
      ["Leverage", <>at most <N v={l.max_leverage} />x, isolated margin</>],
      ["Daily loss", <>stops at <N v={l.max_daily_loss_pct} kind="pct" /></>],
      ["Risk after losses", <><N v={l.tiers.elevated_pct} kind="pct" />, <N v={l.tiers.severe_pct} kind="pct" />, then <N v={l.tiers.critical_pct} kind="pct" /></>],
    ]} />
  );
  const { account: a, portfolio: p, day } = d;
  if (!a || !p || !day || !d.equity_curve) return <><p>These limits will hold:</p>{limits}</>;
  const first = d.equity_curve[0];
  const points = [
    ...(first ? [{ at: before(first.day), label: "Start", v: Number(a.starting_balance) }] : []),
    ...d.equity_curve.map((c) => ({ at: `${c.day}T12:00:00Z`, label: c.day, v: Number(c.equity) })),
    ...(first && d.equity_curve.at(-1)?.day !== day.trading_day ? [{ at: `${day.trading_day}T12:00:00Z`, label: `${day.trading_day}, so far`, v: Number(a.equity) }] : []),
  ];
  return (
    <>
      <Tiles>
        <Tile label="Starting balance"><N v={a.starting_balance} kind="usdt" /></Tile>
        <Tile label="Current balance" note="without open results"><N v={a.wallet_balance} kind="usdt" /></Tile>
        <Tile label="Equity"><N v={a.equity} kind="usdt" /></Tile>
        <Tile label="Unrealised PnL"><N v={a.unrealised_pnl} kind="usdt" sign /></Tile>
        <Tile label="PnL today"><N v={a.daily_pnl} kind="usdt" sign /></Tile>
        <Tile label="Available margin"><N v={a.available_margin} kind="usdt" /></Tile>
        <Tile label="Used margin"><N v={a.used_margin} kind="usdt" /></Tile>
        <Tile label="Open risk" note="if every stop is hit, with costs"><N v={p.open_risk} kind="usdt" /></Tile>
        <Tile label="Active positions"><N v={a.open_positions} kind="int" /> of <N v={l.max_simultaneous_positions} kind="int" /></Tile>
        <Tile label="Trades today"><N v={day.trades} kind="int" /> of <N v={l.max_new_trades_per_day} kind="int" /></Tile>
        <Tile label="Largest drawdown" note={d.drawdown_note}><N v={d.max_drawdown_pct} kind="pct" /></Tile>
        <Tile label="Risk lock">{day.locked ? <Badge tone="bad">On</Badge> : <Badge tone="good">Off</Badge>}</Tile>
      </Tiles>
      {day.lock_reason ? <p className="problem">{day.lock_reason}</p> : null}
      <div className="columns">
        <div>
          <Meter label="Daily loss limit used (USDT)" used={day.loss_used} limit={day.loss_limit} kind="usdt" />
          <h3>Portfolio</h3>
          <Facts rows={[
            ["Long", <N v={p.long_notional} kind="usdt" />],
            ["Short", <N v={p.short_notional} kind="usdt" />],
            ["Net", <N v={p.net_notional} kind="usdt" sign plain />],
            ["If BTC jumps up", p.stress_up === null ? "not known" : <>lose <N v={p.stress_up} kind="usdt" /></>],
            ["If BTC drops", p.stress_down === null ? "not known" : <>lose <N v={p.stress_down} kind="usdt" /></>],
            ...Object.entries(p.correlations).map(([k, v]): [string, React.ReactNode] => [`Correlation ${k}`, <N v={v} />]),
          ]} />
        </div>
        <div>
          <Line title="Equity at the end of each day (USDT)" kind="usdt" points={points} />
          <h3>Limits</h3>{limits}
        </div>
      </div>
    </>
  );
}

function before(day: string): string {
  const d = new Date(`${day}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString();
}

function OnePosition({ id, version }: { id: string; version: string }) {
  const { data, failed } = useOne<PositionDetail>(`/api/v1/positions/${encodeURIComponent(id)}`, version);
  if (failed) return <p className="problem" role="alert">{failed}</p>;
  if (!data) return null;
  const a = data.approval;
  return (
    <section className="panel wide" data-position={id}>
      <header><h2>{data.position.symbol} <Side v={data.position.direction} />, step by step</h2></header>
      <div className="columns">
        <div>
          <h3>What happened</h3>
          <Table rows={data.states} id={(_, i) => String(i)} empty="Nothing stored" columns={[
            { name: "Time", cell: (s) => <T v={s.at} style="full" /> },
            { name: "State", cell: (s) => <W v={s.to_state} /> },
            { name: "Why", cell: (s) => sentence(s.reason) },
          ]} />
          <h3>Fills</h3>
          <Table rows={data.fills} id={(f) => f.fill_id} empty="Nothing was filled" columns={[
            { name: "Time", cell: (f) => <T v={f.at} style="full" /> },
            { name: "For", cell: (f) => words(f.purpose) },
            { name: "Size", num: true, cell: (f) => <N v={f.quantity} kind="price" /> },
            { name: "Price", num: true, cell: (f) => <N v={f.price} kind="price" /> },
            { name: "Fee", num: true, cell: (f) => <N v={f.fee} kind="usdt" /> },
          ]} />
        </div>
        <div>
          <h3>Bookings on the account</h3>
          <Table rows={data.ledger} id={(_, i) => String(i)} empty="No bookings" columns={[
            { name: "Time", cell: (e) => <T v={e.at} style="full" /> },
            { name: "Kind", cell: (e) => words(e.kind) },
            { name: "Amount", num: true, cell: (e) => <N v={e.amount} kind="usdt" sign /> },
          ]} />
          {a ? (
            <>
              <h3>Risk Engine</h3>
              <Facts rows={[
                ["Decision", a.approved ? "Approved" : "Refused"],
                ["Tier", <><W v={a.risk_tier} />, <N v={a.risk_pct_applied} kind="pct" /></>],
                ["Loss at the stop, with costs", <N v={a.risk_amount} kind="usdt" />],
                ["Size limited by", a.limited_by ? words(a.limited_by) : "the risk per trade"],
                ["Checks without data", a.waived.map(words).join(", ") || "none"],
              ]} />
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
}
