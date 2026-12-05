#!/usr/bin/env python3
"""fx_monthend_v1: month-end London 4pm fix and equity hedge rebalancing (PREREGISTRATION.md).

  python research_monthend.py --check   # data coverage and trade counts only (no FX returns)
  python research_monthend.py           # the pre-registered test -> site/research/monthend.json

Data: Dukascopy hourly BID candles (USDJPY, EURUSD, GBPUSD, AUDUSD; the fx_shape_v2
cache, extended back to 2004) and daily closes of the equity indices from Yahoo.

Offline: --bars-dir DIR with <SYMBOL>_h1.csv.gz (index = bar start UTC, BID open/high/low/close)
         --equity-csv FILE with columns symbol,date,close
"""
from __future__ import annotations

import argparse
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
from fxpaper import monthend as M

ROOT = Path(__file__).resolve().parent
DATA_START, DATA_END = (2004, 3), (2026, 11)  # hourly candles
EQUITY_START = "2004-01-01"
REPLICATION = ("2004-04-01", "2012-12-31")  # the paper's sample (reference)
JUDGED = ("2013-01-01", "2026-11-30")  # after the paper's data
LATE_START = "2020-01-01"
THRESHOLD = 1.0  # |D| in %
N_BOOT = 2000
MIN_T = 2.0
MIN_TRADES = 300


def r(x, n=3):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def load(a, log=print) -> tuple[dict, dict, dict]:
    symbols = [p.symbol for p in M.PAIRS]
    equities = [M.US_EQUITY] + [p.equity for p in M.PAIRS]
    if a.bars_dir:
        h1 = {}
        for s in symbols:
            b = pd.read_csv(Path(a.bars_dir) / f"{s}_h1.csv.gz", index_col=0)
            b.index = pd.to_datetime(b.index, utc=True)
            h1[s] = b.sort_index()
        e = pd.read_csv(a.equity_csv)
        eq = {s: pd.Series(g["close"].to_numpy(float), index=pd.to_datetime(g["date"])).sort_index()
              for s, g in e.groupby("symbol")}
        return h1, eq, {"source": "offline"}
    info, t0 = {}, time.time()
    for p in M.PAIRS:
        left = a.budget_min * 60 - (time.time() - t0)
        info[p.symbol] = DK.HourCache(a.cache_dir, p.symbol, factor=p.factor).fill(
            DATA_START, DATA_END, budget_s=max(left, 0), pause=1.0, log=log)
    fetched = sum(len(v["fetched"]) for v in info.values())
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"fetched={fetched}\n")
    missing = {s: v["missing"] for s, v in info.items() if v["missing"]}
    if missing:
        raise SystemExit(f"[monthend] hourly cache incomplete {({s: len(v) for s, v in missing.items()})}: run again")
    h1 = {p.symbol: DK.HourCache(a.cache_dir, p.symbol, factor=p.factor).frame(DATA_START, DATA_END) for p in M.PAIRS}
    from fxpaper import data as FD

    eq = {}
    for s in equities:
        df, _ = FD.fetch_daily(s, EQUITY_START)
        eq[s] = pd.Series(df["close"].to_numpy(float), index=pd.to_datetime(df["date"])).sort_index()
        time.sleep(1.0)
    return h1, eq, {"source": "Dukascopy BID 1時間足 + Yahoo 株価指数（日次終値）", "fetched": fetched}


def coverage(h1: dict, eq: dict) -> dict:
    fx = {s: {"first": str(b.index[0]), "last": str(b.index[-1]), "bars": len(b)} for s, b in h1.items()}
    es = {s: {"first": str(v.index[0].date()), "last": str(v.index[-1].date()), "days": len(v)} for s, v in eq.items()}
    return {"fx": fx, "equity": es}


def period(tab: pd.DataFrame, lo: str, hi: str) -> pd.DataFrame:
    return tab[(tab["day"] >= lo) & (tab["day"] <= hi)]


def counts(tab: pd.DataFrame) -> dict:
    t = tab.dropna(subset=["D"])
    have = t.dropna(subset=["r"]) if "r" in t else t
    trade = have[have["D"].abs() >= THRESHOLD]
    return {"pair_months": len(tab), "with_D": len(t), "with_fix_bar": len(have), "trades": len(trade),
            "by_pair": {p: int(n) for p, n in trade.groupby("pair").size().items()},
            "median_abs_D": r(t["D"].abs().median(), 2) if len(t) else None}


def summarize(tab: pd.DataFrame) -> dict:
    tr = M.trades(tab, THRESHOLD)
    net = M.bootstrap_months(tr, "net", N_BOOT)
    gross = M.bootstrap_months(tr, "gross", N_BOOT)
    sl = M.slope(tab, N_BOOT)
    by_pair = []
    for p in M.PAIRS:
        x = tr[tr["pair"] == p.symbol]
        by_pair.append({"pair": p.symbol, "n": len(x), "mean": r(x["net"].mean()) if len(x) else None,
                        "beta": r(M.slope(tab[tab["pair"] == p.symbol], 500)["beta"])})
    # the reversal leg (reference): the opposite position from 16:00 to 12:00 London next weekday
    rv = tr.dropna(subset=["r_after"])
    after = (-rv["pos"] * rv["r_after"] - rv["cost_after"]) if len(rv) else pd.Series(dtype=float)
    big = tr[tr["D"].abs() >= 3.0]
    return {"trades": len(tr), "mean": r(net["mean"]), "se": r(net["se"]), "t": r(net["t"], 2),
            "gross_mean": r(gross["mean"]), "win": r((tr["net"] > 0).mean()) if len(tr) else None,
            "months": net["months"], "beta": r(sl["beta"]), "beta_t": r(sl["t"], 2), "beta_n": sl["n"],
            "by_pair": by_pair,
            "abs_D_3plus": {"n": len(big), "mean": r(big["net"].mean()) if len(big) else None},
            "after_fix": {"n": len(after), "mean": r(after.mean()) if len(after) else None}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "monthend.json"))
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "h1"))
    ap.add_argument("--bars-dir")
    ap.add_argument("--equity-csv")
    ap.add_argument("--check", action="store_true", help="data coverage and trade counts only")
    ap.add_argument("--budget-min", type=float, default=60.0)
    a = ap.parse_args()
    t0 = time.time()

    h1, eq, src = load(a)
    cov = coverage(h1, eq)
    for s, c in cov["fx"].items():
        print(f"[monthend] {s}: {c['first']}..{c['last']} ({c['bars']} hourly candles)")
    for s, c in cov["equity"].items():
        print(f"[monthend] {s}: {c['first']}..{c['last']} ({c['days']} closes)")

    tab = M.table(h1, eq, REPLICATION[0], JUDGED[1])
    periods = {"replication": REPLICATION, "judged": JUDGED, "late": (LATE_START, JUDGED[1])}
    cnt = {k: counts(period(tab, *v)) for k, v in periods.items()}
    for k, c in cnt.items():
        print(f"[monthend] {k}: {c}")
    if a.check:
        print(f"[monthend] check only ({time.time() - t0:.0f}s): no FX returns shown")
        return 0

    res = {k: summarize(period(tab, *v)) for k, v in periods.items()}
    j, late = res["judged"], res["late"]
    criteria = [
        {"id": 1, "label": f"判定期間のトレード ≥ {MIN_TRADES}回", "pass": j["trades"] >= MIN_TRADES},
        {"id": 2, "label": f"1回あたり平均（コスト込み）> 0 かつ t ≥ {MIN_T}",
         "pass": j["mean"] is not None and j["t"] is not None and j["mean"] > 0 and j["t"] >= MIN_T},
        {"id": 3, "label": "フィックスの1時間の通貨リターンの株価差 D への傾き < 0",
         "pass": j["beta"] is not None and j["beta"] < 0},
        {"id": 4, "label": f"{LATE_START[:4]}年以降も平均（コスト込み）> 0", "pass": late["mean"] is not None and late["mean"] > 0},
    ]
    tr = M.trades(period(tab, *JUDGED), THRESHOLD)
    cum = tr.groupby("month")["net"].sum().cumsum()
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "source": src, "coverage": cov, "threshold_pct": THRESHOLD,
        "periods": {k: list(v) for k, v in periods.items()},
        "pairs": [{"pair": p.symbol, "equity": p.equity, "spread_pips": p.spread_pips} for p in M.PAIRS],
        "us_equity": M.US_EQUITY, "counts": cnt, "results": res,
        "criteria": criteria, "pass": all(c["pass"] for c in criteria),
        "equity_bp": [{"time": m, "value": round(float(v), 2)} for m, v in cum.items()],
        "table": [{k: (r(v, 4) if isinstance(v, float) else v) for k, v in row.items()} for row in tab.to_dict("records")],
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[monthend] wrote {path}; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    for k, v in res.items():
        print(f"[monthend] {k}: {v['trades']} trades, mean {v['mean']} bp (t {v['t']}), gross {v['gross_mean']}, "
              f"beta {v['beta']} bp per 1% (t {v['beta_t']}, n {v['beta_n']}), by pair "
              f"{[(b['pair'], b['n'], b['mean']) for b in v['by_pair']]}, |D|>=3 {v['abs_D_3plus']}, after fix {v['after_fix']}")
    for c in criteria:
        print(f"   [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    print(f"   {'PASS' if out['pass'] else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
