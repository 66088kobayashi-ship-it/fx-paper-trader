#!/usr/bin/env python3
"""fx_meta_v1: fx_mom_v1 + machine-learning entry filter (PREREGISTRATION.md).

  python research_ml.py --check     # data coverage and candidate counts only
  python research_ml.py             # the pre-registered test -> site/research/ml.json

Offline (synthetic data, same flags as research.py):
  python research_ml.py --csv /tmp/USDJPY.csv --pairs-dir /tmp/pairs --now 2026-12-02T01:00:00Z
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

from fxpaper import data as D
from fxpaper import meta as M
from fxpaper.strategy import Params, new_state, prepare
from research import PAIRS, clean, curve_summary, load_pairs, r

ROOT = Path(__file__).resolve().parent
NULL_RUNS = 100

# pass criteria (PREREGISTRATION.md, fx_meta_v1)
MIN_SHARPE = 0.30
MIN_IMPROVEMENT = 0.20
NULL_PCT = 0.95
MIN_TRADES = 100


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def portfolio(states: dict[str, dict], capital: float, split: str) -> tuple[dict, pd.Series]:
    """Same aggregation as research.portfolio: each pair is its own sub-account; sum the P&Ls."""
    pnl = pd.DataFrame({n: pd.Series({e["time"]: e["value"] - capital for e in s["equity"]}) for n, s in states.items()})
    pnl = pnl.sort_index().ffill().fillna(0.0)
    eq = capital + pnl.sum(axis=1)
    out = curve_summary(list(eq.values), list(eq.index), capital, split)
    trades = [t for s in states.values() for t in s["trades"]]
    rr = np.array([t["r"] for t in trades]) if trades else np.array([])
    out["n_trades"] = len(trades)
    out["win_rate"] = float((rr > 0).mean()) if len(rr) else None
    out["avg_r"] = float(rr.mean()) if len(rr) else None
    out["asked"] = sum(s.get("asked", 0) for s in states.values())
    out["vetoed"] = sum(s.get("vetoed", 0) for s in states.values())
    return out, eq


def weekly(eq: pd.Series) -> list[dict]:
    e = pd.Series(eq.values, index=pd.to_datetime(eq.index)).resample("W-FRI").last().dropna()
    return [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v))} for d, v in e.items()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "ml.json"))
    ap.add_argument("--csv")
    ap.add_argument("--pairs-dir")
    ap.add_argument("--now")
    ap.add_argument("--check", action="store_true", help="data coverage and candidate counts only")
    ap.add_argument("--null-runs", type=int, default=NULL_RUNS, help=argparse.SUPPRESS)  # tests only
    a = ap.parse_args()
    t0 = time.time()

    cfg = json.loads(Path(a.config).read_text())
    base = Params.from_config(cfg)
    if base.name != "fx_mom_v1" or base.breakout_lookback <= 0:
        raise SystemExit("fx_meta_v1 is registered on fx_mom_v1 with a breakout entry")
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
    raw, tz = D.load_csv(a.csv) if a.csv else D.fetch_daily(cfg["symbol"], cfg["data_start"])
    usdjpy, _ = D.split_complete(raw, tz, now)

    start = cfg["backtest_start"]
    dates = usdjpy.loc[usdjpy["date"] >= start, "date"]
    split = dates.iloc[len(dates) // 2]
    first_year, last_year = int(start[:4]), int(dates.iloc[-1][:4])

    frames, missing = load_pairs(a, cfg, now, usdjpy)
    preps, params, evs = {}, {}, []
    for name, f in frames.items():
        p = replace(base, pip=f["pip"], spread_pips=f["spread"], swap=False)
        prep = prepare(f["df"], p)
        ev = M.events(prep, p, name)
        preps[name], params[name] = prep, p
        evs.append(ev)
    ev = pd.concat(evs, ignore_index=True)
    test = (ev["date"] >= start).to_numpy()

    print(f"[ml] pairs {list(frames)} (missing {missing}); main period {start}..{dates.iloc[-1]}, split {split}")
    for name in frames:
        e = ev[ev["pair"] == name]
        print(
            f"   {name}: bars {frames[name]['df']['date'].iloc[0]}..{frames[name]['df']['date'].iloc[-1]}  "
            f"candidates {len(e)} (before {start}: {(e['date'] < start).sum()}, main: {(e['date'] >= start).sum()}, "
            f"still open: {e['exit_date'].isna().sum()})"
        )
    print(f"[ml] candidates {len(ev)}: train-only {int((~test).sum())}, main {int(test.sum())}; features {M.FEATURES}")
    if a.check:
        print(f"[ml] check only ({time.time() - t0:.1f}s): no model, no performance")
        return 0

    # ---- walk-forward predictions
    prob, folds = M.walk_forward(ev, first_year, last_year)
    if prob[test].isna().any():
        raise RuntimeError("main-period candidates without a prediction")
    take = (prob >= M.THRESHOLD).to_numpy()
    q = float(take[test].mean())
    print(f"[ml] {len(folds)} folds; accept rate {q:.3f}; train size {folds[0]['n_train']}..{folds[-1]['n_train']}")

    keys = {n: ev[(ev["pair"] == n) & test] for n in frames}
    segs = {n: preps[n][preps[n]["date"] >= start] for n in frames}

    def run_all(gates: dict) -> dict:
        return {n: M.run_gated(segs[n], params[n], gates[n], new_state(params[n], start=start)) for n in frames}

    cap = base.initial_capital
    base_states = run_all({n: M.accept_all for n in frames})
    filt_states = run_all({n: M.table_gate(keys[n], take[keys[n].index]) for n in frames})
    unf, unf_eq = portfolio(base_states, cap, split)
    flt, flt_eq = portfolio(filt_states, cap, split)

    # ---- null: random filters with the same acceptance rate
    null = []
    for k in range(a.null_runs):
        gates = {}
        for j, n in enumerate(frames):
            u = np.random.default_rng([k, j]).random(len(keys[n]))
            gates[n] = M.table_gate(keys[n], u < q)
        null.append(portfolio(run_all(gates), cap, split)[0]["sharpe"])
    null_arr = np.array([x if x is not None else np.nan for x in null], dtype=float)
    beat = float(np.nanmean(null_arr < (flt["sharpe"] if flt["sharpe"] is not None else -np.inf))) if len(null_arr) else None
    print(f"[ml] null {len(null)} runs in {time.time() - t0:.0f}s total")

    # ---- reference diagnostics (not pass/fail)
    known = test & ev["r"].notna().to_numpy()
    y, sc, rv = (ev.loc[known, "r"] > 0).to_numpy(), prob[known].to_numpy(), ev.loc[known, "r"].to_numpy()
    quint = []
    if known.sum() >= 25:
        bins = pd.qcut(sc, 5, labels=False, duplicates="drop")
        for b in sorted(set(bins)):
            m = bins == b
            quint.append({"bin": int(b) + 1, "p_lo": r(sc[m].min()), "p_hi": r(sc[m].max()), "n": int(m.sum()), "avg_r": r(rv[m].mean()), "win": r((rv[m] > 0).mean())})
    imp = pd.DataFrame([f["importance"] for f in folds]).mean().sort_values(ascending=False)
    uj = "USD/JPY"
    usdjpy_out = None
    if uj in frames:
        def one(s):
            return curve_summary([e["value"] for e in s["equity"]], [e["time"] for e in s["equity"]], cap, split) | {"n_trades": len(s["trades"])}
        usdjpy_out = {"unfiltered": clean(one(base_states[uj])), "filtered": clean(one(filt_states[uj]))}

    # ---- pre-registered criteria
    sh, sb = flt["sharpe"], unf["sharpe"]
    ok = lambda x: x is not None  # noqa: E731
    criteria = [
        {"id": 1, "label": f"シャープ（フィルター後）≥ {MIN_SHARPE}", "pass": ok(sh) and sh >= MIN_SHARPE},
        {"id": 2, "label": f"シャープ（フィルター後）≥ シャープ（フィルターなし）＋ {MIN_IMPROVEMENT}", "pass": ok(sh) and ok(sb) and sh >= sb + MIN_IMPROVEMENT},
        {"id": 3, "label": "前半・後半のどちらでも シャープ（フィルター後）> シャープ（フィルターなし）",
         "pass": all(ok(flt[h]) and ok(unf[h]) and flt[h] > unf[h] for h in ("sharpe_h1", "sharpe_h2"))},
        {"id": 4, "label": f"ランダムフィルター{len(null)}回の{NULL_PCT:.0%}以上より高い", "pass": beat is not None and beat >= NULL_PCT},
        {"id": 5, "label": f"採用したトレード ≥ {MIN_TRADES}回", "pass": flt["n_trades"] >= MIN_TRADES},
    ]
    passed = all(c["pass"] for c in criteria)

    import lightgbm

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "lightgbm": lightgbm.__version__,
        "period": {"start": start, "end": dates.iloc[-1], "split": split},
        "pairs": list(frames),
        "missing": missing,
        "n_candidates": {"total": len(ev), "main": int(test.sum())},
        "threshold": M.THRESHOLD,
        "accept_rate": r(q),
        "unfiltered": clean(unf),
        "filtered": clean(flt),
        "null": {"runs": len(null), "beat": r(beat), "median": r(np.nanmedian(null_arr)) if len(null_arr) else None,
                 "p95": r(np.nanpercentile(null_arr, 95)) if len(null_arr) else None},
        "criteria": criteria,
        "pass": passed,
        "reference": {
            "auc": r(M.auc(y, sc)),
            "quintiles": quint,
            "folds": [{k: (r(v) if isinstance(v, float) else v) for k, v in f.items() if k != "importance"} for f in folds],
            "importance": {k: r(v) for k, v in imp.items()},
            "usdjpy": usdjpy_out,
        },
        "equity": {"unfiltered": weekly(unf_eq), "filtered": weekly(flt_eq)},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[ml] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    for k, v in (("unfiltered", unf), ("filtered", flt)):
        print(f"   {k:<10} sharpe {r(v['sharpe'])} (h1 {r(v['sharpe_h1'])}, h2 {r(v['sharpe_h2'])})  dd {r(v['max_dd'])}  trades {v['n_trades']}  avg R {r(v['avg_r'])}")
    print(f"   null: beat {r(beat)} of {len(null)}, median {out['null']['median']}, p95 {out['null']['p95']}; auc {out['reference']['auc']}")
    for c in criteria:
        print(f"   [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    print(f"[ml] {'PASS' if passed else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
