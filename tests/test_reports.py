"""Phase 12: daily, weekly and monthly reports, and the calendar of Brussels."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.contracts.common import Timeframe
from btcbot.contracts.memory import Alternative
from btcbot.contracts.operations import Basis, PeriodKind, PeriodReport, SectionState
from btcbot.contracts.paper import AccountKind
from btcbot.reporting import build as building
from btcbot.reporting import make as making
from btcbot.reporting.__main__ import main
from btcbot.reporting.build import LAYOUT, Facts, build
from btcbot.reporting.figures import drawdown_pct, figures, risk_adjusted
from btcbot.reporting.make import due, make, make_due
from btcbot.reporting.periods import current, midnight, period_of, previous
from btcbot.reporting.render import html
from btcbot.risk.engine import Evidence
from btcbot.storage.db import connect
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository
from tests.dashboard_helpers import CFG, COINS, as_paper, bars, build_world, scan
from tests.memory_helpers import record, result
from tests.paper_helpers import Desk, instrument, proposal
from tests.paper_helpers import hourly as hours

NOW = datetime(2026, 12, 22, 10, 0, 7, tzinfo=UTC)
ZONE = "Europe/Brussels"
DAY, WEEK, MONTH = PeriodKind.DAILY, PeriodKind.WEEKLY, PeriodKind.MONTHLY
D = Decimal
H = timedelta(hours=1)
Conn = sqlite3.Connection


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("reports") / "desk.sqlite"
    build_world(path, NOW)
    with closing(connect(str(path))) as c:
        as_paper(c)
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return path


@pytest.fixture
def conn(world: Path, tmp_path: Path) -> Iterator[Conn]:
    with closing(connect(shutil.copy(world, tmp_path / "desk.sqlite"))) as c:
        yield c


def part(r: PeriodReport, key: str) -> Any:
    return next(s for s in r.sections if s.key == key)


def of(conn: Conn, kind: PeriodKind, day: date, now: datetime = NOW) -> PeriodReport:
    return build(conn, CFG, period_of(kind, day, ZONE), now)


# ------------------------------------------------------- Brussels calendar
def test_a_day_has_23_24_or_25_hours() -> None:
    def length(d: date) -> timedelta:
        p = period_of(DAY, d, ZONE)
        return p.end - p.start

    assert length(date(2026, 12, 21)) == 24 * H
    assert length(date(2026, 3, 29)) == 23 * H  # the clock goes forward
    assert length(date(2026, 10, 25)) == 25 * H  # and back
    p = period_of(DAY, date(2026, 12, 21), ZONE)
    assert (p.start, p.end) == (
        datetime(2026, 12, 20, 23, tzinfo=UTC), datetime(2026, 12, 21, 23, tzinfo=UTC),
    )  # fmt: skip
    summer = period_of(DAY, date(2026, 7, 1), ZONE)
    assert summer.start == datetime(2026, 6, 30, 22, tzinfo=UTC)


@pytest.mark.parametrize("kind", PeriodKind)
def test_periods_follow_each_other_without_a_gap(kind: PeriodKind) -> None:
    p = period_of(kind, date(2025, 12, 1), ZONE)
    for _ in range({DAY: 800, WEEK: 110, MONTH: 26}[kind]):
        after = period_of(kind, p.last + timedelta(days=1), ZONE)
        assert after.start == p.end
        assert after.first == p.last + timedelta(days=1)
        assert previous(after, ZONE) == p
        for t in (p.start, p.end - timedelta(milliseconds=1)):
            assert current(kind, t, ZONE) == p
            assert p.holds(t)
        assert not p.holds(p.end)
        assert midnight(p.first, ZONE) == p.start
        p = after


def test_weeks_and_months_have_their_calendar_names() -> None:
    w = period_of(WEEK, date(2027, 1, 2), ZONE)  # a week of two years
    assert (w.label, w.first, w.last) == ("2026-W53", date(2026, 12, 28), date(2027, 1, 3))
    m = period_of(MONTH, date(2028, 2, 10), ZONE)
    assert (m.label, m.last) == ("2028-02", date(2028, 2, 29))


def test_a_trade_belongs_to_the_day_in_brussels(tmp_path: Path) -> None:
    """One closes at 23:55, one at 00:05 local time. In UTC both are 21 December."""
    path = str(tmp_path / "midnight.sqlite")
    d = Desk(CFG, AccountKind.STUDY, path, at=datetime(2026, 12, 21, 22, 45, tzinfo=UTC))
    for pid, symbol in (("before", "ETHUSDT"), ("after", "SOLUSDT")):
        p = proposal(proposal_id=pid, symbol=symbol, created_at=d.now)
        spec = instrument(symbol, retrieved_at=d.now - H)
        a = d.engine.submit(p, Evidence(instrument=spec, hourly=hours(), slippage_bps=D(1)), d.now)
        assert a.approved, a.rejection_reasons
        d.bar(100, 100, 100, 100, symbol=symbol)
        if pid == "after":
            d.now = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
        d.bar(100, 100, 90, 90, symbol=symbol)
    as_paper(d.conn)
    later = datetime(2026, 12, 23, 12, tzinfo=UTC)
    first, second = (of(d.conn, DAY, date(2026, 12, x), later) for x in (21, 22))
    for r, name in ((first, "before"), (second, "after")):
        assert [t["position_id"] for t in part(r, "executed").data["closed"]] == [name]
        assert part(r, "pnl").data["closed_trades"]["trades"] == 1
    # The one that closed later was still open when its day ended.
    opened = {t["position_id"]: t for t in part(first, "executed").data["opened"]}
    assert set(opened) == {"before", "after"}
    assert (opened["after"]["state"], opened["after"]["net_pnl"]) == ("OPEN", None)
    # And both days together are the whole result.
    both = part(of(d.conn, MONTH, date(2026, 12, 1), later), "result").data
    days = [D(part(r, "pnl").data["pnl"]) for r in (first, second)]
    assert sum(days) == D(both["pnl"]) == d.equity - CFG.account.starting_balance
    d.conn.close()


# ---------------------------------------------------------------- content
def test_every_item_of_the_specification_is_there() -> None:
    titles = {k: [t for _, t, _, _ in LAYOUT[k]] for k in PeriodKind}
    assert titles[DAY] == [
        "Market conditions", "BTC market analysis", "BTC influence on altcoins",
        "Strongest LONG candidates", "Strongest SHORT candidates", "NO TRADE decisions",
        "Executed paper trades", "Rejected setups", "Committee disagreements",
        "Strategy selection", "Microstructure conditions", "News and event risks",
        "Daily profit and loss", "Fees and funding", "Drawdown", "Risk limit status",
        "System health", "Learning observations",
    ]  # fmt: skip
    assert titles[WEEK] == [
        "Result of the week", "Win rate, profit factor and expectancy", "Strategy performance",
        "Coin performance", "Long and short performance", "Regime performance", "Drawdown",
        "Execution quality", "Missed opportunities", "False signals", "Strategy weaknesses",
        "Recommended research hypotheses",
    ]  # fmt: skip
    assert titles[MONTH] == [
        "Equity curve", "Monthly return", "Maximum drawdown", "Strategy comparison",
        "Risk-adjusted figures", "Regime analysis", "Statistical confidence",
        "Strategy stability", "Validation status",
    ]  # fmt: skip


@pytest.mark.parametrize("kind", PeriodKind)
def test_reports_can_be_made_from_everything_and_from_nothing(conn: Conn, kind: PeriodKind) -> None:
    r = of(conn, kind, date(2026, 12, 21))
    assert not [s.note for s in r.sections if "could not be made" in s.note]
    assert "<script" not in html(r)
    empty = of(connect(":memory:"), kind, date(2026, 12, 21))
    assert not [s.note for s in empty.sections if "could not be made" in s.note]
    assert {s.state for s in empty.sections} <= {
        SectionState.MISSING, SectionState.NOTHING, SectionState.PARTIAL,
    }  # fmt: skip
    if kind is DAY:  # not looked at is something else than nothing there
        assert part(empty, "events").state is SectionState.MISSING
    for s in empty.sections:  # nothing measured is never a zero result
        assert s.basis is not Basis.PAPER or s.state is SectionState.MISSING


def test_the_numbers_of_the_day_come_from_the_ledger(conn: Conn) -> None:
    r = of(conn, DAY, date(2026, 12, 21))
    t = part(r, "executed").data
    assert {x["position_id"] for x in t["closed"]} == {"won", "lost"}
    pnl, costs = part(r, "pnl").data, part(r, "costs").data
    assert D(pnl["pnl"]) == D(pnl["ending_equity"]) - D(pnl["starting_equity"])
    assert D(pnl["pnl"]) == D(pnl["booked"]) + D(pnl["change_in_unrealised"])
    p = period_of(DAY, date(2026, 12, 21), ZONE)
    rows = conn.execute("SELECT kind, amount, at_ms FROM account_ledger").fetchall()
    first, last = (int(t.timestamp()) * 1000 for t in (p.start, p.end))
    booked = [D(x["amount"]) for x in rows if x["kind"] != "START" and first <= x["at_ms"] < last]
    assert D(pnl["booked"]) == sum(booked)  # the starting money is no result
    fees = [-D(x["amount"]) for x in rows if x["kind"] == "FEE" and first <= x["at_ms"] < last]
    assert fees
    assert D(costs["fees_paid"]) == sum(fees)
    assert pnl["closed_trades"]["sufficient"] is False
    today = of(conn, DAY, date(2026, 12, 22))
    assert [x["position_id"] for x in part(today, "executed").data["opened"]] == ["open"]
    limits = part(today, "limits").data
    assert limits["limits"] == CFG.risk.model_dump(mode="json")
    assert limits["days"][0]["trades"] == 1


def test_candidates_without_approval_stay_observations(conn: Conn) -> None:
    r = of(conn, DAY, date(2026, 12, 22))
    (row,) = part(r, "long").data["strongest"]
    assert (row["symbol"], row["decision"], row["signal"]) == ("ETHUSDT", "NO_TRADE", "LONG")
    assert part(r, "short").data["setups"] == 0
    assert "no strategy is approved" in part(r, "strategies").note
    # Nothing is missing so far today; most of yesterday is, and the report says how much.
    assert part(r, "market").state is SectionState.COMPLETE
    yesterday = part(of(conn, DAY, date(2026, 12, 21)), "market")
    assert yesterday.state is SectionState.PARTIAL
    assert "candles of 5 minutes are missing" in yesterday.note


def test_the_report_says_how_much_was_measured(conn: Conn) -> None:
    r = of(conn, DAY, date(2026, 12, 22))
    for key in ("microstructure", "long", "no_trade", "system"):
        assert part(r, key).state is SectionState.PARTIAL, key
        assert "% of the" in part(r, key).note
    # One close, ten coins, and the scan of SOL failed: nine judgements.
    small, p = connect(":memory:"), period_of(DAY, date(2026, 12, 22), ZONE)
    for s in COINS:
        LiveRepository(small).add_scan(scan(s, p.start + timedelta(minutes=4)))
    assert Facts(small, CFG, p, p.start + timedelta(minutes=5)).coverage == (0, 0.9)


def test_a_report_does_not_know_what_happened_later(conn: Conn) -> None:
    f = Facts(conn, CFG, period_of(DAY, date(2026, 12, 21), ZONE), NOW)
    assert f.account is not None
    before = building.drawdown(f)[2]
    f.__dict__["account"] = replace(f.account, last_equity=D(1))  # all is lost on the 22nd
    f.__dict__.pop("curve", None)
    assert building.drawdown(f)[2] == before
    assert f.until == f.period.end


def test_no_result_is_no_win(conn: Conn) -> None:
    p = next(p for p in PaperRepository(conn).positions() if p.position_id == "won")
    zero = p.model_copy(update={"realised_pnl": p.fees_paid + p.funding_paid})
    assert zero.net_pnl == 0
    f = figures([zero], CFG)
    assert (f["winning_trades"], f["losing_trades"], f["win_rate"]) == (0, 0, 0)


def test_made_and_never_made_results_are_kept_apart(conn: Conn) -> None:
    memory = MemoryRepository(conn)
    r = record(NOW - 3 * H, "paper refused", kind="REJECTED", source="PAPER")
    memory.remember(r)
    memory.add_outcome(result(r, 2.5, alternative=Alternative.AS_SIGNALLED))
    week = of(conn, WEEK, date(2026, 12, 21))
    missed = part(week, "missed")
    assert missed.basis is Basis.HYPOTHETICAL
    assert missed.data["would_have_won"] == 2
    assert "never made" in missed.note
    assert D(str(part(week, "overall").data["trades"])) == 2  # only the real paper trades
    text = html(week)
    assert "Hypothetical: these trades were never made" in text
    assert text.count("Paper account (simulated money)") == 10
    month = of(conn, MONTH, date(2026, 12, 21))
    assert part(month, "validation").basis is Basis.SIMULATION


def test_a_study_account_is_no_paper_result(world: Path, tmp_path: Path) -> None:
    path = tmp_path / "study.sqlite"
    build_world(path, NOW)
    with closing(connect(str(path))) as c:
        r = of(c, DAY, date(2026, 12, 21))
    assert part(r, "pnl").state is SectionState.MISSING
    assert part(r, "pnl").note == "there is no paper account yet"


def test_one_broken_section_leaves_the_others(conn: Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: building.Facts) -> building.Part:
        raise RuntimeError("planted")

    changed = tuple((k, t, b, broken if k == "pnl" else f) for k, t, b, f in building.LAYOUT[DAY])
    monkeypatch.setattr(building, "LAYOUT", {**building.LAYOUT, DAY: changed})
    r = of(conn, DAY, date(2026, 12, 21))
    assert part(r, "pnl").state is SectionState.MISSING
    assert "planted" in part(r, "pnl").note
    assert part(r, "costs").state is SectionState.COMPLETE


# --------------------------------------------------------- once and final
def test_a_final_report_is_made_once(conn: Conn) -> None:
    live, day = LiveRepository(conn), period_of(DAY, date(2026, 12, 21), ZONE)
    stored = live.final_report(DAY, day.start)
    assert stored is not None
    assert stored.final
    again = make(conn, CFG, day, NOW + timedelta(days=3))
    assert again == stored
    n = len(live.reports())
    today = period_of(DAY, date(2026, 12, 22), ZONE)
    assert not make(conn, CFG, today, NOW).final
    assert not make(conn, CFG, today, NOW + H).final  # so far, and later so far
    assert len(live.reports()) == n + 2
    for sql in ("DELETE FROM period_reports", "UPDATE period_reports SET final=0"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)
    with pytest.raises(ValueError, match="not started"):
        make(conn, CFG, period_of(DAY, date(2026, 12, 23), ZONE), NOW)


def test_missing_reports_are_made_later_but_not_from_before_the_start(conn: Conn) -> None:
    """The invented desk started on 21 December; its report of that day exists."""
    later = datetime(2026, 12, 28, 12, tzinfo=UTC)
    labels = [p.label for p in due(conn, CFG, later)]
    assert labels == [
        "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-W52",
        "2026-12-27",
    ]  # fmt: skip
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    assert make_due(path, CFG, later) == labels
    assert make_due(path, CFG, later) == []
    assert due(connect(":memory:"), CFG, later) == []


def test_a_day_with_missing_candles_waits_for_repair(conn: Conn) -> None:
    end = datetime(2026, 12, 22, 23, tzinfo=UTC)

    def names(t: datetime) -> list[str]:
        return [p.label for p in due(conn, CFG, t)]

    assert names(end + 3 * H) == []
    assert names(end + making.WAIT) == ["2026-12-22"]
    market = MarketRepository(conn)
    for s in COINS:
        market.upsert_candles(bars(s, Timeframe.M5, end, 300, 100))
    assert names(end + timedelta(minutes=1)) == []  # the last data are still arriving
    assert names(end + timedelta(minutes=2)) == ["2026-12-22"]


# ------------------------------------------------------------ the figures
def test_figures_say_nothing_they_do_not_know() -> None:
    f = figures([], CFG)
    assert f["trades"] == 0
    for k in ("win_rate", "expectancy", "profit_factor", "average_r"):
        assert f[k] is None
    curve = [(date(2026, 1, 1) + timedelta(days=i), D(2000 + i * (-1) ** i)) for i in range(40)]
    short, long = risk_adjusted(D(2000), curve[:29]), risk_adjusted(D(2000), curve)
    assert short["sharpe"] is None
    assert short["note"] == "29 days, 30 needed"
    assert isinstance(long["sharpe"], float)


def test_drawdown_counts_from_the_top() -> None:
    days = [date(2026, 1, d) for d in range(1, 6)]
    curve = list(zip(days, map(D, (2100, 1890, 2000, 2200, 1980)), strict=True))
    assert drawdown_pct(D(2000), curve) == pytest.approx(10)
    assert drawdown_pct(D(2000), [(days[0], D(1900))]) == pytest.approx(5)
    assert drawdown_pct(D(2000), [(days[0], D(2100))]) == 0


# ---------------------------------------------------------- page and files
def test_text_from_outside_cannot_become_part_of_the_page(conn: Conn) -> None:
    r = of(conn, DAY, date(2026, 12, 21))
    bad = r.sections[0].model_copy(update={"data": {"title": "<script>alert(1)</script>"}})
    text = html(r.model_copy(update={"sections": (bad, *r.sections[1:])}))
    assert "<script" not in text
    assert "&lt;script&gt;" in text
    assert "Paper trading only." in text
    assert "http" not in text.split("</style>")[0]


def test_the_commands(world: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = shutil.copy(world, tmp_path / "desk.sqlite")
    db = ["--db", str(path)]
    assert main([*db, "make", "weekly", "--day", "2026-12-21", "--to", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main([*db, "list"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["label"] for r in rows} == {"2026-12-21", "2026-W52"}
    assert main([*db, "export", rows[-1]["report_id"], "--to", str(tmp_path / "out")]) == 0
    assert len(list((tmp_path / "out").iterdir())) == 2
    assert main([*db, "export", "nothing", "--to", str(tmp_path)]) == 1
    assert main([*db, "make", "daily", "--day", "2999-01-01"]) == 1
    assert main(["--db", str(tmp_path / "none"), "list"]) == 1
