#!/usr/bin/env python3
"""fx_replicate_v1: four published FX predictors, rules unchanged, after each
paper's sample (PREREGISTRATION.md).

  python research_replicate.py --check    # data coverage and counts only, no returns
  python research_replicate.py            # the pre-registered test -> site/research/replicate.json

Offline (synthetic data):
  python research_replicate.py --csv USDJPY.csv --pairs-dir pairs/ --hourly-csv h.csv --reer-csv reer.csv --now ...
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import carry as CY
from fxpaper import data as D
from fxpaper import replicate as RP
from fxpaper.strategy import Params
from research import load_pairs, r, synthetic_rates

ROOT = Path(__file__).resolve().parent

# pre-registered (PREREGISTRATION.md, fx_replicate_v1)
EVAL_START = "2012-01-01"
COST_BPS = 1.0
MIN_SHARPE = 0.30
ALPHA = 0.10
GOTOBI_ENTRY_JST, GOTOBI_EXIT_JST = 4, 10
IN_SAMPLE = {"H1": ("2007-01-01", "2010-06-30"), "H3": ("2000-01-01", "2011-07-31")}
NAMES = {
    "H1": "ドルキャリー（Lustig ほか 2014）",
    "H2": "FOMC発表日のドル売り（Mueller ほか 2017）",
    "H3": "通貨バリュー（Asness ほか 2013）",
    "H4": "ゴトー日の仲値（秋山ほか 2021）",
}


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip() or None
    except Exception:
        return None


def ppy_of(index) -> float:
    d = pd.to_datetime(pd.Index(index))
    years = max((d[-1] - d[0]).days, 1) / 365.25
    return len(d) / years


def window(s: pd.Series, a: str, b: str | None = None) -> pd.Series:
    idx = pd.Index(s.index).astype(str)
    m = idx >= a
    if b:
        m &= idx <= b
    return s[m]


def daily_summary(ret: pd.Series) -> dict:
    """Stats of a daily net return series (already restricted to the window)."""
    if len(ret) < 20:
        return {"n_days": len(ret)}
    ppy = ppy_of(ret.index)
    mid = len(ret) // 2
    eq = (1 + ret).cumprod()
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq.to_numpy()]))
    dd = float((np.concatenate([[1.0], eq.to_numpy()]) / peak - 1).min())
    years = len(ret) / ppy
    return {
        "start": str(ret.index[0]), "end": str(ret.index[-1]), "n_days": len(ret),
        "sharpe": RP.sharpe(ret, ppy),
        "sharpe_h1": RP.sharpe(ret.iloc[:mid], ppy), "sharpe_h2": RP.sharpe(ret.iloc[mid:], ppy),
        "mean_h1": float(ret.iloc[:mid].mean()), "mean_h2": float(ret.iloc[mid:].mean()),
        "ann_return": float(eq.iloc[-1] ** (1 / years) - 1) if years > 0 and eq.iloc[-1] > 0 else None,
        "ann_vol": float(ret.std(ddof=1) * np.sqrt(ppy)),
        "max_dd": dd,
    }


def weekly(ret: pd.Series) -> list[dict]:
    eq = (1 + ret).cumprod()
    e = pd.Series(eq.to_numpy(), index=pd.to_datetime(eq.index)).resample("W-FRI").last().dropna()
    return [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)} for d, v in e.items()]


def synthetic_reer(seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    months = pd.period_range("1994-01", "2026-10", freq="M").strftime("%Y-%m")
    x = np.exp(np.cumsum(rng.normal(0, 0.015, (len(months), len(CY.CCYS))), axis=0) * 0.8) * 100
    return pd.DataFrame(x, index=months, columns=CY.CCYS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "replicate.json"))
    ap.add_argument("--csv")
    ap.add_argument("--pairs-dir")
    ap.add_argument("--hourly-csv")
    ap.add_argument("--reer-csv")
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
    reer = RP.monthly(pd.read_csv(a.reer_csv, index_col=0) if a.reer_csv else (synthetic_reer() if offline else RP.fetch_reer("1994-01")))
    fomc_all = RP.fomc_dates()
    end = px.index[-1]
    fomc = [d for d in fomc_all if EVAL_START <= d <= end]

    if a.hourly_csv:
        hourly = pd.read_csv(a.hourly_csv, index_col=0)
        hourly.index = pd.to_datetime(hourly.index, utc=True)
    else:
        hourly = RP.fetch_hourly(cfg["symbol"])
    hourly = hourly[hourly.index + pd.Timedelta(hours=1) <= pd.Timestamp(now)]  # completed bars only
    h_start = hourly.index[0].tz_convert("Asia/Tokyo").date()
    h_end = hourly.index[-1].tz_convert("Asia/Tokyo").date()
    gdays = RP.gotobi_dates(h_start, h_end)
    hol = RP.jp_bank_holidays(range(h_start.year - 1, h_end.year + 2))
    bdays = [d.date() for d in pd.date_range(h_start, h_end) if RP.jp_business_day(d.date(), hol)]
    others = [d for d in bdays if d not in set(gdays)]
    g = RP.fix_window(hourly, gdays, GOTOBI_ENTRY_JST, GOTOBI_EXIT_JST)
    o = RP.fix_window(hourly, others, GOTOBI_ENTRY_JST, GOTOBI_EXIT_JST)

    print(f"[replicate] pairs {list(frames)} (missing {missing}); currency prices {px.index[0]}..{end}")
    first_rates = rates.dropna().index[0] if rates.notna().all(axis=1).any() else None
    print(f"[replicate] policy rates complete from {first_rates}; latest {dict((c, r(rates[c].iloc[-1])) for c in CY.CCYS)}")
    rv = reer.dropna()
    print(f"[replicate] REER complete {rv.index[0] if len(rv) else None}..{rv.index[-1] if len(rv) else None}; gaps {int(reer.isna().any(axis=1).sum())} months; latest {dict((c, r(reer[c].dropna().iloc[-1], 1)) for c in CY.CCYS)}")
    by_year = {k: int(v) for k, v in pd.Series([d[:4] for d in fomc]).value_counts().sort_index().items()}
    not_in = [d for d in fomc if d not in set(px.index)]
    print(f"[replicate] FOMC {len(fomc)} days in {EVAL_START}..{end}: {by_year}; not a price date: {not_in}")
    mins = pd.Series(hourly.index.minute).value_counts().to_dict()
    print(f"[replicate] hourly {hourly.index[0]}..{hourly.index[-1]} ({len(hourly)} bars, minute-of-bar {mins}); JST {h_start}..{h_end}")
    print(f"[replicate] gotobi {len(gdays)} days, tradable {len(g)}; other business days {len(others)}, tradable {len(o)}")
    if len(g):
        print(f"[replicate] gotobi entry hours (JST): {pd.Series(pd.to_datetime(g['entry_time']).dt.tz_convert('Asia/Tokyo').dt.hour).value_counts().sort_index().to_dict()}")
    if a.check:
        print(f"[replicate] check only ({time.time() - t0:.1f}s): no returns computed")
        return 0

    # ---- H1-H3: daily currency books
    mask = CY.signal_days(px.index, "M")
    first = px.index[0]
    books = {
        "H1": RP.dollar_carry_weights(rates, mask),
        "H2": RP.fomc_weights(px.index, fomc),
        "H3": RP.value_weights(reer, px.index, mask),
    }
    net, gross, results = {}, {}, {}
    for h, w in books.items():
        net[h] = CY.simulate(px, rates, w, first, COST_BPS, base.swap_markup / 2, base.initial_capital)["ret"]
        gross[h] = CY.simulate(px, rates, w, first, 0.0, 0.0, base.initial_capital)["ret"]

    for h in ("H1", "H3"):
        x = window(net[h], EVAL_START)
        t, p = RP.t_stat(x)
        results[h] = {**daily_summary(x), "t": t, "p": p, "gross_sharpe": daily_summary(window(gross[h], EVAL_START)).get("sharpe")}
        a_, b_ = IN_SAMPLE[h]
        results[h]["in_sample"] = {"period": [a_, b_], **{k: v for k, v in daily_summary(window(net[h], a_, b_)).items() if k in ("sharpe", "n_days", "ann_return")}}
        w = books[h]
        results[h]["share_long_foreign"] = float((w.loc[w.index >= EVAL_START, "USD"] < 0).mean()) if h == "H1" else None

    # H2: per-event net return = announcement day + exit cost on the next day
    x2 = window(net["H2"], EVAL_START)
    idx = list(x2.index)
    pos = {d: k for k, d in enumerate(idx)}
    ev = []
    for d in fomc:
        k = pos.get(d)
        if k is None:
            continue
        ev.append({"date": d, "ret": float(x2.iloc[k] + (x2.iloc[k + 1] if k + 1 < len(idx) else 0.0)),
                   "gross": float(window(gross["H2"], d, d).sum())})
    ev = pd.DataFrame(ev)
    t, p = RP.t_stat(ev["ret"])
    half = len(ev) // 2
    results["H2"] = {**daily_summary(x2), "t": t, "p": p, "n_events": len(ev),
                     "mean_event_bps": float(ev["ret"].mean() * 1e4), "mean_event_gross_bps": float(ev["gross"].mean() * 1e4),
                     "mean_h1": float(ev["ret"].iloc[:half].mean()), "mean_h2": float(ev["ret"].iloc[half:].mean()),
                     "gross_sharpe": daily_summary(window(gross["H2"], EVAL_START)).get("sharpe")}

    # ---- H4: gotobi on hourly USD/JPY
    pip, spread = base.pip, base.spread_pips
    g = g.assign(pips=(g["exit"] - g["entry"]) / pip - spread, ret=(g["exit"] - g["entry"] - spread * pip) / g["entry"],
                 gross=(g["exit"] - g["entry"]) / g["entry"])
    o = o.assign(pips=(o["exit"] - o["entry"]) / pip - spread)
    daily4 = pd.Series(0.0, index=[d.isoformat() for d in bdays])
    daily4_gross = daily4.copy()
    daily4.loc[g["day"]] = g["ret"].to_numpy()
    daily4_gross.loc[g["day"]] = g["gross"].to_numpy()
    t, p = RP.t_stat(g["ret"])
    half = len(g) // 2
    s4 = daily_summary(daily4)
    results["H4"] = {**s4, "t": t, "p": p, "n_events": len(g),
                     "mean_event_pips": float(g["pips"].mean()) if len(g) else None,
                     "mean_h1": float(g["ret"].iloc[:half].mean()) if half else None,
                     "mean_h2": float(g["ret"].iloc[half:].mean()) if half else None,
                     "win_rate": float((g["pips"] > 0).mean()) if len(g) else None,
                     "other_days_mean_pips": float(o["pips"].mean()) if len(o) else None,
                     "other_days_n": len(o),
                     "gross_sharpe": daily_summary(daily4_gross).get("sharpe")}

    # ---- pre-registered decision
    adj = RP.holm({h: results[h]["p"] for h in NAMES})
    for h in NAMES:
        x = results[h]
        x["p_holm"] = adj[h]
        crit = [
            {"label": f"コスト控除後のシャープ ≥ {MIN_SHARPE}", "pass": x.get("sharpe") is not None and x["sharpe"] >= MIN_SHARPE},
            {"label": "前半・後半とも平均リターン > 0", "pass": bool(x.get("mean_h1") is not None and x["mean_h1"] > 0 and x.get("mean_h2") is not None and x["mean_h2"] > 0)},
            {"label": f"Holm 補正後の p ≤ {ALPHA}", "pass": adj[h] is not None and adj[h] <= ALPHA},
        ]
        x["criteria"] = crit
        x["pass"] = all(c["pass"] for c in crit)
        x["name"] = NAMES[h]

    corr = pd.DataFrame({h: window(net[h], EVAL_START) for h in ("H1", "H2", "H3")}).corr()

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": git("log", "-1", "--format=%h %ad", "--date=iso", "--", "PREREGISTRATION.md"),
        "prereg_dirty": bool(git("status", "--porcelain", "--", "PREREGISTRATION.md")),
        "offline": offline,
        "eval_start": EVAL_START,
        "end": end,
        "costs": {"cost_bps": COST_BPS, "markup_per_pair": base.swap_markup, "gotobi_spread_pips": spread},
        "results": {h: {k: (r(v) if isinstance(v, float) else v) for k, v in x.items()} for h, x in results.items()},
        "any_pass": any(results[h]["pass"] for h in NAMES),
        "corr_daily": {h: {k: r(v, 3) for k, v in row.items()} for h, row in corr.to_dict().items()},
        "equity": {h: weekly(window(net[h], EVAL_START)) for h in ("H1", "H2", "H3")},
        "gotobi_trades": [{"day": d, "pips": r(v, 2)} for d, v in zip(g["day"], g["pips"])],
        "runtime_s": round(time.time() - t0, 1),
    }
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)

    print(f"[replicate] wrote {path} in {out['runtime_s']}s; prereg {out['prereg']}{' (UNCOMMITTED CHANGES)' if out['prereg_dirty'] else ''}")
    for h in NAMES:
        x = results[h]
        extra = ""
        if h == "H2":
            extra = f"  events {x['n_events']}, mean {r(x['mean_event_bps'], 2)}bp (gross {r(x['mean_event_gross_bps'], 2)}bp)"
        if h == "H4":
            extra = f"  events {x['n_events']}, mean {r(x['mean_event_pips'], 2)} pips, win {r(x['win_rate'], 3)}; other days {r(x['other_days_mean_pips'], 2)} pips (n {x['other_days_n']})"
        print(f"   {h} {x['name']}: sharpe {r(x.get('sharpe'))} (gross {r(x.get('gross_sharpe'))}), t {r(x['t'], 2)}, p {r(x['p'])}, holm {r(x['p_holm'])} -> {'PASS' if x['pass'] else 'FAIL'}{extra}")
        for c in x["criteria"]:
            print(f"      [{'OK' if c['pass'] else 'NG'}] {c['label']}")
    for h in ("H1", "H3"):
        print(f"   {h} in-sample overlap {results[h]['in_sample']}")
    print(f"[replicate] {'SOME PASS' if out['any_pass'] else 'ALL FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
