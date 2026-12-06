"""fx_search_v1: the rule grid, the dollar orientation, pooling, selection, and the one-shot judge."""
import gzip
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fxpaper import rulesearch as RS

ROOT = Path(__file__).resolve().parents[1]
JPY, EUR = RS.SEARCH_PAIRS[0], RS.SEARCH_PAIRS[1]


def hourly(start, end, pair, seed=0, sigma=10.0, planted=None):
    """Random-walk hourly candles (sigma in bp) on FX trading hours; planted = (NY hour, weekday, bp):
    the dollar rises by bp during that hour."""
    idx = pd.date_range(start, end, freq="h", tz="UTC")
    ny = idx.tz_convert(RS.NY)
    tday = (ny + pd.Timedelta(hours=7))
    idx = idx[tday.day_of_week < 5]
    ny = idx.tz_convert(RS.NY)
    rng = np.random.default_rng(seed)
    step = rng.normal(0, sigma, len(idx))
    if planted:
        h, wd, bp = planted
        tw = (ny + pd.Timedelta(hours=7)).day_of_week
        step = step + np.where((ny.hour == h) & (tw == wd), bp, 0.0)
    usd = np.cumsum(step) / 1e4
    base = 150.0 if pair.usd_base else 1.10
    logp = np.log(base) + (usd if pair.usd_base else -usd)
    c = np.exp(logp)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c}, index=idx)


def test_grid():
    rs = RS.rules()
    assert len(rs) == 24 * 6 * 8 * 4 == 4608
    assert len({x.name for x in rs}) == 4608


def test_legs_dollar_orientation_and_cost():
    for pair in (JPY, EUR):
        h1 = hourly("2024-01-08", "2024-01-13", pair, sigma=5.0, seed=1)
        p = RS.prepare(h1, pair)
        leg = RS.legs(p, 3, 2, "2024-01-08", "2024-01-12")
        t = pd.Timestamp("2024-01-09 03:00", tz=RS.NY).tz_convert("UTC")
        i = h1.index.get_loc(t)
        o, c = h1["open"].iloc[i], h1["close"].iloc[i + 1]
        want = np.log(c / o) * 1e4 * (1 if pair.usd_base else -1)
        k = list(leg["tday"]).index(np.datetime64("2024-01-09"))
        assert leg["r"][k] == pytest.approx(want)
        assert leg["cost"][k] == pytest.approx(pair.spread_pips * pair.pip / o * 1e4)


def test_no_trade_across_the_weekend():
    h1 = hourly("2024-01-08", "2024-01-16", JPY)
    p = RS.prepare(h1, JPY)
    leg = RS.legs(p, 16, 2, "2024-01-08", "2024-01-15")  # Friday 16:00 + 2h runs into the close
    assert np.datetime64("2024-01-12") not in set(leg["tday"])
    assert np.datetime64("2024-01-11") in set(leg["tday"])


def test_positions():
    leg = {"r": np.zeros(4), "wd": np.array([0, 1, 1, 2]), "s1": np.array([1.0, -1.0, np.nan, 1.0]),
           "s4": np.ones(4), "s24": np.ones(4)}
    assert list(RS.positions(leg, RS.Rule(0, "all", "mom1", 1))) == [1, -1, 0, 1]
    assert list(RS.positions(leg, RS.Rule(0, "all", "rev1", 1))) == [-1, 1, 0, -1]
    assert list(RS.positions(leg, RS.Rule(0, "Tue", "short", 1))) == [0, -1, -1, 0]


def test_stats_cluster_se():
    S = np.array([[1.0, 3.0, -2.0, 6.0]])
    N = np.array([[1.0, 2.0, 1.0, 2.0]])
    st = RS.stats(S, N)
    m = 8.0 / 6.0
    resid = S[0] - m * N[0]
    assert st["mean"][0] == pytest.approx(m)
    assert st["se"][0] == pytest.approx(np.sqrt((resid ** 2).sum() * 4 / 3) / 6.0)


def planted_search(planted):
    pairs = RS.SEARCH_PAIRS
    prepared = [RS.prepare(hourly("2016-01-04", "2019-12-31", p, seed=k + 10, planted=planted), p)
                for k, p in enumerate(pairs)]
    rl = RS.rules()
    mat = RS.daily_matrix(prepared, rl, "2016-01-04", "2019-12-31")
    return rl, mat


def test_search_finds_a_planted_rule_and_the_reality_check_sees_it():
    rl, mat = planted_search((3, 1, 6.0))  # dollar +6 bp in the 03:00 New York hour on Tuesdays
    st = RS.stats(mat["S"], mat["N"])
    big = st["n"] >= 300
    best = int(np.nanargmax(np.where(big, st["t"], -np.inf)))
    assert (rl[best].hour, rl[best].days, rl[best].signal) == (3, "Tue", "long")
    chosen = RS.select(mat["S"], mat["N"], big & (st["mean"] > 0), 10, 0.5)
    assert rl[chosen[0]].hour == 3 and rl[chosen[0]].days == "Tue"
    assert len(chosen) == 10 and len(set(chosen)) == 10
    rc = RS.reality_check(mat["S"], mat["N"], big, 200, seed=0)
    assert rc["p"] < 0.05


def test_reality_check_without_an_edge():
    rl, mat = planted_search(None)
    st = RS.stats(mat["S"], mat["N"])
    rc = RS.reality_check(mat["S"], mat["N"], st["n"] >= 300, 200, seed=0)
    assert rc["p"] > 0.05
    assert rc["t_max"] < rc["null_t_max_95"] + 0.5


def test_runner_offline_search_then_judge_once(tmp_path):
    for k, p in enumerate(RS.SEARCH_PAIRS):
        with gzip.open(tmp_path / f"{p.symbol}_h1.csv.gz", "wt") as f:
            hourly("2018-01-01", "2020-01-31", p, seed=k, planted=(3, 1, 6.0)).to_csv(f)
    for k, p in enumerate(RS.HOLDOUT_PAIRS):
        with gzip.open(tmp_path / f"{p.symbol}_h1.csv.gz", "wt") as f:
            hourly("2019-12-01", "2022-12-31", p, seed=20 + k, planted=(3, 1, 6.0)).to_csv(f)
    s, j = tmp_path / "search.json", tmp_path / "judge.json"
    base = [sys.executable, "research_search.py", "--bars-dir", str(tmp_path), "--out-search", str(s), "--out-judge", str(j)]
    subprocess.run(base + ["--search"], cwd=ROOT, check=True)
    sj = json.loads(s.read_text())
    assert len(sj["chosen"]) == 10 and len(sj["t_all"]) == 4608
    assert sj["chosen"][0]["hour"] == 3
    subprocess.run(base + ["--judge"], cwd=ROOT, check=True)
    jj = json.loads(j.read_text())
    assert jj["results"][0]["pass"] and jj["pass"]
    assert [c["id"] for c in jj["results"][0]["criteria"]] == [1, 2, 3]
    again = subprocess.run(base + ["--judge"], cwd=ROOT, capture_output=True, text=True)
    assert again.returncode != 0 and "once" in (again.stderr + again.stdout)
