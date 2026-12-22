"""The risk audit of Phase 13: the rules of the specification under pressure.

A hostile year is played against the real engine with the real configuration: proposals at
every moment, in every direction, in a market that jumps. After every step the rules are
checked from outside, and at the end ``audit`` recalculates them from the stored rows. The
second half shows that ``audit`` does find a broken rule. All prices are invented.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import pytest

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction, Timeframe
from btcbot.contracts.paper import MarketStep
from btcbot.contracts.trading import OrderPurpose
from btcbot.core.time import local_date
from btcbot.quant.series import Bars
from btcbot.reporting import __main__ as cli
from btcbot.reporting.audit import audit
from tests.paper_helpers import BTC, ETH, SOL, D, Desk, T, instrument, proposal
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

HALF_HOUR = timedelta(minutes=30)
REAL = cfg()  # the default configuration: nothing is loosened


@lru_cache
def unrelated(hours: int) -> dict[str, Bars]:
    """1H bars of coins that have nothing to do with each other, so two positions may exist."""
    rng, out = random.Random(5), {}
    for s in (BTC, ETH, SOL):
        rows, last = [], 100.0
        for n in range(200 + hours):
            now = round(last * (1 + rng.gauss(0, 0.004)), 4)
            high, low = max(last, now), min(last, now)
            row = candle(n, last, high, low, now, tf=Timeframe.H1, start=T - timedelta(hours=200))
            rows.append(row.model_copy(update={"symbol": s}))
            last = now
        out[s] = Bars.from_candles(rows)
    return out


def play(
    seed: int, steps: int, path: str = ":memory:", gaps: float = 0
) -> tuple[Desk, Counter[str]]:
    """Every attempt that the rules forbid is really made."""
    rnd, k, seen = random.Random(seed), Desk(REAL, path=path), Counter[str]()
    price = {BTC: 100.0, ETH: 100.0, SOL: 100.0}
    stops: dict[str, Decimal] = {}
    sizes: dict[str, Decimal] = {}
    losses, zone = 0, REAL.reporting.timezone
    for n in range(steps):
        for s in price:
            if rnd.random() < 0.6:
                side = rnd.choice(["LONG", "SHORT"])
                sign, near = (1 if side == "LONG" else -1), D(str(round(price[s], 2)))
                gap = (near * D(str(rnd.choice([0.004, 0.01, 0.03, 0.08])))).quantize(D("0.01"))
                p = proposal(
                    side, symbol=s, proposal_id=f"{n}-{s}", created_at=k.now, entry_price=near,
                    stop_loss=near - sign * gap,
                    take_profits=tuple(near + sign * gap * D(x) for x in ("1.5", "2.5", "3.5")),
                )  # fmt: skip
                seen["asked"] += 1
                held = {x.symbol for x in k.engine.positions} | {x.symbol for x in k.engine.pending}
                locked = k.repo.days()[-1] if k.repo.days() else None
                a = k.submit(p, instrument=instrument(s, retrieved_at=k.now), hourly=unrelated(500))
                if s in held:
                    seen["second entry in a coin"] += 1
                    assert not a.approved
                if locked and locked.locked and locked.trading_day == local_date(k.now, zone):
                    seen["asked after the lock"] += 1
                    assert not a.approved
                if a.approved:
                    assert a.risk_pct_applied <= 5
                    seen["approved after a loss"] += losses > 0
        for s, before in list(price.items()):
            jump = rnd.gauss(0, 0.012) + (rnd.choice([-1, 1]) * 0.12 if rnd.random() < 0.04 else 0)
            # A gap opens beyond the stop: that loses more than was planned.
            o = before * (rnd.choice([0.8, 1.25]) if rnd.random() < gaps else 1)
            c = o * (1 + jump)
            price[s] = c if 5 < c < 5000 else 100.0
            high, low = max(o, c) * (1 + rnd.random() * 0.004), min(o, c) * (1 - rnd.random() / 250)
            k.engine.step(
                MarketStep(
                    symbol=s, start=k.now, end=k.now + HALF_HOUR,
                    open=D(f"{o:.4f}"), high=D(f"{high:.4f}"), low=D(f"{low:.4f}"),
                    close=D(f"{c:.4f}"), volume=D(rnd.choice([0, 50, 10**6])),
                ),
                None,
                {},
            )  # fmt: skip
        k.now += HALF_HOUR
        now = k.engine.positions
        seen["two at once"] += len(now) == 2
        assert len(now) <= 2
        for x in now:
            sign = 1 if x.direction is Direction.LONG else -1
            assert sign * (x.current_stop_loss - stops.get(x.position_id, x.initial_stop_loss)) >= 0
            assert x.open_quantity <= sizes.get(x.position_id, x.initial_quantity)
            stops[x.position_id], sizes[x.position_id] = x.current_stop_loss, x.open_quantity
        losses = (
            sum(1 for x in k.repo.positions() if x.closed_at and x.net_pnl < 0) if n < 99 else 1
        )
    return k, seen


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_no_rule_is_broken_in_a_hostile_market(seed: int) -> None:
    k, seen = play(seed, 600)
    assert {f.rule: f.broken for f in audit(k.conn, REAL) if f.broken} == {}
    # It was really under pressure.
    days = Counter(local_date(p.opened_at, REAL.reporting.timezone) for p in k.repo.positions())
    assert max(days.values()) == 3
    assert len(k.repo.positions()) > 25
    for what in ("two at once", "second entry in a coin", "approved after a loss"):
        assert seen[what] > 0, what
    losers = [p for p in k.repo.positions() if p.net_pnl < 0]
    assert losers


def test_the_day_is_locked_under_pressure() -> None:
    """Prices that jump over the stop: from then on no entry, however often it is asked."""
    found = [play(seed, 300, gaps=0.04) for seed in (11, 12)]
    assert sum(seen["asked after the lock"] for _, seen in found) > 0
    for k, _ in found:
        assert not any(f.broken for f in audit(k.conn, REAL))


def test_the_configuration_is_the_one_of_the_specification() -> None:
    r = REAL.risk
    assert (r.max_new_trades_per_day, r.max_simultaneous_positions) == (3, 2)
    assert (r.max_leverage, r.max_margin_per_trade_pct) == (D(5), D(20))
    assert (r.risk_per_trade_pct, r.max_daily_loss_pct) == (D(5), D(15))
    assert (REAL.execution.mode, REAL.execution.margin_mode) == ("paper", "isolated")


# ------------------------------------------------- the audit finds mistakes
@pytest.fixture(scope="module")
def played(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("audit") / "played.sqlite"
    k, _ = play(1, 500, str(path))
    k.conn.close()
    return path


def reopened(played: Path) -> sqlite3.Connection:
    """A copy in memory in which everything can be changed."""
    copy = sqlite3.connect(":memory:", isolation_level=None)
    source = sqlite3.connect(played)
    source.backup(copy)
    source.close()
    copy.row_factory = sqlite3.Row
    for (name,) in copy.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        copy.execute(f"DROP TRIGGER {name}")
    return copy


def broken(conn: sqlite3.Connection, c: AppConfig = REAL) -> set[str]:
    return {f.rule for f in audit(conn, c) if f.broken}


@pytest.mark.parametrize(
    ("over", "rule"),
    [
        ({"max_new_trades_per_day": 2}, "at most 2 new trades per day"),
        ({"max_simultaneous_positions": 1}, "at most 1 positions at the same time"),
        ({"max_leverage": 2}, "leverage of at most 2x"),
        ({"max_margin_per_trade_pct": 5}, "margin of at most 5% of the equity"),
    ],
)
def test_what_would_break_a_stricter_rule_is_found(
    played: Path, over: dict[str, int], rule: str
) -> None:
    assert rule in broken(reopened(played), cfg(risk=over))


def change(conn: sqlite3.Connection, **values: str) -> None:
    pid, text = conn.execute("SELECT position_id, payload FROM paper_positions").fetchone()
    body = {**json.loads(text), **values}
    conn.execute(
        "UPDATE paper_positions SET payload=? WHERE position_id=?", (json.dumps(body), pid)
    )


def test_a_risk_above_the_budget_is_found(played: Path) -> None:
    conn = reopened(played)
    change(conn, risk_at_entry="101")
    assert {x[:20] for x in broken(conn)} == {"risk of at most 5.0%"}


def test_a_moved_stop_is_found(played: Path) -> None:
    conn = reopened(played)
    p = json.loads(conn.execute("SELECT payload FROM paper_positions").fetchone()[0])
    s = 1 if p["direction"] == "LONG" else -1
    wider = str(Decimal(p["initial_stop_loss"]) - s * 5)
    change(conn, initial_stop_loss=wider)
    assert "the stop is never wider than in the proposal" in broken(conn)


def test_a_second_entry_is_found(played: Path) -> None:
    conn = reopened(played)
    row = dict(conn.execute("SELECT * FROM paper_fills").fetchone())
    body = json.loads(row["payload"])
    assert body["purpose"] == OrderPurpose.ENTRY.value
    body["fill_id"] = row["fill_id"] = "extra"
    row["payload"] = json.dumps(body)
    if "seq" in row:
        row["seq"] = 10**6
    marks = ",".join("?" * len(row))
    conn.execute(f"INSERT INTO paper_fills ({','.join(row)}) VALUES ({marks})", [*row.values()])
    assert "no averaging down: one entry, and then only smaller" in broken(conn)


def test_a_trade_after_the_lock_is_found(played: Path) -> None:
    conn = reopened(played)
    conn.execute("UPDATE daily_risk_state SET locked_at_ms=1, lock_reason='synthetic'")
    assert "no new trade after a daily loss of 15.0%" in broken(conn)


def test_an_unexplained_amount_is_found(played: Path) -> None:
    conn = reopened(played)
    before = broken(conn)
    conn.execute("DELETE FROM paper_positions WHERE json_extract(payload,'$.closed_at') IS NULL")
    conn.execute("UPDATE paper_account SET last_equity='1'")
    assert broken(conn) - before == {"the ledger explains the balance"}


def test_the_command(played: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--db", str(played), "audit"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert {x["state"] for x in said} <= {"OK", "NOTHING TO CHECK"}
    empty = tmp_path / "empty.sqlite"
    Desk(REAL, path=str(empty)).conn.close()
    assert cli.main(["--db", str(empty), "audit"]) == 0
    assert {x["state"] for x in json.loads(capsys.readouterr().out)} >= {"NOTHING TO CHECK"}
