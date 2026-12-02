#!/usr/bin/env python3
"""Run the pre-registered etf_tsmom_v1 test (PREREGISTRATION.md) and write site/research/etf.json.

  python research_etf.py               # real data (yfinance)
  python research_etf.py --offline     # synthetic data, for testing the code only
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

from fxpaper import rates as RT
from fxpaper import tsmom as TS

ROOT = Path(__file__).resolve().parent
MAIN = ("2007-01-01", "2023-12-31")
HOLDOUT_START = "2024-01-01"
BLEND_A = 0.20  # v2 pre-registered: 80% 60/40 + 20% A


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)


def rr(d: dict) -> dict:
    return {k: (r(v) if isinstance(v, float) else v) for k, v in d.items()}


def synthetic(seed: int = 5, end: str = "2026-12-01") -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2003-01-01", end)
    vols = {"株式": 0.18, "債券": 0.07, "商品": 0.25, "通貨": 0.08, "不動産": 0.22}
    first = {"EMB": "2007-12-19", "UUP": "2007-02-20", "FXY": "2007-02-13", "FXA": "2006-06-26", "DBA": "2007-01-05",
             "DBC": "2006-02-06", "USO": "2006-04-10", "SLV": "2006-04-28", "FXE": "2005-12-12", "GLD": "2004-11-18", "VNQ": "2004-09-29"}
    cols = {}
    for s, c in TS.UNIVERSE.items():
        v = vols[c] / np.sqrt(252)
        drift = np.repeat(rng.normal(0.0002, 0.0006, len(idx) // 150 + 1), 150)[: len(idx)]
        p = 100 * np.exp(np.cumsum(drift + rng.normal(0, v, len(idx))))
        ser = pd.Series(p, index=idx.strftime("%Y-%m-%d"))
        if s in first:
            ser[ser.index < first[s]] = np.nan
        cols[s] = ser
    rf = pd.Series(0.02, index=idx.strftime("%Y-%m-%d"))
    return pd.DataFrame(cols), rf


def git_commit_of(path: str) -> str | None:
    try:
        return subprocess.check_output(["git", "log", "-1", "--format=%h %ad", "--date=iso", "--", path], cwd=ROOT, text=True).strip() or None
    except Exception:
        return None


def weekly(ret: pd.Series) -> list:
    eq = (1 + ret).cumprod()
    e = pd.Series(eq.to_numpy(), index=pd.to_datetime(ret.index)).resample("W-FRI").last().dropna()
    return [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)} for d, v in e.items()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "etf.json"))
    a = ap.parse_args()
    t0 = time.time()

    if a.offline:
        px, rf_ann = synthetic()
    else:
        px = TS.fetch_prices(list(TS.UNIVERSE))
        usd = RT.fetch_usd_rate("2003-01-01")
        rf_ann = pd.Series(usd["usd"].to_numpy(), index=usd["date"].to_numpy())
    px = px[[c for c in TS.UNIVERSE if c in px.columns]]
    rf_d = TS.daily_rf(rf_ann, px.index)
    end = px.index[-1]
    spy = px["SPY"].pct_change(fill_method=None)
    print(f"[etf] {px.shape[1]} ETFs, {px.index[0]}..{end}; missing {[s for s in TS.UNIVERSE if s not in px.columns]}")

    main_idx = px.index[(px.index >= MAIN[0]) & (px.index <= MAIN[1])]
    split = main_idx[len(main_idx) // 2]

    def evaluate(targets: pd.DataFrame | None = None, cost=TS.COST_BPS, ret_override: pd.Series | None = None) -> dict:
        if ret_override is not None:
            ret = ret_override
            rf = rf_d.reindex(ret.index)
            full = {"ret": ret, "rf": rf}
        else:
            full = TS.simulate(px, rf_d, targets, MAIN[0], end, cost_bps=cost)
            ret, rf = full["ret"], full["rf"]
        m = (ret.index <= MAIN[1])
        h1 = m & (ret.index < split)
        h2 = m & (ret.index >= split)
        ho = ret.index >= HOLDOUT_START
        out = {
            "main": rr(TS.stats(ret[m], rf[m], spy)),
            "h1": rr(TS.stats(ret[h1], rf[h1], spy)),
            "h2": rr(TS.stats(ret[h2], rf[h2], spy)),
            "holdout": rr(TS.stats(ret[ho], rf[ho], spy)),
            "_full": full,
        }
        return out

    res = {}
    rets = {}
    for mode in ("A", "B"):
        tw = TS.weights_path(px, rf_d, mode)
        ev = evaluate(tw)
        full = ev.pop("_full")
        rets[mode] = full["ret"]
        m = full["ret"].index <= MAIN[1]
        leg = full["leg"][m]
        cls_contrib = {c: r(leg[[s for s in px.columns if TS.UNIVERSE[s] == c]].sum(axis=1).sum()) for c in TS.CLASSES}
        w = full["w"]
        latest = tw.iloc[-1]
        ev.update(
            equity=weekly(full["ret"]),
            class_contrib=cls_contrib,
            avg_gross=r(w[m].abs().sum(axis=1).mean()),
            avg_net=r(w[m].sum(axis=1).mean()),
            cost_total=r(full["cost"]),
            latest={"as_of": tw.index[-1], "weights": {s: r(v, 3) for s, v in latest.items() if abs(v) > 1e-6}},
        )
        res[mode] = ev

    benches = {}
    for key, spec in (("spy", {"SPY": 1.0}), ("sixty40", {"SPY": 0.6, "IEF": 0.4}), ("ew", "ew")):
        ev = evaluate(TS.fixed_weights(px, spec))
        full = ev.pop("_full")
        rets[key] = full["ret"]
        ev["equity"] = weekly(full["ret"])
        benches[key] = ev

    # ---- v2: 80% 60/40 + 20% A (pre-registered after v1; main period already seen)
    def blend(x: float) -> pd.Series:
        return (1 - x) * rets["sixty40"] + x * rets["A"]

    bl = evaluate(ret_override=blend(BLEND_A))
    bl.pop("_full")
    bl["equity"] = weekly(blend(BLEND_A))
    s6 = benches["sixty40"]

    # ---- pre-registered verdict (main period)
    A, B, b6040 = res["A"]["main"], res["B"]["main"], benches["sixty40"]["main"]

    def chk(name, value, op, thr):
        ok = value is not None and thr is not None and (value >= thr if op == ">=" else value > thr)
        return {"name": name, "value": value, "op": op, "threshold": thr, "ok": bool(ok)}

    va = [
        chk("シャープ（主期間）", A["sharpe"], ">=", 0.40),
        chk("シャープ（前半）", res["A"]["h1"]["sharpe"], ">=", 0.20),
        chk("シャープ（後半）", res["A"]["h2"]["sharpe"], ">=", 0.20),
        chk("最大DD", A["max_dd"], ">", -0.25),
    ]
    vb = [
        chk("シャープ ≥ 60/40", B["sharpe"], ">=", b6040["sharpe"]),
        chk("最大DD が 60/40 より浅い", B["max_dd"], ">", b6040["max_dd"]),
    ]
    vh = {m: chk("最終確認期間のシャープ", res[m]["holdout"]["sharpe"], ">=", -0.5) for m in ("A", "B")}
    verdict = {
        "A": {"pass": all(c["ok"] for c in va), "checks": va, "holdout": vh["A"]},
        "B": {"pass": all(c["ok"] for c in vb), "checks": vb, "holdout": vh["B"]},
    }
    sp = lambda d: d["sharpe"]  # noqa: E731
    v2c = [
        chk("シャープ ≥ 60/40 + 0.05", sp(bl["main"]), ">=", r(sp(s6["main"]) + 0.05)),
        chk("最大DD が 60/40 より3pt以上浅い", bl["main"]["max_dd"], ">=", r(s6["main"]["max_dd"] + 0.03)),
        chk("前半シャープ ≥ 60/40", sp(bl["h1"]), ">=", sp(s6["h1"])),
        chk("後半シャープ ≥ 60/40", sp(bl["h2"]), ">=", sp(s6["h2"])),
    ]
    verdict["v2"] = {
        "pass": all(c["ok"] for c in v2c),
        "checks": v2c,
        "holdout": chk("最終確認期間 ≥ 60/40 − 0.10", sp(bl["holdout"]), ">=", r(sp(s6["holdout"]) - 0.10)),
    }
    blend_posthoc = []
    for x in (0.1, 0.2, 0.3, 0.5):
        e2 = evaluate(ret_override=blend(x))
        blend_posthoc.append({"a_share": x, "main": e2["main"]["sharpe"], "dd": e2["main"]["max_dd"], "h1": e2["h1"]["sharpe"], "h2": e2["h2"]["sharpe"], "holdout": e2["holdout"]["sharpe"]})
    a_6040_corr = r(rets["A"].corr(rets["sixty40"]))

    # ---- post-hoc robustness (not used for the verdict)
    rob = {"lookback": [], "cost2x": {}, "leave_out": []}
    for lb in (63, 126, 189, 252):
        row = {"months": lb // 21}
        for mode in ("A", "B"):
            ev = evaluate(TS.weights_path(px, rf_d, mode, lookback=lb))
            row[mode] = ev["main"]["sharpe"]
            row[mode + "_h1"], row[mode + "_h2"] = ev["h1"]["sharpe"], ev["h2"]["sharpe"]
        rob["lookback"].append(row)
    for mode in ("A", "B"):
        rob["cost2x"][mode] = evaluate(TS.weights_path(px, rf_d, mode), cost=TS.COST_BPS * 2)["main"]["sharpe"]
    for c in TS.CLASSES:
        ex = tuple(s for s in px.columns if TS.UNIVERSE[s] == c)
        rob["leave_out"].append({"class": c, "A": evaluate(TS.weights_path(px, rf_d, "A", exclude=ex))["main"]["sharpe"]})

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "name": "etf_tsmom_v1",
        "prereg": git_commit_of("PREREGISTRATION.md"),
        "offline": a.offline,
        "universe": [{"sym": s, "cls": TS.UNIVERSE[s], "first": px[s].first_valid_index()} for s in px.columns],
        "periods": {"main": list(MAIN), "split": split, "holdout": [HOLDOUT_START, end]},
        "results": res,
        "bench": benches,
        "verdict": verdict,
        "robustness": rob,
        "blend": {"a_share": BLEND_A, "result": bl, "posthoc": blend_posthoc, "corr_a_6040": a_6040_corr},
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[etf] wrote {path} ({path.stat().st_size / 1024:.0f} KB) in {out['runtime_s']}s; prereg {out['prereg']}")
    for k in ("A", "B"):
        x = res[k]
        print(f"[etf] {k}: main sharpe {x['main']['sharpe']} cagr {x['main']['cagr']} dd {x['main']['max_dd']} corr {x['main'].get('corr_spy')} | h1 {x['h1']['sharpe']} h2 {x['h2']['sharpe']} | holdout {x['holdout']['sharpe']} | gross {x['avg_gross']} net {x['avg_net']}")
        print(f"[etf]    classes {x['class_contrib']}; verdict {'PASS' if verdict[k]['pass'] else 'FAIL'} {[(c['name'], c['value'], c['ok']) for c in verdict[k]['checks']]}; holdout ok {verdict[k]['holdout']['ok']}")
    for k, b in benches.items():
        print(f"[etf] bench {k}: main sharpe {b['main']['sharpe']} cagr {b['main']['cagr']} dd {b['main']['max_dd']} | holdout {b['holdout']['sharpe']}")
    print(f"[etf] robustness {json.dumps(rob, ensure_ascii=False)}")
    print(f"[etf] v2 blend: main {bl['main']['sharpe']} dd {bl['main']['max_dd']} h1 {bl['h1']['sharpe']} h2 {bl['h2']['sharpe']} holdout {bl['holdout']['sharpe']} | 60/40 main {s6['main']['sharpe']} dd {s6['main']['max_dd']} h1 {s6['h1']['sharpe']} h2 {s6['h2']['sharpe']} holdout {s6['holdout']['sharpe']} | corr(A,60/40) {a_6040_corr}")
    print(f"[etf] v2 verdict {'PASS' if verdict['v2']['pass'] else 'FAIL'} {[(c['name'], c['value'], c['threshold'], c['ok']) for c in v2c]}; holdout {verdict['v2']['holdout']}")
    print(f"[etf] v2 post-hoc {blend_posthoc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
