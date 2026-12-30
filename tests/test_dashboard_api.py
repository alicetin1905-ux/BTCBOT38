"""Phase 12: the dashboard API against an invented desk (tests/dashboard_helpers.py)."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from btcbot.api import sections as api_sections
from btcbot.api.app import create_app
from btcbot.api.sections import DEPENDS, PER_COIN, VIEWS, Sections
from btcbot.contracts.operations import CandidateStage, SystemHealth
from btcbot.reporting.views import Source, View, risk, trading
from btcbot.storage import db as database
from btcbot.storage.db import connect
from btcbot.storage.live_repo import PLAN, TICKER, LiveRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.watchdog.checks import examine
from tests import ts_types
from tests.dashboard_helpers import CFG, COINS, build_world, floor5, ticker

NOW = datetime(2026, 12, 22, 10, 0, 7, tzinfo=UTC)
D = Decimal
HOST = {"host": "127.0.0.1:8000"}


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("world") / "desk.sqlite"
    build_world(path, NOW)
    return path


@pytest.fixture
def desk(world: Path, tmp_path: Path) -> Path:
    """A copy that a test may change."""
    with closing(sqlite3.connect(world)) as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return Path(shutil.copy(world, tmp_path / "desk.sqlite"))


def client(path: Path, now: Callable[[], datetime] | datetime = NOW) -> TestClient:
    clock = now if callable(now) else lambda: now
    return TestClient(create_app(db=path, clock=clock), headers=HOST)


def ask(c: TestClient, name: str, **params: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/dashboard/{name}", params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# ------------------------------------------------------- answers and types
#: Section -> the type with which the screen reads it.
SCREEN = {
    "market": "Market", "scanner": "Scanner", "committee": "Committee",
    "strategies": "Strategies", "trading": "Trading", "risk": "Risk",
    "structure": "Structure", "liquidity": "Liquidity", "orderflow": "OrderFlow",
    "btc": "Btc", "events": "Events", "memory": "Memory", "supervisor": "Supervisor",
    "system": "System", "reports": "Reports", "watching": "Watching",
    "ai-trial": "AiTrial",
}  # fmt: skip


def test_every_section_has_a_view_a_version_and_a_screen() -> None:
    assert set(VIEWS) == set(DEPENDS) == set(SCREEN)
    assert set(VIEWS) >= PER_COIN


@pytest.mark.parametrize("name", SCREEN)
def test_answers_have_the_form_the_screens_expect(world: Path, name: str) -> None:
    c, types = client(world), ts_types.load()
    for symbol in ("BTCUSDT", "ETHUSDT") if name in PER_COIN else ("BTCUSDT",):
        body = ask(c, name, symbol=symbol)
        assert body["section"] == name
        assert body["paper_trading_only"] is True
        assert body["status"] in ("OK", "PARTIAL")
        assert body["status"] == "OK" or body["missing"]
        assert types.errors(SCREEN[name], body["data"]) == []


@pytest.mark.parametrize("name", SCREEN)
def test_answers_without_any_data_have_that_form_too(tmp_path: Path, name: str) -> None:
    path = tmp_path / "none.sqlite"
    body = ask(client(path), name)
    assert body["status"] in ("EMPTY", "PARTIAL") or name == "system"
    assert body["missing"] or name == "system"
    assert ts_types.load().errors(SCREEN[name], body["data"]) == []
    assert not path.exists()  # looking makes nothing


def test_details_have_the_form_the_screens_expect(world: Path) -> None:
    c, types = client(world), ts_types.load()
    for d in ask(c, "committee")["data"]["decisions"]:
        body = c.get(f"/api/v1/committee/{d['decision_id']}").json()
        assert types.errors("Decision", body) == []
    t = ask(c, "trading")["data"]
    for p in t["open"] + t["closed"]:
        body = c.get(f"/api/v1/positions/{p['position_id']}").json()
        assert types.errors("PositionDetail", body) == []


def test_the_type_check_itself_finds_mistakes() -> None:
    t = ts_types.Types(
        "type Num = number | null; type L<T> = T[] | Record<string, T>;"
        "export interface A { a: string; b?: Num; c: { d: boolean }[]; e: L<Num> }"
    )
    good: dict[str, Any] = {"a": "x", "b": None, "c": [{"d": True}], "e": {"1": 2}}
    assert t.errors("A", good) == []
    bad: dict[str, Any]
    for bad in ({"a": 1}, {"b": "1"}, {"c": [{}]}, {"c": [{"d": 1}]}, {"e": ["x"]}):
        assert t.errors("A", good | bad), bad
    assert t.errors("A", {k: v for k, v in good.items() if k != "a"}) == ["A.a is missing"]


def test_unknown_names_are_404(world: Path) -> None:
    c = client(world)
    for path in (
        "dashboard/nothing",
        "dashboard/btc?symbol=PEPEUSDT",
        "committee/none",
        "positions/none",
        "reports/none",
        "reports/none/page",
    ):
        r = c.get(f"/api/v1/{path}")
        assert r.status_code == 404, path


# -------------------------------------------------------- it only looks
def test_nothing_can_be_changed_through_the_api(desk: Path) -> None:
    app = create_app(db=desk, clock=lambda: NOW)
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    assert len(routes) == 11
    assert {m for r in routes for m in r.methods or ()} <= {"GET", "HEAD"}
    before = hashlib.sha256(desk.read_bytes()).hexdigest()
    c = client(desk)
    for name in VIEWS:
        ask(c, name)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert c.request(method, f"/api/v1/dashboard/{name}").status_code == 405
    assert hashlib.sha256(desk.read_bytes()).hexdigest() == before
    with pytest.raises(sqlite3.OperationalError, match="readonly"), api_sections.reading(desk) as x:
        x.execute("DELETE FROM coin_scans")


def test_other_names_and_other_sites_are_refused(world: Path) -> None:
    c = client(world)
    assert c.get("/api/v1/account", headers={"host": "evil.example"}).status_code == 400
    for host in ("127.0.0.1:8000", "localhost:9", "[::1]:8000"):
        assert c.get("/health", headers={"host": host}).status_code == 200
    r = c.get("/api/v1/dashboard")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in r.headers


# ------------------------------------------------- old, missing, stale data
def test_old_data_is_never_shown_as_current(world: Path) -> None:
    c = client(world, NOW + timedelta(hours=1))
    for name in ("market", "scanner", "trading", "structure", "btc", "orderflow"):
        assert ask(c, name)["status"] == "STALE", name
    m = ask(c, "market")["data"]
    assert m["market_status"] == "NO DATA"
    assert m["btc"]["regime"] is None
    assert m["btc_influence"]["average_long_score"] is None
    assert not any(x["current"] for x in m["coins"])
    assert ask(c, "liquidity")["data"]["book"] is None
    rows = ask(c, "scanner")["data"]["rows"]
    assert {r["decision"] for r in rows} == {"NO_TRADE"}
    assert all("the judgement is too old" in r["reasons"] for r in rows)
    assert ask(c, "system")["data"]["entries_allowed"] is False


def test_a_part_that_is_missing_is_named(desk: Path) -> None:
    with closing(connect(str(desk))) as c:
        c.execute("DELETE FROM latest_views WHERE component='ticker' AND symbol='SOLUSDT'")
    body = ask(client(desk), "market")
    assert body["status"] == "PARTIAL"
    assert "no price of SOLUSDT was received yet" in body["missing"]
    sol = next(x for x in body["data"]["coins"] if x["symbol"] == "SOLUSDT")
    assert sol == {"symbol": "SOLUSDT", "current": False}
    assert body["data"]["breadth"]["measured"] == len(COINS) - 1


def test_a_broken_section_says_so_and_the_others_go_on(
    world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: Source) -> View:
        raise RuntimeError("planted")

    monkeypatch.setitem(VIEWS, "scanner", broken)
    c = client(world)
    r = c.get("/api/v1/dashboard/scanner")
    assert r.status_code == 500
    assert r.json()["status"] == "ERROR"
    assert r.json()["data"] is None
    assert "planted" in r.json()["missing"][0]
    assert ask(c, "market")["status"] in ("OK", "PARTIAL")


def test_a_database_of_an_older_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "old.sqlite"
    with monkeypatch.context() as m:
        every = database._available()
        # Without the tables of the trial. Those of version 13 are not read by the dashboard.
        m.setattr(database, "_available", lambda: every[:11])
        connect(str(path)).close()
    c = client(path)
    r = c.get("/api/v1/dashboard/market")
    assert r.status_code == 500
    assert "older than this program" in r.json()["missing"][0]
    assert c.get("/health").status_code == 200
    assert c.get("/api/v1/dashboard").json()["versions"] == {}


# ----------------------------------------------------- versions and stream
def test_a_version_changes_with_its_data_and_only_then(desk: Path) -> None:
    s = Sections(CFG, desk, lambda: NOW)
    first = s.versions()
    assert s.versions() == first
    assert s.answer("market", "BTCUSDT") is s.answer("market", "BTCUSDT")  # nothing new to make
    with closing(connect(str(desk))) as c:
        at = NOW - timedelta(milliseconds=1)
        LiveRepository(c).put(TICKER, "BTCUSDT", at, ticker("BTCUSDT", at, "99").model_dump_json())
    new = s.versions()
    changed = {k for k in new if new[k] != first[k]}
    assert changed == {k for k, (needs, _) in DEPENDS.items() if "live" in needs}
    body = s.answer("market", "BTCUSDT")
    assert body["version"] == new["market"]
    assert body["data"]["btc"]["last_price"] == "99"
    # Data that gets old changes the answer too, without anything new.
    later = Sections(CFG, desk, lambda: NOW + timedelta(minutes=2)).versions()
    assert later["market"] != new["market"]
    assert later["memory"] == new["memory"]


def test_many_windows_make_an_answer_once(world: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = VIEWS["risk"]

    def slow(x: Source) -> View:
        calls.append(1)
        time.sleep(0.05)
        return real(x)

    monkeypatch.setitem(VIEWS, "risk", slow)
    s, found = Sections(CFG, world, lambda: NOW), []
    jobs = [
        threading.Thread(target=lambda: found.append(s.answer("risk", "BTCUSDT"))) for _ in range(8)
    ]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    assert len(found) == 8
    assert len(calls) == 1


def test_the_stream_says_what_changed_and_nothing_else(
    desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("btcbot.api.stream.LOOK_SECONDS", 0.05)
    c = client(desk)
    with c.websocket_connect("/api/v1/stream", headers=HOST) as ws:
        first = ws.receive_json()
        assert set(first) == {"type", "at", "versions"}
        assert set(first["versions"]) == set(VIEWS)
        ws.send_text("DELETE FROM everything")  # the stream has no commands
        with closing(connect(str(desk))) as conn:
            conn.execute(
                "INSERT INTO health_changes (at_ms, name, state, detail) VALUES (1,'x','OK','x')"
            )
        second = ws.receive_json()
        assert set(second["versions"]) == {"system"}
        assert ask(c, "system")["version"] == second["versions"]["system"]


def test_a_quiet_stream_still_shows_that_it_lives(
    world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("btcbot.api.stream.LOOK_SECONDS", 0.02)
    monkeypatch.setattr("btcbot.api.stream.ALIVE_SECONDS", 0.1)
    with client(world).websocket_connect("/api/v1/stream", headers=HOST) as ws:
        assert ws.receive_json()["versions"]
        assert ws.receive_json()["versions"] == {}


def test_another_site_cannot_listen(world: Path) -> None:
    c = client(world)
    bad = HOST | {"origin": "http://evil.example"}
    with (
        pytest.raises(WebSocketDisconnect),
        c.websocket_connect("/api/v1/stream", headers=bad) as ws,
    ):
        ws.receive_json()
    good = HOST | {"origin": "http://127.0.0.1:8000"}
    with c.websocket_connect("/api/v1/stream", headers=good) as ws:
        assert ws.receive_json()["versions"]


# ------------------------------------------------------ account and history
def health(path: Path) -> SystemHealth:
    with closing(connect(str(path))) as c:
        return examine(c, CFG, NOW)


def test_the_account_on_the_screen_is_the_sum_of_the_ledger(world: Path) -> None:
    c = client(world)
    a, t = ask(c, "risk")["data"], ask(c, "trading")["data"]
    money = ("starting_balance", "wallet_balance", "equity", "unrealised_pnl", "used_margin",
             "available_margin")  # fmt: skip
    acc = {k: D(a["account"][k]) for k in money}
    with closing(connect(str(world))) as conn:
        ledger = PaperRepository(conn).ledger()
    booked = sum((e.amount for e in ledger), D(0))
    assert acc["wallet_balance"] == booked
    unrealised = sum(D(p["unrealised_pnl"]) for p in t["open"])
    assert acc["equity"] == booked + unrealised
    assert acc["unrealised_pnl"] == unrealised
    parts = sum(D(p["net_pnl"]) for p in t["open"] + t["closed"])
    assert booked == acc["starting_balance"] + parts
    assert acc["used_margin"] + acc["available_margin"] <= acc["equity"]
    assert D(a["equity_curve"][-1]["equity"]) == acc["equity"]
    assert D(a["day"]["pnl"]) == acc["equity"] - D(a["day"]["loss_limit"]) / D("0.15")
    results = t["results"]
    assert (results["trades"], results["winning_trades"], results["losing_trades"]) == (2, 1, 1)
    assert D(results["net_pnl"]) == sum(D(p["net_pnl"]) for p in t["closed"])
    # The older address gives the same account.
    old = c.get("/api/v1/account").json()
    assert D(str(old["account"]["equity"])) == acc["equity"]


def test_a_ledger_that_does_not_agree_blocks_new_entries(desk: Path) -> None:
    def check() -> tuple[str, str]:
        h = next(x for x in health(desk).checks if x.name == "profit and loss")
        return h.state.value, h.detail

    assert check()[0] == "OK"
    with closing(sqlite3.connect(desk)) as c:
        c.execute("UPDATE paper_account SET last_equity = '1234'")
        c.commit()
    state, detail = check()
    assert state == "FAILED"
    assert "1234 as stored" in detail
    assert "profit and loss" in ask(client(desk), "system")["data"]["blocking"]


def test_closed_trades_stay_available(world: Path) -> None:
    c = client(world, NOW + timedelta(days=900))
    t = ask(c, "trading")["data"]
    assert [p["symbol"] for p in t["closed"]] == ["SOLUSDT", "ETHUSDT"]  # newest first
    won = c.get("/api/v1/positions/won").json()
    states = [s["to_state"] for s in won["states"]]
    assert states[0] == "SETUP_DETECTED"
    assert states[-1] == won["position"]["state"]
    assert won["position"]["closed_at"]
    assert won["fills"][0]["purpose"] == "ENTRY"
    assert sum(D(f["quantity"]) for f in won["fills"][1:]) == D(won["fills"][0]["quantity"])
    assert sum(D(e["amount"]) for e in won["ledger"]) == D(won["position"]["net_pnl"])
    assert won["approval"]["approved"] is True
    # More trades than fit on the screen: the total is shown and each one can be opened.
    with closing(connect(str(world))) as conn:
        short = trading(Source(conn, CFG, NOW), closed=1).data
    assert len(short["closed"]) == 1
    assert short["closed_total"] == 2


def test_open_positions_survive_a_restart(world: Path) -> None:
    first = ask(client(world), "trading")["data"]
    again = ask(client(world), "trading")["data"]
    assert first == again
    (p,) = first["open"]
    assert p["position_id"] == "open"
    assert p["closed_at"] is None
    (o,) = first["pending"]
    assert o["symbol"] == "SOLUSDT"


# ---------------------------------------------------------------- the risk
def test_risk_values_are_the_configured_limits_and_can_be_followed(world: Path) -> None:
    body = ask(client(world), "risk")["data"]
    assert body["limits"] == CFG.risk.model_dump(mode="json")
    with closing(connect(str(world))) as conn:
        days = PaperRepository(conn).days()
    day = body["day"]
    assert D(day["loss_limit"]) == days[-1].start_of_day_equity * D("0.15")
    assert day["trades"] + day["trades_left"] == CFG.risk.max_new_trades_per_day
    assert day["locked"] is False
    assert day["trading_day"] == "2026-12-22"
    (p,) = ask(client(world), "trading")["data"]["open"]
    # What is lost if the stop is hit: distance, slippage, fees and the reserve for funding.
    q, price, stop = (D(p[k]) for k in ("open_quantity", "last_price", "current_stop_loss"))
    k, reserve = CFG.costs, CFG.paper.funding_reserve_pct / 100
    out = stop * (1 - k.base_slippage_bps / 10_000)
    fees = k.taker_fee_pct / 100 * (price + out) + reserve * price
    assert D(p["remaining_risk"]) == q * (price - out + fees)
    assert D(p["margin"]) <= D(body["account"]["equity"]) * CFG.risk.max_margin_per_trade_pct / 100


def test_a_risk_lock_is_shown_with_its_reason(desk: Path) -> None:
    with closing(connect(str(desk))) as c:
        repo = PaperRepository(c)
        today = repo.days()[-1]
        repo.save_day(today.model_copy(update={"locked_at": NOW, "lock_reason": "planted"}))
    with closing(connect(str(desk))) as conn:
        day = risk(Source(conn, CFG, NOW)).data["day"]
    assert day["locked"] is True
    assert day["lock_reason"] == "planted"


# ------------------------------------------------- committee and strategies
def test_disagreement_and_veto_are_visible(world: Path) -> None:
    c = ask(client(world), "committee")["data"]
    newest, older = c["decisions"]
    assert (newest["risk_veto"], newest["final_action"], newest["final_score"]) == (
        True, "NO_TRADE", None,
    )  # fmt: skip
    assert newest["disagreements"] >= 1
    assert older["disagreements"] == 0
    d = c["latest"]
    assert d["decision_id"] == newest["decision_id"]
    assert len(d["initial"]) == 5
    contrarian = next(a for a in d["revised"] if a["agent_role"] == "RISK_CONTRARIAN")
    assert (contrarian["direction"], contrarian["veto"]) == ("SHORT", True)
    assert contrarian["veto_reason"] == "synthetic veto"
    assert any("RISK_CONTRARIAN SHORT" in x for x in d["disagreements"])
    assert d["debate"]
    assert all(a["evidence"] for a in d["initial"])


def test_a_signal_without_approval_is_no_trade(world: Path) -> None:
    rows = ask(client(world), "scanner")["data"]["rows"]
    eth = rows[0]
    assert eth["symbol"] == "ETHUSDT"
    assert (eth["decision"], eth["signal"]) == ("NO_TRADE", "LONG")
    assert "no approved strategy: the signal is only for observation" in eth["reasons"]
    assert eth["take_profits"] == ["103", "105", "107"]
    sol = next(r for r in rows if r["symbol"] == "SOLUSDT")
    assert "synthetic failure" in sol["reasons"]


def test_watched_strategies_are_shown_apart_and_as_hypothetical(world: Path) -> None:
    d = ask(client(world), "watching")["data"]
    drift, other = d["watched"]
    assert (drift["strategy_id"], other["strategy_id"]) == ("drift", "chandelier")
    r = drift["result"]
    assert (r["trades"], drift["needed_trades"], r["enough"]) == (3, 100, False)
    assert r["expectancy_r"] == pytest.approx(1 / 3)
    assert r["average_without_best_5"] is None
    assert [t["net_r"] for t in drift["trades"]] == ["0.5", "-1.0", "1.5"]  # newest first
    assert (len(drift["open"]), drift["missing_bars"], drift["errors"]) == (1, 2, 1)
    assert (other["until"], other["result"], other["trades"]) == (None, None, [])
    assert "no order was placed" in d["note"]
    # Nothing of it is in the figures of the strategy, the account or the approval.
    strategies = ask(client(world), "strategies")["data"]["strategies"]
    row = next(s for s in strategies if s["strategy_id"] == "drift")
    assert (row["paper"]["trades"], row["may_give_candidates"], row["study"]) == (0, False, None)
    trading = ask(client(world), "trading")["data"]
    assert not any("watched" in p["position_id"] for p in trading["closed"])


def test_a_new_result_of_a_watch_reaches_the_screen(desk: Path) -> None:
    c = client(desk)
    before = ask(c, "watching")["version"]
    with closing(connect(str(desk))) as conn:
        repo = WatchRepository(conn)
        r = repo.result(repo.newest()["drift"].watch_id)
        assert r is not None
        repo.put_result(r.model_copy(update={"until": r.until + timedelta(minutes=5)}))
    assert ask(c, "watching")["version"] != before


def test_the_ai_trial_is_shown_apart_and_as_an_experiment(world: Path) -> None:
    body = ask(client(world), "ai-trial")
    d = body["data"]
    assert (body["status"], d["doing"]) == ("OK", "waiting for the next close")
    assert "experiment with paper money" in d["note"]
    ai, rules, practice = d["accounts"]
    assert (ai["side"], ai["start"], ai["balance"]) == ("AI", "2000.0", "2035")
    assert (ai["result"]["trades"], ai["result"]["enough"]) == (2, False)
    assert (rules["side"], rules["balance"], rules["trades"]) == ("RULES", None, [])
    assert (practice["side"], practice["balance"]) == ("PRACTICE", "1950")
    since = [datetime.fromisoformat(a["since"]) for a in (ai, rules, practice)]
    assert since[2] > since[1] == since[0] == datetime.fromisoformat(d["trial"]["started_at"])
    choices = d["practice"]["decisions"]
    assert [x["outcome"] for x in choices] == ["FULL", "TRADE", "TRADE"]  # newest first
    assert datetime.fromisoformat(choices[-1]["as_of"]) == since[2]
    assert not {x["decision_id"] for x in choices} & {x["decision_id"] for x in d["decisions"]}
    assert choices[1]["picks"][0]["check"].startswith("not entered: BTC opposes")
    assert (choices[2]["picks"][0]["check"], d["practice"]["enabled"]) == (
        "went to the Risk Engine", True,
    )  # fmt: skip
    assert [r["kept"] for r in d["playbook"]["rules"]] == [True, False]
    book = d["playbook"]
    assert (book["tried_in_total"], book["without"]) == (3, ["BEAR", "SIDEWAYS"])
    assert "tried" not in book  # only how many: it can be a long list
    assert [y["year"] for y in book["rules"][0]["design"]["years"]] == [2020, 2021, 2022]
    assert book["rules"][1]["without_cycle"]["average_r"] == 0.12
    assert book["rules"][1]["without_clusters"]["average_r"] == 0.12
    coins = d["liquidations"]["coins"]
    assert coins["BTCUSDT"]["real"] is None  # unknown, not zero
    assert coins["ETHUSDT"]["real"]["last_24h"]["heard_pct"] == 41
    assert d["liquidations_check"]["verdict"] == "too early to say"
    checks = [p["check"] for x in d["decisions"] for p in x["picks"]]
    assert [x["outcome"] for x in d["decisions"]] == [
        "UNAVAILABLE", "REJECTED", "TRADE", "NO_TRADE",
    ]  # fmt: skip
    assert checks == ["refused by the second reader", "went to the Risk Engine"]
    assert d["counts"]["TRADE"] == 1
    # Nothing of it is in the account, the strategies or the approvals.
    strategies = ask(client(world), "strategies")["data"]["strategies"]
    assert not [s for s in strategies if s["strategy_id"].startswith("ai:")]
    trading = ask(client(world), "trading")["data"]
    assert not any("tried" in p["position_id"] for p in trading["closed"])


def test_the_plan_of_the_ai_is_only_shown_while_it_says_something(desk: Path) -> None:
    def plan() -> Any:
        return ask(client(desk), "ai-trial")["data"]["plan"]

    found = plan()
    assert [(r["symbol"], r["true"], r["of"]) for r in found["rows"]] == [
        ("ETHUSDT", 2, 3), ("BTCUSDT", 0, 3),
    ]  # fmt: skip
    with closing(connect(str(desk))) as conn:
        views = LiveRepository(conn)
        at, _ = views.latest(PLAN)[""]
        views.put(PLAN, "", at, json.dumps(found | {"playbook_id": "another"}))
        assert plan() is None  # of strategies that were replaced
        views.put(PLAN, "", at, json.dumps(found))
        assert plan() == found
        conn.execute(
            "UPDATE latest_views SET at_ms = at_ms - 16 * 60000 WHERE component=?", (PLAN,)
        )
        assert plan() is None  # too old to say something about now


@pytest.mark.parametrize("practice", [False, True])
def test_a_new_decision_of_the_ai_reaches_the_screen(desk: Path, practice: bool) -> None:
    before = ask(client(desk), "ai-trial")["version"].split("/")[0]
    with closing(connect(str(desk))) as conn:
        repo = TrialRepository(conn, practice)
        trial = repo.newest()
        assert trial is not None
        d = repo.decisions(trial.trial_id)[0]
        late = {
            "decision_id": "trial-decide-9",
            "as_of": d.as_of + timedelta(minutes=1),
            "offered": (),
        }
        repo.add_decision(d.model_copy(update=late))
    assert ask(client(desk), "ai-trial")["version"].split("/")[0] != before


def test_what_became_of_every_candidate(world: Path, tmp_path: Path) -> None:
    rows = ask(client(world), "scanner")["data"]["candidates"]
    assert [r["stage"] for r in rows] == [x.value for x in reversed(CandidateStage)]  # newest first
    assert rows[0]["reasons"] == ["synthetic reason"]
    assert ask(client(tmp_path / "none.sqlite"), "scanner")["data"]["candidates"] == []


def test_enough_trades_come_before_two_lucky_ones() -> None:
    def row(e: float | None, sample: str) -> dict[str, Any]:
        verdict = {"stage": "SAMPLE_SIZE", "outcome": sample}
        return {"study": {"expectancy_r": e, "verdicts": [verdict]}}

    good, lucky, bad, none = (
        row(0.1, "PASS"), row(3.0, "FAIL"), row(-0.2, "PASS"), {"study": None},
    )  # fmt: skip
    from btcbot.reporting.views import _standing

    assert sorted([none, lucky, bad, good], key=_standing) == [good, bad, lucky, none]


def test_the_change_of_a_day_uses_the_bar_of_24_hours_ago(world: Path) -> None:
    from btcbot.contracts.common import Timeframe
    from btcbot.storage.market_repo import MarketRepository

    first = floor5(NOW) - timedelta(hours=24, minutes=5)
    with closing(connect(str(world))) as conn:
        (bar,) = MarketRepository(conn).get_candles(
            "ETHUSDT", Timeframe.M5, first, first + timedelta(minutes=5)
        )
    coins = ask(client(world), "market")["data"]["coins"]
    eth = next(x for x in coins if x["symbol"] == "ETHUSDT")
    assert eth["change_24h_pct"] == pytest.approx(float(D("101.5") / bar.close - 1) * 100)
