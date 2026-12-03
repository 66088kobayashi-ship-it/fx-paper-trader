import json
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import paper_econmom as PE
from fxpaper import carry as CY

ROOT = Path(__file__).resolve().parent.parent


def _px(start="2004-01-01", end="2027-02-26", seed=4):
    days = pd.bdate_range(start, end).strftime("%Y-%m-%d")
    rng = np.random.default_rng(seed)
    px = pd.DataFrame(1.0, index=days, columns=CY.CCYS)
    for i, c in enumerate(CY.CCYS[:-1]):
        px[c] = (80 + 10 * i) * np.exp(np.cumsum(rng.normal(0, 0.006, len(days))))
    return px


def _rates(index):
    vals = {"USD": 0.04, "EUR": 0.02, "GBP": 0.045, "AUD": 0.035, "NZD": 0.03, "CAD": 0.03, "CHF": 0.0, "JPY": 0.005}
    return pd.DataFrame({c: vals[c] for c in CY.CCYS}, index=index)


def _sig(month, eff, w):
    return {"month": month, "signal_day": None, "decided_at": None, "effective_after": eff,
            "weights": {c: w.get(c, 0.0) for c in CY.CCYS}}


def test_last_weekday_and_final_month():
    assert PE.last_weekday("2026-11") == date(2026, 11, 30)
    assert PE.last_weekday("2027-01") == date(2027, 1, 29)  # 30th, 31st are a weekend
    idx = pd.Index(["2026-10-29", "2026-10-30", "2026-11-26", "2026-11-27"])
    assert PE.final_month(idx, date(2026, 11, 30)) == ("2026-10", "2026-10-30")  # Nov 30 still to come
    idx2 = pd.Index(list(idx) + ["2026-11-30"])
    assert PE.final_month(idx2, date(2026, 11, 30)) == ("2026-10", "2026-10-30")  # bar of today: not complete
    assert PE.final_month(idx2, date(2026, 12, 1)) == ("2026-11", "2026-11-30")
    # a missing last weekday (holiday) once the month is over
    assert PE.final_month(idx, date(2026, 12, 1)) == ("2026-11", "2026-11-27")


def test_due_month_once_per_month_from_first_month():
    st = PE.new_state()
    idx = pd.Index(["2026-10-30", "2026-11-30", "2026-12-01"])
    now = datetime(2026, 12, 2, 2, 0, tzinfo=timezone.utc)
    assert PE.due_month(st, idx, now) == ("2026-11", "2026-11-30")
    st["signals"].append(_sig("2026-11", "2026-12-02", {}))
    assert PE.due_month(st, idx, now) is None
    old = pd.Index(["2026-09-30", "2026-10-01"])
    assert PE.due_month(PE.new_state(), old, datetime(2026, 10, 2, 2, 0, tzinfo=timezone.utc)) is None  # before FIRST_MONTH


def test_accrue_matches_carry_simulate():
    px = _px("2026-10-01", "2027-02-26")
    rates = _rates(px.index)
    st = PE.new_state()
    w1 = {"USD": 0.2, "GBP": 0.1, "CHF": -0.2, "JPY": -0.1}
    w2 = {"USD": -0.1, "EUR": 0.15, "AUD": 0.05, "NZD": -0.1}
    st["signals"] = [_sig("2026-11", "2026-12-03", w1), _sig("2026-12", "2027-01-05", w2)]
    rows = PE.accrue(st, px, rates)
    assert rows[0]["date"] == "2026-12-04" and rows[-1]["date"] == "2027-02-26"
    tw = pd.DataFrame({"2026-12-03": pd.Series(st["signals"][0]["weights"]), "2027-01-05": pd.Series(st["signals"][1]["weights"])}).T[CY.CCYS]
    sim = CY.simulate(px, rates, tw, "2026-12-04", PE.COST_BPS, PE.MARKUP, PE.CAPITAL)["ret"]
    got = pd.Series({x["date"]: x["ret"] for x in rows})
    assert got.to_numpy() == pytest.approx(sim.loc[got.index].to_numpy(), abs=1e-8)
    assert rows[-1]["nav"] == pytest.approx(float((1 + sim).prod()), rel=1e-7)
    # rebalancing cost only on the first day of each signal
    costs = {x["date"]: x["cost"] for x in rows if x["cost"] != 0}
    assert set(costs) == {"2026-12-04", "2027-01-06"}
    assert costs["2026-12-04"] == pytest.approx(-0.6e-4)


def test_accrue_is_append_only():
    px = _px("2026-10-01", "2027-01-29")
    rates = _rates(px.index)
    st = PE.new_state()
    st["signals"] = [_sig("2026-11", "2026-12-03", {"USD": 0.3, "CHF": -0.3})]
    part = px.loc[:"2026-12-15"]
    first = PE.accrue(st, part, rates)
    snap = json.dumps(st["days"])
    assert PE.accrue(st, part, rates) == []
    px2 = px.copy()
    px2.loc["2026-12-10", "USD"] *= 1.05  # a later revision of a recorded day
    more = PE.accrue(st, px2, rates)
    assert json.dumps(st["days"][: len(first)]) == snap
    assert more[0]["date"] == "2026-12-16" and st["last_date"] == "2027-01-29"


def test_accrue_rejects_bad_prices():
    px = _px("2026-11-01", "2026-12-31")
    px.loc["2026-12-08", "GBP"] *= 2.0
    st = PE.new_state()
    st["signals"] = [_sig("2026-11", "2026-12-03", {"GBP": 0.1, "JPY": -0.1})]
    with pytest.raises(PE.DataError):
        PE.accrue(st, px, _rates(px.index))


def test_decision_uses_nothing_after_the_signal_day():
    from research_econmom import synthetic_kei

    px = _px()
    long = synthetic_kei()
    w, info, _ = PE.weights_at(px, long, "2026-11-30")
    px2 = px.copy()
    px2.loc["2026-12-01":, "USD"] *= 1.3
    w2, _, _ = PE.weights_at(px2, long, "2026-11-30")
    assert w.loc["2026-11-30"].to_dict() == pytest.approx(w2.loc["2026-11-30"].to_dict())
    assert info["currencies_with_trend_h12"] == {"activity": 8, "inflation": 8}
    # the series used for 2026-11 stop at reference month 2026-09 (monthly) / 2026-08 (quarterly)
    refs = {x["ref"] for x in info["series"]}
    assert max(refs) <= "2026-09"


def _write_market(tmp_path, end="2027-02-26"):
    days = pd.bdate_range("2004-01-01", end)
    rng = np.random.default_rng(1)
    pairs = tmp_path / "pairs"
    pairs.mkdir(exist_ok=True)

    def write(path, base):
        c = base * np.exp(np.cumsum(rng.normal(0, 0.005, len(days))))
        pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "open": c, "high": c * 1.002, "low": c * 0.998, "close": c}).to_csv(path, index=False)

    write(tmp_path / "USDJPY.csv", 110.0)
    for name, b in [("EURJPY", 130.0), ("EURUSD", 1.2), ("GBPUSD", 1.4), ("AUDUSD", 0.8), ("NZDUSD", 0.7), ("USDCAD", 1.3), ("USDCHF", 0.95)]:
        write(pairs / f"{name}.csv", b)


def _run(tmp_path, now, *extra):
    cmd = [sys.executable, str(ROOT / "paper_econmom.py"), "--csv", str(tmp_path / "USDJPY.csv"), "--pairs-dir", str(tmp_path / "pairs"),
           "--state", str(tmp_path / "s.json"), "--public", str(tmp_path / "p.json"), "--now", now, *extra]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)


def test_offline_forward_flow(tmp_path):
    _write_market(tmp_path)
    r = _run(tmp_path, "2026-12-02T12:00:00Z")  # before the start: initial files only
    assert r.returncode == 0, r.stderr[-1500:]
    st = json.loads((tmp_path / "s.json").read_text())
    assert st["signals"] == [] and st["days"] == []

    r = _run(tmp_path, "2026-12-03T02:00:00Z")  # first decision: the 2026-11 month-end
    assert r.returncode == 0, r.stderr[-1500:]
    st = json.loads((tmp_path / "s.json").read_text())
    assert [s["month"] for s in st["signals"]] == ["2026-11"]
    assert st["signals"][0]["signal_day"] == "2026-11-30" and st["signals"][0]["effective_after"] == "2026-12-03"
    assert st["days"] == []

    r = _run(tmp_path, "2026-12-10T02:00:00Z")
    assert r.returncode == 0, r.stderr[-1500:]
    st = json.loads((tmp_path / "s.json").read_text())
    assert [x["date"] for x in st["days"]] == ["2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]

    # the OECD data cannot be read at the next month-end: rows still added, weights kept, run fails
    r = _run(tmp_path, "2027-01-05T02:00:00Z", "--kei-csv", str(tmp_path / "missing.csv"))
    assert r.returncode != 0
    st = json.loads((tmp_path / "s.json").read_text())
    assert [s["month"] for s in st["signals"]] == ["2026-11"] and st["pending"]["month"] == "2026-12"
    assert st["last_date"] == "2027-01-04"

    r = _run(tmp_path, "2027-01-07T02:00:00Z")
    assert r.returncode == 0, r.stderr[-1500:]
    st = json.loads((tmp_path / "s.json").read_text())
    assert [s["month"] for s in st["signals"]] == ["2026-11", "2026-12"] and st["pending"] is None
    assert st["signals"][1]["effective_after"] == "2027-01-07"
    assert all(x["sig"] == "2026-11" for x in st["days"])  # new weights from 2027-01-08 on
    assert st["signals"][1]["drift_of_earlier"][0]["month"] == "2026-11"

    pub = json.loads((tmp_path / "p.json").read_text())
    assert pub["name"] == PE.NAME and pub["current"]["month"] == "2026-12" and pub["next_decision"] == "2027-02-01"
    assert len(pub["equity"]) == len(st["days"]) and pub["pending"] is None


def test_fingerprint_mismatch_stops(tmp_path):
    _write_market(tmp_path, end="2026-12-31")
    st = PE.new_state()
    st["fingerprint"] = "000000000000"
    (tmp_path / "s.json").write_text(json.dumps(st))
    r = _run(tmp_path, "2026-12-10T02:00:00Z")
    assert r.returncode != 0 and "fingerprint" in r.stderr
