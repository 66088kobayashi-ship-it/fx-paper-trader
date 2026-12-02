#!/usr/bin/env python3
"""v2-past: the v2 rules on unseen 1975-2006 proxy data (PREREGISTRATION.md).

  python research_past.py --check     # data coverage only, no performance
  python research_past.py             # the pre-registered test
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

from fxpaper import pastdata as PD
from fxpaper import tsmom as TS

ROOT = Path(__file__).resolve().parent
MAIN = ("1975-01-01", PD.END)
A_SHARE = 0.20
CRISES = [
    ("金利上昇（1977〜81）", "1977-01-01", "1981-09-30"),
    ("ブラックマンデー（1987/10）", "1987-10-01", "1987-10-31"),
    ("湾岸危機（1990）", "1990-07-16", "1990-10-11"),
    ("債券急落（1994）", "1994-02-01", "1994-11-30"),
    ("ITバブル崩壊（2000〜02）", "2000-03-24", "2002-10-09"),
]


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def rr(d):
    return {k: (r(v) if isinstance(v, float) else v) for k, v in d.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "past.json"))
    a = ap.parse_args()
    t0 = time.time()

    px, rf_ann, info = PD.build()
    rf_d = TS.daily_rf(rf_ann, px.index)
    hist = px.notna().cumsum()
    start_row = px.index[px.index >= MAIN[0]][0]
    eligible_start = [c for c in px.columns if hist.at[start_row, c] >= TS.MIN_HIST]
    print(f"[past] assets {list(px.columns)}; calendar {px.index[0]}..{px.index[-1]}")
    for k, v in info.items():
        print(f"[past]   {k}: {v}")
    print(f"[past] eligible at {start_row}: {len(eligible_start)} {eligible_start}")
    if a.check:
        # data sanity only: units, splices, extreme moves. No strategy or benchmark returns.
        probe = ["1975-01-02", "1981-09-30", "1998-12-31", "1999-01-04", "2006-12-29"]
        print("[past] rf (decimal) at probes: " + ", ".join(f"{d} {rf_ann.get(d, float('nan')):.4f}" for d in probe))
        for k in px.columns:
            s = px[k]
            vals = ", ".join(f"{d} {s.get(d, float('nan')):.5g}" for d in probe)
            dr = s.pct_change(fill_method=None)
            top = dr.abs().sort_values(ascending=False).head(3)
            print(f"[past]   {k}: {vals} | max|daily| " + ", ".join(f"{d} {dr[d]:+.3f}" for d in top.index))
        print("[past] --check: data coverage only, no performance computed")
        return 0

    valid = len(eligible_start) >= 8
    end = MAIN[1]
    main_idx = px.index[(px.index >= MAIN[0]) & (px.index <= end)]
    split = main_idx[len(main_idx) // 2]

    def ev(ret: pd.Series) -> dict:
        rf = rf_d.reindex(ret.index)
        m1, m2 = ret.index < split, ret.index >= split
        return {"main": rr(TS.stats(ret, rf)), "h1": rr(TS.stats(ret[m1], rf[m1])), "h2": rr(TS.stats(ret[m2], rf[m2]))}

    tw = TS.weights_path(px, rf_d, "A")
    simA = TS.simulate(px, rf_d, tw, MAIN[0], end)
    sim64 = TS.simulate(px, rf_d, TS.fixed_weights(px, {"SPX": 0.6, "UST10": 0.4}), MAIN[0], end)
    simSPX = TS.simulate(px, rf_d, TS.fixed_weights(px, {"SPX": 1.0}), MAIN[0], end)
    rA, r64 = simA["ret"], sim64["ret"]
    rBl = (1 - A_SHARE) * r64 + A_SHARE * rA
    res = {"v2": ev(rBl), "sixty40": ev(r64), "A": ev(rA), "spx": ev(simSPX["ret"])}

    def chk(name, value, op, thr):
        ok = value is not None and thr is not None and (value >= thr if op == ">=" else value > thr)
        return {"name": name, "value": value, "op": op, "threshold": thr, "ok": bool(ok)}

    b, s6 = res["v2"], res["sixty40"]
    checks = [
        chk("シャープ ≥ 60/40 + 0.05", b["main"]["sharpe"], ">=", r(s6["main"]["sharpe"] + 0.05)),
        chk("最大DD が 60/40 より3pt以上浅い", b["main"]["max_dd"], ">=", r(s6["main"]["max_dd"] + 0.03)),
        chk("前半シャープ ≥ 60/40", b["h1"]["sharpe"], ">=", s6["h1"]["sharpe"]),
        chk("後半シャープ ≥ 60/40", b["h2"]["sharpe"], ">=", s6["h2"]["sharpe"]),
    ]
    verdict = {"valid": valid, "pass": valid and all(c["ok"] for c in checks), "checks": checks}

    crises = []
    for label, s, e in CRISES:
        m = (rBl.index >= s) & (rBl.index <= e)
        if m.sum() < 5:
            continue
        cum = lambda x: float((1 + x[m]).prod() - 1)  # noqa: E731
        crises.append({"label": label, "start": s, "end": e, "v2": r(cum(rBl)), "sixty40": r(cum(r64)), "A": r(cum(rA)), "spx": r(cum(simSPX["ret"]))})

    leg = simA["leg"]
    cls = {}
    for k in px.columns:
        cls.setdefault(PD.ASSETS[k][1], 0.0)
        cls[PD.ASSETS[k][1]] += float(leg[k].sum())

    def weekly(ret):
        e = pd.Series((1 + ret).cumprod().to_numpy(), index=pd.to_datetime(ret.index)).resample("W-FRI").last().dropna()
        return [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)} for d, v in e.items()]

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "name": "v2-past",
        "periods": {"main": list(MAIN), "split": split},
        "assets": [{"key": k, "name": PD.ASSETS[k][0], "cls": PD.ASSETS[k][1], "first": px[k].first_valid_index()} for k in px.columns],
        "missing": [k for k in PD.ASSETS if k not in px.columns],
        "eligible_at_start": eligible_start,
        "data_info": info,
        "results": res,
        "verdict": verdict,
        "crises": crises,
        "class_contrib_A": {k: r(v) for k, v in cls.items()},
        "corr_A_6040": r(rA.corr(r64)),
        "avg_gross_A": r(simA["w"].abs().sum(axis=1).mean()),
        "equity": {"v2": weekly(rBl), "sixty40": weekly(r64), "A": weekly(rA)},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)
    print(f"[past] valid {valid}; verdict {'PASS' if verdict['pass'] else 'FAIL'}: {[(c['name'], c['value'], c['threshold'], c['ok']) for c in checks]}")
    for k, v in res.items():
        print(f"[past] {k}: main sharpe {v['main']['sharpe']} cagr {v['main']['cagr']} dd {v['main']['max_dd']} | h1 {v['h1']['sharpe']} h2 {v['h2']['sharpe']}")
    print(f"[past] crises {crises}")
    print(f"[past] A class contrib {out['class_contrib_A']}; corr(A,60/40) {out['corr_A_6040']}; gross {out['avg_gross_A']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
