"""A stored report as one HTML page: no scripts, nothing loaded from elsewhere."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from html import escape
from typing import Any

from btcbot.backtest.report import _ticks
from btcbot.contracts.operations import Basis, PeriodReport, ReportSection, SectionState
from btcbot.core.time import to_local

_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_BASIS = {
    Basis.PAPER: "Paper account (simulated money)",
    Basis.OBSERVED: "Observed",
    Basis.SIMULATION: "Simulation on stored history",
    Basis.HYPOTHETICAL: "Hypothetical: these trades were never made",
}
_STATE = {
    SectionState.COMPLETE: "",
    SectionState.PARTIAL: "Incomplete",
    SectionState.NOTHING: "Nothing in this period",
    SectionState.MISSING: "Not measured",
}


def words(key: str) -> str:
    text = key.replace("_", " ").removesuffix(" pct") + (" (%)" if key.endswith("_pct") else "")
    text = re.sub(r"\bbps\b", "(bps)", text)
    return text if text.isupper() or re.search(r"[A-Z0-9]{3,}", text) else text.capitalize()


def number(x: float) -> str:
    """Four significant digits for small values, two decimals for large ones."""
    if x == int(x) and abs(x) < 1e15:
        return f"{int(x):,}"
    return f"{x:,.2f}" if abs(x) >= 100 else f"{x:.4g}"


def show(v: Any, zone: str) -> str:
    """Plain text of one value; the caller escapes it."""
    if v is None:
        return "not known"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int | float):
        return number(v)
    if isinstance(v, str):
        if _TIME.match(v):
            return f"{to_local(datetime.fromisoformat(v), zone):%Y-%m-%d %H:%M}"
        return number(float(v)) if _NUMBER.match(v) else v
    if isinstance(v, Mapping):
        return ", ".join(f"{words(str(k))}: {show(x, zone)}" for k, x in v.items()) or "none"
    return "; ".join(show(x, zone) for x in v) or "none"


def _is_number(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    return isinstance(v, int | float) or (isinstance(v, str) and bool(_NUMBER.match(v)))


def _table(rows: Sequence[Mapping[str, Any]], zone: str) -> str:
    keys = list(dict.fromkeys(k for r in rows for k in r))
    right = {k for k in keys if any(_is_number(r.get(k)) for r in rows)}

    def cell(tag: str, k: str, text: str) -> str:
        return f"<{tag}{' class=n' if k in right else ''}>{escape(text)}</{tag}>"

    head = "".join(cell("th", k, words(k)) for k in keys)
    body = "".join(
        f"<tr>{''.join(cell('td', k, show(r.get(k), zone)) for k in keys)}</tr>" for r in rows
    )
    return f"<div class=scroll><table><tr>{head}</tr>{body}</table></div>"


def _curve(data: Mapping[str, Any]) -> str:
    """Equity per day: one line, with the value of each day on hover."""
    points = [("start", float(data["start"]))]
    points += [(d["day"], float(d["equity"])) for d in data["days"]]
    wide, tall, left = 760, 200, 64
    ticks = _ticks(min(v for _, v in points), max(v for _, v in points))
    low, high = ticks[0], ticks[-1]

    def x(i: int) -> float:
        return left + i / max(1, len(points) - 1) * (wide - left - 16)

    def y(v: float) -> float:
        return 10 + (high - v) / ((high - low) or 1) * (tall - 40)

    grid = "".join(
        f"<line class=g x1={left} x2={wide - 16} y1={y(t):.1f} y2={y(t):.1f} />"
        f"<text x={left - 8} y={y(t) + 4:.1f} text-anchor=end>{t:,.0f}</text>"
        for t in ticks
    )
    path = "M" + "L".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    dots = "".join(
        f"<g><circle cx={x(i):.1f} cy={y(v):.1f} r=4 /><circle class=hit cx={x(i):.1f} "
        f"cy={y(v):.1f} r=12><title>{escape(d)}: {v:,.2f} USDT</title></circle></g>"
        for i, (d, v) in enumerate(points)
    )
    ends = (
        f"<text x={left} y={tall - 6}>start</text>"
        f"<text x={wide - 16} y={tall - 6} text-anchor=end>{escape(points[-1][0])}</text>"
    )
    return (
        f'<svg viewBox="0 0 {wide} {tall}" role=img aria-label="Equity in USDT">'
        f'{grid}{ends}<path d="{path}" />{dots}</svg>'
    )


def _content(data: Mapping[str, Any], zone: str) -> str:
    """Single values first, then one table per list or group of rows."""
    single, blocks = [], []
    for k, v in data.items():
        rows: list[Mapping[str, Any]] = []
        if isinstance(v, list) and v and all(isinstance(r, Mapping) for r in v):
            rows = v
        elif isinstance(v, Mapping) and v and all(isinstance(r, Mapping) for r in v.values()):
            rows = [{"name": name, **r} for name, r in v.items()]
        if rows:
            blocks.append(f"<h3>{escape(words(k))}</h3>{_table(rows, zone)}")
        else:
            single.append(f"<div><dt>{escape(words(k))}</dt><dd>{escape(show(v, zone))}</dd></div>")
    return (f"<dl>{''.join(single)}</dl>" if single else "") + "".join(blocks)


def _section(s: ReportSection, zone: str) -> str:
    state = f"<b class={s.state.value.lower()}>{_STATE[s.state]}</b>" if _STATE[s.state] else ""
    note = f"<p class=note>{escape(s.note)}</p>" if s.note else ""
    chart = _curve(s.data) if s.key == "equity" and s.data.get("days") else ""
    return (
        f"<section id={escape(s.key)}><h2>{escape(s.title)} {state}</h2>"
        f"<p class=basis>{_BASIS[s.basis]}</p>{note}{chart}{_content(s.data, zone)}</section>"
    )


def html(r: PeriodReport) -> str:
    z = r.timezone
    span = " to ".join(f"{to_local(t, z):%Y-%m-%d %H:%M}" for t in (r.period_start, r.period_end))
    made = f"{to_local(r.generated_at, z):%Y-%m-%d %H:%M}"
    unfinished = (
        "" if r.final else "<p class=note>This period is not over: the report is not final.</p>"
    )
    title = f"{r.kind.value.capitalize()} report {r.label}"
    return f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>
<h1>{escape(title)}</h1>
<p>{span}, {escape(z)}. Made at {made} by version {escape(r.code_version)}.<br>
<strong>Paper trading only.</strong> Simulated money, no real orders.</p>{unfinished}
{"".join(_section(s, z) for s in r.sections)}
</main></body></html>"""


_CSS = """
:root{color-scheme:light dark;--bg:#fff;--ink:#191919;--soft:#666;--grid:#e6e6e6;--s1:#257de0}
@media (prefers-color-scheme:dark){:root{--bg:#191919;--ink:#efefef;--soft:#9c9c9c;--grid:#333;
--s1:#338ced}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,sans-serif}main{max-width:960px;margin:auto;padding:24px 16px 80px}
h1{font-size:26px}h2{font-size:18px;margin:0}h3{font-size:14px;margin:20px 0 4px}
section{border-top:1px solid var(--grid);margin-top:28px;padding-top:20px}
.basis{color:var(--soft);font-size:13px;margin:0}.note{margin:8px 0}
h2 b{font-size:12px;font-weight:500;border:1px solid var(--soft);border-radius:4px;padding:1px 6px;
margin-left:8px;color:var(--soft);vertical-align:2px}
dl{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px 20px;
margin:12px 0}
dt{color:var(--soft);font-size:12px}dd{margin:0;overflow-wrap:anywhere}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px;width:100%}
th,td{text-align:left;padding:5px 12px 5px 0;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--soft);font-weight:500}.n{text-align:right;font-variant-numeric:tabular-nums}
svg{display:block;width:100%;height:auto;margin:12px 0}svg text{fill:var(--soft);font-size:12px}
.g{stroke:var(--grid)}path{fill:none;stroke:var(--s1);stroke-width:2}
circle{fill:var(--s1);opacity:0}g:hover circle:first-child{opacity:1}
.hit{fill:transparent;opacity:1}
"""
