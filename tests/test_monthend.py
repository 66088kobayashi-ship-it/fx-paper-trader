"""fx_monthend_v1: calendar, equity windows, fix-hour trades (hand-made data)."""
import gzip
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fxpaper import monthend as M

ROOT = Path(__file__).resolve().parents[1]
JPY, EUR = M.PAIRS[0], M.PAIRS[1]


def test_month_ends_are_last_weekdays():
    got = [d.strftime("%Y-%m-%d") for d in M.month_ends("2020-02-01", "2024-03-31")]
    assert got[0] == "2020-02-28"  # Feb 29 2020 was a Saturday
    assert "2021-05-31" in got  # a UK bank holiday, still the month's last weekday
    assert got[-1] == "2024-03-29"


def test_london_hour_follows_daylight_saving():
    assert M.london_hour(pd.Timestamp("2024-01-31"), 15) == pd.Timestamp("2024-01-31 15:00", tz="UTC")
    assert M.london_hour(pd.Timestamp("2024-07-31"), 15) == pd.Timestamp("2024-07-31 14:00", tz="UTC")


def test_month_to_date_window():
    idx = pd.to_datetime(["2024-02-28", "2024-02-29", "2024-03-01", "2024-03-27", "2024-03-28", "2024-03-29"])
    closes = pd.Series([90.0, 100.0, 101.0, 104.0, 105.0, 200.0], index=idx)
    # month-end 2024-03-29: from the Feb 29 close to the Mar 28 close (the close on the day itself is not used)
    assert M.month_to_date(closes, pd.Timestamp("2024-03-29")) == pytest.approx(5.0)
    assert M.month_to_date(closes.iloc[2:], pd.Timestamp("2024-03-29")) is None  # no close before the month


def test_foreign_return_sign_and_cost():
    assert M.foreign_bp(JPY, 150.0, 150.15) == pytest.approx(-1e4 * np.log(150.15 / 150.0))  # USD/JPY up = yen down
    assert M.foreign_bp(EUR, 1.10, 1.1011) == pytest.approx(1e4 * np.log(1.1011 / 1.10))
    assert M.cost_bp(JPY, 150.0) == pytest.approx(0.3 * 0.01 / 150.0 * 1e4)


def hourly(start, end, price, moves):
    idx = pd.date_range(start, end, freq="h", tz="UTC")
    df = pd.DataFrame({"open": price, "high": price, "low": price, "close": price}, index=idx, dtype=float)
    for t, (o, c) in moves.items():
        df.loc[pd.Timestamp(t, tz="UTC"), ["open", "high", "low", "close"]] = [o, max(o, c), min(o, c), c]
    return df


def test_trade_direction_follows_the_equity_gap():
    days = pd.to_datetime(["2024-01-30", "2024-01-31", "2024-02-27", "2024-02-28", "2024-02-29"])
    # Japan +4% vs US 0% in February -> sell yen in the fix hour = buy USD/JPY
    eq = {M.US_EQUITY: pd.Series([100, 100, 100, 100, 999], index=days, dtype=float),
          "^N225": pd.Series([100, 100, 103, 104, 1], index=days, dtype=float)}
    h1 = {"USDJPY": hourly("2024-02-01", "2024-03-02", 150.0, {"2024-02-29 15:00": (150.0, 150.3)})}
    tab = M.table(h1, eq, "2024-02-01", "2024-02-29")
    row = tab[(tab.pair == "USDJPY") & (tab.month == "2024-02")].iloc[0]
    assert row.D == pytest.approx(4.0)
    tr = M.trades(tab, 1.0)
    assert len(tr) == 1 and tr.iloc[0].pos == -1  # short the yen
    assert tr.iloc[0].net == pytest.approx(1e4 * np.log(150.3 / 150.0) - M.cost_bp(JPY, 150.0))


def test_small_gap_is_not_traded():
    days = pd.to_datetime(["2024-01-31", "2024-02-28"])
    eq = {M.US_EQUITY: pd.Series([100, 100.5], index=days), "^N225": pd.Series([100, 101.0], index=days)}
    h1 = {"USDJPY": hourly("2024-02-01", "2024-03-02", 150.0, {})}
    assert len(M.trades(M.table(h1, eq, "2024-02-01", "2024-02-29"), 1.0)) == 0


def test_slope_recovers_a_planted_effect():
    rng = np.random.default_rng(0)
    n = 400
    D = rng.normal(0, 3, n)
    tab = pd.DataFrame({"month": [f"m{i // 4}" for i in range(n)], "D": D, "r": -1.4 * D + rng.normal(0, 5, n)})
    s = M.slope(tab, 300)
    assert s["beta"] == pytest.approx(-1.4, abs=0.3) and s["t"] < -5


def test_bootstrap_months_mean():
    t = pd.DataFrame({"month": ["a", "a", "b", "c"], "net": [1.0, 3.0, 2.0, 6.0]})
    b = M.bootstrap_months(t, "net", 500)
    assert b["mean"] == pytest.approx(3.0) and b["n"] == 4 and b["months"] == 3


def test_runner_offline(tmp_path):
    rng = np.random.default_rng(1)
    idx = pd.date_range("2012-11-01", "2014-01-10", freq="h", tz="UTC")
    for p in M.PAIRS:
        base = 100.0 if p.usd_base else 1.2
        c = base * np.exp(np.cumsum(rng.normal(0, 5e-4, len(idx))))
        o = np.r_[base, c[:-1]]
        df = pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c}, index=idx)
        with gzip.open(tmp_path / f"{p.symbol}_h1.csv.gz", "wt") as f:
            df.to_csv(f)
    days = pd.bdate_range("2012-10-01", "2014-01-10")
    rows = []
    for s in [M.US_EQUITY] + [p.equity for p in M.PAIRS]:
        v = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(days))))
        rows += [{"symbol": s, "date": d.strftime("%Y-%m-%d"), "close": x} for d, x in zip(days, v)]
    pd.DataFrame(rows).to_csv(tmp_path / "eq.csv", index=False)
    out = tmp_path / "monthend.json"
    subprocess.run([sys.executable, "research_monthend.py", "--bars-dir", str(tmp_path), "--equity-csv",
                    str(tmp_path / "eq.csv"), "--out", str(out)], cwd=ROOT, check=True)
    j = json.loads(out.read_text())
    assert [c["id"] for c in j["criteria"]] == [1, 2, 3, 4]
    assert j["results"]["judged"]["trades"] > 0 and isinstance(j["pass"], bool)
    assert {r["pair"] for r in j["table"]} == {p.symbol for p in M.PAIRS}
