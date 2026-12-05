#!/usr/bin/env python3
"""fx_shape_v1: intraday entry / stop / target from the chart shape (PREREGISTRATION.md).

  python research_shape.py --fetch            # fill the Dukascopy minute cache (resumable)
  python research_shape.py --check            # data, decision counts, label stats BEFORE the main period only
  python research_shape.py                    # the pre-registered test -> site/research/shape.json

--check and the test also fill missing months first (within --budget-min) and stop
with an error if the cache is still incomplete: run --fetch again.

Offline (synthetic or exported bars: CSV, index = bar start UTC, BID open/high/low/close):
  python research_shape.py --bars-csv /tmp/m15.csv --now 2026-12-04T00:00:00Z
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import barrier as B
from fxpaper import dukascopy as DK
from fxpaper import shape as S

ROOT = Path(__file__).resolve().parent
DATA_START = (2012, 1)
MAIN_START = "2016-01-01"
NULL_RUNS = 100

# pass criteria (PREREGISTRATION.md, fx_shape_v1)
MIN_T = 2.0
MIN_SHARPE = 0.5
NULL_PCT = 0.95
MIN_TRADES = 300


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def clean(d: dict) -> dict:
    return {k: (r(v) if isinstance(v, float) else v) for k, v in d.items()}


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def last_complete_month(now: datetime) -> tuple[int, int]:
    return (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)


def crosscheck(cache: DK.MinuteCache, ym: tuple[int, int]) -> dict:
    """Minute candles resampled to hours vs Dukascopy's own hourly file for one month.
    Confirms the minute file layout (day folder, offsets from the start of the day)."""
    import requests

    with requests.Session() as s:
        hours = DK.decode_hours(DK.fetch_month(s, cache.symbol, *ym), *ym)
    mine = B.resample(cache.load(*ym), 60)
    j = hours[["open", "close"]].join(mine[["open", "close"]], rsuffix="_m", how="inner")
    ok = ((j["open"] - j["open_m"]).abs() <= 0.0015) & ((j["close"] - j["close_m"]).abs() <= 0.0015)
    return {"month": f"{ym[0]}-{ym[1]:02d}", "hours": len(hours), "matched": int(len(j)), "equal": r(ok.mean() if len(j) else 0.0)}


def load_bars(a, spec: S.Spec, now: datetime, log=print) -> tuple[pd.DataFrame, dict]:
    if a.bars_csv:
        b = pd.read_csv(a.bars_csv, index_col=0)
        b.index = pd.to_datetime(b.index, utc=True)
        return b.sort_index(), {"source": "offline"}
    cache = DK.MinuteCache(a.cache_dir, spec.symbol)
    end = last_complete_month(now)
    info = cache.fill(DATA_START, end, budget_s=a.budget_min * 60, pause=1.0, log=log)
    if os.environ.get("GITHUB_OUTPUT"):  # read by the shape / shape-fetch workflows
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"fetched={len(info['fetched'])}\ndays={info['days']}\nmissing={len(info['missing'])}\n"
                    f"complete={str(info['complete']).lower()}\n")
    if a.fetch:
        return None, info | {"cache": str(cache.dir)}
    if not info["complete"]:
        raise SystemExit(f"[shape] minute cache incomplete ({len(info['missing'])} months left from {info['missing'][0]}): run with --fetch again")
    m1 = cache.frame(DATA_START, end)
    bars = B.resample(m1, spec.bar_minutes)
    out = {"source": "Dukascopy BID 1分足 → 15分足", "minutes": len(m1)}
    if a.check:
        out["crosscheck"] = crosscheck(cache, end)
    return bars, out


def coverage(bars: pd.DataFrame) -> dict:
    per = pd.Series(1, index=bars.index).resample("MS").size()
    med = float(per.median()) if len(per) else 0.0
    thin = [d.strftime("%Y-%m") for d, n in per.items() if n < 0.5 * med]
    return {"first": str(bars.index[0]), "last": str(bars.index[-1]), "bars": len(bars), "median_month": med, "thin_months": thin}


def label_stats(d: dict, rows: np.ndarray, spec: S.Spec) -> list[dict]:
    lab, dec = d["lab"], d["dec"]
    hold = lab["exit"][rows] - dec["i"].to_numpy()[rows][:, None]
    out = []
    for a, act in enumerate(spec.actions):
        rr, why = lab["r"][rows, a], lab["reason"][rows, a]
        out.append({"action": act.name, "mean_r": r(rr.mean()), "target": r((why == B.TARGET).mean()),
                    "stop": r((why == B.STOP).mean()), "time": r((why == B.TIME).mean()),
                    "tie": r(lab["tie"][rows, a].mean()), "hold_bars": r(hold[:, a].mean(), 1)})
    return out


def weekly(d: dict, sim: dict, days: np.ndarray) -> list[dict]:
    cum = S.daily(sim, d, days).cumsum()
    s = pd.Series(cum.values, index=pd.to_datetime(cum.index)).resample("W-FRI").last().dropna()
    return [{"time": t.strftime("%Y-%m-%d"), "value": round(float(v), 2)} for t, v in s.items()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "shape.json"))
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "dukascopy"))
    ap.add_argument("--bars-csv")
    ap.add_argument("--now")
    ap.add_argument("--fetch", action="store_true", help="fill the minute cache only")
    ap.add_argument("--check", action="store_true", help="data, decision counts and label stats before the main period only")
    ap.add_argument("--budget-min", type=float, default=100.0, help="minutes of downloading per run")
    ap.add_argument("--export", help="write the 15-minute bars to this .csv.gz and stop (development data)")
    ap.add_argument("--null-runs", type=int, default=NULL_RUNS, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--main-start", default=MAIN_START, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--trees", type=int, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--min-leaf", type=int, help=argparse.SUPPRESS)  # tests only
    a = ap.parse_args()
    t0 = time.time()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)

    spec = S.Spec(threads=os.cpu_count() or 1)
    if a.trees:
        spec = replace(spec, n_trees=a.trees)
    if a.min_leaf:
        spec = replace(spec, min_data_in_leaf=a.min_leaf)

    bars, src = load_bars(a, spec, now)
    if a.fetch:
        state = "cache complete" if src["complete"] else f"{len(src['missing'])} months left: run --fetch again"
        if src.get("error"):
            state += f" (stopped by a network error, progress kept: {src['error'][:120]})"
        print(f"[shape] fetched {len(src['fetched'])} months ({src['days']} new days); {state}")
        return 0
    cov = coverage(bars)
    if a.export:
        Path(a.export).parent.mkdir(parents=True, exist_ok=True)
        bars.to_csv(a.export, float_format="%.3f", compression="gzip")
        print(f"[shape] exported {len(bars)} bars ({cov['first']}..{cov['last']}) to {a.export}")
        return 0
    print(f"[shape] {src['source']}: {cov['first']}..{cov['last']}, {cov['bars']} bars, median {cov['median_month']:.0f}/month, thin months {cov['thin_months']}")
    if src.get("crosscheck"):
        cc = src["crosscheck"]
        print(f"[shape] crosscheck vs hourly file {cc['month']}: {cc['matched']}/{cc['hours']} hours matched, equal {cc['equal']}")
        if cc["matched"] < 0.95 * cc["hours"] or (cc["equal"] or 0) < 0.99:
            raise SystemExit("[shape] minute candles disagree with the hourly file: the minute file layout is wrong")

    d = S.prepare(bars, spec)
    dec = d["dec"]
    years = dec["time"].dt.year
    main = (dec["time"] >= pd.Timestamp(a.main_start, tz="UTC")).to_numpy()
    print(f"[shape] decisions {len(dec)} (before {a.main_start}: {int((~main).sum())}, main: {int(main.sum())}); "
          f"features {len(S.feature_names(spec))}; actions {[x.name for x in spec.actions]}; prepared in {time.time() - t0:.0f}s")
    print(f"   per year: {years.value_counts().sort_index().to_dict()}")
    if a.check:
        pre = np.flatnonzero(~main)
        print(f"[shape] labels before {a.main_start} only ({len(pre)} decisions; ATR median {dec['atr_pips'].iloc[pre].median():.1f} pips):")
        for row in label_stats(d, pre, spec):
            print("   " + "  ".join(f"{k} {v}" for k, v in row.items()))
        atr_h = dec.iloc[pre].groupby("jst_hour")["atr_pips"].median().round(1).to_dict()
        print(f"   ATR (pips) by JST hour: {atr_h}")
        print(f"[shape] check only ({time.time() - t0:.0f}s): no model, no performance in the main period")
        return 0

    # ---- walk-forward predictions and the policy
    first_year, last_year = int(a.main_start[:4]), int(years.max())
    pred, folds, gain = S.walk_forward(d, spec, first_year, last_year)
    test = np.flatnonzero(main)
    if np.isnan(pred[test]).any():
        raise RuntimeError("main-period decisions without a prediction")
    choice = S.choose(pred[test], spec.threshold)
    sim = S.simulate(d, test, choice)
    days = np.unique(dec["day"].to_numpy()[test])
    res = S.summary(sim, d, days)
    print(f"[shape] model: {res['n_trades']} trades of {res['asked']} asked, avg R {r(res['avg_r'])} (t {r(res['t'])}), sharpe {r(res['sharpe'])}")

    # ---- null: same trade rate and action mix, random timing
    null_total, null_sharpe = [], []
    if res["n_trades"]:
        rate = res["n_trades"] / res["asked"]
        mix = np.bincount(sim["action"], minlength=len(spec.actions)) / res["n_trades"]
        for k in range(a.null_runs):
            ns = S.simulate(d, test, S.random_choice(np.random.default_rng(k), len(test), rate, mix))
            s = S.summary(ns, d, days)
            null_total.append(s["total_r"])
            null_sharpe.append(s["sharpe"] if s["sharpe"] is not None else np.nan)
    null_total = np.array(null_total)
    beat = float((null_total < res["total_r"]).mean()) if len(null_total) else None
    print(f"[shape] null {len(null_total)} runs: median total R {r(np.median(null_total)) if len(null_total) else None}, beat {r(beat)}")

    # ---- reference diagnostics (not pass/fail)
    pt = pred[test]
    best = np.argmax(pt, axis=1)
    realized = d["lab"]["r"][test, best]
    calib = []
    bins = pd.qcut(pt[np.arange(len(pt)), best], 10, labels=False, duplicates="drop")
    for b in sorted(set(bins)):
        m = bins == b
        calib.append({"bin": int(b) + 1, "pred": r(pt[m, best[m]].mean()), "realized": r(realized[m].mean()), "n": int(m.sum())})
    trade_hour = dec["jst_hour"].to_numpy()[sim["rows"]]
    by_hour = [{"hour": int(h), "n": int((trade_hour == h).sum()), "avg_r": r(sim["r"][trade_hour == h].mean())}
               for h in sorted(set(trade_hour))]
    by_action = [{"action": x.name, "n": int((sim["action"] == k).sum()),
                  "avg_r": r(sim["r"][sim["action"] == k].mean()) if (sim["action"] == k).any() else None}
                 for k, x in enumerate(spec.actions)]
    trade_year = dec["time"].dt.year.to_numpy()[sim["rows"]]
    by_year = [{"year": int(y), "n": int((trade_year == y).sum()), "avg_r": r(sim["r"][trade_year == y].mean()),
                "total_r": r(sim["r"][trade_year == y].sum(), 2)} for y in sorted(set(trade_year))]
    reasons = d["lab"]["reason"][sim["rows"], sim["action"]] if res["n_trades"] else np.zeros(0, dtype=int)
    names = S.feature_names(spec)
    top = np.argsort(gain)[::-1][:20]

    # ---- pre-registered criteria
    ok = lambda x: x is not None  # noqa: E731
    criteria = [
        {"id": 1, "label": f"平均R > 0 かつ t ≥ {MIN_T}", "pass": ok(res["t"]) and res["avg_r"] > 0 and res["t"] >= MIN_T},
        {"id": 2, "label": f"日次Rのシャープ ≥ {MIN_SHARPE}", "pass": ok(res["sharpe"]) and res["sharpe"] >= MIN_SHARPE},
        {"id": 3, "label": "前半・後半のどちらでも平均R > 0",
         "pass": all(ok(res[h]) and res[h] > 0 for h in ("avg_r_h1", "avg_r_h2"))},
        {"id": 4, "label": f"同じ取引率・同じ行動の割合でタイミングだけ無作為にした{len(null_total)}回の{NULL_PCT:.0%}以上より合計Rが大きい",
         "pass": beat is not None and beat >= NULL_PCT},
        {"id": 5, "label": f"トレード ≥ {MIN_TRADES}回", "pass": res["n_trades"] >= MIN_TRADES},
    ]
    passed = all(c["pass"] for c in criteria)

    import lightgbm

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "lightgbm": lightgbm.__version__,
        "spec": spec.as_dict(),
        "source": src,
        "coverage": cov,
        "period": {"main_start": a.main_start, "end": str(dec["time"].iloc[-1]), "split": res["split"]},
        "n_decisions": {"total": len(dec), "main": int(main.sum())},
        "model": clean(res),
        "null": {"runs": len(null_total), "beat": r(beat),
                 "median_total_r": r(np.median(null_total)) if len(null_total) else None,
                 "p95_total_r": r(np.percentile(null_total, 95)) if len(null_total) else None,
                 "median_sharpe": r(np.nanmedian(null_sharpe)) if len(null_sharpe) else None},
        "criteria": criteria,
        "pass": passed,
        "reference": {
            "calibration": calib,
            "by_action": by_action,
            "by_hour_jst": by_hour,
            "by_year": by_year,
            "reasons": {"target": r((reasons == B.TARGET).mean()) if len(reasons) else None,
                        "stop": r((reasons == B.STOP).mean()) if len(reasons) else None,
                        "time": r((reasons == B.TIME).mean()) if len(reasons) else None},
            "unconditional": label_stats(d, test, spec),
            "folds": [clean(f) for f in folds],
            "importance": {names[i]: r(gain[i]) for i in top},
        },
        "equity_r": weekly(d, sim, days),
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[shape] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    print(f"   halves: avg R {r(res['avg_r_h1'])} / {r(res['avg_r_h2'])} (n {res['n_h1']} / {res['n_h2']}), max DD {r(res['max_dd_r'], 1)} R")
    for c in criteria:
        print(f"   [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    print(f"[shape] {'PASS' if passed else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
