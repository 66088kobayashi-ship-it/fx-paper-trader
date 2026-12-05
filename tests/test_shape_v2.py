"""fx_shape_v2 runner: the method is the development variant, pairs are combined correctly,
the hourly cache works, and the offline run produces the six criteria."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("lightgbm")

import research_shape_dev as D  # noqa: E402
import research_shape_v2 as V  # noqa: E402
from fxpaper import dukascopy as DK  # noqa: E402
from tests.synth_intraday import bars as synth  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def test_v2_is_the_development_variant():
    assert V.V2 == {"name": "fx_shape_v2"} | D.VARIANTS["h1_ctx2_s"]
    spec = V.spec_for("EURUSD", 1)
    assert spec.features == "ctx2" and spec.bar_minutes == 60 and spec.jst_session == ("09:00", "03:00")
    assert spec.threshold == 0.10 and spec.threshold_mode == "abs" and spec.seed == 0 and len(spec.actions) == 12
    assert (spec.pip, spec.spread_pips) == (0.0001, 0.4) and V.spec_for("USDJPY", 1).spread_pips == 0.3
    assert set(V.JUDGED) == {"EURUSD", "GBPUSD", "AUDUSD"} and "USDJPY" not in V.JUDGED


def _pairs(tmp_path, signal=0.3, start="2012-01-01", end="2016-07-01"):
    scales = {"EURUSD": (1.10, 0.0008), "GBPUSD": (1.30, 0.0010), "AUDUSD": (0.75, 0.0006), "USDJPY": (110.0, 0.09)}
    for k, (s, (base, sigma)) in enumerate(scales.items()):
        dec = 3 if s.endswith("JPY") else 5
        synth(start, end, seed=20 + k, signal=signal, minutes=60, base=base, sigma=sigma, decimals=dec).to_csv(
            tmp_path / f"{s}_h1.csv.gz", compression="gzip")
    return tmp_path


def test_combined_sums_the_pairs():
    days = np.array(["2016-01-04", "2016-01-05", "2016-01-06", "2016-01-07"])

    def fake(r, rows_days):
        dec = pd.DataFrame({"day": rows_days})
        return {"sim": {"r": np.array(r), "rows": np.arange(len(r)), "action": np.zeros(len(r), dtype=int), "asked": 10},
                "d": {"dec": dec}, "days": days}

    res = {"A": fake([1.0, -0.5], ["2016-01-04", "2016-01-06"]), "B": fake([0.5, 0.5, -1.0], ["2016-01-04", "2016-01-05", "2016-01-07"])}
    c = V.combined(res)
    assert c["n_trades"] == 5 and c["total_r"] == pytest.approx(0.5) and c["avg_r"] == pytest.approx(0.1)
    assert c["_daily"].tolist() == [1.5, 0.5, -0.5, -1.0]
    assert (c["n_h1"], c["n_h2"]) == (3, 2) and c["avg_r_h1"] == pytest.approx(2.0 / 3) and c["avg_r_h2"] == pytest.approx(-0.75)


def test_hour_cache_fills_and_reads(tmp_path, monkeypatch):
    calls = []

    def fake(session, url, retries=4):
        calls.append(url)
        y, m0 = (int(x) for x in url.split("/")[-3:-1])
        idx = pd.date_range(pd.Timestamp(year=y, month=m0 + 1, day=2, tz="UTC"), periods=5, freq="h")
        df = pd.DataFrame({"open": 1.10123, "high": 1.10200, "low": 1.10001, "close": 1.10150, "volume": 1.0}, index=idx)
        return DK.encode_hours(df, y, m0 + 1, factor=100000.0)

    monkeypatch.setattr(DK, "fetch_url", fake)
    monkeypatch.setattr(DK.time, "sleep", lambda s: None)
    cache = DK.HourCache(tmp_path, "eurusd", factor=100000.0)
    info = cache.fill((2024, 1), (2024, 3), session=object(), log=lambda *a: None)
    assert info["complete"] and len(calls) == 3 and calls[0].endswith("/EURUSD/2024/00/BID_candles_hour_1.bi5")
    f = cache.frame((2024, 1), (2024, 3))
    assert len(f) == 15 and f["open"].iloc[0] == pytest.approx(1.10123) and cache.dir.name == "EURUSD_BID_h1"


def test_offline_check_and_run(tmp_path):
    bars_dir = _pairs(tmp_path)
    out = tmp_path / "shape_v2.json"
    cmd = [sys.executable, str(ROOT / "research_shape_v2.py"), "--bars-dir", str(bars_dir), "--out", str(out),
           "--now", "2016-07-02T00:00:00Z", "--main-start", "2015-01-01", "--main-end", "2016-06-30",
           "--null-runs", "5", "--min-leaf", "300"]
    chk = subprocess.run(cmd + ["--check"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert chk.returncode == 0, chk.stderr[-2000:]
    assert "check only" in chk.stdout and "EURUSD" in chk.stdout and not out.exists()
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, run.stderr[-2000:]
    res = json.loads(out.read_text())
    assert [c["id"] for c in res["criteria"]] == [1, 2, 3, 4, 5, 6]
    assert set(res["per_pair"]) == {"EURUSD", "GBPUSD", "AUDUSD"} and "USDJPY" in res["reference"]["usdjpy_development"]
    assert res["model"]["n_trades"] == sum(v["n_trades"] for v in res["per_pair"].values()) > 0
    assert res["null"]["runs"] == 5 and res["equity_r"] and res["spec"]["GBPUSD"]["spread_pips"] == 1.1
