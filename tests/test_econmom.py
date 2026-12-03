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


def _long(rows):
    return pd.DataFrame(rows, columns=["source", "area", "freq", "measure", "unit", "activity", "adj", "transf", "period", "value"])


def _rows(area, freq, comp, periods, values, source="KEI"):
    m, u, a, j, t = EM.CPI18 if source == "CPI18" else EM.COMPONENTS[comp]
    return [(source, area, freq, m, u, a, j, t, p, v) for p, v in zip(periods, values)]


def test_parse_kei_csv_codes_and_labels():
    text = ("DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,ADJUSTMENT,TRANSFORMATION,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
            "x,USA,M,PRVM,IX,BTE,Y,_Z,2024-05,102.5,A\n"
            "x,NZL: New Zealand,Q,CP,IX,_Z,_Z,_Z,2024-Q2,130.1,A\n"
            "x,USA,M,PRVM,IX,BTE,Y,_Z,2024-06,,A\n")
    out = EM.parse_kei_csv(text)
    assert list(out["area"]) == ["USA", "NZL"] and set(out["source"]) == {"KEI"}
    assert out.loc[1, "period"] == "2024-Q2" and out.loc[1, "value"] == pytest.approx(130.1)


def test_parse_cpi_database_keeps_national_methodology():
    text = ("DATAFLOW,REF_AREA,FREQ,METHODOLOGY,MEASURE,UNIT_MEASURE,EXPENDITURE,ADJUSTMENT,TRANSFORMATION,TIME_PERIOD,OBS_VALUE\n"
            "x,JPN,M,N,CPI,IX,_T,N,_Z,2026-10,117.5\n"
            "x,CHE,M,HICP,CPI,IX,_T,N,_Z,2026-10,109.2\n"
            "x,CHE,M,N,CPI,IX,_T,N,_Z,2026-10,109.0\n")
    out = EM.parse_sdmx_csv(text, "CPI18")
    assert list(out["area"]) == ["JPN", "CHE"] and list(out["value"]) == pytest.approx([117.5, 109.0])
    assert set(out["source"]) == {"CPI18"} and set(out["activity"]) == {"_T"}


def test_quarter_maps_to_its_last_month():
    assert EM._ref_month("2024-Q2", "Q") == "2024-06"
    assert EM._ref_month("2024-Q4", "Q") == "2024-12"
    assert EM._ref_month("2024-05", "M") == "2024-05"


def test_asof_monthly_uses_t_minus_2_and_drops_stale():
    months = pd.period_range("2020-01", "2021-12", freq="M").strftime("%Y-%m")
    s = pd.Series(np.arange(1, 13, dtype=float), index=pd.period_range("2020-01", "2020-12", freq="M").strftime("%Y-%m"))
    v = EM.asof(s, "M", months)
    assert np.isnan(v["2020-02"])           # needs reference month 2019-12
    assert v["2020-03"] == 1.0              # 2020-01 value
    assert v["2021-02"] == 12.0             # 2020-12 value, the last one
    # latest observation 2020-12; expected reference month t-2; stale once t-2 > 2020-12 + 6
    assert v["2021-08"] == 12.0             # t-2 = 2021-06 = 6 months late -> still used
    assert np.isnan(v["2021-09"])           # 7 months late -> not used


def test_asof_quarterly_available_three_months_after_quarter_end():
    s = pd.Series([10.0, 11.0], index=["2020-03", "2020-06"])  # Q1, Q2
    months = pd.period_range("2020-04", "2020-10", freq="M").strftime("%Y-%m")
    v = EM.asof(s, "Q", months)
    assert np.isnan(v["2020-05"])
    assert v["2020-06"] == 10.0 and v["2020-08"] == 10.0
    assert v["2020-09"] == 11.0 and v["2020-10"] == 11.0


def test_select_series_order_and_rules():
    per_m = pd.period_range("2005-01", "2026-09", freq="M").strftime("%Y-%m").tolist()
    per_q = [f"{y}-Q{q}" for y in range(2005, 2026) for q in range(1, 5)] + ["2026-Q1", "2026-Q2"]
    rows = []
    rows += _rows("EA", "M", "unemp", per_m, [8.0] * len(per_m))         # EA20 missing -> EA
    rows += _rows("EA20", "M", "cpi", per_m, [100.0] * len(per_m))
    rows += _rows("AUS", "Q", "cpi", per_q, [100.0] * len(per_q))         # no monthly -> quarterly
    rows += _rows("JPN", "M", "ip", per_m[-60:], [100.0] * 60)            # starts too late -> unused
    rows += _rows("JPN", "Q", "ip", per_q, [100.0] * len(per_q))
    rows += _rows("GBR", "M", "retail", per_m[:-20], [100.0] * (len(per_m) - 20))  # stale -> unused
    sel = EM.select_series(_long(rows), "2026-11")
    assert sel[("EUR", "unemp")]["area"] == "EA" and sel[("EUR", "unemp")]["freq"] == "M"
    assert sel[("EUR", "cpi")]["area"] == "EA20" and sel[("EUR", "cpi")]["current"]
    assert sel[("AUD", "cpi")]["freq"] == "Q"
    assert sel[("JPY", "ip")]["freq"] == "Q"
    assert sel[("GBP", "retail")]["current"] is False  # ended: used while it was published
    assert ("USD", "ip") not in sel


def test_cpi_falls_back_to_cpi_database_when_kei_stops():
    per_m = pd.period_range("1995-01", "2026-10", freq="M").strftime("%Y-%m").tolist()
    old = per_m[: per_m.index("2025-12") + 1]
    rows = _rows("EA20", "M", "cpi", old, [100.0] * len(old))                    # KEI stops 2025-12
    rows += _rows("EA", "M", "cpi", per_m[12:], [100.0] * (len(per_m) - 12), source="CPI18")
    rows += _rows("JPN", "M", "cpi", old[:318], [100.0] * 318)                  # KEI stops 2021-06
    rows += _rows("JPN", "M", "cpi", per_m, [100.0] * len(per_m), source="CPI18")
    rows += _rows("CAN", "M", "cpi", per_m, [100.0] * len(per_m))
    rows += _rows("CAN", "M", "cpi", per_m, [100.0] * len(per_m), source="CPI18")
    sel = EM.select_series(_long(rows), "2026-11")
    assert (sel[("EUR", "cpi")]["source"], sel[("EUR", "cpi")]["area"]) == ("CPI18", "EA")
    assert sel[("JPY", "cpi")]["source"] == "CPI18"
    assert sel[("CAD", "cpi")]["source"] == "KEI"   # KEI first when it is still published


def test_sort_weights_halves_and_missing():
    w = EM.sort_weights(np.array([8, 7, 6, 5, 4, 3, 2, 1], dtype=float))
    assert list(w) == [0.25] * 4 + [-0.25] * 4
    w = EM.sort_weights(np.array([1, np.nan, 3, 2, 5, 4, 7, 6], dtype=float))
    assert w.sum() == pytest.approx(0.0) and (w > 0).sum() == 3 and (w < 0).sum() == 3 and w[1] == 0
    assert w[0] < 0 and w[6] > 0
    w = EM.sort_weights(np.array([1.0, 1.0, 1.0, np.nan, np.nan, np.nan, np.nan, np.nan]))
    assert (w == 0).all()  # fewer than 4 currencies -> no position
    w = EM.sort_weights(np.zeros(8))
    assert list(w) == [0.25] * 4 + [-0.25] * 4  # ties: CCYS order


def test_inverse_unemployment_raises_activity_trend():
    months = pd.period_range("2010-01", "2012-12", freq="M").strftime("%Y-%m")
    pan = {c: pd.DataFrame(np.log(100.0), index=months, columns=CY.CCYS) for c in EM.COMPONENTS}
    falling = np.linspace(10, 5, len(months))
    pan["unemp"] = pd.DataFrame(np.log(10.0), index=months, columns=CY.CCYS)
    pan["unemp"]["GBP"] = -np.log(falling)
    tr = EM.index_trend(pan, "activity", 12)
    assert tr.loc["2012-12", "GBP"] > 0 and tr.loc["2012-12", "USD"] == 0
    # mean over the three components
    assert tr.loc["2012-12", "GBP"] == pytest.approx((-np.log(falling[-1]) + np.log(falling[-13])) / 3)


def test_signal_positions_skip_last_partial_month():
    idx = pd.Index(["2026-10-29", "2026-10-30", "2026-11-02", "2026-11-30", "2026-12-01", "2026-12-02"])
    assert list(EM.signal_positions(idx)) == [1, 3]


def test_combine_inverse_vol_and_no_lookahead():
    n = 400
    days = pd.bdate_range("2015-01-01", periods=n).strftime("%Y-%m-%d")
    rng = np.random.default_rng(0)
    px = pd.DataFrame(1.0, index=days, columns=CY.CCYS)
    px["USD"] = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    px["EUR"] = 120 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    sig_pos = EM.signal_positions(pd.Index(days))
    sw = np.zeros((len(sig_pos), 2, 8))
    sw[:, 0, 0], sw[:, 0, 7] = 1.0, -1.0   # long USD vs JPY (vol ~1%)
    sw[:, 1, 1], sw[:, 1, 7] = 1.0, -1.0   # long EUR vs JPY (vol ~0.2%)
    w = EM.combine(px, sig_pos, sw)
    assert len(w) > 0
    first = w.index[0]
    assert days.get_loc(first) >= sig_pos[0] + EM.MIN_VOL_DAYS  # needs MIN_VOL_DAYS of history
    last = w.iloc[-1]
    assert last["EUR"] / last["USD"] == pytest.approx(5.0, rel=0.5)  # ~ inverse vol ratio
    assert last["USD"] + last["EUR"] == pytest.approx(1.0)
    # changing prices after a signal does not change the weights at that signal
    k = sig_pos[-3]
    px2 = px.copy()
    px2.iloc[k + 1:, 0] *= 1.5
    w2 = EM.combine(px2, sig_pos, sw)
    assert w2.loc[days[k]].to_dict() == pytest.approx(w.loc[days[k]].to_dict())


def test_offline_run(tmp_path):
    days = pd.bdate_range("2004-01-01", "2026-11-30")
    rng = np.random.default_rng(1)
    pairs = tmp_path / "pairs"
    pairs.mkdir()

    def write(path, base):
        c = base * np.exp(np.cumsum(rng.normal(0, 0.005, len(days))))
        pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "open": c, "high": c * 1.002, "low": c * 0.998, "close": c}).to_csv(path, index=False)

    write(tmp_path / "USDJPY.csv", 110.0)
    for name, b in [("EURJPY", 130.0), ("EURUSD", 1.2), ("GBPUSD", 1.4), ("AUDUSD", 0.8), ("NZDUSD", 0.7), ("USDCAD", 1.3), ("USDCHF", 0.95)]:
        write(pairs / f"{name}.csv", b)
    out = tmp_path / "em.json"
    cmd = [sys.executable, str(ROOT / "research_econmom.py"), "--csv", str(tmp_path / "USDJPY.csv"), "--pairs-dir", str(pairs),
           "--now", "2026-12-02T12:00:00Z", "--out", str(out)]
    chk = subprocess.run(cmd + ["--check"], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert chk.returncode == 0, chk.stderr[-2000:]
    assert "no returns computed" in chk.stdout and not out.exists()
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stderr[-2000:]
    res = json.loads(out.read_text())
    assert res["offline"] is True and res["eval_start"] == "2017-04-01"
    assert len(res["result"]["criteria"]) == 3 and isinstance(res["result"]["pass"], bool)
    assert {c["freq"] for c in res["coverage"] if c["ccy"] == "AUD"} == {"Q"}
    assert all(c["current"] and c["source"] == "KEI" for c in res["coverage"])
    assert set(res["equity"]) == {"all", "activity", "inflation"} and len(res["equity"]["all"]) > 400
