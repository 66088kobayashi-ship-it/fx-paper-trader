#!/usr/bin/env python3
"""fx_round_v1: round numbers in USD/JPY (PREREGISTRATION.md).

  python research_round.py --check   # data coverage and trade counts only (no P&L)
  python research_round.py           # the pre-registered test -> site/research/round.json

Two rules (fxpaper/roundnum.py), each on the round grid and on control grids
shifted by whole pips: breakout through xx.00 / xx.50 (Osler 2003, 2005) and
Lien's "Fading the Double Zeros" at xx.00 (Lien 2005).

Offline (synthetic minutes; CSV index = minute start UTC, BID open/high/low/close in yen):
  python research_round.py --minutes-csv /tmp/m1.csv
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
from fxpaper import roundnum as R

ROOT = Path(__file__).resolve().parent
SYMBOL = "USDJPY"
DATA_START, DATA_END = (2012, 1), (2026, 11)  # fixed in the pre-registration
LATE_START = "2020-01-01"
TENTH = 0.001  # yen per 0.1 pip
COSTS = R.Costs(spread=3, slip=2)
BREAKOUT = R.Breakout()
FADE = R.Fade()
BREAKOUT_CONTROLS = list(range(100, 401, 50))  # 10, 15, ..., 40 pips past the 50-pip grid
FADE_CONTROLS = list(range(100, 401, 50)) + list(range(600, 901, 50))  # 100-pip grid, away from xx.00 and xx.50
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


def load(a, log=print) -> tuple[dict, dict]:
    if a.minutes_csv:
        df = pd.read_csv(a.minutes_csv, index_col=0)
        df.index = pd.to_datetime(df.index, utc=True)
        return R.from_frame(df.sort_index(), TENTH), {"source": "offline"}
    cache = DK.MinuteCache(a.cache_dir, SYMBOL)
    info = cache.fill(DATA_START, DATA_END, budget_s=a.budget_min * 60, pause=1.0, log=log)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"fetched={len(info['fetched'])}\ndays={info['days']}\n")
    if not info["complete"]:
        raise SystemExit(f"[round] minute cache incomplete ({len(info['missing'])} months left from {info['missing'][0]}): run again")
    z = cache.arrays(DATA_START, DATA_END)
    return R.minutes(z["t"], z["o"], z["h"], z["l"], z["c"]), {"source": "Dukascopy BID 1分足", "fetched": info["fetched"]}


def coverage(m: dict) -> dict:
    idx = m["index"]
    per = pd.Series(1, index=idx).resample("MS").size()
    med = float(per.median())
    return {"first": str(idx[0]), "last": str(idx[-1]), "minutes": len(idx), "days": int(m["day"].max() + 1),
            "median_month": med, "thin_months": [d.strftime("%Y-%m") for d, n in per.items() if n < 0.5 * med],
            "price_min": r(m["l"].min() * TENTH), "price_max": r(m["h"].max() * TENTH)}


def run_grids(m: dict, which: str, offsets: list[int]) -> dict[int, pd.DataFrame]:
    out = {}
    b = R.bars15(m, FADE.bar) if which == "fade" else None
    for off in offsets:
        if which == "breakout":
            out[off] = R.breakout(m, BREAKOUT, COSTS, off)
        elif which == "breakout60":
            out[off] = R.breakout(m, R.Breakout(hold=60), COSTS, off)
        else:
            out[off] = R.fade(m, FADE, COSTS, off, b)
    return out


def pips(x: float) -> float | None:
    return r(x / 10.0, 3) if x is not None and np.isfinite(x) else None


def describe(m: dict, tr: pd.DataFrame) -> dict:
    if not len(tr):
        return {"n": 0}
    pnl = tr["pnl"].to_numpy()
    hold = (m["t"][tr["exit"].to_numpy()] - m["t"][tr["entry"].to_numpy()]) / 60 + 1
    side = lambda s: {"n": int((tr["dir"] == s).sum()), "mean": pips(pnl[tr["dir"] == s].mean()) if (tr["dir"] == s).any() else None}  # noqa: E731
    gross = pnl + COSTS.spread  # the spread back (slippage and the fill rules stay)
    return {"n": len(tr), "mean": pips(pnl.mean()), "gross_mean": pips(gross.mean()), "win": r((pnl > 0).mean()),
            "median": pips(float(np.median(pnl))), "hold_min": r(hold.mean(), 1), "long": side(1), "short": side(-1),
            "reasons": {k: r(v) for k, v in tr["reason"].value_counts(normalize=True).items()}}


def yearly(m: dict, tr: pd.DataFrame) -> list[dict]:
    if not len(tr):
        return []
    y = m["index"][tr["entry"].to_numpy()].year
    g = pd.DataFrame({"y": y, "p": tr["pnl"].to_numpy()}).groupby("y")["p"]
    return [{"year": int(k), "n": int(v.size), "mean": pips(v.mean()), "total": r(v.sum() / 10.0, 1)} for k, v in g]


def weekly(m: dict, tr: pd.DataFrame) -> list[dict]:
    if not len(tr):
        return []
    s = pd.Series(tr["pnl"].to_numpy() / 10.0, index=m["index"][tr["exit"].to_numpy()]).sort_index().cumsum()
    w = s.resample("W-FRI").last().dropna()
    return [{"time": t.strftime("%Y-%m-%d"), "value": round(float(v), 1)} for t, v in w.items()]


def late(m: dict, tr: pd.DataFrame) -> dict:
    sel = tr[m["index"][tr["entry"].to_numpy()] >= pd.Timestamp(LATE_START, tz="UTC")] if len(tr) else tr
    return {"n": len(sel), "mean": pips(sel["pnl"].mean()) if len(sel) else None}


def evaluate(m: dict, grids: dict[int, pd.DataFrame], n_days: int) -> dict:
    rnd = grids[0]
    ctrl = pd.concat([g for off, g in grids.items() if off != 0], ignore_index=True)
    bs = R.bootstrap(R.by_day(rnd, m, n_days), R.by_day(ctrl, m, n_days), N_BOOT, seed=0)
    lt = late(m, rnd)
    criteria = [
        {"id": 1, "label": f"キリ番のトレード ≥ {MIN_TRADES}回", "pass": len(rnd) >= MIN_TRADES},
        {"id": 2, "label": f"キリ番の1回あたり平均損益（コスト込み）> 0 かつ t ≥ {MIN_T}",
         "pass": bs["round_t"] is not None and bs["round"] > 0 and bs["round_t"] >= MIN_T},
        {"id": 3, "label": f"キリ番の平均 − 比較用の水準の平均 > 0 かつ t ≥ {MIN_T}",
         "pass": bs["diff_t"] is not None and bs["diff"] > 0 and bs["diff_t"] >= MIN_T},
        {"id": 4, "label": f"{LATE_START[:4]}年以降もキリ番の平均損益 > 0", "pass": lt["mean"] is not None and lt["mean"] > 0},
    ]
    return {"round": describe(m, rnd), "late": lt,
            "control": {"mean": pips(bs["control"]), "n": len(ctrl),
                        "by_offset": [{"offset_pips": off / 10, "n": len(g), "mean": pips(g["pnl"].mean()) if len(g) else None}
                                      for off, g in grids.items() if off != 0]},
            "test": {"round_mean": pips(bs["round"]), "round_se": pips(bs["round_se"]), "round_t": r(bs["round_t"], 2),
                     "diff": pips(bs["diff"]), "diff_se": pips(bs["diff_se"]), "diff_t": r(bs["diff_t"], 2),
                     "n_boot": N_BOOT, "days": n_days},
            "criteria": criteria, "pass": all(c["pass"] for c in criteria),
            "by_year": yearly(m, rnd), "equity_pips": weekly(m, rnd)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "round.json"))
    ap.add_argument("--cache-dir", default=str(ROOT / "cache" / "dukascopy"))
    ap.add_argument("--minutes-csv")
    ap.add_argument("--check", action="store_true", help="data coverage and trade counts only")
    ap.add_argument("--budget-min", type=float, default=60.0)
    a = ap.parse_args()
    t0 = time.time()

    m, src = load(a)
    cov = coverage(m)
    n_days = cov["days"]
    print(f"[round] {src['source']}: {cov['first']}..{cov['last']}, {cov['minutes']} minutes, {n_days} trading days, "
          f"median {cov['median_month']:.0f}/month, thin months {cov['thin_months']}, price {cov['price_min']}..{cov['price_max']}")

    rules = {"breakout": (BREAKOUT, [0] + BREAKOUT_CONTROLS), "fade": (FADE, [0] + FADE_CONTROLS)}
    grids = {}
    for name, (_, offs) in rules.items():
        t1 = time.time()
        grids[name] = run_grids(m, name, offs)
        counts = {off / 10: len(g) for off, g in grids[name].items()}
        print(f"[round] {name}: trades per grid offset (pips) {counts} ({time.time() - t1:.0f}s)")
    if a.check:
        print(f"[round] check only ({time.time() - t0:.0f}s): no P&L computed or shown")
        return 0

    results = {}
    for name, (rule, offs) in rules.items():
        res = evaluate(m, grids[name], n_days)
        res["rule"] = rule.as_dict()
        res["controls_pips"] = [o / 10 for o in offs if o]
        results[name] = res

    # reference (not pass/fail)
    br = grids["breakout"][0]
    lvl_kind = np.where(br["level"].to_numpy() % 1000 == 0, "00", "50") if len(br) else np.array([])
    results["breakout"]["by_level"] = [
        {"level": k, "n": int((lvl_kind == k).sum()), "mean": pips(br["pnl"].to_numpy()[lvl_kind == k].mean()) if (lvl_kind == k).any() else None}
        for k in ("00", "50")]
    b60 = run_grids(m, "breakout60", [0] + BREAKOUT_CONTROLS)
    e60 = evaluate(m, b60, n_days)
    results["breakout"]["hold60"] = {"round": e60["round"], "test": e60["test"]}

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "symbol": SYMBOL, "costs_pips": {"spread": COSTS.spread / 10, "slip": COSTS.slip / 10},
        "source": src, "coverage": cov, "late_start": LATE_START,
        "rules": results,
        "pass": {k: v["pass"] for k, v in results.items()},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[round] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    for name, res in results.items():
        t, rd = res["test"], res["round"]
        print(f"[round] {name}: {rd['n']} trades, mean {t['round_mean']} pips (t {t['round_t']}), "
              f"controls {res['control']['mean']} pips (n {res['control']['n']}), diff {t['diff']} (t {t['diff_t']}), "
              f"since {LATE_START[:4]} {res['late']['mean']} (n {res['late']['n']})")
        for c in res["criteria"]:
            print(f"   [{'OK' if c['pass'] else 'NG'}] {c['label']}")
        print(f"   {'PASS' if res['pass'] else 'FAIL'}")
    h = results["breakout"]["hold60"]["test"]
    print(f"[round] reference breakout 60 min: mean {h['round_mean']} (t {h['round_t']}), diff {h['diff']} (t {h['diff_t']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
