"""fx_meta_v1: the ML filter must not change the engine, must not see the future,
and its labels must be exactly the trades the engine would make."""
import numpy as np
import pandas as pd
import pytest

from fxpaper import meta as M
from fxpaper.strategy import Params, prepare, run
from tests.test_engine import synthetic

P = Params(swap=False)


def prep(n=2500, seed=1):
    return prepare(synthetic(n, seed), P)


def test_accept_all_gate_equals_engine():
    df = prep()
    a, b = run(df, P), M.run_gated(df, P, M.accept_all)
    assert a["equity"] == b["equity"]
    assert a["trades"] == b["trades"]
    assert b["asked"] > 10 and b["vetoed"] == 0


def test_every_engine_entry_is_a_candidate_with_the_same_outcome():
    df = prep()
    ev = M.events(df, P)
    gate = M.table_gate(ev, np.ones(len(ev), dtype=bool))  # KeyError if the engine asks about a non-candidate
    s = M.run_gated(df, P, gate)
    assert s["trades"] == run(df, P)["trades"]
    by_entry = {(e.entry_date, e.dir): e for e in ev.itertuples() if e.entry_date}
    for t in s["trades"]:
        e = by_entry[(t["entry_date"], 1 if t["dir"] == "long" else -1)]
        assert e.exit_date == t["exit_date"]
        assert e.r == pytest.approx(t["r"], abs=1e-9)


def test_reject_all_gate_never_trades():
    df = prep()
    s = M.run_gated(df, P, lambda d, k: False)
    assert s["trades"] == [] and s["position"] is None
    assert s["asked"] == s["vetoed"] > 10


def test_vetoed_breakout_is_asked_again_next_bar():
    df = prep()
    ev = M.events(df, P)
    first = ev.iloc[0]
    asked = []

    def gate(date, direction):
        asked.append(date)
        return date != first["date"]

    M.run_gated(df, P, gate)
    nxt = ev[ev["date"] > first["date"]].iloc[0]
    assert asked[:2] == [first["date"], nxt["date"]]


def test_features_are_causal():
    raw = synthetic(2500, 3)
    full = prepare(raw, P)
    f_full = M.features(full, M.signal_dirs(full, P))
    for k in (900, 1700):
        part = prepare(raw.iloc[:k], P)
        f_part = M.features(part, M.signal_dirs(part, P))
        pd.testing.assert_frame_equal(f_part, f_full.iloc[:k])


def test_uniqueness():
    ev = pd.DataFrame({"pair": ["a", "a", "a", "b"], "entry_idx": [0, 0, 10, 0], "exit_idx": [3, 3, 12, 3]})
    np.testing.assert_allclose(M.avg_uniqueness(ev), [0.5, 0.5, 1.0, 1.0])
    ev2 = pd.DataFrame({"pair": ["a", "a"], "entry_idx": [0, 2], "exit_idx": [3, 5]})
    np.testing.assert_allclose(M.avg_uniqueness(ev2), [0.75, 0.75])


def test_auc():
    assert M.auc([0, 0, 1, 1], [0.1, 0.2, 0.3, 0.4]) == 1.0
    assert M.auc([1, 1, 0, 0], [0.1, 0.2, 0.3, 0.4]) == 0.0
    assert M.auc([0, 1], [0.5, 0.5]) == 0.5
    assert M.auc([1, 1], [0.1, 0.2]) is None


def _events(raws):
    out = []
    for i, raw in enumerate(raws):
        out.append(M.events(prepare(raw, P), P, f"p{i}"))
    return pd.concat(out, ignore_index=True)


def test_walk_forward_does_not_see_the_future():
    """Cutting the data mid-year must not change that year's earlier predictions."""
    pytest.importorskip("lightgbm")
    raws = [synthetic(4000, s) for s in (11, 12, 13)]
    full = _events(raws)
    year = 2022
    prob, folds = M.walk_forward(full, year, year)
    assert folds and folds[0]["n_train"] >= M.MIN_TRAIN

    cut = f"{year}-07-01"
    short = _events([r[r["date"] < cut] for r in raws])
    prob_s, _ = M.walk_forward(short, year, year)
    a = full.assign(p=prob)[lambda d: (d["date"] >= f"{year}-01-01") & (d["date"] < cut)]
    b = short.assign(p=prob_s)[lambda d: d["date"] >= f"{year}-01-01"]
    assert len(a) > 5
    np.testing.assert_array_equal(a[["pair", "date"]].to_numpy(), b[["pair", "date"]].to_numpy())
    np.testing.assert_allclose(a["p"].to_numpy(), b["p"].to_numpy())


def test_walk_forward_trains_only_on_closed_trades():
    pytest.importorskip("lightgbm")
    ev = _events([synthetic(4000, s) for s in (11, 12, 13)])
    seen = []
    orig = M.fit

    def spy(train):
        seen.append(train)
        return orig(train)

    M.fit = spy
    try:
        M.walk_forward(ev, 2021, 2022)
    finally:
        M.fit = orig
    for y, train in zip((2021, 2022), seen):
        assert (train["exit_date"] < f"{y}-01-01").all()
        assert train["r"].notna().all()
