#!/usr/bin/env python3
"""fx_econmom_rt_v1: fx_econmom_v1 with the activity indicators as they were published
at each month-end (OECD revisions database), to see whether the v1 pass relied on
revised data (PREREGISTRATION.md).

  python research_econmom_rt.py --check    # data coverage only, no returns
  python research_econmom_rt.py            # the pre-registered run -> site/research/econmom_rt.json

Offline (synthetic data): --csv USDJPY.csv --pairs-dir pairs/ --now ...
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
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
from research_econmom import ALPHA, COST_BPS, EVAL_START, IN_SAMPLE, MIN_SHARPE, synthetic_kei
from research_replicate import daily_summary, git, weekly, window

ROOT = Path(__file__).resolve().parent
NAME = "経済モメンタム・当時の公表値（fx_econmom_rt_v1）"


def synthetic_rev(long: pd.DataFrame, first: str = "200601", last: str = "202609", keep: int = 72, seed: int = 5, noise: float = 0.003) -> pd.DataFrame:
    """Editions of the synthetic activity series: each edition holds the last `keep`
    months up to the month before it, the newest 6 values revised by a small error."""
    rng = np.random.default_rng(seed)
    eds = pd.period_range(pd.Period(f"{first[:4]}-{first[4:]}", "M"), pd.Period(f"{last[:4]}-{last[4:]}", "M"), freq="M")
    rows = []
    for ccy, areas in EM.AREAS.items():
        for comp, (m, u, acts) in EM.REV_COMPONENTS.items():
            spec = EM.COMPONENTS[comp]
            freq = "Q" if ccy in ("AUD", "NZD") else "M"
            s = EM.series_of(long, areas[0], freq, spec, "KEI")
            if s.empty:
                continue
            per = pd.PeriodIndex(s.index, freq="M")
            vals = s.to_numpy()
            for e in eds:
                sel = (per <= e - 1) & (per >= e - keep)
                if not sel.any():
                    continue
                v = vals[sel].copy()
                v[-6:] *= 1 + rng.normal(0, noise, min(6, len(v)))
                labels = [f"{p.year}-Q{p.month // 3}" if freq == "Q" else p.strftime("%Y-%m") for p in per[sel]]
                ed = e.strftime("%Y%m")
                rows += [(ed, areas[0], freq, m, u, acts[0], lab, float(x)) for lab, x in zip(labels, v)]
    return pd.DataFrame(rows, columns=["edition", "area", "freq", "measure", "unit", "activity", "period", "value"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "econmom_rt.json"))
    ap.add_argument("--csv")
    ap.add_argument("--pairs-dir")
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
    long = synthetic_kei() if offline else EM.fetch_all("1995-01")
    rev = synthetic_rev(long) if offline else EM.fetch_revisions("200601")
    end = px.index[-1]
    sig_pos = EM.signal_positions(px.index)
    sig_months = [px.index[p][:7] for p in sig_pos]
    selected = EM.select_series(long, sig_months[-1])
    months = pd.period_range(pd.Period(sig_months[0], "M") - 61, pd.Period(sig_months[-1], "M"), freq="M").strftime("%Y-%m")
    pan = EM.panels(selected, months)
    act_rt, info = EM.rt_activity(rev, sig_months)

    ev = [m for m in sig_months if m >= EVAL_START[:7]]
    eds = sorted(rev["edition"].unique())
    print(f"[econmom-rt] pairs {list(frames)} (missing {missing}); currency prices {px.index[0]}..{end}")
    print(f"[econmom-rt] revisions rows {len(rev)}; editions {eds[0]}..{eds[-1]} ({len(eds)}); areas {sorted(rev['area'].unique())}")
    print(f"[econmom-rt] signals {len(sig_months)}; in evaluation {len(ev)} ({ev[0]}..{ev[-1]})")
    late = [m for m in ev if info.get(m, {}).get("edition", "") != m.replace("-", "")]
    print(f"[econmom-rt] evaluation months without their own edition (latest earlier edition used): {late}")
    for comp in EM.INDICES["activity"]:
        for ccy in CY.CCYS:
            labs = Counter(info[m]["used"].get(f"{ccy}/{comp}", "none") for m in ev if m in info)
            print(f"   {ccy} {comp:6s}: {dict(labs.most_common())}")
    k = {m: i for i, m in enumerate(sig_months)}
    for h in (1, 12, 60):
        n_ok = np.isfinite(act_rt[[k[m] for m in ev], h - 1, :]).sum(axis=1)
        v1 = EM.index_trend(pan, "activity", h).reindex(ev).notna().sum(axis=1).to_numpy()
        print(f"   activity h={h:2d}: currencies with a real-time trend in eval min {n_ok.min()} / first {n_ok[0]} / latest {n_ok[-1]}"
              f" (latest-vintage v1: min {v1.min()})")
    if a.check:
        print(f"[econmom-rt] check only ({time.time() - t0:.1f}s): no returns computed")
        return 0

    # ---- strategy: real-time activity + inflation as in v1; v1 recomputed for comparison
    sw_rt, labels = EM.sub_weights(pan, sig_months, override={"activity": act_rt})
    sw_v1, _ = EM.sub_weights(pan, sig_months)
    is_act = np.array([ix == "activity" for ix, _ in labels])
    books = {
        "all": EM.combine(px, sig_pos, sw_rt),
        "activity": EM.combine(px, sig_pos, sw_rt, is_act),
        "v1": EM.combine(px, sig_pos, sw_v1),
        "v1_activity": EM.combine(px, sig_pos, sw_v1, is_act),
    }
    first = px.index[0]
    net = {k: CY.simulate(px, rates, w, first, COST_BPS, base.swap_markup / 2, base.initial_capital)["ret"] for k, w in books.items()}
    gross = CY.simulate(px, rates, books["all"], first, 0.0, 0.0, base.initial_capital)["ret"]

    x = window(net["all"], EVAL_START)
    t, p = RP.t_stat(x)
    res = {**daily_summary(x), "t": t, "p": p, "gross_sharpe": daily_summary(window(gross, EVAL_START)).get("sharpe")}
    crit = [
        {"label": f"コスト控除後のシャープ ≥ {MIN_SHARPE}", "pass": res.get("sharpe") is not None and res["sharpe"] >= MIN_SHARPE},
        {"label": "前半・後半とも平均リターン > 0", "pass": bool(res.get("mean_h1") is not None and res["mean_h1"] > 0 and res.get("mean_h2") is not None and res["mean_h2"] > 0)},
        {"label": f"片側 t 検定の p ≤ {ALPHA}", "pass": p is not None and p <= ALPHA},
    ]
    res["criteria"] = crit
    res["pass"] = all(c["pass"] for c in crit)
    res["name"] = NAME

    sh = lambda k: daily_summary(window(net[k], EVAL_START)).get("sharpe")  # noqa: E731
    wa, wb = books["all"], books["v1"]
    common = wa.index.intersection(wb.index)
    common = common[common >= EVAL_START]
    ref = {
        "v1_sharpe": sh("v1"),
        "activity_sharpe": sh("activity"),
        "v1_activity_sharpe": sh("v1_activity"),
        "corr_v1": float(pd.concat([x, window(net["v1"], EVAL_START)], axis=1).corr().iloc[0, 1]),
        "weight_diff": float((wa.loc[common] - wb.loc[common]).abs().sum(axis=1).mean() / 2) if len(common) else None,
        "in_sample": {"period": list(IN_SAMPLE), "sharpe": daily_summary(window(net["all"], *IN_SAMPLE)).get("sharpe")},
        "editions": [eds[0], eds[-1]],
    }
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "offline": offline,
        "eval_start": EVAL_START,
        "end": end,
        "result": {k: (r(v) if isinstance(v, float) else v) for k, v in res.items()},
        "reference": {k: ({kk: (r(vv) if isinstance(vv, float) else vv) for kk, vv in v.items()} if isinstance(v, dict) else (r(v) if isinstance(v, float) else v)) for k, v in ref.items()},
        "equity": {k: weekly(window(net[k], EVAL_START)) for k in ("all", "v1")},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[econmom-rt] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    print(f"   {NAME}: sharpe {r(res.get('sharpe'))} (gross {r(res.get('gross_sharpe'))}), t {r(t, 2)}, p {r(p)} -> {'PASS' if res['pass'] else 'FAIL'}")
    for c in crit:
        print(f"      [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    print(f"   reference {out['reference']}")
    print(f"[econmom-rt] {'PASS' if res['pass'] else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
