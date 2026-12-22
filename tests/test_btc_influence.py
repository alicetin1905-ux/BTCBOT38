"""Phase 4: synchronisation, relative metrics, correlation samples, shocks,
the influence score and its confirmation rules, missing BTC data, Risk
Engine independence and lookahead."""

from __future__ import annotations

import ast
import json
import math
import statistics
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from btcbot.btc_influence import relative as rel
from btcbot.btc_influence.__main__ import main
from btcbot.btc_influence.engine import ALWAYS_UNAVAILABLE, BTC, Key
from btcbot.btc_influence.shock import ShockDetector
from btcbot.btc_influence.sync import SyncError, synced
from btcbot.contracts import Candle
from btcbot.contracts.analysis import BTCInfluenceAssessment, BTCStance, LiveStress
from btcbot.contracts.common import Direction, Timeframe
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from tests.btc_helpers import (
    analyses_for,
    btc_cfg,
    candles_from_returns,
    engine,
    returns,
    truncate,
)
from tests.quant_helpers import START, quant_cfg

N = 3000  # 5M bars, ~10.4 days
H1 = Timeframe.H1


@pytest.fixture(scope="module")
def market() -> dict[Key, Analysis]:
    # up, then sideways, then down: every stance occurs
    btc_r = (
        returns(1500, seed=1, drift=0.00008, sigma=0.0012)
        + returns(800, seed=31, sigma=0.0012)
        + returns(N - 2300, seed=32, drift=-0.00012, sigma=0.0012)
    )
    noise = returns(N, seed=2, sigma=0.0006)
    eth_r = [1.2 * b + e for b, e in zip(btc_r, noise, strict=True)]  # strongly coupled
    ind_r = returns(N, seed=3, sigma=0.0012)  # independent of BTC
    return analyses_for(
        {
            "BTCUSDT": candles_from_returns("BTCUSDT", btc_r, 60000, seed=11),
            "ETHUSDT": candles_from_returns("ETHUSDT", eth_r, 3000, seed=12),
            "XRPUSDT": candles_from_returns("XRPUSDT", ind_r, 2.0, seed=13),
            # few bars: correlation sample too small
            "NEWUSDT": candles_from_returns(
                "NEWUSDT", ind_r, 1.0, seed=14, skip=set(range(N - 300))
            ),
        }
    )


def t_at(i: int) -> datetime:
    return START + (i + 1) * Timeframe.M5.duration  # close of 5M bar i


T_END = START + N * Timeframe.M5.duration


# ------------------------------------------------------------------ synchronisation


def test_sync_skips_bars_missing_in_either_series_and_never_spans_a_gap() -> None:
    r = returns(40, seed=5)
    a = Bars.from_candles(candles_from_returns("BTCUSDT", r, 100, 1, skip={10, 11}))
    b = Bars.from_candles(candles_from_returns("ETHUSDT", r, 50, 2, skip={20}))
    s = synced(a, b, a.close_time(len(a) - 1), timedelta(days=1))
    idx = [int((t - START) / Timeframe.M5.duration) for t in s.open_time]
    assert 10 not in idx and 11 not in idx and 20 not in idx and len(idx) == 37
    ridx = [int((t - START) / Timeframe.M5.duration) for t in s.return_time]
    # a return needs the bar and the bar before it in BOTH series
    assert 0 not in ridx and 12 not in ridx and 21 not in ridx and 20 not in ridx
    assert len(ridx) == 37 - 3
    for k, t in enumerate(s.return_time):
        i, j = a.find(t), b.find(t)
        assert i is not None and j is not None
        assert s.ret_a[k] == pytest.approx(math.log(a.close[i] / a.close[i - 1]))
        assert s.ret_b[k] == pytest.approx(math.log(b.close[j] / b.close[j - 1]))


def test_sync_window_is_bounded_in_time_and_point_in_time() -> None:
    r = returns(100, seed=6)
    a = Bars.from_candles(candles_from_returns("BTCUSDT", r, 100, 1))
    b = Bars.from_candles(candles_from_returns("ETHUSDT", r, 50, 2, skip=set(range(30))))
    t = a.close_time(59)
    s = synced(a, b, t, timedelta(minutes=5 * 20))
    assert len(s.open_time) == 20 and s.open_time[-1] == a.open_time[59]
    assert all(a.close_time(a.find(x) or 0) <= t for x in s.open_time)
    s2 = synced(a, b, a.close_time(40), timedelta(hours=10))
    assert s2.open_time[0] == a.open_time[30]  # nothing before the later series starts


def test_sync_requires_one_timeframe(market: dict[Key, Analysis]) -> None:
    with pytest.raises(SyncError):
        synced(market[(BTC, H1)].bars, market[(BTC, Timeframe.H4)].bars, T_END, timedelta(days=1))


# ---------------------------------------------------------- correlation and relatives


def test_pearson_and_beta_match_statistics_module() -> None:
    x = np.array(returns(200, seed=8))
    y = 0.7 * x + np.array(returns(200, seed=9))
    assert rel.pearson(y, x) == pytest.approx(statistics.correlation(list(y), list(x)))
    slope = statistics.linear_regression(list(x), list(y)).slope
    assert rel.beta(y, x) == pytest.approx(slope)
    assert rel.pearson(x, x) == pytest.approx(1.0)
    assert rel.pearson(x, -x) == pytest.approx(-1.0)
    flat = np.zeros(200)
    assert rel.pearson(x, flat) is None and rel.beta(x, flat) is None
    assert rel.pearson(x[:1], x[:1]) is None
    with pytest.raises(ValueError):
        rel.pearson(x, x[:-1])


def test_correlation_sample_requirement(market: dict[Key, Analysis]) -> None:
    btc = market[(BTC, H1)].bars
    window = timedelta(hours=168)
    eth = synced(market[("ETHUSDT", H1)].bars, btc, T_END, window)
    ok = rel.correlation(eth, 72)
    # 168 bars in the window, each with its previous bar present -> 168 returns
    assert ok.sufficient and ok.samples == 168 and ok.rho is not None and ok.rho > 0.8
    new = synced(market[("NEWUSDT", H1)].bars, btc, T_END, window)
    few = rel.correlation(new, 72)
    assert not few.sufficient and few.rho is None and few.beta is None
    assert few.samples == new.samples < 72


def test_relative_strength_and_cross_trend_match_manual(market: dict[Key, Analysis]) -> None:
    eth, btc = market[("ETHUSDT", H1)].bars, market[(BTC, H1)].bars
    n = 24
    rs = rel.relative_strength(eth, btc, T_END, n)
    e1, b1 = eth.close[-1], btc.close[-1]
    e0, b0 = eth.close[-1 - n], btc.close[-1 - n]
    assert rs == pytest.approx((e1 / e0 - 1) - (b1 / b0 - 1))
    ct = rel.cross_trend(eth, btc, T_END, n, 20, 50)
    assert ct.change == pytest.approx((e1 / b1) / (e0 / b0) - 1)
    assert ct.trend in (-1, 0, 1)
    # an end point missing in one series -> undefined, not approximated
    assert rel.relative_strength(eth, btc, START + timedelta(hours=1), n) is None
    assert rel.ratio(2.0, 0.0) is None and rel.ratio(None, 1.0) is None
    assert rel.ratio(3.0, 1.5) == 2.0


# ---------------------------------------------------------------------- shocks


def _shock_series(spike_at: int | None, n: int = 700) -> Bars:
    r = returns(n, seed=21, sigma=0.0008)
    if spike_at is not None:
        r[spike_at] = -0.03  # about 37 sigma in one bar
    return Bars.from_candles(candles_from_returns("BTCUSDT", r, 60000, seed=22))


def test_calm_data_has_no_shock() -> None:
    det = ShockDetector(analyse(_shock_series(None), quant_cfg()), None, btc_cfg())
    states = [det.state_at(i) for i in range(292, 700)]
    assert all(s.available and not s.active for s in states)


def test_spike_triggers_shock_with_cooldown_and_direction() -> None:
    a = analyse(_shock_series(500), quant_cfg())
    cfg = btc_cfg()
    det = ShockDetector(a, None, cfg)
    assert not det.state_at(499).active  # nothing before the spike (no lookahead)
    s = det.state_at(500)
    assert s.active and s.direction == -1 and s.trigger is not None
    assert s.trigger.index == 500 and "rapid move" in s.trigger.factors[0]
    last = 500 + cfg.shock_move_bars - 1  # the move window still contains the spike
    assert det.state_at(last + cfg.shock_cooldown_bars).active
    assert not det.state_at(last + cfg.shock_cooldown_bars + 1).active


def test_shock_needs_its_lookback() -> None:
    det = ShockDetector(analyse(_shock_series(None), quant_cfg()), None, btc_cfg())
    s = det.state_at(100)
    assert not s.available and "shock statistics need" in s.reason
    assert det.state_at(3 + 288).available


def test_two_supporting_factors_trigger_without_rapid_move() -> None:
    from tests.quant_helpers import candle

    rows = []
    for i in range(400):
        c = 100.0 + (0.05 if i % 2 else 0.0)
        wide = i >= 380  # wide-range bars, heavy volume, close unchanged
        rows.append(
            candle(
                i,
                100.0,
                c + (3 if wide else 0.1),
                99.9 - (3 if wide else 0),
                c,
                v="1000" if wide else "10",
            )
        )
    a = analyse(Bars.from_candles(rows), quant_cfg())
    det = ShockDetector(a, None, btc_cfg(shock_move_sigma=1000))
    trig = det.trigger_at(382)
    assert trig is not None
    assert any("abnormal volume" in f for f in trig.factors)
    assert any("volatility expansion" in f for f in trig.factors)
    assert not any("rapid" in f for f in trig.factors)


# --------------------------------------------------------------- the assessment


def _check_rules(x: BTCInfluenceAssessment, cfg: object) -> None:
    """Every assessment obeys the documented rules."""
    c = btc_cfg()
    if x.stance is BTCStance.UNAVAILABLE:
        assert x.score is None and x.requires_additional_confirmation
        return
    f = x.features
    assert x.score is not None
    assert x.score == pytest.approx(
        max(0.0, min(100.0, 50 + 50 * f["alignment"] * f["coupling"])), abs=1e-3
    )
    assert f["btc_bias"] == pytest.approx(
        0.30 * f["btc_structure_4h"]
        + 0.25 * f["btc_regime_4h"]
        + 0.25 * f["btc_structure_1h"]
        + 0.20 * f["btc_momentum_15m"]
    )
    if x.btc_shock_detected:
        assert x.stance is BTCStance.HIGH_RISK
    elif x.score >= float(c.supportive_at):
        assert x.stance is BTCStance.SUPPORTIVE
    elif x.score <= float(c.opposing_at):
        assert x.stance is BTCStance.OPPOSING
    else:
        assert x.stance is BTCStance.NEUTRAL
    adverse = x.stance in (BTCStance.OPPOSING, BTCStance.HIGH_RISK)
    assert x.requires_additional_confirmation == (adverse or x.btc_shock_detected)
    if x.reject_recommended:
        assert adverse
    if adverse and x.score <= float(c.reject_at):
        assert x.reject_recommended
    for item in ALWAYS_UNAVAILABLE:
        assert item in x.unavailable_inputs


@pytest.mark.parametrize("symbol", ["BTCUSDT", "ETHUSDT", "XRPUSDT", "NEWUSDT"])
def test_assessments_follow_the_rules(market: dict[Key, Analysis], symbol: str) -> None:
    eng = engine(market)
    seen = set()
    for i in range(2400, N, 7):
        for d in (Direction.LONG, Direction.SHORT):
            x = eng.assess(symbol, d, t_at(i))
            _check_rules(x, None)
            seen.add((x.stance, x.reject_recommended))
    assert all(s is not BTCStance.UNAVAILABLE for s, _ in seen)
    if symbol in ("BTCUSDT", "ETHUSDT"):  # coupled to BTC: every outcome occurs
        assert seen >= {
            (BTCStance.SUPPORTIVE, False),
            (BTCStance.NEUTRAL, False),
            (BTCStance.OPPOSING, False),
            (BTCStance.OPPOSING, True),
        }
    if symbol == "XRPUSDT":  # independent of BTC: weak coupling keeps it neutral
        assert seen == {(BTCStance.NEUTRAL, False)}


def test_btc_target_long_and_short_are_mirror_images(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    for i in range(2400, N, 50):
        lg = eng.assess(BTC, Direction.LONG, t_at(i))
        sh = eng.assess(BTC, Direction.SHORT, t_at(i))
        assert lg.score is not None and sh.score is not None
        assert lg.score + sh.score == pytest.approx(100.0)


def test_coupling_follows_correlation(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    eth = eng.assess("ETHUSDT", Direction.LONG, T_END)
    xrp = eng.assess("XRPUSDT", Direction.LONG, T_END)
    assert eth.correlation is not None and eth.correlation > 0.8
    assert eth.correlation_sample_size == 168
    assert xrp.correlation is not None and abs(xrp.correlation) < 0.3
    assert eth.features["coupling"] == pytest.approx(eth.correlation)
    assert eth.features["coupling"] > xrp.features["coupling"]
    assert any("not causation" in r for r in eth.reasons)


def test_unknown_correlation_is_fail_safe(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    for d in (Direction.LONG, Direction.SHORT):
        x = eng.assess("NEWUSDT", d, T_END)
        assert x.correlation is None and 0 < x.correlation_sample_size < 72
        assert "correlation (insufficient synchronised sample)" in x.unavailable_inputs
        if x.features["alignment"] < 0:
            assert x.features["coupling"] == 1.0  # opposition counts fully
        else:
            assert x.features["coupling"] == 0.0 and x.score == 50.0  # support ignored
    # a symbol with no data at all behaves the same way
    y = eng.assess("NODATAUSDT", Direction.LONG, T_END)
    assert y.correlation is None and y.correlation_sample_size == 0


def test_cross_market_context_does_not_move_the_score(market: dict[Key, Analysis]) -> None:
    without_eth = {k: v for k, v in market.items() if k[0] != "ETHUSDT"}
    a = engine(market).assess("XRPUSDT", Direction.LONG, T_END)
    b = engine(without_eth).assess("XRPUSDT", Direction.LONG, T_END)
    assert a.score == b.score and a.stance is b.stance
    assert "eth_btc_change" in a.features and "eth_btc_change" not in b.features
    assert "eth_btc (no ETHUSDT 1H data)" in b.unavailable_inputs
    assert "relative_strength_1h" in a.features
    assert any(u.startswith("btc_dominance") for u in a.unavailable_inputs)


def test_supportive_is_context_not_approval(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    for i in range(2400, N, 5):
        for d in (Direction.LONG, Direction.SHORT):
            x = eng.assess(BTC, d, t_at(i))
            if x.stance is BTCStance.SUPPORTIVE:
                assert any("does not approve" in r for r in x.reasons)
                return
    pytest.fail("no supportive assessment in the sample")


# ------------------------------------------------------------- missing BTC data


def test_missing_btc_data_is_unavailable(market: dict[Key, Analysis]) -> None:
    no_btc = {k: v for k, v in market.items() if k[0] != BTC}
    x = engine(no_btc).assess("ETHUSDT", Direction.LONG, T_END)
    assert x.stance is BTCStance.UNAVAILABLE and x.score is None
    assert x.requires_additional_confirmation and not x.reject_recommended
    assert any("BTCUSDT 5 data missing" in r for r in x.reasons)
    no_15m = {k: v for k, v in market.items() if k != (BTC, Timeframe.M15)}
    assert engine(no_15m).assess(BTC, Direction.LONG, T_END).stance is BTCStance.UNAVAILABLE


def test_stale_btc_data_is_unavailable(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    assert eng.assess(BTC, Direction.LONG, T_END).stance is not BTCStance.UNAVAILABLE
    late = eng.assess(BTC, Direction.LONG, T_END + timedelta(minutes=10))
    assert late.stance is BTCStance.UNAVAILABLE
    assert any("stale" in r for r in late.reasons)


def test_warm_up_is_unavailable(market: dict[Key, Analysis]) -> None:
    x = engine(market).assess(BTC, Direction.LONG, t_at(400))
    assert x.stance is BTCStance.UNAVAILABLE
    assert any("regime unavailable" in r or "shock statistics" in r for r in x.reasons)


def test_btc_gap_makes_context_unavailable_until_rewarmed() -> None:
    r = returns(N, seed=1, drift=0.00005, sigma=0.0012)
    gap = set(range(2800, 2803))
    an = analyses_for({"BTCUSDT": candles_from_returns("BTCUSDT", r, 60000, 11, skip=gap)})
    x = engine(an).assess(BTC, Direction.LONG, t_at(2900))
    assert x.stance is BTCStance.UNAVAILABLE  # 5M shock statistics restart after the gap


# ------------------------------------------------------------------ shock in context


def test_shock_makes_high_risk_and_rejects_against_direction() -> None:
    r = returns(N, seed=1, drift=0.00005, sigma=0.0012)
    r[2900] = -0.04
    an = analyses_for({"BTCUSDT": candles_from_returns("BTCUSDT", r, 60000, 11)})
    eng = engine(an)
    lg = eng.assess(BTC, Direction.LONG, t_at(2900))
    sh = eng.assess(BTC, Direction.SHORT, t_at(2900))
    for x in (lg, sh):
        assert x.btc_shock_detected and x.stance is BTCStance.HIGH_RISK
        assert x.requires_additional_confirmation
    assert lg.reject_recommended  # the shock moves against a long
    assert any("shock against the direction" in r for r in lg.reasons)
    before = eng.assess(BTC, Direction.LONG, t_at(2899))
    assert not before.btc_shock_detected  # not known before the spike bar closed


# ------------------------------------------------------- Risk Engine independence


def test_btc_influence_cannot_reach_money_modules() -> None:
    pkg = Path(__file__).resolve().parents[1] / "src" / "btcbot" / "btc_influence"
    forbidden = {"account", "risk", "execution", "state", "committee", "strategies"}
    for f in pkg.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            for n in names:
                parts = n.split(".")
                assert not (parts[0] == "btcbot" and len(parts) > 1 and parts[1] in forbidden), (
                    f.name,
                    n,
                )


# ------------------------------------------------------------------- lookahead


@pytest.mark.parametrize("i", [2500, 2711, 2800, 2950, N - 1])
def test_truncation_equals_point_in_time(market: dict[Key, Analysis], i: int) -> None:
    t = t_at(i)
    full, head = engine(market), engine(truncate(market, t))
    for sym in ("BTCUSDT", "ETHUSDT", "XRPUSDT", "NEWUSDT"):
        for d in (Direction.LONG, Direction.SHORT):
            assert head.assess(sym, d, t) == full.assess(sym, d, t), (sym, d)


# ------------------------------------------------------------------------- CLI


def _store(path: Path, candles: list[Candle]) -> str:
    conn = connect(path)
    MarketRepository(conn).upsert_candles(candles)
    conn.commit()
    conn.close()
    return str(path)


def test_cli_reports_shocks_and_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    r = returns(700, seed=21, sigma=0.0008)
    r[500] = -0.03
    db = _store(tmp_path / "a.sqlite", candles_from_returns("BTCUSDT", r, 60000, seed=22))
    assert main(["--db", db, "shocks", "--limit", "0"]) == 0
    none = json.loads(capsys.readouterr().out)
    assert none["triggers"] > 0 and none["events"] == []
    assert main(["--db", db, "shocks", "--limit", "1"]) == 0
    assert len(json.loads(capsys.readouterr().out)["events"]) == 1
    # only 5M stored: no 15M/1H/4H context, so the assessment is unavailable
    assert main(["--db", db, "assess", "--symbol", "ETHUSDT"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["stance"] == "UNAVAILABLE" and out["score"] is None


def test_cli_without_btc_data_exits_with_a_message(tmp_path: Path) -> None:
    eth = candles_from_returns("ETHUSDT", returns(20, seed=1), 3000, seed=2)
    db = _store(tmp_path / "b.sqlite", eth)
    with pytest.raises(SystemExit, match="no stored BTCUSDT 5M candles"):
        main(["--db", db, "assess"])


# ============================================================ live shock inputs (Phase 5)
def stress(t: datetime, spike: bool | None, shaky: bool | None, sym: str = BTC) -> LiveStress:
    return LiveStress(
        symbol=sym,
        as_of=t,
        liquidation_spike=spike,
        liquidity_deteriorating=shaky,
        reasons=("synthetic",),
    )


def test_live_stress_adds_supporting_factors(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    b5 = market[(BTC, Timeframe.M5)].bars
    det = eng.shock
    assert det is not None
    calm = next(
        i
        for i in range(2500, len(b5))
        if not det.state_at(i).active and not det._trigger(i, ("x",))
    )
    t = b5.close_time(calm)
    base = eng.assess("ETHUSDT", Direction.LONG, t)
    assert not base.btc_shock_detected
    both = eng.assess("ETHUSDT", Direction.LONG, t, stress(t, True, True))
    assert both.btc_shock_detected and both.stance is BTCStance.HIGH_RISK
    assert both.requires_additional_confirmation and both.score == base.score
    assert any("liquidation spike" in r for r in both.reasons)
    # One factor alone is not a shock (the rule is unchanged), and calm input changes nothing.
    for spike, shaky in ((True, False), (False, True), (False, False)):
        x = eng.assess("ETHUSDT", Direction.LONG, t, stress(t, spike, shaky))
        assert not x.btc_shock_detected and x.stance is base.stance
        assert not any(u.startswith("liqui") for u in x.unavailable_inputs)
    # Live factors are not written into the bar history.
    assert eng.assess("ETHUSDT", Direction.LONG, t) == base


def test_missing_or_old_live_stress_is_listed_as_unavailable(market: dict[Key, Analysis]) -> None:
    eng = engine(market)
    b5 = market[(BTC, Timeframe.M5)].bars
    t = b5.close_time(2500)
    old = stress(t - timedelta(minutes=2), True, True)
    base = eng.assess("ETHUSDT", Direction.LONG, t)
    for live in (None, old, stress(t, None, None)):
        x = eng.assess("ETHUSDT", Direction.LONG, t, live)
        assert x == base
        assert sum(u.startswith("liqui") for u in x.unavailable_inputs) == 2
    with pytest.raises(ValueError, match="later than"):
        eng.assess("ETHUSDT", Direction.LONG, t, stress(t + timedelta(seconds=1), True, True))
    with pytest.raises(ValueError, match="must be for BTCUSDT"):
        eng.assess("ETHUSDT", Direction.LONG, t, stress(t, True, True, "ETHUSDT"))


def test_live_factors_never_remove_a_shock() -> None:
    det = ShockDetector(analyse(_shock_series(500), quant_cfg()), None, btc_cfg())
    for i in range(500, 503 + btc_cfg().shock_cooldown_bars):
        assert det.state_at(i, ()).active
        assert det.state_at(i, ("liquidation spike",)).active
    calm = 499
    assert not det.state_at(calm, ("one factor",)).active
    both = det.state_at(calm, ("liquidation spike", "order-book liquidity deteriorating"))
    assert both.active and both.trigger is not None and both.trigger.index == calm
    assert not det.state_at(calm).active  # not cached
    assert not det.state_at(100, ("a", "b")).available  # statistics still required
