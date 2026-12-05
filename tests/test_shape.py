"""fx_shape_v1: features must not see the future, the walk-forward must not train on
labels that end after the cut, one position at a time, and the pipeline must find a
planted shape (and not invent one in noise)."""
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("lightgbm")

from fxpaper import barrier as B  # noqa: E402
from fxpaper import shape as S  # noqa: E402
from fxpaper.indicators import atr  # noqa: E402
from tests.synth_intraday import bars as synth  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FAST = replace(S.Spec(), n_trees=40, min_data_in_leaf=300, threads=1, vol_lookback=400)


def _features(df, spec=FAST):
    clk = B.clock(df.index, spec.bar_minutes, spec.flat)
    raw = atr(df, spec.atr_period).to_numpy()
    eff = np.maximum(np.nan_to_num(raw), spec.min_atr_pips * spec.pip)
    return S.features(df, clk, raw, eff, spec)


def test_features_do_not_see_the_future():
    df = synth("2024-01-01", "2024-02-20", seed=4)
    X, ready = _features(df)
    k = 2000
    fut = df.copy()
    fut.iloc[k + 1:] = fut.iloc[k + 1:] * 1.01 + 0.3  # rewrite everything after bar k
    X2, ready2 = _features(fut)
    np.testing.assert_array_equal(X[: k + 1], X2[: k + 1])
    np.testing.assert_array_equal(ready[: k + 1], ready2[: k + 1])
    assert ready[k] and not np.array_equal(X[k + 1:], X2[k + 1:])


def test_shape_features_are_scaled_by_atr_around_the_current_close():
    df = synth("2024-01-01", "2024-02-20", seed=4)
    X, _ = _features(df)
    names = S.feature_names(FAST)
    big = df.copy()
    big[["open", "high", "low", "close"]] = 100 + (big[["open", "high", "low", "close"]] - 100) * 3  # same shape, 3x the size
    X3, _ = _features(big)
    shape_cols = [i for i, n in enumerate(names) if n not in S.CONTEXT]
    np.testing.assert_allclose(X[3000, shape_cols], X3[3000, shape_cols], rtol=1e-4, atol=1e-4)
    assert names.index("h0") < names.index("c1") and "c0" not in names


def test_walk_forward_trains_only_on_finished_labels(monkeypatch):
    df = synth("2021-06-01", "2024-01-01", seed=1)
    d = S.prepare(df, FAST)
    calls = []

    def fake(Xtr, Rtr, Xte, spec):
        calls.append((len(Xtr), len(Xte)))
        return np.zeros((len(Xte), Rtr.shape[1])), np.zeros(Xtr.shape[1])

    monkeypatch.setattr(S, "fit_predict", fake)
    pred, folds, _ = S.walk_forward(d, FAST, 2022, 2023, log=lambda *a: None)
    dec = d["dec"]
    for f, (ntr, nte) in zip(folds, calls):
        cut = pd.Timestamp(year=f["year"], month=1, day=1, tz="UTC")
        assert pd.Timestamp(f["train_last"]) <= cut
        expect = ((dec["t_end"] <= cut).to_numpy() & (np.arange(len(dec)) % FAST.train_stride == 0)).sum()
        assert ntr == expect == f["n_train"] and nte == f["n_test"]
    yrs = dec["time"].dt.year.to_numpy()
    assert np.isnan(pred[yrs < 2022]).all() and not np.isnan(pred[yrs >= 2022]).any()


def test_one_position_at_a_time():
    df = synth("2024-01-01", "2024-03-01", seed=3)
    d = S.prepare(df, FAST)
    rows = np.arange(len(d["dec"]))
    choice = np.random.default_rng(0).integers(-3, len(FAST.actions), len(rows))
    sim = S.simulate(d, rows, choice)
    i_bar = d["dec"]["i"].to_numpy()[sim["rows"]]
    ex = d["lab"]["exit"][sim["rows"], sim["action"]]
    assert len(sim["rows"]) > 50
    assert (i_bar[1:] >= ex[:-1]).all()  # next decision at or after the previous exit bar
    assert (choice[np.searchsorted(rows, sim["rows"])] >= 0).all()


def test_choose_takes_the_best_action_above_threshold():
    p = np.array([[0.0, 0.2, 0.15], [0.05, -0.1, 0.09], [np.nan, 0.3, 0.0]])
    assert S.choose(p, 0.1).tolist() == [1, -1, 1]


@pytest.mark.parametrize("signal", [0.0, 0.4])
def test_finds_a_planted_shape_and_nothing_in_noise(signal):
    df = synth("2021-09-01", "2024-01-01", seed=8, signal=signal)
    d = S.prepare(df, FAST)
    pred, _, _ = S.walk_forward(d, FAST, 2023, 2023, log=lambda *a: None)
    test = np.flatnonzero(~np.isnan(pred[:, 0]))
    sim = S.simulate(d, test, S.choose(pred[test], FAST.threshold))
    days = np.unique(d["dec"]["day"].to_numpy()[test])
    res = S.summary(sim, d, days)
    if signal:
        assert res["n_trades"] > 500 and res["avg_r"] > 0.1 and res["t"] > 5
        rate = res["n_trades"] / res["asked"]
        mix = np.bincount(sim["action"], minlength=len(FAST.actions)) / res["n_trades"]
        null = [S.summary(S.simulate(d, test, S.random_choice(np.random.default_rng(k), len(test), rate, mix)), d, days)["total_r"]
                for k in range(10)]
        assert res["total_r"] > max(null)
    else:
        assert res["t"] is None or abs(res["t"]) < 3


def test_offline_research_run(tmp_path):
    df = synth("2021-01-01", "2023-07-01", seed=9, signal=0.3)
    csv = tmp_path / "m15.csv"
    df.to_csv(csv)
    out = tmp_path / "shape.json"
    cmd = [sys.executable, str(ROOT / "research_shape.py"), "--bars-csv", str(csv), "--out", str(out), "--now", "2023-07-02T00:00:00Z",
           "--main-start", "2022-07-01", "--null-runs", "5", "--trees", "30", "--min-leaf", "300"]
    chk = subprocess.run(cmd + ["--check"], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert chk.returncode == 0, chk.stderr[-2000:]
    assert "check only" in chk.stdout and not out.exists()
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stderr[-2000:]
    res = json.loads(out.read_text())
    assert [c["id"] for c in res["criteria"]] == [1, 2, 3, 4, 5]
    assert res["model"]["n_trades"] > 0 and res["null"]["runs"] == 5
    assert res["period"]["main_start"] == "2022-07-01" and res["equity_r"]
    assert {f["year"] for f in res["reference"]["folds"]} == {2022, 2023}
    assert len(res["reference"]["unconditional"]) == 12


# ---------------------------------------------------------------- fx_shape_v2 development options


def test_v1_defaults_are_unchanged():
    spec = S.Spec()
    assert spec.features == "v1" and spec.threshold_mode == "abs" and spec.bars_per_day == 96
    names = S.feature_names(spec)
    assert len(names) == 101 and names[-6:] == S.CONTEXT


@pytest.mark.parametrize("features", ["ctx", "v1x"])
def test_extra_features_do_not_see_the_future(features):
    spec = replace(FAST, features=features)
    df = synth("2023-01-01", "2024-02-20", seed=4)
    X, ready = _features(df, spec)
    k = len(df) - 1500
    fut = df.copy()
    fut.iloc[k + 1:] = fut.iloc[k + 1:] * 1.01 + 0.3
    X2, ready2 = _features(fut, spec)
    np.testing.assert_array_equal(X[: k + 1], X2[: k + 1])
    assert ready[k] and X.shape[1] == len(S.feature_names(spec))
    names = S.feature_names(spec)
    assert set(np.unique(X[ready, names.index("gotobi")])) == {0.0, 1.0}


def test_quantile_threshold_uses_only_earlier_predictions():
    rng = np.random.default_rng(0)
    pred = rng.normal(0, 0.05, (5000, 4))
    spec = replace(FAST, threshold_mode="quantile", threshold=0.0, threshold_q=0.9, q_window=500)
    ch = S.choose_spec(pred, spec)
    assert (ch[:500] == -1).all()
    rate = (ch[500:] >= 0).mean()
    assert 0.07 < rate < 0.13  # about the top 10%
    later = pred.copy()
    later[3000:] += 1.0  # changing later predictions must not change earlier choices
    np.testing.assert_array_equal(S.choose_spec(later, spec)[:3000], ch[:3000])
