"""research_gotobi_history (offline): a planted gotobi effect comes out in the yearly and
period tables, and the window is 04:00 -> 10:00 JST on Japanese business days."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("holidays")  # needed for the Japanese bank holidays

from fxpaper import replicate as RP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EFFECT = 5.0  # pips planted on gotobi days


def synthetic_hours(path: Path):
    """Flat 150.00 everywhere; on each business day the 09:00 JST bar closes
    `EFFECT` pips (gotobi) or 0 pips (other days) above the 04:00 open, plus noise."""
    idx = pd.date_range("2023-12-31 00:00", "2024-03-31 23:00", freq="h", tz="UTC")
    h = pd.DataFrame({"open": 150.0, "close": 150.0}, index=idx)
    hol = RP.jp_bank_holidays([2023, 2024, 2025])
    days = [d.date() for d in pd.date_range("2024-01-01", "2024-03-31") if RP.jp_business_day(d.date(), hol)]
    gset = set(RP.gotobi_dates(days[0], days[-1]))
    rng = np.random.default_rng(0)
    for d in days:
        exit_bar = (pd.Timestamp(d.isoformat(), tz="Asia/Tokyo") + pd.Timedelta(hours=9)).tz_convert("UTC")  # 09:00 JST bar
        move = (EFFECT if d in gset else 0.0) + rng.normal(0, 1.0)
        h.loc[exit_bar, "close"] = 150.0 + move / 100
        # bars just outside the window must not matter
        h.loc[exit_bar + pd.Timedelta(hours=1), "close"] = 160.0  # 10:00 JST bar
        h.loc[exit_bar - pd.Timedelta(hours=6), "open"] = 140.0  # 03:00 JST bar
    h.to_csv(path)
    return gset


def test_planted_effect_shows_up(tmp_path):
    csv, out = tmp_path / "h.csv", tmp_path / "out.json"
    gset = synthetic_hours(csv)
    r = subprocess.run([sys.executable, str(ROOT / "research_gotobi_history.py"), "--hourly-csv", str(csv), "--out", str(out),
                        "--replicate", str(tmp_path / "none.json"), "--now", "2024-04-02T00:00:00Z"],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    d = json.loads(out.read_text())
    # data up to the last complete month only (March 2024)
    assert d["hours"]["last"].startswith("2024-03-31T23:00")
    (y,) = d["years"]
    assert y["year"] == 2024
    assert y["n_g"] == len([g for g in gset if g.month <= 3])
    assert y["mean_g"] == pytest.approx(EFFECT, abs=1.0)
    assert y["mean_o"] == pytest.approx(0.0, abs=0.5)
    assert y["diff"] == pytest.approx(EFFECT, abs=1.2)
    p = {x["label"]: x for x in d["periods"]}
    assert p["2024〜"]["n_g"] == y["n_g"] and p["論文の期間"]["n_g"] == 0
    assert len(d["cum"]) == y["n_g"]
    assert d["crosscheck"] is None
