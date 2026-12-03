import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fxpaper import carry as CY
from fxpaper import econmom as EM

ROOT = Path(__file__).resolve().parent.parent
COLS = ["edition", "area", "freq", "measure", "unit", "activity", "period", "value"]


def _rows(ed, area, comp, periods, values, freq="M", act=None):
    m, u, acts = EM.REV_COMPONENTS[comp]
    return [(ed, area, freq, m, u, act or acts[0], p, float(v)) for p, v in zip(periods, values)]


def _months(a, b):
    return pd.period_range(a, b, freq="M").strftime("%Y-%m").tolist()


def test_parse_rev_csv():
    text = ("DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,EDITION,TIME_PERIOD,OBS_VALUE\n"
            "x,USA,M,PRVM,IX,BTE,202609,2026-07,102\n"
            "x,NZL,Q,UNEMP,PT_LF,_T,202609,2026-Q2,5.6\n")
    out = EM.parse_rev_csv(text)
    assert list(out.columns) == COLS
    assert out.loc[0, "edition"] == "202609" and out.loc[1, "period"] == "2026-Q2" and out.loc[1, "value"] == pytest.approx(5.6)


def test_each_month_uses_its_own_edition():
    per = _months("2014-01", "2019-12")
    base = np.linspace(100, 110, len(per))
    rows = _rows("202001", "USA", "ip", per, base)
    rev = base.copy()
    rev[-1] *= 1.10                                   # edition 202002 revises Dec 2019 up 10%
    rows += _rows("202002", "USA", "ip", per + ["2020-01"], list(rev) + [rev[-1]])
    out, info = EM.rt_activity(pd.DataFrame(rows, columns=COLS), ["2020-01", "2020-02", "2020-05"])
    usd = CY.CCYS.index("USD")
    # t = 2020-01 (edition 202001): V_t = Nov 2019, V_{t-1} = Oct 2019
    assert out[0, 0, usd] == pytest.approx(np.log(base[-2] / base[-3]))
    # t = 2020-02 (edition 202002): V_t = Dec 2019 (revised), V_{t-1} = Nov 2019
    assert out[1, 0, usd] == pytest.approx(np.log(rev[-1] / base[-2]))
    assert info["2020-01"]["edition"] == "202001" and info["2020-02"]["edition"] == "202002"
    assert info["2020-05"]["edition"] == "202002"      # after the last edition: the latest one
    assert np.isnan(out[0, 0, CY.CCYS.index("GBP")])   # no series -> no trend


def test_area_and_activity_order():
    per = _months("2015-01", "2020-12")
    v = np.linspace(100, 105, len(per))
    rows = _rows("202101", "EA19", "ip", per, v, act="C")
    rows += _rows("202101", "EA19", "ip", per, v * 2, act="BTE")
    rows += _rows("202102", "EA20", "ip", per, v * 3, act="BTE")
    rows += _rows("202102", "EA19", "ip", per, v * 4, act="BTE")
    idx = EM._rev_index(pd.DataFrame(rows, columns=COLS))
    assert EM.rt_pick(idx["202101"], "EUR", "ip", "2021-01")[2] == "EA19/M/BTE"
    assert EM.rt_pick(idx["202102"], "EUR", "ip", "2021-02")[2] == "EA20/M/BTE"
    q = _rows("202101", "AUS", "ip", ["2020-Q1", "2020-Q2", "2020-Q3"], [1.0, 2.0, 3.0], freq="Q")
    hit = EM.rt_pick(EM._rev_index(pd.DataFrame(q, columns=COLS))["202101"], "AUD", "ip", "2021-01")
    assert hit[1] == "Q"


def test_unrevised_editions_reproduce_latest_vintage():
    from research_econmom import synthetic_kei
    from research_econmom_rt import synthetic_rev

    long = synthetic_kei()
    rev = synthetic_rev(long, first="201601", last="201812", noise=0.0)
    sig = _months("2017-04", "2018-12")
    act, _ = EM.rt_activity(rev, sig)
    sel = EM.select_series(long, sig[-1])
    pan = EM.panels(sel, pd.Index(_months("2010-01", "2018-12")))
    for h in (1, 7, 24, 60):
        v1 = EM.index_trend(pan, "activity", h).reindex(sig).to_numpy()
        assert np.allclose(act[:, h - 1, :], v1, equal_nan=True)


def test_sub_weights_override_matches_panel():
    from research_econmom import synthetic_kei

    long = synthetic_kei()
    sig = _months("2017-01", "2017-06")
    pan = EM.panels(EM.select_series(long, sig[-1]), pd.Index(_months("2010-01", "2017-06")))
    tr = np.stack([EM.index_trend(pan, "activity", h).reindex(sig).to_numpy() for h in EM.HORIZONS], axis=1)
    a, _ = EM.sub_weights(pan, sig)
    b, _ = EM.sub_weights(pan, sig, override={"activity": tr})
    assert np.array_equal(a, b)


def test_offline_run(tmp_path):
    days = pd.bdate_range("2010-01-01", "2026-11-30")
    rng = np.random.default_rng(2)
    pairs = tmp_path / "pairs"
    pairs.mkdir()

    def write(path, b):
        c = b * np.exp(np.cumsum(rng.normal(0, 0.005, len(days))))
        pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "open": c, "high": c * 1.002, "low": c * 0.998, "close": c}).to_csv(path, index=False)

    write(tmp_path / "USDJPY.csv", 110.0)
    for name, b in [("EURJPY", 130.0), ("EURUSD", 1.2), ("GBPUSD", 1.4), ("AUDUSD", 0.8), ("NZDUSD", 0.7), ("USDCAD", 1.3), ("USDCHF", 0.95)]:
        write(pairs / f"{name}.csv", b)
    out = tmp_path / "rt.json"
    cmd = [sys.executable, str(ROOT / "research_econmom_rt.py"), "--csv", str(tmp_path / "USDJPY.csv"), "--pairs-dir", str(pairs),
           "--now", "2026-12-02T12:00:00Z", "--out", str(out)]
    chk = subprocess.run(cmd + ["--check"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert chk.returncode == 0, chk.stderr[-2000:]
    assert "no returns computed" in chk.stdout and not out.exists()
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, run.stderr[-2000:]
    res = json.loads(out.read_text())
    assert len(res["result"]["criteria"]) == 3 and isinstance(res["result"]["pass"], bool)
    assert res["reference"]["corr_v1"] > 0.5 and res["reference"]["editions"][0] == "200601"
