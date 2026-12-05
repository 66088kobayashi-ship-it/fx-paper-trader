#!/usr/bin/env python3
"""fx_shape_v2: the method chosen on USD/JPY (development), judged once on EUR/USD,
GBP/USD and AUD/USD (PREREGISTRATION.md).

  python research_shape_v2.py --fetch     # fill the Dukascopy hourly cache (4 pairs, resumable)
  python research_shape_v2.py --check     # data, decision counts, label stats BEFORE 2016 only
  python research_shape_v2.py             # the pre-registered test -> site/research/shape_v2.json

USD/JPY is run with the same procedure as a reference (it is the development set, not evidence).
Offline: --bars-dir DIR with <SYMBOL>_h1.csv.gz files (index = bar start UTC, BID open/high/low/close).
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
MAIN_END = "2026-11-30"  # inclusive (UTC date of the decision)
NULL_RUNS = 100

# the development variant h1_ctx2_s (research_shape_dev.py), unchanged
V2 = {"name": "fx_shape_v2", "bar_minutes": 60, "window": 24, "max_hold": 6, "min_bars_left": 1, "vol_lookback": 480,
      "min_data_in_leaf": 1000, "train_stride": 1, "q_window": 500, "features": "ctx2", "jst_session": ("09:00", "03:00")}

# spreads: GMO Click FX Neo fixed spreads (June 2026, 09:00-03:00 JST) + 0.1 pip
JUDGED = {
    "EURUSD": {"pip": 0.0001, "factor": 100000.0, "spread_pips": 0.4},
    "GBPUSD": {"pip": 0.0001, "factor": 100000.0, "spread_pips": 1.1},
    "AUDUSD": {"pip": 0.0001, "factor": 100000.0, "spread_pips": 0.5},
}
REFERENCE = {"USDJPY": {"pip": 0.01, "factor": 1000.0, "spread_pips": 0.3}}

# pass criteria (PREREGISTRATION.md, fx_shape_v2)
MIN_T, MIN_SHARPE, NULL_PCT, MIN_TRADES, MIN_PAIRS_POSITIVE = 2.0, 0.5, 0.95, 300, 2


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def spec_for(symbol: str, threads: int, over: dict | None = None) -> S.Spec:
    p = JUDGED.get(symbol) or REFERENCE[symbol]
    return replace(S.Spec(threads=threads), symbol=symbol, pip=p["pip"], spread_pips=p["spread_pips"], **(V2 | (over or {})))


def last_complete_month(now: datetime) -> tuple[int, int]:
    return (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)


def load_all(a, now: datetime, log=print) -> tuple[dict[str, pd.DataFrame] | None, dict]:
    symbols = list(JUDGED) + list(REFERENCE)
    if a.bars_dir:
        out = {}
        for s in symbols:
            f = Path(a.bars_dir) / f"{s}_h1.csv.gz"
            if f.exists():
                b = pd.read_csv(f, index_col=0)
                b.index = pd.to_datetime(b.index, utc=True)
                out[s] = b.sort_index()
        return out, {"source": "offline"}
    end = last_complete_month(now)
    info, t0 = {}, time.time()
    for s in symbols:
        left = a.budget_min * 60 - (time.time() - t0)
        cache = DK.HourCache(a.cache_dir, s, factor=(JUDGED.get(s) or REFERENCE[s])["factor"])
        info[s] = cache.fill(DATA_START, end, budget_s=max(left, 0), pause=1.0, log=log)
    fetched = sum(len(v["fetched"]) for v in info.values())
    complete = all(v["complete"] for v in info.values())
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"fetched={fetched}\ncomplete={str(complete).lower()}\n")
    if a.fetch:
        return None, {"info": info, "complete": complete}
    if not complete:
        left = {s: len(v["missing"]) for s, v in info.items() if v["missing"]}
        raise SystemExit(f"[v2] hourly cache incomplete {left}: run with --fetch again")
    out = {s: DK.HourCache(a.cache_dir, s, factor=(JUDGED.get(s) or REFERENCE[s])["factor"]).frame(DATA_START, end) for s in symbols}
    return out, {"source": "Dukascopy BID 1時間足"}


def coverage(bars: pd.DataFrame, spec: S.Spec) -> dict:
    per = pd.Series(1, index=bars.index).resample("MS").size()
    med = float(per.median()) if len(per) else 0.0
    return {"first": str(bars.index[0]), "last": str(bars.index[-1]), "bars": len(bars), "median_month": med,
            "thin_months": [d.strftime("%Y-%m") for d, n in per.items() if n < 0.5 * med],
            "close_min": r(bars["close"].min(), 5), "close_max": r(bars["close"].max(), 5)}


def label_stats(d: dict, rows: np.ndarray, spec: S.Spec) -> list[dict]:
    lab = d["lab"]
    return [{"action": x.name, "mean_r": r(lab["r"][rows, a].mean()), "target": r((lab["reason"][rows, a] == B.TARGET).mean()),
             "stop": r((lab["reason"][rows, a] == B.STOP).mean()), "tie": r(lab["tie"][rows, a].mean())}
            for a, x in enumerate(spec.actions)]


def in_main(dec: pd.DataFrame, main_start: str, main_end: str) -> np.ndarray:
    t = dec["time"]
    return ((t >= pd.Timestamp(main_start, tz="UTC")) & (t < pd.Timestamp(main_end, tz="UTC") + pd.Timedelta(days=1))).to_numpy()


def run_pair(bars: pd.DataFrame, spec: S.Spec, main_start: str, main_end: str, log=print) -> dict:
    d = S.prepare(bars, spec)
    dec = d["dec"]
    main = in_main(dec, main_start, main_end)
    test = np.flatnonzero(main)
    pred, folds, gain = S.walk_forward(d, spec, int(main_start[:4]), int(dec["time"].iloc[test[-1]].year),
                                       log=lambda m: log(f"[v2] {spec.symbol} {m.split('] ', 1)[-1]}"))
    if np.isnan(pred[test]).any():
        raise RuntimeError(f"{spec.symbol}: main-period decisions without a prediction")
    choice = S.choose_spec(pred[test], spec)
    sim = S.simulate(d, test, choice)
    return {"spec": spec, "d": d, "test": test, "pred": pred[test], "sim": sim, "folds": folds, "gain": gain,
            "days": np.unique(dec["day"].to_numpy()[test])}


def combined(res: dict[str, dict]) -> dict:
    """All trades of the pairs together: t over trades, Sharpe of the summed daily R,
    halves by the main period's trading days (union of the pairs' days)."""
    days = np.unique(np.concatenate([x["days"] for x in res.values()]))
    half = len(days) // 2
    r_all, day_all = [], []
    daily = pd.Series(0.0, index=days)
    for x in res.values():
        rr, dd = x["sim"]["r"], x["d"]["dec"]["day"].to_numpy()[x["sim"]["rows"]].astype(str)
        r_all.append(rr)
        day_all.append(dd)
        daily = daily.add(S.daily(x["sim"], x["d"], days), fill_value=0.0)
    rr, dd = np.concatenate(r_all), np.concatenate(day_all)
    n = len(rr)
    sd = rr.std(ddof=1) if n > 1 else np.nan
    first = dd < days[half] if len(days) else np.zeros(n, dtype=bool)

    def sharpe(x):
        s = x.std(ddof=1)
        return float(x.mean() / s * np.sqrt(252)) if len(x) > 1 and s > 0 else None

    cum = daily.cumsum()
    return {
        "n_trades": int(n), "avg_r": float(rr.mean()) if n else None,
        "t": float(rr.mean() / (sd / np.sqrt(n))) if n > 1 and sd > 0 else None,
        "win_rate": float((rr > 0).mean()) if n else None, "total_r": float(rr.sum()),
        "sharpe": sharpe(daily), "sharpe_h1": sharpe(daily.iloc[:half]), "sharpe_h2": sharpe(daily.iloc[half:]),
        "avg_r_h1": float(rr[first].mean()) if first.any() else None, "avg_r_h2": float(rr[~first].mean()) if (~first).any() else None,
        "n_h1": int(first.sum()), "n_h2": int((~first).sum()), "max_dd_r": float((cum.cummax() - cum).max()) if len(cum) else 0.0,
        "split": str(days[half]) if len(days) else None, "first_day": str(days[0]), "last_day": str(days[-1]), "_daily": daily,
    }


def null_totals(res: dict[str, dict], runs: int) -> np.ndarray:
    """Per run k: one generator (seed k) used for the pairs in a fixed order; each pair keeps
    the model's trade rate and action mix, only the timing is random. Returns the summed total R."""
    params = {}
    for s, x in res.items():
        n, asked = len(x["sim"]["r"]), x["sim"]["asked"]
        mix = np.bincount(x["sim"]["action"], minlength=len(x["spec"].actions)) / max(n, 1)
        params[s] = (n / asked if asked else 0.0, mix if n else np.full(len(mix), 1 / len(mix)))
    out = []
    for k in range(runs):
        rng = np.random.default_rng(k)
        tot = 0.0
        for s, x in res.items():
            rate, mix = params[s]
            tot += S.simulate(x["d"], x["test"], S.random_choice(rng, len(x["test"]), rate, mix))["r"].sum()
        out.append(tot)
    return np.array(out)


def pair_summary(x: dict) -> dict:
    s = S.summary(x["sim"], x["d"], x["days"])
    return {k: (r(v) if isinstance(v, float) else v) for k, v in s.items()}


def reference(res: dict[str, dict]) -> dict:
    """Diagnostics over the judged pairs together (not pass/fail)."""
    pred_best, real_best, acts, rr, hours, years, reasons = [], [], [], [], [], [], []
    for x in res.values():
        p = x["pred"]
        best = np.argmax(p, axis=1)
        pred_best.append(p[np.arange(len(p)), best])
        real_best.append(x["d"]["lab"]["r"][x["test"], best])
        sim, dec = x["sim"], x["d"]["dec"]
        acts.append([x["spec"].actions[a].name for a in sim["action"]])
        rr.append(sim["r"])
        hours.append(dec["jst_hour"].to_numpy()[sim["rows"]])
        years.append(dec["time"].dt.year.to_numpy()[sim["rows"]])
        reasons.append(x["d"]["lab"]["reason"][sim["rows"], sim["action"]] if len(sim["r"]) else np.zeros(0, dtype=int))
    pb, rb = np.concatenate(pred_best), np.concatenate(real_best)
    acts, rr = np.concatenate(acts), np.concatenate(rr)
    hours, years, reasons = np.concatenate(hours), np.concatenate(years), np.concatenate(reasons)
    bins = pd.qcut(pb, 10, labels=False, duplicates="drop")
    group = lambda keys: [{"key": (int(k) if not isinstance(k, str) else k), "n": int((keys == k).sum()),  # noqa: E731
                           "avg_r": r(rr[keys == k].mean())} for k in sorted(set(keys.tolist()))]
    return {
        "calibration": [{"bin": int(b) + 1, "pred": r(pb[bins == b].mean()), "realized": r(rb[bins == b].mean()),
                         "n": int((bins == b).sum())} for b in sorted(set(bins))],
        "by_action": group(acts), "by_hour_jst": group(hours), "by_year": group(years),
        "reasons": {k: r((reasons == v).mean()) if len(reasons) else None for k, v in
                    (("target", B.TARGET), ("stop", B.STOP), ("time", B.TIME))},
    }


def weekly(daily: pd.Series) -> list[dict]:
    s = pd.Series(daily.cumsum().values, index=pd.to_datetime(daily.index)).resample("W-FRI").last().dropna()
    return [{"time": t.strftime("%Y-%m-%d"), "value": round(float(v), 2)} for t, v in s.items()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "shape_v2.json"))
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "h1"))
    ap.add_argument("--bars-dir")
    ap.add_argument("--now")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--budget-min", type=float, default=100.0)
    ap.add_argument("--null-runs", type=int, default=NULL_RUNS, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--main-start", default=MAIN_START, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--main-end", default=MAIN_END, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--min-leaf", type=int, help=argparse.SUPPRESS)  # tests only
    a = ap.parse_args()
    t0 = time.time()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)
    threads = os.cpu_count() or 1
    over = {"min_data_in_leaf": a.min_leaf} if a.min_leaf else {}

    bars, src = load_all(a, now)
    if a.fetch:
        for s, v in src["info"].items():
            print(f"[v2] {s}: fetched {len(v['fetched'])} months, {len(v['missing'])} left{' (' + v['error'][:100] + ')' if v['error'] else ''}")
        print(f"[v2] {'cache complete' if src['complete'] else 'run --fetch again'}")
        return 0
    if not set(JUDGED) <= set(bars):
        raise SystemExit(f"[v2] missing pairs: {sorted(set(JUDGED) - set(bars))}")

    cov = {}
    for s, b in bars.items():
        spec = spec_for(s, threads, over)
        cov[s] = coverage(b, spec)
        print(f"[v2] {s}: {cov[s]['first']}..{cov[s]['last']} {cov[s]['bars']} bars, median {cov[s]['median_month']:.0f}/month, "
              f"close {cov[s]['close_min']}..{cov[s]['close_max']}, thin {cov[s]['thin_months']}")

    if a.check:
        for s, b in bars.items():
            spec = spec_for(s, threads, over)
            d = S.prepare(b, spec)
            dec = d["dec"]
            pre = np.flatnonzero((dec["time"] < pd.Timestamp(a.main_start, tz="UTC")).to_numpy())
            atr_med = float(dec["atr_pips"].iloc[pre].median())
            print(f"[v2] {s}{' (reference, development set)' if s in REFERENCE else ''}: decisions {len(dec)} "
                  f"(before {a.main_start}: {len(pre)}, main: {int(in_main(dec, a.main_start, a.main_end).sum())}); "
                  f"ATR median before {a.main_start}: {atr_med:.1f} pips")
            print(f"   per year: {dec['time'].dt.year.value_counts().sort_index().to_dict()}")
            if not 3 <= atr_med <= 60:
                raise SystemExit(f"[v2] {s}: ATR median {atr_med:.1f} pips is implausible (price factor or pip size wrong)")
            for row in label_stats(d, pre, spec):
                print("   " + "  ".join(f"{k} {v}" for k, v in row.items()))
        print(f"[v2] check only ({time.time() - t0:.0f}s): no model, no performance in the main period")
        return 0

    res = {}
    for s in JUDGED:
        res[s] = run_pair(bars[s], spec_for(s, threads, over), a.main_start, a.main_end)
        ps = pair_summary(res[s])
        print(f"[v2] {s}: {ps['n_trades']} trades, avg R {ps['avg_r']} (t {ps['t']}), sharpe {ps['sharpe']}")
    ref = {}
    for s in REFERENCE:
        if s in bars:
            x = run_pair(bars[s], spec_for(s, threads, over), a.main_start, a.main_end, log=lambda *m: None)
            ref[s] = pair_summary(x)
            print(f"[v2] {s} (reference, development set): {ref[s]['n_trades']} trades, avg R {ref[s]['avg_r']} (t {ref[s]['t']})")

    c = combined(res)
    daily = c.pop("_daily")
    null = null_totals(res, a.null_runs)
    beat = float((null < c["total_r"]).mean()) if len(null) else None
    per_pair = {s: pair_summary(x) for s, x in res.items()}
    positive = sum(1 for v in per_pair.values() if v["avg_r"] is not None and v["avg_r"] > 0)
    ok = lambda x: x is not None  # noqa: E731
    criteria = [
        {"id": 1, "label": f"3ペア合計で平均R > 0 かつ t ≥ {MIN_T}", "pass": ok(c["t"]) and c["avg_r"] > 0 and c["t"] >= MIN_T},
        {"id": 2, "label": f"日次Rのシャープ ≥ {MIN_SHARPE}", "pass": ok(c["sharpe"]) and c["sharpe"] >= MIN_SHARPE},
        {"id": 3, "label": "前半・後半のどちらでも平均R > 0", "pass": all(ok(c[h]) and c[h] > 0 for h in ("avg_r_h1", "avg_r_h2"))},
        {"id": 4, "label": f"タイミングだけ無作為にした{len(null)}回の{NULL_PCT:.0%}以上より合計Rが大きい",
         "pass": beat is not None and beat >= NULL_PCT},
        {"id": 5, "label": f"トレード ≥ {MIN_TRADES}回", "pass": c["n_trades"] >= MIN_TRADES},
        {"id": 6, "label": f"3ペアのうち{MIN_PAIRS_POSITIVE}ペア以上で平均R > 0", "pass": positive >= MIN_PAIRS_POSITIVE},
    ]
    passed = all(x["pass"] for x in criteria)

    import lightgbm

    names = S.feature_names(spec_for("EURUSD", threads, over))
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "lightgbm": lightgbm.__version__,
        "spec": {s: spec_for(s, threads, over).as_dict() for s in JUDGED},
        "source": src, "coverage": cov,
        "period": {"main_start": a.main_start, "main_end": a.main_end, "split": c["split"]},
        "model": {k: (r(v) if isinstance(v, float) else v) for k, v in c.items()},
        "per_pair": per_pair,
        "null": {"runs": len(null), "beat": r(beat), "median_total_r": r(np.median(null)) if len(null) else None,
                 "p95_total_r": r(np.percentile(null, 95)) if len(null) else None},
        "criteria": criteria, "pass": passed,
        "reference": reference(res) | {
            "usdjpy_development": ref,
            "unconditional": {s: label_stats(x["d"], x["test"], x["spec"]) for s, x in res.items()},
            "folds": {s: x["folds"] for s, x in res.items()},
            "importance": {s: {names[i]: r(x["gain"][i]) for i in np.argsort(x["gain"])[::-1]} for s, x in res.items()},
        },
        "equity_r": weekly(daily),
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)
    print(f"[v2] combined: {c['n_trades']} trades, avg R {r(c['avg_r'])} (t {r(c['t'])}), sharpe {r(c['sharpe'])}, "
          f"halves {r(c['avg_r_h1'])}/{r(c['avg_r_h2'])}, null beat {r(beat)}, pairs positive {positive}/3")
    print(f"[v2] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    for x in criteria:
        print(f"   [{'OK' if x['pass'] else 'NG'}] {x['label']}")
    print(f"[v2] {'PASS' if passed else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
