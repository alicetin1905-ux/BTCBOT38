"""Phase 11: the Strategy Challenger and learning governance. Made-up trades and candles."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.backtest import study as studies
from btcbot.challenger import __main__ as cli
from btcbot.challenger import experiment as lab
from btcbot.challenger.experiment import (
    ExperimentError,
    candidate,
    conclude,
    confidence_for,
    prepare,
    rebuild,
    run_experiment,
)
from btcbot.challenger.weakness import ideas, make_proposal, weaknesses
from btcbot.config.loader import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts.experiments import (
    ChangeProposal,
    Conclusion,
    Experiment,
    ExperimentResult,
    ProposalKind,
)
from btcbot.contracts.memory import Alternative, Lesson
from btcbot.contracts.research import BacktestRun, Outcome
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.experiment_repo import ExperimentRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import Registry
from tests.backtest_helpers import T, trade
from tests.test_backtest_validation import BTC, conn, db, done, passing, path_of, small

DAY = timedelta(days=1)
WHY = "a longer confirmation keeps out breakouts that fail at once"
__all__ = ["conn", "db", "done"]  # fixtures


def change(**over: Any) -> ChangeProposal:
    base: dict[str, Any] = {
        "at": T,
        "author": "a person",
        "strategy_id": "breakout",
        "base_version": _cls("breakout")(small()).version,
        "kind": ProposalKind.PARAMETER,
        "hypothesis": WHY,
        "evidence": ["an idea"],
        "changes": {"common.min_room_r": "1.9"},
    }
    return make_proposal(**{**base, **over})


def _cls(name: str) -> Any:
    return next(c for c in STRATEGIES if c.id == name)


def without(coins: list[str], **over: Any) -> ChangeProposal:
    return change(kind=ProposalKind.UNIVERSE, changes=None, exclude=coins, **over)


# ------------------------------------------------- what a candidate may change
def test_only_parameters_of_the_strategy_can_change() -> None:
    c = small()
    got = candidate(c, change(), "1.0.1", 97.5)
    a, b = c.model_dump(), got.model_dump()
    assert b["strategies"]["common"].pop("min_room_r") != a["strategies"]["common"].pop(
        "min_room_r"
    )
    assert b["strategies"]["breakout"].pop("version") == "1.0.1"
    a["strategies"]["breakout"].pop("version")
    assert b["validation"].pop("confidence_pct") == a["validation"].pop("confidence_pct") + type(
        a["validation"]["max_overfit_probability"]
    )("2.5")
    assert a == b


@pytest.mark.parametrize(
    "path",
    [
        "risk.risk_per_trade_pct",
        "account.max_leverage",
        "common.risk.risk_per_trade_pct",
        "costs.taker_fee_pct",
        "validation.confidence_pct",
        "trend.min_adx",  # another strategy
        "breakout.version",
        "breakout.no_such_thing",
        "min_room_r",
        "",
    ],
)
def test_nothing_else_can_be_named(path: str) -> None:
    c = small()
    with pytest.raises((ExperimentError, ValueError)):
        candidate(c, change(changes={path: "1"}), "1.0.1", 97.5)


@pytest.mark.parametrize("value", [True, None, [1], {"a": 1}, "many", "-5", "nan"])
def test_a_value_must_be_a_valid_number(value: Any) -> None:
    with pytest.raises(ExperimentError):
        candidate(small(), change(changes={"common.min_room_r": value}), "1.0.1", 97.5)


def test_yes_and_no_are_not_numbers() -> None:
    """``True`` would silently become 1."""
    with pytest.raises(ExperimentError, match="needs a number"):
        candidate(small(), change(changes={"breakout.max_age_minutes": True}), "1.0.1", 97.5)


def test_every_attempt_needs_more_proof() -> None:
    c = small()
    got = [confidence_for(c, n) for n in (1, 2, 5, 10)]
    assert got == [95, 97.5, 99, 99.5]


def test_a_proposal_is_a_documented_hypothesis() -> None:
    wrongs: tuple[dict[str, Any], ...] = (
        {"hypothesis": "try it"},
        {"evidence": []},
        {"changes": None},
        {"exclude": [BTC]},
        {"kind": ProposalKind.FILTER},
    )
    for wrong in wrongs:
        with pytest.raises(ValueError):
            change(**wrong)
    a = change()
    assert change(at=T + DAY, evidence=["later"]).proposal_id == a.proposal_id
    assert change(changes={"common.min_room_r": "1.8"}).proposal_id != a.proposal_id
    assert a.testable
    assert not change(kind=ProposalKind.ENTRY, changes=None).testable


# ------------------------------------------------- the register of attempts
def _start(c: sqlite3.Connection, p: ChangeProposal, run: BacktestRun, **cfg: Any) -> Any:
    settings = small()
    if cfg:
        raw = settings.model_dump()
        raw["challenger"] |= cfg
        settings = AppConfig.model_validate(raw)
    return prepare(path_of(c), settings, p, run, T)


def test_an_attempt_counts_before_it_runs(done: studies.Outcome, conn: sqlite3.Connection) -> None:
    run, repo = done[0], ExperimentRepository(conn)
    e, new = _start(conn, change(), run)
    assert (e.attempt, e.confidence_pct) == (2, 97.5)
    assert e.candidate_version == new.strategies.breakout.version != change().base_version
    assert repo.experiments() == [(e, None)]  # nothing ran, and it still counts
    # The same proposal may be started again, as another attempt with another version.
    again, _ = _start(conn, change(), run)
    assert (again.attempt, again.confidence_pct) == (3, pytest.approx(98.333333))
    assert again.candidate_version != e.candidate_version
    # Another strategy has its own count.
    other = change(strategy_id="trend", base_version=_cls("trend")(small()).version)
    assert _start(conn, other, run)[0].attempt == 2
    with pytest.raises(ExperimentError, match="new data is needed"):
        _start(conn, change(), run, max_attempts=3)
    assert repo.attempts("breakout") == 2


def test_attempts_cannot_be_erased(done: studies.Outcome, conn: sqlite3.Connection) -> None:
    _start(conn, change(), done[0])
    for table in ("change_proposals", "experiments"):
        for sql in (f"UPDATE {table} SET payload='x'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)


def test_what_cannot_be_tested(done: studies.Outcome, conn: sqlite3.Connection) -> None:
    run = done[0]
    for p, why in (
        (change(kind=ProposalKind.FILTER, changes=None), "needs new code"),
        (change(strategy_id="martingale"), "unknown strategy"),
        (change(base_version="0.0.9"), "proposed for 0.0.9"),
        (without(["SOLUSDT"]), "coins to leave out"),
        (without([BTC]), "coins to leave out"),
        (change(changes={"common.min_room_r": str(small().strategies.common.min_room_r)}),
         "changes nothing"),
    ):  # fmt: skip
        with pytest.raises(ExperimentError, match=why):
            _start(conn, p, run)
    s = run.strategies[0].model_copy(update={"parameter_hash": "other"})
    other = run.model_copy(update={"strategies": (s, *run.strategies[1:])})
    with pytest.raises(ExperimentError, match="not tested the active version"):
        _start(conn, change(strategy_id=s.strategy_id, base_version=s.strategy_version), other)
    assert ExperimentRepository(conn).experiments() == []


# ------------------------------------------------- a complete experiment
def _faked(run: BacktestRun, outcomes: Any, seen: list[Any]) -> Any:
    """A study without calculations: the verdicts are given."""

    def fake(db: str, cfg: AppConfig, symbols: Any, start: Any, end: Any, **kw: Any) -> Any:
        seen.append((cfg, symbols, start, end, kw["only"]))
        s = _cls(kw["only"])(cfg)
        old = next(x for x in run.strategies if x.strategy_id == s.id)
        good = next(x for x in passing(run).strategies if x.strategy_id == s.id)
        new = (good if outcomes is Outcome.PASS else old).model_copy(
            update={"strategy_version": s.version, "parameter_hash": s.parameter_hash()}
        )
        return (
            run.model_copy(
                update={"run_id": f"bt-{s.version}", "strategies": (new,), "symbols": symbols}
            ),
            {s.id: [], "portfolio": []},
            {s.id: [], "portfolio": []},
        )

    return fake


def test_an_experiment_changes_nothing_that_is_active(
    done: studies.Outcome, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, seen, c = done[0], list[Any](), small()
    file = Path(__file__).parents[1] / "config/default.toml"
    before = (file.read_bytes(), c.model_dump_json(), load_config().fingerprint)
    monkeypatch.setattr(lab, "run_study", _faked(run, Outcome.PASS, seen))
    p = change()
    e, r, _ = run_experiment(path_of(conn), c, p, run, clock=lambda: T)
    assert r.conclusion is Conclusion.READY_FOR_FINAL_TEST
    (settings, symbols, start, end, only) = seen[0]
    assert (symbols, start, end, only) == (run.symbols, run.period_start, run.data_end, "breakout")
    assert float(settings.validation.confidence_pct) == 97.5
    # The best result there is approves nothing.
    store = Registry(StrategyRepository(conn))
    v = store.get("breakout", e.candidate_version)
    assert v is not None
    assert v.status.value == "IN_VALIDATION"
    active = store.get("breakout", p.base_version)
    assert active is None or active.status.value != "APPROVED"
    assert before == (file.read_bytes(), c.model_dump_json(), load_config().fingerprint)
    assert _cls("breakout")(c).version == p.base_version
    # Tested once is tested.
    with pytest.raises(ExperimentError, match="has been tested"):
        run_experiment(path_of(conn), c, p, run)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM experiment_results")


def test_a_stopped_experiment_still_counts(
    done: studies.Outcome, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(*a: Any, **k: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(lab, "run_study", breaks)
    with pytest.raises(KeyboardInterrupt):
        run_experiment(path_of(conn), small(), change(), done[0])
    assert ExperimentRepository(conn).attempts("breakout") == 1


def test_only_a_ready_candidate_gets_a_final_test(
    done: studies.Outcome, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, c, path = done[0], small(), path_of(conn)
    monkeypatch.setattr(lab, "run_study", _faked(run, None, []))
    e, r, _ = run_experiment(path, c, change(), run)
    assert r.conclusion is Conclusion.INCONCLUSIVE
    with pytest.raises(ExperimentError, match="INCONCLUSIVE"):
        rebuild(path, c, e.experiment_id)
    with pytest.raises(ExperimentError, match="no finished"):
        rebuild(path, c, "x")
    seen: list[Any] = []
    monkeypatch.setattr(lab, "run_study", _faked(run, Outcome.PASS, seen))
    p = change(changes={"common.min_room_r": "1.8"})
    e, r, tested = run_experiment(path, c, p, run)
    settings, stored = rebuild(path, c, e.experiment_id)
    assert (settings, stored) == (seen[0][0], tested)
    other = c.model_copy(
        update={"costs": c.costs.model_copy(update={"base_slippage_bps": Decimal(9)})}
    )
    with pytest.raises(ExperimentError, match="settings have changed"):
        rebuild(path, other, e.experiment_id)


def test_the_conclusion_follows_the_verdicts(done: studies.Outcome) -> None:
    s = passing(done[0]).strategies[0]
    assert conclude(s) is Conclusion.READY_FOR_FINAL_TEST
    bad = s.verdicts[0].model_copy(update={"outcome": Outcome.FAIL})
    assert (
        conclude(s.model_copy(update={"verdicts": (bad, *s.verdicts[1:])})) is Conclusion.REJECTED
    )
    open_ = s.verdicts[0].model_copy(update={"outcome": Outcome.INCONCLUSIVE})
    assert (
        conclude(s.model_copy(update={"verdicts": (open_, *s.verdicts[1:])}))
        is Conclusion.INCONCLUSIVE
    )


def test_a_real_experiment_from_the_command_line(
    done: studies.Outcome,
    conn: sqlite3.Connection,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The complete study of one candidate; nothing is replaced except the small settings."""

    class Loaded:
        config = small()

    monkeypatch.setattr(cli, "load_config", lambda: Loaded)
    run, journals, curves = done
    BacktestRepository(conn).save_run(run, journals, curves, T)

    def call(*a: str) -> Any:
        assert cli.main(["--db", path_of(conn), *a]) == 0
        return json.loads(capsys.readouterr().out)

    idea = {
        "author": "a person",
        "strategy_id": "momentum",
        "base_version": _cls("momentum")(small()).version,
        "kind": "PARAMETER",
        "hypothesis": WHY,
        "evidence": ["an idea"],
        "changes": {"common.min_room_r": "1.9"},
    }
    file = tmp_path / "idea.json"
    file.write_text(json.dumps(idea))
    stored = call("propose", str(file))
    assert stored["stored"] is True
    assert call("propose", str(file))["stored"] is False
    got = call("test", stored["proposal_id"], "--jobs", "1", "--cache", str(tmp_path / "c"))
    e = Experiment.model_validate_json(json.dumps(got["experiment"]))
    r = ExperimentResult.model_validate_json(json.dumps(got["result"]))
    tested = BacktestRepository(conn).run(r.run_id)
    assert tested is not None
    (s,) = tested.strategies
    assert (s.strategy_id, s.strategy_version) == ("momentum", e.candidate_version)
    assert s.parameter_hash == e.parameter_hash
    assert (tested.period_start, tested.period_end) == (run.period_start, run.period_end)
    assert r.conclusion is not Conclusion.READY_FOR_FINAL_TEST  # six days prove nothing
    with pytest.raises(SystemExit, match=r.conclusion.value):
        cli.main(["--db", path_of(conn), "final", e.experiment_id])
    listed = call("list")
    assert [x["result"]["conclusion"] for x in listed["experiments"]] == [r.conclusion.value]
    found = call("ideas")
    assert found["run"] == run.run_id  # the run of all strategies, not the experiment
    for bad, why in (
        ({**idea, "author": " Challenger "}, "name of the person"),
        ({**idea, "kind": "RISK"}, "not a valid proposal"),
        ({**idea, "approve": True}, "not a valid proposal"),
    ):
        file.write_text(json.dumps(bad))
        with pytest.raises(SystemExit, match=why):
            cli.main(["--db", path_of(conn), "propose", str(file)])
    with pytest.raises(SystemExit, match="no such proposal"):
        cli.main(["--db", path_of(conn), "test", "x"])


# ------------------------------------------------- weaknesses and ideas
def _series(n: int, r: float, **over: Any) -> list[Any]:
    """Alternating around ``r``, one trade per day."""
    return [trade(r + (0.3 if i % 2 else -0.3), T + i * DAY, **over) for i in range(n)]


def _mixed() -> list[Any]:
    """SOL loses, and so does ETH in a range. Everything else earns."""
    return [
        *_series(60, 0.9),
        *_series(60, -0.4, symbol="SOLUSDT", direction="SHORT"),
        *_series(60, -0.4, regime="RANGE"),
    ]


def test_a_loss_must_be_more_than_chance() -> None:
    c = small()
    found = {(w.kind, w.key) for w in weaknesses("trend", _mixed(), c)}
    # SHORT and BULL_TREND SHORT are the same trades as SOL: named once.
    assert found == {("symbol", "SOLUSDT"), ("regime", "RANGE")}
    assert weaknesses("trend", _series(60, 0.0), c) == []
    few = [trade(-0.9 + i % 3 / 10, T + i * 7 * DAY) for i in range(20)]
    assert weaknesses("trend", few, c) == []  # 20 weeks, but too few trades to say anything
    assert weaknesses("trend", [], c) == []


def test_costs_that_eat_the_profit_are_a_weakness() -> None:
    c = small()
    x = [
        t.model_copy(update={"gross_pnl": t.net_pnl + 2})
        for t in _series(c.tournament.min_trades, -0.1)
    ]
    assert "costs" in {w.kind for w in weaknesses("trend", x, c)}
    bad = [t.model_copy(update={"gross_pnl": t.net_pnl / 2}) for t in x]  # also loses without
    assert "costs" not in {w.kind for w in weaknesses("trend", bad, c)}


def test_ideas_are_proposals_and_nothing_more(done: studies.Outcome) -> None:
    run, c = done[0], small()
    journals: dict[str, Any] = {s.strategy_id: [] for s in run.strategies}
    journals["trend"] = _mixed()
    help_ = Lesson(
        alternative=Alternative.OPPOSITE,
        trades=200, difference_r=0.3, low=0.1, high=0.5,  verdict="HELPS",
    )  # fmt: skip
    no = help_.model_copy(update={"alternative": Alternative.NO_TRADE})
    weak, found = ideas(run, journals, {"trend": [help_, no]}, c, T)
    assert len(weak) == 2
    kinds = [p.kind for p in found]
    assert kinds.count(ProposalKind.UNIVERSE) == 1
    assert kinds.count(ProposalKind.NEW_STRATEGY) == 1
    assert ProposalKind.FILTER in kinds
    assert next(p for p in found if p.exclude_symbols).exclude_symbols == ("SOLUSDT",)
    assert not [p for p in found if "NO_TRADE" in p.hypothesis]  # stopping is not a change
    assert all(p.author == "challenger" and p.evidence for p in found)
    # All coins bad: leaving them all out is not an idea.
    journals["trend"] = _series(60, -0.4) + _series(60, -0.4, symbol="SOLUSDT", direction="SHORT")
    weak, found = ideas(run, journals, {}, c, T)
    assert len([w for w in weak if w.kind == "symbol"]) == 2
    assert not [p for p in found if p.exclude_symbols]


def test_the_challenger_cannot_reach_risk_or_approval() -> None:
    """No code path from here to an approval, the account or the configuration file."""
    for f in (Path(lab.__file__).parent).glob("*.py"):
        text = f.read_text(encoding="utf-8")
        for word in ("approve(", "write_text", "default.toml", "risk.engine", "PaperEngine"):
            assert word not in text, (f.name, word)
