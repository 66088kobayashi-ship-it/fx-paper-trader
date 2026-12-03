import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("holidays")

from fxpaper import dukascopy as DK  # noqa: E402
from fxpaper import replicate as RP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def test_month_folder_is_zero_based():
    assert DK.month_url("usdjpy", 2010, 1).endswith("/USDJPY/2010/00/BID_candles_hour_1.bi5")
    assert DK.month_url("USDJPY", 2010, 12, "ask").endswith("/USDJPY/2010/11/ASK_candles_hour_1.bi5")


def test_decode_round_trip_drops_closed_hours():
    idx = pd.date_range("2024-03-01 00:00", periods=5, freq="h", tz="UTC")
    df = pd.DataFrame({"open": [150.123, 150.2, 150.2, 150.0, 149.9], "high": [150.3, 150.4, 150.2, 150.1, 150.0],
                       "low": [150.0, 150.1, 150.2, 149.8, 149.7], "close": [150.2, 150.3, 150.2, 149.9, 149.95],
                       "volume": [12.5, 3.0, 0.0, 7.0, 1.0]}, index=idx)
    raw = DK.encode_hours(df, 2024, 3)
    out = DK.decode_hours(raw, 2024, 3)
    assert len(out) == 4 and idx[2] not in out.index
    assert out.loc[idx[0], "open"] == pytest.approx(150.123)
    assert out.loc[idx[4], "close"] == pytest.approx(149.95)
    assert out.index.tz is not None and str(out.index.tz) == "UTC"


def test_decode_reads_big_endian_records():
    rec = np.zeros(1, dtype=DK.RECORD)
    rec["t"], rec["o"], rec["c"], rec["l"], rec["h"], rec["v"] = 3600, 110500, 110600, 110400, 110700, 5.5
    import lzma

    raw = lzma.compress(rec.tobytes(), format=lzma.FORMAT_ALONE)
    out = DK.decode_hours(raw, 2005, 1)
    assert list(out.index) == [pd.Timestamp("2005-01-01 01:00", tz="UTC")]
    assert out.iloc[0][["open", "high", "low", "close"]].tolist() == pytest.approx([110.5, 110.7, 110.4, 110.6])


def test_decode_empty_file():
    assert DK.decode_hours(b"", 2024, 1).empty


class _Resp:
    def __init__(self, code, content=b""):
        self.status_code, self.content = code, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Session:
    def __init__(self, codes):
        self.codes, self.urls, self.headers = list(codes), [], []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        self.headers.append(headers)
        code = self.codes.pop(0)
        return _Resp(code, b"data" if code == 200 else b"")


def test_fetch_month_404_empty_and_retry(monkeypatch):
    monkeypatch.setattr(DK.time, "sleep", lambda s: None)
    assert DK.fetch_month(_Session([404]), "USDJPY", 2004, 2) == b""
    s = _Session([500, 200])
    assert DK.fetch_month(s, "USDJPY", 2004, 2) == b"data"
    assert len(s.urls) == 2 and s.urls[0].endswith("/2004/01/BID_candles_hour_1.bi5")
    assert "fx-paper-trader" in s.headers[0]["User-Agent"]
    with pytest.raises(RuntimeError):
        DK.fetch_month(_Session([429] * 4), "USDJPY", 2004, 2)
    assert DK.fetch_month(_Session([503, 200]), "USDJPY", 2004, 2) == b"data"  # throttled once


def _synthetic_hours(start: str, end: str, bump: float) -> pd.DataFrame:
    """Hourly bars when the market is open (Sun 21:00 UTC .. Fri 21:00 UTC). On gotobi
    days the price jumps by `bump` in the 08:00 JST bar."""
    idx = pd.date_range(start, end, freq="h", tz="UTC", inclusive="left")
    wd, hr = idx.day_of_week, idx.hour
    open_ = ~((wd == 5) | ((wd == 6) & (hr < 21)) | ((wd == 4) & (hr >= 21)))
    idx = idx[open_]
    rng = np.random.default_rng(3)
    step = rng.normal(0, 0.03, len(idx))
    g = set(RP.gotobi_dates(date(2017, 12, 1), date(2021, 1, 31)))
    jst = idx.tz_convert("Asia/Tokyo")
    hit = np.array([(t.hour == 8 and t.date() in g) for t in jst])
    step = step + np.where(hit, bump, 0.0)
    close = 110 + np.cumsum(step)
    opn = np.concatenate([[110.0], close[:-1]])
    return pd.DataFrame({"open": opn, "close": close}, index=idx)


def test_offline_history(tmp_path):
    h = _synthetic_hours("2018-01-01", "2020-12-01", 0.10)
    csv = tmp_path / "h.csv"
    h.to_csv(csv)
    out = tmp_path / "gh.json"
    run = subprocess.run([sys.executable, str(ROOT / "research_gotobi_history.py"), "--hourly-csv", str(csv), "--out", str(out),
                          "--now", "2020-12-03T00:00:00Z", "--replicate", str(tmp_path / "none.json")],
                         cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stderr[-2000:]
    res = json.loads(out.read_text())
    yrs = {y["year"]: y for y in res["years"]}
    assert set(yrs) == {2018, 2019, 2020}
    for y in yrs.values():
        assert y["mean_g"] - y["mean_o"] == pytest.approx(10.0, abs=1.5)  # +10 pips on gotobi days
    assert res["hours"]["last"] < "2020-12-01"
    assert res["cum"][-1]["g"] > 0 and res["crosscheck"] is None
    assert res["periods"][0]["label"] == "論文の期間"
