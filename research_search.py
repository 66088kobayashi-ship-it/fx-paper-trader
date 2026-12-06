#!/usr/bin/env python3
"""fx_search_v1: brute-force search over 4,608 simple hourly rules (PREREGISTRATION.md).

  python research_search.py --fetch    # fill the hourly caches; coverage only (no returns)
  python research_search.py --search   # search period -> site/research/search.json (the 10 chosen rules)
  python research_search.py --judge    # once: the 10 rules on the untouched pairs -> site/research/search_judge.json

Search: USDJPY, EURUSD, GBPUSD, AUDUSD, trading days 2004-03-01..2019-12-31.
Judge:  USDCHF, USDCAD, NZDUSD (never used before), trading days 2020-01-01..2026-11-30.

Offline: --bars-dir DIR with <SYMBOL>_h1.csv.gz (index = bar start UTC, BID open/high/low/close).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import dukascopy as DK
from fxpaper import rulesearch as RS

ROOT = Path(__file__).resolve().parent
SEARCH_DAYS = ("2004-03-01", "2019-12-31")
JUDGE_DAYS = ("2020-01-01", "2026-11-30")
SEARCH_MONTHS = ((2004, 3), (2020, 1))  # January 2020 only for exits of the last trades
JUDGE_MONTHS = ((2019, 12), (2026, 11))  # December 2019 only for the 24-hour lookback of the first days
MIN_TRADES_SEARCH = 500
TOP_K = 10
MAX_CORR = 0.5
N_BOOT = 500
MIN_TRADES_JUDGE = 300
T_JUDGE = 2.576  # one-sided 0.5% each: 5% over the 10 rules (Bonferroni)
OUT_SEARCH = ROOT / "site" / "research" / "search.json"
OUT_JUDGE = ROOT / "site" / "research" / "search_judge.json"


def r(x, n=3):
    return None if x is None or not np.isfinite(float(x)) else round(float(x), n)


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def load(a, pairs: list[RS.Pair], months, log=print) -> dict[str, pd.DataFrame]:
    if a.bars_dir:
        out = {}
        for p in pairs:
            b = pd.read_csv(Path(a.bars_dir) / f"{p.symbol}_h1.csv.gz", index_col=0)
            b.index = pd.to_datetime(b.index, utc=True)
            out[p.symbol] = b.sort_index()
        return out
    return {p.symbol: DK.HourCache(a.cache_dir, p.symbol, factor=p.factor).frame(*months) for p in pairs}


def fetch(a, log=print) -> int:
    t0, fetched, missing = time.time(), 0, {}
    for pairs, months in ((RS.SEARCH_PAIRS, SEARCH_MONTHS), (RS.HOLDOUT_PAIRS, JUDGE_MONTHS)):
        for p in pairs:
            left = a.budget_min * 60 - (time.time() - t0)
            info = DK.HourCache(a.cache_dir, p.symbol, factor=p.factor).fill(*months, budget_s=max(left, 0), pause=1.0, log=log)
            fetched += len(info["fetched"])
            if info["missing"]:
                missing[p.symbol] = len(info["missing"])
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"fetched={fetched}\n")
    if missing:
        print(f"[search] hourly cache incomplete {missing}: run --fetch again")
        return 1
    for pairs, months in ((RS.SEARCH_PAIRS, SEARCH_MONTHS), (RS.HOLDOUT_PAIRS, JUDGE_MONTHS)):
        for sym, b in load(a, pairs, months).items():
            per = pd.Series(1, index=b.index).resample("MS").size()
            print(f"[search] {sym}: {b.index[0]}..{b.index[-1]}, {len(b)} hourly candles, "
                  f"months with < 50% of the median: {[d.strftime('%Y-%m') for d, n in per.items() if n < 0.5 * per.median()]}")
    print("[search] coverage only: no returns computed")
    return 0


def rule_rows(rule_list, idx, st, per_pair) -> list[dict]:
    rows = []
    for i in idx:
        pp = {s: r(v[i, 0] / v[i, 1]) if v[i, 1] else None for s, v in per_pair.items()}
        rows.append({**rule_list[i].as_dict(), "n": int(st["n"][i]), "mean": r(st["mean"][i]),
                     "se": r(st["se"][i]), "t": r(st["t"][i], 2), "by_pair": pp})
    return rows


def search(a) -> int:
    t0 = time.time()
    h1 = load(a, RS.SEARCH_PAIRS, SEARCH_MONTHS)
    prepared = [RS.prepare(h1[p.symbol], p) for p in RS.SEARCH_PAIRS]
    rule_list = RS.rules()
    mat = RS.daily_matrix(prepared, rule_list, *SEARCH_DAYS)
    S, N = mat["S"], mat["N"]
    st = RS.stats(S, N)
    big = st["n"] >= MIN_TRADES_SEARCH
    eligible = big & (st["mean"] > 0)
    rc = RS.reality_check(S, N, big, N_BOOT, seed=0)
    chosen = RS.select(S, N, eligible, TOP_K, MAX_CORR)
    order = [i for i in np.argsort(-np.nan_to_num(st["t"], nan=-np.inf)) if big[i]]
    tvals = st["t"][big]
    hist = np.histogram(np.clip(tvals, -6, 6), bins=np.arange(-6, 6.5, 0.5))
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "search_days": list(SEARCH_DAYS),
        "pairs": [{"pair": p.symbol, "spread_pips": p.spread_pips} for p in RS.SEARCH_PAIRS],
        "grid": {"hours": len(RS.HOURS), "days": list(RS.DAYS), "signals": list(RS.SIGNALS), "holds": list(RS.HOLDS)},
        "rules": len(rule_list), "rules_with_min_trades": int(big.sum()), "min_trades": MIN_TRADES_SEARCH,
        "positive": int((big & (st["mean"] > 0)).sum()),
        "count_t2": int((tvals >= 2).sum()), "count_t3": int((tvals >= 3).sum()),
        "reality_check": rc,
        "t_hist": {"edges": [float(x) for x in hist[1]], "counts": [int(x) for x in hist[0]]},
        "top": rule_rows(rule_list, order[:30], st, mat["per_pair"]),
        "selection": {"k": TOP_K, "max_corr": MAX_CORR},
        "chosen": rule_rows(rule_list, chosen, st, mat["per_pair"]),
        "t_all": [r(x, 3) for x in st["t"]],  # every rule, in RS.rules() order
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out_search)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"[search] {len(rule_list)} rules, {int(big.sum())} with >= {MIN_TRADES_SEARCH} trades, "
          f"t>=2: {out['count_t2']} (chance ~{r(rc['null_count_t2'], 1)}), t>=3: {out['count_t3']} (chance ~{r(rc['null_count_t3'], 1)})")
    print(f"[search] reality check: best t {r(rc['t_max'], 2)}, chance 95% {r(rc['null_t_max_95'], 2)}, p {r(rc['p'])}")
    for x in out["chosen"]:
        print(f"[search] chosen {x['name']}: n {x['n']}, mean {x['mean']} bp, t {x['t']}, by pair {x['by_pair']}")
    print(f"[search] wrote {path} ({out['runtime_s']}s); prereg {out['prereg']}")
    return 0


def judge(a) -> int:
    src, dst = Path(a.out_search), Path(a.out_judge)
    if dst.exists():
        raise SystemExit(f"[search] {dst} exists: the judgement is made once")
    if not src.exists():
        raise SystemExit(f"[search] {src} missing: run --search first")
    raw = src.read_bytes()
    sel = json.loads(raw)
    chosen = [RS.Rule(x["hour"], x["days"], x["signal"], x["hold"]) for x in sel["chosen"]]
    t0 = time.time()
    h1 = load(a, RS.HOLDOUT_PAIRS, JUDGE_MONTHS)
    prepared = [RS.prepare(h1[p.symbol], p) for p in RS.HOLDOUT_PAIRS]
    mat = RS.daily_matrix(prepared, chosen, *JUDGE_DAYS)
    st = RS.stats(mat["S"], mat["N"])
    results = []
    for i, ru in enumerate(chosen):
        pp = {s: r(v[i, 0] / v[i, 1]) if v[i, 1] else None for s, v in mat["per_pair"].items()}
        pos_pairs = sum(1 for v in pp.values() if v is not None and v > 0)
        c = [
            {"id": 1, "label": f"トレード ≥ {MIN_TRADES_JUDGE}回", "pass": bool(st["n"][i] >= MIN_TRADES_JUDGE)},
            {"id": 2, "label": f"平均（コスト込み）> 0 かつ t ≥ {T_JUDGE}",
             "pass": bool(np.isfinite(st["t"][i]) and st["mean"][i] > 0 and st["t"][i] >= T_JUDGE)},
            {"id": 3, "label": "3ペアのうち2つ以上で平均 > 0", "pass": pos_pairs >= 2},
        ]
        results.append({**ru.as_dict(), "search_t": sel["chosen"][i]["t"], "search_mean": sel["chosen"][i]["mean"],
                        "n": int(st["n"][i]), "mean": r(st["mean"][i]), "se": r(st["se"][i]), "t": r(st["t"][i], 2),
                        "by_pair": pp, "criteria": c, "pass": all(x["pass"] for x in c)})
    # reference: does the search ranking carry over at all? (all rules, rank correlation of t)
    rule_list = RS.rules()
    full = RS.daily_matrix(prepared, rule_list, *JUDGE_DAYS)
    st_all = RS.stats(full["S"], full["N"])
    ts, th = np.array(sel["t_all"], dtype=float), st_all["t"]
    ok = np.isfinite(ts) & np.isfinite(th)
    rank_corr = float(pd.Series(ts[ok]).corr(pd.Series(th[ok]), method="spearman")) if ok.sum() > 2 else None
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "selection_sha256": hashlib.sha256(raw).hexdigest(), "selection_commit": git("log", "-1", "--format=%h", "--", str(src)),
        "judge_days": list(JUDGE_DAYS),
        "pairs": [{"pair": p.symbol, "spread_pips": p.spread_pips} for p in RS.HOLDOUT_PAIRS],
        "t_required": T_JUDGE, "results": results, "pass": any(x["pass"] for x in results),
        "holdout_all_rules": {"mean_of_means": r(np.nanmean(st_all["mean"])), "count_t2": int(np.sum(st_all["t"] >= 2)),
                              "rules": len(rule_list), "rank_corr_search_t": r(rank_corr)},
        "runtime_s": round(time.time() - t0, 1),
    }
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for x in results:
        print(f"[judge] {x['name']}: n {x['n']}, mean {x['mean']} bp, t {x['t']} (search t {x['search_t']}), "
              f"by pair {x['by_pair']} -> {'PASS' if x['pass'] else 'fail'}")
    print(f"[judge] {'PASS' if out['pass'] else 'FAIL'}; holdout, all {len(rule_list)} rules: "
          f"t>=2 {out['holdout_all_rules']['count_t2']}, rank correlation with the search t "
          f"{out['holdout_all_rules']['rank_corr_search_t']}; wrote {dst}; prereg {out['prereg']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fetch", action="store_true")
    g.add_argument("--search", action="store_true")
    g.add_argument("--judge", action="store_true")
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "h1"))
    ap.add_argument("--bars-dir")
    ap.add_argument("--out-search", default=str(OUT_SEARCH))
    ap.add_argument("--out-judge", default=str(OUT_JUDGE))
    ap.add_argument("--budget-min", type=float, default=60.0)
    a = ap.parse_args()
    if a.fetch:
        return fetch(a)
    if a.search:
        return search(a)
    return judge(a)


if __name__ == "__main__":
    sys.exit(main())
