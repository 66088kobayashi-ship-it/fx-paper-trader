#!/usr/bin/env python3
"""fx_shape_v2 development: compare variants of fx_shape_v1 on the DEVELOPMENT set.

USD/JPY 2016+ was the main period of fx_shape_v1, so it is already seen: anything
can be tried here, and nothing here is evidence. The variant chosen here is
pre-registered as fx_shape_v2 and judged once on pairs that have not been looked at.

  python research_shape_dev.py --bars-csv usdjpy_m15.csv.gz                # every variant
  python research_shape_dev.py --bars-csv usdjpy_m15.csv.gz --variants v1,ctx
(15-minute BID bars: `shape` workflow, mode=export -> branch dev-data)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import barrier as B
from fxpaper import shape as S

ROOT = Path(__file__).resolve().parent

H1 = {"bar_minutes": 60, "window": 24, "max_hold": 6, "min_bars_left": 1, "vol_lookback": 480,
      "min_data_in_leaf": 1000, "train_stride": 1, "q_window": 500}
WIDE = {"sl": (2.0, 3.0), "tp": (2.0, 3.0, 4.0)}
FEW = {"sl": (2.0,), "tp": (2.0, 3.0)}
QUANT = {"threshold_mode": "quantile", "threshold": 0.0}

VARIANTS: dict[str, dict] = {
    "v1": {},  # fx_shape_v1 as registered
    "ctx": {"features": "ctx"},  # no shape, more context
    "v1x": {"features": "v1x"},  # shape + more context
    "wide": WIDE,  # stops 2-3 ATR, targets 2-4 ATR
    "few": FEW,  # 4 actions
    "q5": QUANT,  # top 5% of recent best predictions (and > 0)
    "h1": H1,  # hourly bars
    "h1_ctx": H1 | {"features": "ctx"},
    "h1_ctx_q5": H1 | {"features": "ctx"} | QUANT,
    "ctx_wide_q5": {"features": "ctx"} | WIDE | QUANT,
    "ctx_few_q5": {"features": "ctx"} | FEW | QUANT,
    # round 2: hourly bars (other pairs' hourly history is one file per month)
    "h1_q5": H1 | QUANT,
    "h1_wide": H1 | WIDE,
    "h1_few": H1 | FEW,
    "h1_wide_q5": H1 | WIDE | QUANT,
    "h1_ctx2": H1 | {"features": "ctx2"},
    "wide_q5": WIDE | QUANT,
    # round 3: only 09:00-03:00 JST (outside it a Japanese broker's spread is about 10x wider)
    "h1_ctx2_s": H1 | {"features": "ctx2", "jst_session": ("09:00", "03:00")},
    "h1_ctx2_s_sp5": H1 | {"features": "ctx2", "jst_session": ("09:00", "03:00"), "spread_pips": 0.5},
    "h1_s": H1 | {"jst_session": ("09:00", "03:00")},
    "h1_wide_s": H1 | WIDE | {"jst_session": ("09:00", "03:00")},
    # seed check of the candidate (LightGBM bagging seed)
    "h1_ctx2_s_seed1": H1 | {"features": "ctx2", "jst_session": ("09:00", "03:00"), "seed": 1},
    "h1_ctx2_s_seed2": H1 | {"features": "ctx2", "jst_session": ("09:00", "03:00"), "seed": 2},
}


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def evaluate(bars15: pd.DataFrame, name: str, over: dict, main_start: str, null_runs: int, threads: int, log=print) -> dict:
    t0 = time.time()
    spec = replace(S.Spec(threads=threads), name=name, **over)
    bars = bars15 if spec.bar_minutes == 15 else B.resample(bars15, spec.bar_minutes)
    d = S.prepare(bars, spec)
    dec = d["dec"]
    years = dec["time"].dt.year
    main = (dec["time"] >= pd.Timestamp(main_start, tz="UTC")).to_numpy()
    pred, folds, gain = S.walk_forward(d, spec, int(main_start[:4]), int(years.max()), log=lambda *a: None)
    test = np.flatnonzero(main)
    sim = S.simulate(d, test, S.choose_spec(pred[test], spec))
    days = np.unique(dec["day"].to_numpy()[test])
    res = S.summary(sim, d, days)
    beat = None
    if res["n_trades"]:
        rate = res["n_trades"] / res["asked"]
        mix = np.bincount(sim["action"], minlength=len(spec.actions)) / res["n_trades"]
        tot = [S.summary(S.simulate(d, test, S.random_choice(np.random.default_rng(k), len(test), rate, mix)), d, days)["total_r"]
               for k in range(null_runs)]
        beat = float((np.array(tot) < res["total_r"]).mean())
    pt = pred[test]
    best = np.argmax(pt, axis=1)
    top = pt[np.arange(len(pt)), best]
    hi = top >= np.quantile(top, 0.9)
    trade_year = dec["time"].dt.year.to_numpy()[sim["rows"]]
    names = S.feature_names(spec)
    crit = {
        "t>=2": bool(res["t"] is not None and res["avg_r"] > 0 and res["t"] >= 2.0),
        "sharpe>=0.5": bool(res["sharpe"] is not None and res["sharpe"] >= 0.5),
        "halves>0": bool(all(res[h] is not None and res[h] > 0 for h in ("avg_r_h1", "avg_r_h2"))),
        "null>=95%": bool(beat is not None and beat >= 0.95),
        "trades>=300": bool(res["n_trades"] >= 300),
    }
    out = {
        "variant": name,
        "spec": {k: v for k, v in over.items()},
        "n_trades": res["n_trades"], "avg_r": r(res["avg_r"]), "t": r(res["t"], 2), "sharpe": r(res["sharpe"], 2),
        "avg_r_h1": r(res["avg_r_h1"]), "avg_r_h2": r(res["avg_r_h2"]), "total_r": r(res["total_r"], 1),
        "max_dd_r": r(res["max_dd_r"], 1), "null_beat": r(beat, 2), "criteria": crit, "pass": all(crit.values()),
        "top10_pred": r(top[hi].mean()), "top10_realized": r(d["lab"]["r"][test][hi, best[hi]].mean()),
        "trades_per_year": {int(y): int((trade_year == y).sum()) for y in sorted(set(trade_year))},
        "importance": {names[i]: r(gain[i], 3) for i in np.argsort(gain)[::-1][:6]},
        "runtime_s": round(time.time() - t0, 1),
    }
    log(f"[dev] {name:12s} n {out['n_trades']:5d}  avgR {out['avg_r']}  t {out['t']}  sharpe {out['sharpe']}  "
        f"halves {out['avg_r_h1']}/{out['avg_r_h2']}  null {out['null_beat']}  pass {out['pass']}  ({out['runtime_s']}s)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars-csv", required=True)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "shape_dev.json"))
    ap.add_argument("--main-start", default="2016-01-01")
    ap.add_argument("--null-runs", type=int, default=20)
    ap.add_argument("--threads", type=int, default=os.cpu_count() or 1)
    a = ap.parse_args()
    bars = pd.read_csv(a.bars_csv, index_col=0)
    bars.index = pd.to_datetime(bars.index, utc=True)
    bars = bars.sort_index()
    path = Path(a.out)
    done = json.loads(path.read_text())["variants"] if path.exists() else {}
    for name in a.variants.split(","):
        done[name] = evaluate(bars, name, VARIANTS[name], a.main_start, a.null_runs, a.threads)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"set": "USD/JPY development (seen in fx_shape_v1)", "main_start": a.main_start,
                                    "null_runs": a.null_runs, "variants": done}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
