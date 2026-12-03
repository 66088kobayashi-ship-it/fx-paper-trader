#!/usr/bin/env python3
"""fx_econmom_v1: economic momentum (Dahlquist & Hasseltoft 2020) after the paper's
sample (PREREGISTRATION.md).

  python research_econmom.py --check    # data coverage only, no returns
  python research_econmom.py            # the pre-registered test -> site/research/econmom.json

Offline (synthetic data):
  python research_econmom.py --csv USDJPY.csv --pairs-dir pairs/ --kei-csv kei.csv --now ...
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

from fxpaper import carry as CY
from fxpaper import data as D
from fxpaper import econmom as EM
from fxpaper import replicate as RP
from fxpaper.strategy import Params
from research import load_pairs, r, synthetic_rates
from research_replicate import daily_summary, git, weekly, window

ROOT = Path(__file__).resolve().parent

# pre-registered (PREREGISTRATION.md, fx_econmom_v1)
EVAL_START = "2017-04-01"
IN_SAMPLE = ("2008-01-01", "2017-03-31")
COST_BPS = 1.0
MIN_SHARPE = 0.30
ALPHA = 0.10
NAME = "経済モメンタム（Dahlquist & Hasseltoft 2020）"


def synthetic_kei(seed: int = 11, end: str = "2026-09") -> pd.DataFrame:
    """KEI-like long frame: monthly everywhere except AUD/NZD (quarterly)."""
    rng = np.random.default_rng(seed)
    rows = []
    for ccy, areas in EM.AREAS.items():
        area = areas[0]
        freq = "Q" if ccy in ("AUD", "NZD") else "M"
        months = pd.period_range("1995-01", end, freq="M")
        for comp, (m, u, a, j, t) in EM.COMPONENTS.items():
            g = 0.002 if comp != "unemp" else 0.0
            x = np.exp(np.cumsum(rng.normal(g, 0.01, len(months))))
            x = x * (6.0 if comp == "unemp" else 100.0)
            for p, v in zip(months, x):
                if freq == "Q":
                    if p.month % 3:
                        continue
                    per = f"{p.year}-Q{p.month // 3}"
                else:
                    per = p.strftime("%Y-%m")
                rows.append(("KEI", area, freq, m, u, a, j, t, per, float(v)))
    return pd.DataFrame(rows, columns=["source", "area", "freq", "measure", "unit", "activity", "adj", "transf", "period", "value"])


def coverage(selected: dict) -> list[dict]:
    out = []
    for ccy in CY.CCYS:
        for comp in EM.COMPONENTS:
            hit = selected.get((ccy, comp))
            if hit:
                s = hit["s"]
                out.append({"ccy": ccy, "comp": comp, "source": hit["source"], "area": hit["area"], "freq": hit["freq"],
                            "first": s.index[0], "last": s.index[-1], "n": int(len(s)), "current": bool(hit["current"])})
            else:
                out.append({"ccy": ccy, "comp": comp, "source": None, "area": None, "freq": None, "first": None, "last": None, "n": 0, "current": False})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "econmom.json"))
    ap.add_argument("--csv")
    ap.add_argument("--pairs-dir")
    ap.add_argument("--kei-csv")
    ap.add_argument("--now")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    offline = bool(a.pairs_dir)

    cfg = json.loads(Path(a.config).read_text())
    base = Params.from_config(cfg)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)
    raw, tz = D.load_csv(a.csv) if a.csv else D.fetch_daily(cfg["symbol"], cfg["data_start"])
    usdjpy, _ = D.split_complete(raw, tz, now)

    # ---- data
    frames, missing = load_pairs(a, cfg, now, usdjpy)
    px = CY.currency_prices(frames)
    rates = synthetic_rates(px.index) if offline else CY.fetch_policy_rates("2003-01-01")
    rates = rates.reindex(px.index.union(rates.index)).sort_index().ffill().reindex(px.index)
    if a.kei_csv:
        long = pd.read_csv(a.kei_csv, dtype={"period": str})
    else:
        long = synthetic_kei() if offline else EM.fetch_all("1995-01")
    if "source" not in long:
        long.insert(0, "source", "KEI")
    end = px.index[-1]
    sig_pos = EM.signal_positions(px.index)
    sig_months = [px.index[p][:7] for p in sig_pos]
    now_month = sig_months[-1]
    selected = EM.select_series(long, now_month)
    cov = coverage(selected)
    months = pd.period_range(pd.Period(sig_months[0], "M") - 61, pd.Period(now_month, "M"), freq="M").strftime("%Y-%m")
    pan = EM.panels(selected, months)

    print(f"[econmom] pairs {list(frames)} (missing {missing}); currency prices {px.index[0]}..{end}")
    first_rates = rates.dropna().index[0] if rates.notna().all(axis=1).any() else None
    print(f"[econmom] policy rates complete from {first_rates}")
    print(f"[econmom] OECD rows {len(long)} ({long['source'].value_counts().to_dict()}); areas {sorted(long['area'].unique())}")
    combos = long.groupby(["source", "area", "freq", "measure", "unit", "activity", "adj", "transf"]).size()
    print(f"[econmom] series available: {len(combos)}")
    for k, v in combos.items():
        print(f"   {'.'.join(k)}: {v}")
    print(f"[econmom] selected series (KEI M, KEI Q, CPI18 M, CPI18 Q; must start by {EM.NEED_FROM}; lag M{EM.LAG['M']}/Q{EM.LAG['Q']}):")
    for c in cov:
        print(f"   {c['ccy']} {c['comp']:7s} {c['source'] or '-':5s} {c['area'] or '-':5s} {c['freq'] or '-'} {c['first']}..{c['last']} n={c['n']}{'' if c['current'] else '  (ENDED)' if c['n'] else ''}")
    ev = [m for m in sig_months if m >= EVAL_START[:7]]
    print(f"[econmom] signals {len(sig_months)} ({sig_months[0]}..{sig_months[-1]}); in evaluation {len(ev)} ({ev[0] if ev else None}..{ev[-1] if ev else None})")
    for ix in EM.INDICES:
        for h in (1, 12, 60):
            tr = EM.index_trend(pan, ix, h).reindex(sig_months)
            n_ok = tr.notna().sum(axis=1)
            evn = n_ok[[m for m in sig_months if m >= EVAL_START[:7]]]
            print(f"   {ix:9s} h={h:2d}: currencies with a trend at first eval signal {int(evn.iloc[0]) if len(evn) else None}, "
                  f"min in eval {int(evn.min()) if len(evn) else None}, latest {int(n_ok.iloc[-1])}")
    evm = [m for m in months if m >= EVAL_START[:7]]
    for comp in EM.COMPONENTS:
        n_ok = pan[comp].loc[evm].notna().sum(axis=1)
        low = n_ok[n_ok < 8]
        print(f"   {comp:7s}: currencies with a value in eval months min {int(n_ok.min())}; months below 8: {len(low)}"
              f"{' (' + low.index[0] + '..' + low.index[-1] + ')' if len(low) else ''}")
    latest = {}
    for comp in EM.COMPONENTS:
        row = pan[comp].loc[now_month]
        latest[comp] = int(row.notna().sum())
    print(f"[econmom] currencies with a value at {now_month} by component: {latest}")
    if a.check:
        print(f"[econmom] check only ({time.time() - t0:.1f}s): no returns computed")
        return 0

    # ---- strategy
    sw, labels = EM.sub_weights(pan, sig_months)
    is_act = np.array([ix == "activity" for ix, _ in labels])
    books = {
        "all": EM.combine(px, sig_pos, sw),
        "activity": EM.combine(px, sig_pos, sw, is_act),
        "inflation": EM.combine(px, sig_pos, sw, ~is_act),
    }
    first = px.index[0]
    net, gross, sims = {}, {}, {}
    for k, w in books.items():
        sims[k] = CY.simulate(px, rates, w, first, COST_BPS, base.swap_markup / 2, base.initial_capital)
        net[k] = sims[k]["ret"]
        gross[k] = CY.simulate(px, rates, w, first, 0.0, 0.0, base.initial_capital)["ret"]

    x = window(net["all"], EVAL_START)
    t, p = RP.t_stat(x)
    res = {**daily_summary(x), "t": t, "p": p, "gross_sharpe": daily_summary(window(gross["all"], EVAL_START)).get("sharpe")}
    crit = [
        {"label": f"コスト控除後のシャープ ≥ {MIN_SHARPE}", "pass": res.get("sharpe") is not None and res["sharpe"] >= MIN_SHARPE},
        {"label": "前半・後半とも平均リターン > 0", "pass": bool(res.get("mean_h1") is not None and res["mean_h1"] > 0 and res.get("mean_h2") is not None and res["mean_h2"] > 0)},
        {"label": f"片側 t 検定の p ≤ {ALPHA}", "pass": p is not None and p <= ALPHA},
    ]
    res["criteria"] = crit
    res["pass"] = all(c["pass"] for c in crit)
    res["name"] = NAME

    wv = sims["all"]["weights"]
    wv = wv[wv.index >= EVAL_START]
    carry = CY.run_carry(px, rates, first, k=3, freq="M", mode="neutral", cost_bps=COST_BPS, markup=base.swap_markup / 2)["ret"]
    ref = {
        "activity": {k: v for k, v in daily_summary(window(net["activity"], EVAL_START)).items() if k in ("sharpe", "ann_return", "ann_vol")},
        "inflation": {k: v for k, v in daily_summary(window(net["inflation"], EVAL_START)).items() if k in ("sharpe", "ann_return", "ann_vol")},
        "in_sample": {"period": list(IN_SAMPLE), **{k: v for k, v in daily_summary(window(net["all"], *IN_SAMPLE)).items() if k in ("sharpe", "n_days", "ann_return")}},
        "turnover_per_year": sims["all"]["turnover_per_year"],
        "avg_gross_exposure": float(wv.abs().sum(axis=1).mean() / 2) if len(wv) else None,
        "corr_carry": float(pd.concat([x, window(carry, EVAL_START)], axis=1).corr().iloc[0, 1]),
    }
    lw = books["all"].iloc[-1] if len(books["all"]) else None

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "offline": offline,
        "eval_start": EVAL_START,
        "end": end,
        "costs": {"cost_bps": COST_BPS, "markup_per_pair": base.swap_markup},
        "coverage": cov,
        "result": {k: (r(v) if isinstance(v, float) else v) for k, v in res.items()},
        "reference": {k: ({kk: (r(vv) if isinstance(vv, float) else vv) for kk, vv in v.items()} if isinstance(v, dict) else (r(v) if isinstance(v, float) else v)) for k, v in ref.items()},
        "latest_weights": {"date": books["all"].index[-1], **{c: r(float(v), 3) for c, v in lw.items()}} if lw is not None else None,
        "equity": {k: weekly(window(net[k], EVAL_START)) for k in books},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[econmom] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    print(f"   {NAME}: sharpe {r(res.get('sharpe'))} (gross {r(res.get('gross_sharpe'))}), t {r(t, 2)}, p {r(p)} -> {'PASS' if res['pass'] else 'FAIL'}")
    for c in crit:
        print(f"      [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    print(f"   reference {out['reference']}")
    print(f"[econmom] {'PASS' if res['pass'] else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
