#!/usr/bin/env python3
"""Screening of the USD fix reversal (fxpaper/fixrev.py) on Dukascopy hourly bars.

Past data only decides WHETHER to start a forward record and WHICH of four designs,
fixed here before the data is looked at (they differ in the pairs traded; the legs
and times come from the paper, the costs from a Japanese broker):

  dol    A, B: USD/JPY, EUR/USD, GBP/USD, AUD/USD   C, D: EUR/USD, GBP/USD, AUD/USD
         (the paper's Europe reversal does not hold for the yen)
  cheap  A, B: USD/JPY, EUR/USD                     C, D: EUR/USD   (lowest spreads)
  tokyo  A, B: USD/JPY, EUR/USD                     (Tokyo only: the paper's strongest)
  eur    A, B, C, D: EUR/USD

Rule: the design with the highest t of its net daily P&L over 2020-01-01..2026-11-30
(after the paper's sample, which ends in 2019) is the candidate; a forward record
starts only if that mean is > 0 and t >= 1.0. The evidence itself comes only from the
forward record (paper_fix.py), never from this screening.

  python research_fix.py                     # uses the shape-v2 hourly cache (cache/h1)
  python research_fix.py --bars-dir DIR      # <PAIR>_h1.csv.gz files (offline)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import dukascopy as DK
from fxpaper import evidence as EV
from fxpaper import fixrev as F

ROOT = Path(__file__).resolve().parent
FIRST, LAST = date(2012, 1, 2), date(2026, 11, 30)
SPLIT = date(2020, 1, 1)
SPREADS = {"USDJPY": 0.3, "EURUSD": 0.4, "GBPUSD": 1.1, "AUDUSD": 0.5}  # GMO Click FX Neo (June 2026) + 0.1 pip
ALL4, NOJPY = ["USDJPY", "EURUSD", "GBPUSD", "AUDUSD"], ["EURUSD", "GBPUSD", "AUDUSD"]
DESIGNS = {
    "dol": {"A": ALL4, "B": ALL4, "C": NOJPY, "D": NOJPY},
    "cheap": {"A": ["USDJPY", "EURUSD"], "B": ["USDJPY", "EURUSD"], "C": ["EURUSD"], "D": ["EURUSD"]},
    "tokyo": {"A": ["USDJPY", "EURUSD"], "B": ["USDJPY", "EURUSD"]},
    "eur": {"A": ["EURUSD"], "B": ["EURUSD"], "C": ["EURUSD"], "D": ["EURUSD"]},
}
MIN_T = 1.0


def r(x, n=3):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def stats(x) -> dict:
    x = np.asarray(x, dtype=float)
    n = len(x)
    sd = x.std(ddof=1) if n > 1 else np.nan
    return {"n": n, "mean_bp": r(x.mean()) if n else None, "sd_bp": r(sd),
            "t": r(x.mean() / sd * np.sqrt(n), 2) if n > 1 and sd > 0 else None,
            "sharpe": r(x.mean() / sd * np.sqrt(252), 2) if n > 1 and sd > 0 else None,
            "win_rate": r((x > 0).mean()) if n else None}


def load(a) -> dict[str, pd.DataFrame]:
    out = {}
    for p in ALL4:
        if a.bars_dir:
            b = pd.read_csv(Path(a.bars_dir) / f"{p}_h1.csv.gz", index_col=0)
            b.index = pd.to_datetime(b.index, utc=True)
        else:
            b = DK.HourCache(a.cache_dir, p, factor=1000.0 if p.endswith("JPY") else 100000.0).frame((2012, 1), (2026, 11))
        out[p] = b.sort_index()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "fix_screen.json"))
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "h1"))
    ap.add_argument("--bars-dir")
    ap.add_argument("--first", default=FIRST.isoformat(), help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--last", default=LAST.isoformat(), help=argparse.SUPPRESS)
    ap.add_argument("--split", default=SPLIT.isoformat(), help=argparse.SUPPRESS)
    a = ap.parse_args()
    t0 = time.time()
    hourly = load(a)
    for p, b in hourly.items():
        print(f"[fix] {p}: {b.index[0]}..{b.index[-1]} {len(b)} bars, open {b['open'].min():.5g}..{b['open'].max():.5g}")
    days = F.cycles(date.fromisoformat(a.first), date.fromisoformat(a.last))
    split = a.split

    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "spreads_pips": SPREADS,
           "designs": DESIGNS, "split": split, "rule": f"highest t after {split}; start only if mean > 0 and t >= {MIN_T}",
           "results": {}}
    for name, design in DESIGNS.items():
        legs = F.leg_table(hourly, days, design, SPREADS)
        d = F.daily(legs)
        pre, post = d[d.index < split], d[d.index >= split]
        per_leg = {}
        for leg in sorted(legs["leg"].unique()):
            L = legs[legs["leg"] == leg]
            before, after = L[L["day"] < split], L[L["day"] >= split]
            per_leg[leg] = {"before": stats(before["net_bp"]) | {"gross_bp": r(before["gross_bp"].mean())},
                            "after": stats(after["net_bp"]) | {"gross_bp": r(after["gross_bp"].mean()),
                                                               "cost_bp": r(after["cost_bp"].mean())},
                            "pairs_after_gross_bp": {c[:-3]: r(after[c].mean()) for c in L.columns
                                                     if c.endswith("_bp") and c[:6] in F.PAIRS and after[c].notna().any()}}
        years = {int(y): stats(v.to_numpy()) for y, v in d.groupby(d.index.str[:4].astype(int))}
        res = {"all": stats(d), "before": stats(pre), "after": stats(post), "legs": per_leg,
               "by_year": {y: {"n": s["n"], "mean_bp": s["mean_bp"], "t": s["t"]} for y, s in years.items()},
               "worst_day_bp": r(d.min()), "worst_day": d.idxmin() if len(d) else None}
        out["results"][name] = res
        print(f"[fix] {name:6s} before {split}: n {res['before']['n']} mean {res['before']['mean_bp']} t {res['before']['t']}"
              f" | after: n {res['after']['n']} mean {res['after']['mean_bp']} bp (sd {res['after']['sd_bp']}) t {res['after']['t']}"
              f" sharpe {res['after']['sharpe']} | worst {res['worst_day_bp']} ({res['worst_day']})")
        for leg, v in per_leg.items():
            print(f"    {leg}: before gross {v['before']['gross_bp']} net {v['before']['mean_bp']} (t {v['before']['t']}) | "
                  f"after gross {v['after']['gross_bp']} cost {v['after']['cost_bp']} net {v['after']['mean_bp']} (t {v['after']['t']}) "
                  f"pairs {v['pairs_after_gross_bp']}")

    ts = {k: (v["after"]["t"] if v["after"]["t"] is not None else -np.inf) for k, v in out["results"].items()}
    best = max(ts, key=ts.get)
    b = out["results"][best]["after"]
    go = bool(b["mean_bp"] is not None and b["mean_bp"] > 0 and b["t"] is not None and b["t"] >= MIN_T)
    # meter unit: sd of the candidate's daily P&L BEFORE the split (data the forward record never uses)
    legs = F.leg_table(hourly, days, DESIGNS[best], SPREADS)
    d = F.daily(legs)
    unit = float(np.round(d[d.index < split].std(ddof=1)))
    post = d[d.index >= split]
    e = EV.eprocess(post.to_numpy(), unit)
    k = EV.first_pass(e)
    out["candidate"] = {"design": best, "go": go, "unit_bp": unit,
                        "illustration": {"note": "the meter run over the screening period itself (not evidence)",
                                         "end_value": r(e[-1]) if len(e) else None,
                                         "first_pass_day": post.index[k] if k is not None else None,
                                         "max_value": r(e.max()) if len(e) else None,
                                         "worst_cap_hits": int((post / unit < -EV.CAP).sum())}}
    out["runtime_s"] = round(time.time() - t0, 1)
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    c = out["candidate"]
    print(f"[fix] candidate {best} (t after {split} = {b['t']}); go = {go}; meter unit {unit} bp; "
          f"illustration: meter over {split}.. ends at {c['illustration']['end_value']}, first reached 20 on "
          f"{c['illustration']['first_pass_day']}, losses beyond the cap: {c['illustration']['worst_cap_hits']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
