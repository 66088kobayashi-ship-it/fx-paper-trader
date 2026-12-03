#!/usr/bin/env python3
"""Gotobi over the long run: USD/JPY from 04:00 to 10:00 JST on gotobi days vs other
Japanese business days, every year since 2003 (Dukascopy hourly BID candles).

Descriptive only. It is not a test and does not change gotobi_short_v1 (its rules
and the forward record are fixed in PREREGISTRATION.md).

  python research_gotobi_history.py                       # -> site/research/gotobi_history.json
  python research_gotobi_history.py --hourly-csv h.csv    # offline (index = UTC bar start, open, close)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import dukascopy as DK
from fxpaper import replicate as RP

ROOT = Path(__file__).resolve().parent
SYMBOL = "USDJPY"
START = (2003, 5)
ENTRY_JST, EXIT_JST = 4, 10
PIP = 0.01
PAPER = ("2003-05-01", "2019-06-30")  # Akiyama et al. (2021) sample


def r(x, n=2):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def stats(x: pd.Series) -> dict:
    x = x.dropna()
    t, _ = RP.t_stat(x)
    return {"n": int(len(x)), "mean": r(x.mean()) if len(x) else None, "sd": r(x.std(ddof=1)) if len(x) > 1 else None, "t": r(t)}


def last_complete_month(now: datetime) -> tuple[int, int]:
    y, m = now.year, now.month
    return (y - 1, 12) if m == 1 else (y, m - 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "gotobi_history.json"))
    ap.add_argument("--hourly-csv")
    ap.add_argument("--replicate", default=str(ROOT / "site" / "research" / "replicate.json"))
    ap.add_argument("--now")
    a = ap.parse_args()
    t0 = time.time()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)
    end = last_complete_month(now)

    if a.hourly_csv:
        h = pd.read_csv(a.hourly_csv, index_col=0)
        h.index = pd.to_datetime(h.index, utc=True)
        source = "offline"
    else:
        h = DK.fetch_hours(SYMBOL, START, end)
        source = "Dukascopy BID 1時間足"
    end_ts = pd.Timestamp(year=end[0] + (end[1] == 12), month=end[1] % 12 + 1, day=1, tz="UTC")
    h = h[h.index < end_ts]
    months = pd.Series(1, index=h.index).resample("MS").size()
    thin = [d.strftime("%Y-%m") for d, n in months.items() if n < 300]
    print(f"[gotobi-history] {source}: {h.index[0]}..{h.index[-1]}, {len(h)} hours; months with < 300 hours: {thin}")

    d0 = (h.index[0] + pd.Timedelta(days=1)).tz_convert("Asia/Tokyo").date()
    d1 = h.index[-1].tz_convert("Asia/Tokyo").date()
    hol = RP.jp_bank_holidays(range(d0.year - 1, d1.year + 2))
    gdays = RP.gotobi_dates(d0, d1)
    gset = set(gdays)
    bdays = [d.date() for d in pd.date_range(d0, d1) if RP.jp_business_day(d.date(), hol)]
    others = [d for d in bdays if d not in gset]
    g = RP.fix_window(h, gdays, ENTRY_JST, EXIT_JST)
    o = RP.fix_window(h, others, ENTRY_JST, EXIT_JST)
    for x in (g, o):
        x["pips"] = (x["exit"] - x["entry"]) / PIP
        x["year"] = x["day"].str[:4].astype(int)
        x["entry_hour"] = pd.to_datetime(x["entry_time"]).dt.tz_convert("Asia/Tokyo").dt.hour
    print(f"[gotobi-history] JST {d0}..{d1}: gotobi {len(gdays)} days, with prices {len(g)}; other business days {len(others)}, with prices {len(o)}")
    print(f"[gotobi-history] gotobi entry hours (JST): {g['entry_hour'].value_counts().sort_index().to_dict()}")

    # ---- yearly and by period
    years = []
    for y in sorted(set(g["year"]) | set(o["year"])):
        sg, so = stats(g.loc[g["year"] == y, "pips"]), stats(o.loc[o["year"] == y, "pips"])
        years.append({"year": y, "n_g": sg["n"], "mean_g": sg["mean"], "t_g": sg["t"], "n_o": so["n"], "mean_o": so["mean"],
                      "diff": r(sg["mean"] - so["mean"]) if sg["mean"] is not None and so["mean"] is not None else None})

    def period(label, a_, b_):
        mg = (g["day"] >= a_) & (g["day"] <= b_)
        mo = (o["day"] >= a_) & (o["day"] <= b_)
        sg, so = stats(g.loc[mg, "pips"]), stats(o.loc[mo, "pips"])
        return {"label": label, "start": a_, "end": b_, "n_g": sg["n"], "mean_g": sg["mean"], "t_g": sg["t"],
                "n_o": so["n"], "mean_o": so["mean"], "t_o": so["t"]}

    last_day = g["day"].iloc[-1] if len(g) else None
    periods = [
        period("論文の期間", *PAPER),
        period("論文の後", "2019-07-01", last_day or "2019-07-01"),
        period("2019-07〜2021", "2019-07-01", "2021-12-31"),
        period("2022〜2023", "2022-01-01", "2023-12-31"),
        period("2024〜", "2024-01-01", last_day or "2024-01-01"),
        period("全期間", g["day"].iloc[0] if len(g) else "", last_day or ""),
    ]

    # ---- cumulative and its peak (where the running total stopped rising)
    yr_other = o.groupby("year")["pips"].mean()
    g["excess"] = g["pips"] - g["year"].map(yr_other)
    cum_g = g["pips"].cumsum()
    cum_x = g["excess"].fillna(0.0).cumsum()
    pk_g, pk_x = int(cum_g.to_numpy().argmax()), int(cum_x.to_numpy().argmax())
    peak = {
        "gotobi": {"day": g["day"].iloc[pk_g], "cum": r(cum_g.iloc[pk_g], 1), "after_mean": r(g["pips"].iloc[pk_g + 1:].mean()), "after_n": int(len(g) - pk_g - 1)},
        "excess": {"day": g["day"].iloc[pk_x], "cum": r(cum_x.iloc[pk_x], 1), "after_mean": r(g["excess"].iloc[pk_x + 1:].mean()), "after_n": int(len(g) - pk_x - 1)},
    }

    # ---- cross-check against the yfinance-based fx_replicate_v1 H4 (net of 0.3 pips)
    cross = None
    rp = Path(a.replicate)
    if rp.exists():
        tr = pd.DataFrame(json.loads(rp.read_text()).get("gotobi_trades", []))
        if len(tr):
            m = tr.merge(g[["day", "pips", "entry_time"]], on="day", suffixes=("_yf", "_dk"))
            m["dk_net"] = m["pips_dk"] - 0.3
            mon = pd.to_datetime(m["day"]).dt.day_of_week == 0
            cross = {
                "n": int(len(m)), "mean_yf": r(m["pips_yf"].mean()), "mean_dk_net": r(m["dk_net"].mean()),
                "corr": r(m["pips_yf"].corr(m["dk_net"]), 3),
                "corr_ex_monday": r(m.loc[~mon, "pips_yf"].corr(m.loc[~mon, "dk_net"]), 3),
                "mean_abs_diff_ex_monday": r((m.loc[~mon, "pips_yf"] - m.loc[~mon, "dk_net"]).abs().mean()),
            }
            print(f"[gotobi-history] cross-check vs yfinance H4: {cross}")

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "symbol": "USD/JPY",
        "hours": {"first": h.index[0].isoformat(), "last": h.index[-1].isoformat(), "n": int(len(h)), "thin_months": thin},
        "rule": {"entry_jst": ENTRY_JST, "exit_jst": EXIT_JST, "unit": "銭（コスト前、BID）"},
        "note": "記述的な集計。gotobi_short_v1 のルールと判定には使わない。",
        "years": years,
        "periods": periods,
        "peak": peak,
        "cum": [{"time": d, "g": r(cg, 1), "x": r(cx, 1)} for d, cg, cx in zip(g["day"], cum_g, cum_x)],
        "crosscheck": cross,
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[gotobi-history] wrote {path} in {out['runtime_s']}s")
    print("   year  gotobi(n, mean, t)    other(n, mean)   diff")
    for y in years:
        print(f"   {y['year']}  {y['n_g']:3d} {y['mean_g']!s:>7} {y['t_g']!s:>6}   {y['n_o']:4d} {y['mean_o']!s:>7}   {y['diff']!s:>7}")
    for p in periods:
        print(f"   {p['label']}: gotobi n={p['n_g']} mean={p['mean_g']} t={p['t_g']}; other n={p['n_o']} mean={p['mean_o']}")
    print(f"   peak {peak}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
