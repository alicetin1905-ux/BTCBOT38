"""The study as one HTML page without outside files, and as CSV."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from html import escape
from pathlib import Path

from btcbot.contracts.research import (
    BacktestResult,
    BacktestRun,
    BacktestTrade,
    EquityPoint,
    HoldoutUse,
    Outcome,
    Sample,
    StrategyStudy,
)

Journals = Mapping[str, Sequence[BacktestTrade]]
Curves = Mapping[str, Sequence[EquityPoint]]
_WIDE, _LEFT, _RIGHT = 760, 64, 16


# ------------------------------------------------------------------------ CSV
def write_csv(folder: Path, run_id: str, journals: Journals, curves: Curves) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    trades, equity = folder / f"{run_id}-trades.csv", folder / f"{run_id}-equity.csv"
    names = list(BacktestTrade.model_fields)
    with trades.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["account", *names])
        for k, v in journals.items():
            for t in v:
                row = t.model_dump(mode="json") | {"exits": " ".join(t.exits)}
                w.writerow([k, *(row[n] for n in names)])
    with equity.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["account", "day", "equity", "drawdown_pct"])
        for k, c in curves.items():
            w.writerows([k, p.day.isoformat(), p.equity, round(p.drawdown_pct, 4)] for p in c)
    return [trades, equity]


# --------------------------------------------------------------------- pieces
class Markup(str):
    """HTML made here. Every other text is escaped."""

    __slots__ = ()


def _safe(x: str) -> str:
    return x if isinstance(x, Markup) else escape(x)


def _n(x: object, digits: int = 2, sign: bool = False, unit: str = "") -> str:
    if x is None:
        return "-"
    return f"{float(x):{'+' if sign else ''},.{digits}f}{unit}"  # type: ignore[arg-type]


def _r(s: Sample) -> str:
    if s.average_r is None:
        return "-"
    span = f" ({s.low:+.2f} to {s.high:+.2f})" if s.low is not None and s.high is not None else ""
    return f"{s.average_r:+.3f} R{span}"


def _table(head: Sequence[str], rows: Iterable[Sequence[str]], text: int = 1) -> str:
    """``text``: the number of leading columns that hold words."""

    def cells(tag: str, row: Sequence[str]) -> str:
        return "".join(
            f"<{tag}{'' if i < text else ' class=n'}>{_safe(x)}</{tag}>" for i, x in enumerate(row)
        )

    body = "".join(f"<tr>{cells('td', r)}</tr>" for r in rows)
    return f"<div class=scroll><table><tr>{cells('th', head)}</tr>{body}</table></div>"


def _ticks(low: float, high: float) -> list[float]:
    """About four round numbers that enclose the values."""
    span = max(high - low, 1e-9)
    raw = span / 4
    size = 10.0 ** math.floor(math.log10(raw))
    step = next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= raw)
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [k * step for k in range(first, last + 1)]


def _line(
    points: Sequence[EquityPoint], start: date, end: date, kind: str, first: float, name: str
) -> str:
    """Equity in USDT, or drawdown in percent. One series, with a crosshair."""
    draw = kind == "drawdown"
    values = [-p.drawdown_pct if draw else float(p.equity) for p in points]
    tall, top, foot = (110 if draw else 190), 10, 22
    ticks = _ticks(min([*values, 0.0 if draw else first]), max([*values, 0.0 if draw else first]))
    low, high = ticks[0], ticks[-1]
    days = max(1, (end - start).days)

    def x(d: date) -> float:
        return _LEFT + (d - start).days / days * (_WIDE - _LEFT - _RIGHT)

    def y(v: float) -> float:
        return top + (high - v) / (high - low or 1) * (tall - top - foot)

    def number(t: float) -> str:
        """As many decimals as the smallest step needs, and never "-0"."""
        digits = next((n for n in (0, 1, 2) if all(abs(v - round(v, n)) < 1e-9 for v in ticks)), 3)
        return f"{round(t, digits) + 0.0:,.{digits}f}"

    grid = "".join(
        f"<line class=g x1={_LEFT} x2={_WIDE - _RIGHT} y1={y(t):.1f} y2={y(t):.1f} />"
        f"<text x={_LEFT - 8} y={y(t) + 4:.1f} text-anchor=end>"
        f"{number(t)}{'%' if draw else ''}</text>"
        for t in ticks
    )
    years = range(start.year, end.year + 1)
    marks = [d for y_ in years for m in (1, 7) if start <= (d := date(y_, m, 1)) <= end]
    grid += "".join(
        f"<text x={x(d):.1f} y={tall - 6} text-anchor=middle>{d:%b %Y}</text>"
        for d in marks
        if _LEFT + 20 < x(d) < _WIDE - 40
    )
    # Days without a position have no point: the balance stays what it was.
    path = f"M{x(start):.1f},{y(0.0 if draw else first):.1f}"
    path += "".join(f"H{x(p.day):.1f}V{y(v):.1f}" for p, v in zip(points, values, strict=True))
    path += f"H{x(end):.1f}"
    data = [
        [f"{p.day}", round(x(p.day), 1), round(v, 2)] for p, v in zip(points, values, strict=True)
    ]
    label = f"{name}: {'drawdown in percent' if draw else 'equity in USDT'}"
    return (
        f'<svg viewBox="0 0 {_WIDE} {tall}" role=img aria-label="{escape(label)}" class=line'
        f' data-unit="{"%" if draw else " USDT"}" data-points="{escape(json.dumps(data))}">'
        f'{grid}<path class=s1 d="{path}" />'
        f"<line class=cross y1={top} y2={tall - foot} /></svg>"
    )


def _bars(rows: Sequence[tuple[str, float, str]], unit: str, label: str) -> str:
    """Horizontal bars around zero. ``rows``: name, value, tooltip."""
    if not rows:
        return "<p>No trades.</p>"
    left, band = 190, 30
    low, high = min(0.0, *(v for _, v, _ in rows)), max(0.0, *(v for _, v, _ in rows))
    ends = 64  # room for the number at the tip
    a, b = left + (ends if low < 0 else 0), _WIDE - ends
    scale = (b - a) / ((high - low) or 1)
    zero = a - low * scale
    out = []
    for i, (name, v, tip) in enumerate(rows):
        y, w = i * band + 6, abs(v) * scale
        x = zero if v >= 0 else zero - w
        side = "start" if v >= 0 else "end"
        at = zero + w + 6 if v >= 0 else zero - w - 6
        round_ = min(4.0, w)
        # Rounded at the data end, square at the baseline.
        if v >= 0:
            d = f"M{x:.1f},{y}h{w - round_:.1f}q{round_},0 {round_},4v10q0,4 -{round_},4H{x:.1f}z"
        else:
            d = f"M{zero:.1f},{y}h-{w - round_:.1f}q-{round_},0 -{round_},4"
            d += f"v10q0,4 {round_},4H{zero:.1f}z"
        out.append(
            f'<g class=bar tabindex=0 data-tip="{escape(f"{name}: {tip}")}">'
            f"<rect class=hit x=0 y={i * band} width={_WIDE} height={band} />"
            f"<text x={left - 10} y={y + 13} text-anchor=end>{escape(name)}</text>"
            f'<path class={"pos" if v >= 0 else "neg"} d="{d}" />'
            f"<text class=v x={at:.1f} y={y + 13} text-anchor={side}>{v:+.2f}{unit}</text></g>"
        )
    tall = len(rows) * band
    axis = f"<line class=axis x1={zero:.1f} x2={zero:.1f} y1=0 y2={tall} />"
    return (
        f'<svg viewBox="0 0 {_WIDE} {tall}" role=img aria-label="{escape(label)}">'
        f"{''.join(out)}{axis}</svg>"
    )


def _cost_bars(rows: Sequence[tuple[str, BacktestResult]]) -> str:
    """Fees, slippage and funding paid, stacked per strategy."""
    parts = [("Fees", "s1"), ("Slippage", "s2"), ("Funding paid", "s3")]
    legend = "".join(f"<span><i class={c}></i>{n}</span>" for n, c in parts)
    amounts = [(k, [float(r.fees), float(r.slippage), max(0.0, float(r.funding))]) for k, r in rows]
    most = max((sum(v) for _, v in amounts), default=0) or 1
    left, band, out = 190, 30, []
    for i, (name, values) in enumerate(amounts):
        x, y = float(left), i * band + 6
        out.append(f"<text x={left - 10} y={y + 13} text-anchor=end>{escape(name)}</text>")
        for (part, colour), v in zip(parts, values, strict=True):
            w = v / most * (_WIDE - left - 80)
            if w > 0:
                tip = escape(f"{name}, {part.lower()}: {v:,.2f} USDT")
                out.append(
                    f'<rect class="{colour} bar" tabindex=0 data-tip="{tip}"'
                    f" x={x:.1f} y={y} width={max(1.0, w - 2):.1f} height=18 />"
                )
            x += w
        out.append(f"<text class=v x={x + 6:.1f} y={y + 13}>{sum(values):,.0f}</text>")
    return (
        f"<p class=legend>{legend}</p>"
        f'<svg viewBox="0 0 {_WIDE} {len(amounts) * band}" role=img'
        f' aria-label="Costs in USDT per strategy">{"".join(out)}</svg>'
    )


_ICON = {
    Outcome.PASS: ("✓", "good"),
    Outcome.FAIL: ("✕", "bad"),
    Outcome.INCONCLUSIVE: ("?", "warn"),
    Outcome.NOT_RUN: ("-", "none"),
}


def _badge(o: Outcome) -> Markup:
    icon, css = _ICON[o]
    words = escape(o.value.replace("_", " ").lower())
    return Markup(f'<span class="badge {css}"><b>{icon}</b> {words}</span>')


# ----------------------------------------------------------------------- page
def _tiles(r: BacktestResult) -> str:
    items = [
        ("Net result", _n(r.net_pnl, 0, True, " USDT")),
        ("Return", _n(r.return_pct, 1, True, "%")),
        ("Average per trade", _n(r.expectancy_r, 3, True, " R")),
        ("Profit factor", _n(r.profit_factor)),
        ("Largest drawdown", _n(r.max_drawdown_pct, 1, unit="%")),
        ("Closed trades", f"{r.total_trades:,}"),
    ]
    return (
        "<div class=tiles>"
        + "".join(f"<div><span>{k}</span><strong>{v}</strong></div>" for k, v in items)
        + "</div>"
    )


def _compare(rows: Sequence[tuple[str, BacktestResult]]) -> str:
    def row(name: str, f: object) -> list[str]:
        return [name, *(f(r) for _, r in rows)]  # type: ignore[operator]

    interval = lambda r: (  # noqa: E731
        "-" if r.expectancy_low is None else f"{r.expectancy_low:+.3f} to {r.expectancy_high:+.3f}"
    )
    return _table(
        ["", *(k for k, _ in rows)],
        [
            row("Starting balance", lambda r: _n(r.starting_balance)),
            row("Ending balance", lambda r: _n(r.ending_balance)),
            row("Gross result", lambda r: _n(r.gross_pnl, sign=True)),
            row("Fees", lambda r: _n(r.fees)),
            row("Slippage", lambda r: _n(r.slippage)),
            row("Funding", lambda r: _n(r.funding)),
            row("Net result", lambda r: _n(r.net_pnl, sign=True)),
            row("Return", lambda r: _n(r.return_pct, 1, True, "%")),
            row("Closed trades", lambda r: f"{r.total_trades}"),
            row("Open at the end", lambda r: f"{r.open_at_end}"),
            row("Win rate", lambda r: _n(r.win_rate and r.win_rate * 100, 1, unit="%")),
            row("Average win", lambda r: _n(r.average_win, sign=True)),
            row("Average loss", lambda r: _n(r.average_loss, sign=True)),
            row("Average per trade", lambda r: _n(r.expectancy, sign=True)),
            row("Average R", lambda r: _n(r.expectancy_r, 3, True)),
            row("95% interval of average R", interval),
            row("Profit factor", lambda r: _n(r.profit_factor)),
            row("Largest drawdown", lambda r: _n(r.max_drawdown_pct, 1, unit="%")),
            row("Sharpe", lambda r: _n(r.sharpe)),
            row("Sortino", lambda r: _n(r.sortino)),
            row("Calmar", lambda r: _n(r.calmar)),
            row("Funding moments without a rate", lambda r: f"{r.missing_funding:,}"),
        ],
    )


def _groups(r: BacktestResult) -> str:
    rows = [
        [
            kind,
            name,
            f"{x.trades}",
            _n(x.net_pnl, sign=True),
            _n(x.win_rate * 100, 0, unit="%"),
            _n(x.average_r, 3, True),
        ]
        for kind, part in (
            ("Direction", r.by_direction),
            ("Coin", r.by_symbol),
            ("Regime", r.by_regime),
            ("Month", r.by_month),
        )
        for name, x in part.items()
    ]
    head = ["Group", "", "Trades", "Net USDT", "Won", "Average R"]
    return _table(head, rows, 2) if rows else "<p>No trades.</p>"


def _strategy(s: StrategyStudy) -> str:
    w, m = s.walk_forward, s.monte_carlo
    verdicts = _table(
        ["Stage", "Outcome", "Why"],
        [
            [v.stage.value.replace("_", " ").lower(), _badge(v.outcome), v.reason]
            for v in s.verdicts
        ],
        3,
    )
    scenarios = _table(
        ["The same signals with", "Trades", "Average R", "Net USDT", "Largest drawdown"],
        [
            [
                name,
                f"{r.total_trades}",
                _n(r.expectancy_r, 3, True),
                _n(r.net_pnl, sign=True),
                _n(r.max_drawdown_pct, 1, unit="%"),
            ]
            for name, r in [
                ("standard costs", s.standard),
                *s.costs.items(),
                ("limit entry (may not fill)", s.limit_entry),
            ]
        ]
        + [
            [
                "adverse funding, always paid",
                f"{s.adverse_funding.trades}",
                _n(s.adverse_funding.average_r, 3, True),
                "-",
                "-",
            ]
        ],
    )
    regimes = _bars(
        [(k, x.average_r or 0.0, f"{_r(x)}, {x.trades} trades") for k, x in s.regimes.items()],
        " R",
        f"{s.strategy_id}: average R per market regime",
    )
    windows = _table(
        [
            "Test window",
            "Parameters chosen before it",
            "Training R",
            "Test R",
            "Trades",
            "Standard R",
        ],
        [
            [
                f"{f.test_start:%Y-%m-%d}",
                f.chosen,
                _n(f.train.average_r, 2, True),
                _n(f.test.average_r, 2, True),
                f"{f.test.trades}",
                _n(f.standard_test.average_r, 2, True),
            ]
            for f in w.folds
        ],
        2,
    )
    near = _bars(
        [
            (k.partition(" ")[2], x.average_r or 0.0, f"{_r(x)}, {x.trades} trades")
            for k, x in s.variants.items()
        ],
        " R",
        f"{s.strategy_id}: average R with neighbouring parameters",
    )
    luck = (
        "<p>No trades.</p>"
        if m is None
        else _table(
            [f"{m.runs:,} other histories with the same trades", ""],
            [
                ["Median drawdown", _n(m.median_drawdown_pct, 1, unit="%")],
                ["Drawdown exceeded in 1 of 20", _n(m.drawdown_95_pct, 1, unit="%")],
                ["Probability of ruin", _n(m.ruin_probability * 100, 1, unit="%")],
                ["Probability of ending with a loss", _n(m.loss_probability * 100, 1, unit="%")],
                [
                    "Final balance / start: 5%, 50%, 95%",
                    f"{m.end_low:.2f}, {m.end_median:.2f}, {m.end_high:.2f}",
                ],
            ],
        )
    )
    share = "-" if w.windows_positive is None else f"{w.windows_positive:.0%}"
    p = "-" if s.overfit_probability is None else f"{s.overfit_probability:.0%}"
    d = "-" if s.deflated_sharpe is None else f"{s.deflated_sharpe:.0%}"
    refused = _table(
        ["Signals without a trade: failed check", "Setups"],
        [[k, f"{v}"] for k, v in sorted(s.standard.refusals.items(), key=lambda kv: -kv[1])],
    )
    return f"""<section><h2>{escape(s.strategy_id)} {escape(s.strategy_version)}</h2>
{_tiles(s.standard)}{verdicts}
<h3>Costs and entry</h3>{scenarios}
<h3>Average R per market regime</h3>{regimes}
<h3>Walk-forward</h3><p>All test windows together: chosen parameters {_r(w.chosen)},
{w.chosen.trades} trades; standard parameters {_r(w.standard)}. Windows positive: {share}.
Probability of overfitting: {p}. Probability that the Sharpe ratio is not luck: {d}.</p>
<details><summary>{len(w.folds)} windows</summary>{windows}</details>
<h3>Neighbouring parameters</h3>{near}
<h3>Monte Carlo</h3>{luck}
<details><summary>By direction, coin, regime and month</summary>{_groups(s.standard)}</details>
<details><summary>{s.signals} setups, and why some were not traded</summary>{refused}</details>
</section>"""


def _final(uses: Sequence[HoldoutUse]) -> str:
    if not uses:
        return "<p>Not opened. It opens for a strategy only after all other stages have passed.</p>"
    return _table(
        ["Strategy", "Outcome", "Why", "Trades", "Average R", "Net USDT", "Earlier looks"],
        [
            [
                f"{u.strategy_id} {u.strategy_version}",
                _badge(u.verdict.outcome),
                u.verdict.reason,
                f"{u.result.total_trades}",
                _n(u.result.expectancy_r, 3, True),
                _n(u.result.net_pnl, sign=True),
                f"{u.earlier_uses}",
            ]
            for u in uses
        ],
        3,
    )


def html(run: BacktestRun, curves: Curves, uses: Sequence[HoldoutUse] = ()) -> str:
    start, end = run.period_start.date(), run.period_end.date()
    rows = [(s.strategy_id, s.standard) for s in run.strategies]
    everything = [*rows, ("portfolio", run.portfolio)]
    stages = [v.stage for v in run.strategies[0].verdicts]
    overview = _table(
        ["", *(k for k, _ in rows)],
        [
            [
                stage.value.replace("_", " ").lower(),
                *(
                    _badge(next(v.outcome for v in s.verdicts if v.stage is stage))
                    for s in run.strategies
                ),
            ]
            for stage in stages
        ],
        9,
    )
    charts = "".join(
        f"<h3>{escape(k)}</h3>"
        + _line(curves[k], start, end, "equity", float(r.starting_balance), k)
        + _line(curves[k], start, end, "drawdown", 0, k)
        for k, r in everything
    )
    data = _table(
        [
            "Coin",
            "First candle",
            "Last candle",
            "5M candles",
            "Missing",
            "Longest gap",
            "Funding rates",
            "Sources",
        ],
        [
            [
                k,
                f"{c.first:%Y-%m-%d}",
                f"{c.last:%Y-%m-%d}",
                f"{c.bars:,}",
                f"{c.missing_bars:,}",
                f"{c.longest_gap_minutes} min",
                f"{c.funding_rates:,}",
                ", ".join(f"{s} {n:,}" for s, n in c.sources.items()),
            ]
            for k, c in run.coverage.items()
        ],
    )
    limits = "".join(f"<li>{escape(x)}</li>" for x in run.limitations)
    return f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>Backtest {escape(run.run_id)}</title><style>{_CSS}</style></head><body><main>
<h1>Backtest {start} to {end}</h1>
<p>Run {escape(run.run_id)}. {", ".join(run.symbols)}. {run.evaluations:,} moments evaluated.
Paper trading only. A simulation of the past is no promise about the future.</p>
<h2>Verdict per strategy</h2>{overview}
<h2>All strategies on one account</h2>{_tiles(run.portfolio)}
<h2>Comparison</h2><p>Every strategy traded alone on its own account.</p>{_compare(everything)}
<h2>Equity and drawdown</h2>{charts}
<h2>Costs in USDT</h2>{_cost_bars(everything)}
<h2>Final test period: {end} to {run.data_end.date()}</h2>{_final(uses)}
{"".join(_strategy(s) for s in run.strategies)}
<h2>Data</h2>{data}<h2>Limitations</h2><ul>{limits}</ul>
</main><div id=tip hidden></div><script>{_JS}</script></body></html>"""


_CSS = """
:root{color-scheme:light;--bg:#fff;--ink:#191919;--soft:#666;--grid:#e6e6e6;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--neg:#ec4647;--good:#0aac23;--warn:#fbb315;--bad:#dc3c3d}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;
--soft:#9c9c9c;--grid:#333;--s1:#338ced;--s2:#e76624;--s3:#00a888;--neg:#eb6263}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,sans-serif}main{max-width:860px;margin:auto;padding:24px 16px 80px}
h1{font-size:26px}h2{font-size:20px;margin:40px 0 8px}h3{font-size:15px;margin:24px 0 6px}
section{border-top:1px solid var(--grid);margin-top:48px}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px;width:100%;margin:8px 0}
th,td{text-align:left;padding:5px 10px 5px 0;border-bottom:1px solid var(--grid);
vertical-align:top}th{color:var(--soft);font-weight:500}
.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:12px;
margin:12px 0}.tiles span{display:block;color:var(--soft);font-size:12px}
.tiles strong{font-size:20px;font-weight:600}
.badge{white-space:nowrap}.badge b{display:inline-block;width:18px;height:18px;line-height:18px;
text-align:center;border-radius:9px;font-size:11px;background:var(--grid);color:var(--ink)}
.badge.good b{background:var(--good);color:#191919}.badge.bad b{background:var(--bad);color:#fff}
.badge.warn b{background:var(--warn);color:#191919}
svg{display:block;width:100%;height:auto;margin:4px 0}svg text{fill:var(--soft);font-size:12px}
svg text.v{fill:var(--ink)}.g{stroke:var(--grid)}.axis{stroke:var(--soft)}
path.s1{fill:none;stroke:var(--s1);stroke-width:2;stroke-linejoin:round}
rect.s1,i.s1{fill:var(--s1);background:var(--s1)}.s2{fill:var(--s2);background:var(--s2)}
.s3{fill:var(--s3);background:var(--s3)}.pos{fill:var(--s1)}.neg{fill:var(--neg)}
.hit{fill:transparent}.bar:focus{outline:2px solid var(--soft)}
.cross{stroke:var(--soft);visibility:hidden}.legend span{margin-right:16px;font-size:13px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
details{margin:12px 0}summary{cursor:pointer}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);padding:6px 10px;
border-radius:6px;font-size:13px;max-width:320px;z-index:9}
"""

_JS = """
const tip=document.getElementById('tip');
function show(text,x,y){tip.textContent=text;tip.hidden=false;
 tip.style.left=Math.min(x+14,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=(y+14)+'px'}
function hide(){tip.hidden=true}
for(const b of document.querySelectorAll('.bar')){
 b.addEventListener('pointermove',e=>show(b.dataset.tip,e.clientX,e.clientY));
 b.addEventListener('pointerleave',hide);b.addEventListener('blur',hide);
 b.addEventListener('focus',()=>{const r=b.getBoundingClientRect();
  show(b.dataset.tip,r.left,r.bottom)})}
for(const s of document.querySelectorAll('svg.line')){
 const p=JSON.parse(s.dataset.points),c=s.querySelector('.cross');if(!p.length)continue;
 s.addEventListener('pointermove',e=>{const r=s.getBoundingClientRect();
  const x=(e.clientX-r.left)*s.viewBox.baseVal.width/r.width;let a=p[0];
  for(const q of p)if(Math.abs(q[1]-x)<Math.abs(a[1]-x))a=q;
  c.setAttribute('x1',a[1]);c.setAttribute('x2',a[1]);c.style.visibility='visible';
  show(a[2].toLocaleString('en')+s.dataset.unit+', '+a[0],e.clientX,e.clientY)});
 s.addEventListener('pointerleave',()=>{hide();c.style.visibility='hidden'})}
"""
