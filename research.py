#!/usr/bin/env python3
"""Robustness research for fx_mom_v1.

  1. Swap impact and long/short breakdown of the current rules
  2. Long-only variant vs USD/JPY buy & hold (with and without swap)
  3. Parameter sweep: SMA x ATR multiple x breakout lookback x side
     with Sharpe in the first and second half of the sample (overfitting check)

Writes site/research/research.json (committed by the research workflow).

  python research.py                                   # real data (yfinance)
  python research.py --csv data.csv --usd-rate 0.03    # offline
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
import time
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from fxpaper import carry as CY
from fxpaper import data as D
from fxpaper import rates as RT
from fxpaper.metrics import curve_stats
from fxpaper.strategy import Params, new_state, prepare, run

ROOT = Path(__file__).resolve().parent

# (yfinance symbols to try, display name, quote currency, pip, typical retail spread in pips)
PAIRS = [
    (["USDJPY=X", "JPY=X"], "USD/JPY", "JPY", 0.01, 0.3),
    (["EURJPY=X"], "EUR/JPY", "JPY", 0.01, 0.5),
    (["EURUSD=X"], "EUR/USD", "USD", 0.0001, 0.3),
    (["GBPUSD=X"], "GBP/USD", "USD", 0.0001, 0.8),
    (["AUDUSD=X"], "AUD/USD", "USD", 0.0001, 0.5),
    (["NZDUSD=X"], "NZD/USD", "USD", 0.0001, 1.0),
    (["CAD=X", "USDCAD=X"], "USD/CAD", "CAD", 0.0001, 1.0),
    (["CHF=X", "USDCHF=X"], "USD/CHF", "CHF", 0.0001, 1.0),
]

GRID = {
    "sma_period": [100, 150, 200, 250],
    "atr_mult": [2.0, 2.5, 3.0, 3.5, 4.0],
    "breakout_lookback": [0, 10, 20, 40, 55],
    "side": ["both", "long"],
}


def r(x, n=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def sharpe(rets: np.ndarray, ppy: float) -> float | None:
    if len(rets) < 20:
        return None
    sd = rets.std(ddof=1)
    return float(rets.mean() / sd * math.sqrt(ppy)) if sd > 0 else None


def curve_summary(values: list[float], dates: list[str], initial: float, split: str) -> dict:
    eq = np.asarray(values, dtype=float)
    out = curve_stats(eq, dates, initial)
    series = np.concatenate([[initial], eq])
    rets = np.diff(series) / series[:-1]
    years = max((date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days, 1) / 365.25
    ppy = len(eq) / years
    d = np.asarray(dates)
    out["sharpe_h1"] = sharpe(rets[d < split], ppy)
    out["sharpe_h2"] = sharpe(rets[d >= split], ppy)
    out["return"] = float(eq[-1] / initial - 1)
    return out


def evaluate(prepared: pd.DataFrame, p: Params, start: str, split: str) -> dict:
    seg = prepared[prepared["date"] >= start]
    s = run(seg, p, new_state(p, start=start))
    vals = [e["value"] for e in s["equity"]]
    dates = [e["time"] for e in s["equity"]]
    out = curve_summary(vals, dates, p.initial_capital, split)
    tr = s["trades"]
    pnl = np.array([t["pnl"] for t in tr]) if tr else np.array([])
    out["n_trades"] = len(tr)
    out["win_rate"] = float((pnl > 0).mean()) if len(pnl) else None
    loss = -pnl[pnl <= 0].sum() if len(pnl) else 0
    out["pf"] = float(pnl[pnl > 0].sum() / loss) if loss > 0 else None
    out["swap"] = float(sum(t["swap"] for t in tr) + (s["position"]["swap"] if s["position"] else 0.0))
    out["exposure"] = s["bars_in_pos"] / s["bars"] if s["bars"] else 0.0
    out["_state"] = s
    return out


def buy_and_hold(df: pd.DataFrame, start: str, initial: float, p: Params, with_swap: bool, split: str) -> dict:
    """1x long USD/JPY from the first open, swap accrued like the engine."""
    seg = df[df["date"] >= start].reset_index(drop=True)
    half = p.spread_pips * p.pip / 2
    entry = seg["open"].iloc[0] + half
    units = initial / entry
    swap = 0.0
    vals = []
    prev = None
    for row in seg.itertuples():
        if with_swap and prev is not None:
            days = (date.fromisoformat(row.date) - date.fromisoformat(prev.date)).days
            swap += units * prev.close * (prev.carry - p.swap_markup) * days / 365.0
        vals.append(initial + units * (row.close - half - entry) + swap)
        prev = row
    out = curve_summary(vals, list(seg["date"]), initial, split)
    out.update(n_trades=1, win_rate=None, pf=None, swap=swap, exposure=1.0)
    return out


def side_breakdown(trades: list[dict]) -> dict:
    out = {}
    for side in ("long", "short"):
        tt = [t for t in trades if t["dir"] == side]
        out[side] = {
            "n": len(tt),
            "win_rate": r(np.mean([t["pnl"] > 0 for t in tt])) if tt else None,
            "pnl": r(sum(t["pnl"] for t in tt), 0),
            "price_pnl": r(sum(t["pnl"] - t["swap"] for t in tt), 0),
            "swap": r(sum(t["swap"] for t in tt), 0),
            "avg_r": r(np.mean([t["r"] for t in tt]), 3) if tt else None,
        }
    return out


def clean(d: dict) -> dict:
    return {k: (r(v) if isinstance(v, float) else v) for k, v in d.items() if not k.startswith("_")}


def sweep_summary(rows: list[dict], is_current) -> dict:
    sh = np.array([x["sharpe"] if x["sharpe"] is not None else np.nan for x in rows])
    h1 = np.array([x["sharpe_h1"] if x["sharpe_h1"] is not None else np.nan for x in rows])
    h2 = np.array([x["sharpe_h2"] if x["sharpe_h2"] is not None else np.nan for x in rows])
    ok = ~np.isnan(h1) & ~np.isnan(h2)
    rank_corr = float(pd.Series(h1[ok]).rank().corr(pd.Series(h2[ok]).rank())) if ok.sum() > 5 else None
    cur_row = next((x for x in rows if is_current(x)), None)
    order = sorted(rows, key=lambda x: -(x["sharpe"] if x["sharpe"] is not None else -9))
    return {
        "n": len(rows),
        "pct_sharpe_pos": r(np.nanmean(sh > 0)),
        "median_sharpe": r(np.nanmedian(sh)),
        "pct_both_halves_pos": r(np.mean((h1 > 0) & (h2 > 0))),
        "rank_corr_halves": r(rank_corr),
        "current_rank": (order.index(cur_row) + 1) if cur_row else None,
        "best": order[0],
        "top": order[:5],
    }


def asof(dates: np.ndarray, src_dates: np.ndarray, src_vals: np.ndarray) -> np.ndarray:
    idx = np.searchsorted(src_dates, dates, side="right") - 1
    out = src_vals[np.clip(idx, 0, None)].astype(float)
    out[idx < 0] = np.nan
    return out


def load_pairs(a, cfg, now, usdjpy: pd.DataFrame) -> tuple[dict, list]:
    """Return {name: df with qjpy} for every pair that could be loaded."""
    frames, missing = {}, []
    for syms, name, quote, pip, spread in PAIRS:
        if name == "USD/JPY":
            df = usdjpy[["date", "open", "high", "low", "close"]].copy()
        else:
            df = None
            for sym in syms:
                try:
                    if a.pairs_dir:
                        raw, tz = D.load_csv(str(Path(a.pairs_dir) / (name.replace("/", "") + ".csv")))
                    else:
                        raw, tz = D.fetch_daily(sym, cfg["data_start"], retries=2)
                    df, _ = D.split_complete(raw, tz, now)
                    break
                except Exception as e:
                    print(f"[portfolio] {sym}: {e!r}")
            if df is None or len(df) < 600:
                missing.append(name)
                continue
        frames[name] = {"df": df, "quote": quote, "pip": pip, "spread": spread}

    uj = usdjpy[["date", "close"]]
    ujd, ujv = uj["date"].to_numpy(), uj["close"].to_numpy()
    for name, f in frames.items():
        d = f["df"]["date"].to_numpy()
        if f["quote"] == "JPY":
            q = np.ones(len(d))
        elif f["quote"] == "USD":
            q = asof(d, ujd, ujv)
        else:  # USD/xxx pair: xxx->JPY = USDJPY / USDxxx
            q = asof(d, ujd, ujv) / f["df"]["close"].to_numpy()
        f["df"] = f["df"].assign(qjpy=q).dropna(subset=["qjpy"]).reset_index(drop=True)
    return frames, missing


def portfolio(frames: dict, base: Params, start: str, split: str, cache: dict, combo: dict | None = None) -> dict:
    """Run every pair with the same rules on its own JPY sub-account (risk_per_trade each);
    the portfolio P&L is the sum of the sub-account P&Ls."""
    pnl_by_pair, per_pair, n_trades = {}, [], 0
    for name, f in frames.items():
        p = replace(base, pip=f["pip"], spread_pips=f["spread"], swap=False, **(combo or {}))
        key = (name, p.sma_period, p.atr_period, p.breakout_lookback)
        if key not in cache:
            cache[key] = prepare(f["df"], p)
        res = evaluate(cache[key], p, start, split)
        st = res.pop("_state")
        pnl_by_pair[name] = pd.Series({e["time"]: e["value"] - p.initial_capital for e in st["equity"]})
        n_trades += res["n_trades"]
        per_pair.append({"name": name, **clean(res), "pnl": r(st["equity"][-1]["value"] - p.initial_capital, 0)})
    pnl = pd.DataFrame(pnl_by_pair).sort_index().ffill().fillna(0.0)
    eq = base.initial_capital + pnl.sum(axis=1)
    out = curve_summary(list(eq.values), list(eq.index), base.initial_capital, split)
    out["n_trades"] = n_trades
    out["_equity"] = eq
    out["_pairs"] = per_pair
    out["_daily_corr"] = float(np.nanmean(np.where(np.eye(pnl.shape[1]) == 1, np.nan, pnl.diff().corr().to_numpy()))) if pnl.shape[1] > 1 else None
    return out


CARRY_GRID = {"k": [1, 2, 3], "freq": ["W", "M", "Q"], "mom": [0, 63, 126, 252], "mode": ["neutral", "jpy"]}
CARRY_BASE = {"k": 3, "freq": "M", "mom": 0, "mode": "neutral"}
CARRY_START = "2005-01-01"  # includes the 2008 carry crash
CARRY_COST_BPS = 1.0


def synthetic_rates(index: pd.Index, seed: int = 3) -> pd.DataFrame:
    """Offline stand-in for BIS policy rates: step functions per currency."""
    rng = np.random.default_rng(seed)
    out = {}
    for i, c in enumerate(CY.CCYS):
        lvl = {"JPY": 0.001, "CHF": 0.005, "EUR": 0.015, "USD": 0.025, "GBP": 0.025, "CAD": 0.025, "AUD": 0.04, "NZD": 0.045}[c]
        steps = np.repeat(rng.normal(0, 0.0025, len(index) // 60 + 1), 60)[: len(index)]
        out[c] = np.clip(lvl + np.cumsum(steps) * 0.3, -0.0075, 0.08)
    return pd.DataFrame(out, index=index)


def _periodic(eq: pd.Series, capital: float, rule: str) -> pd.Series:
    e = pd.Series(eq.values, index=pd.to_datetime(eq.index))
    last = e.resample(rule).last().dropna()
    return last / last.shift(1).fillna(capital) - 1.0


def carry_section(frames: dict, base: Params, offline: bool) -> dict:
    px = CY.currency_prices(frames)
    rates = synthetic_rates(px.index) if offline else CY.fetch_policy_rates("2003-01-01")
    rates = rates.reindex(px.index.union(rates.index)).sort_index().ffill().reindex(px.index)
    first_ok = rates.dropna().index[0]
    start = max(CARRY_START, (pd.Timestamp(px.index[0]) + pd.Timedelta(days=380)).strftime("%Y-%m-%d"), first_ok)
    dates = px.index[px.index >= start]
    split = dates[len(dates) // 2]
    cap = base.initial_capital

    def ev(cfg: dict) -> dict:
        res = CY.run_carry(px, rates, start, cost_bps=CARRY_COST_BPS, markup=base.swap_markup, capital=cap, **cfg)
        eq = res["equity"]
        out = curve_summary(list(eq.values), list(eq.index), cap, split)
        mret = _periodic(eq, cap, "ME")
        out.update(worst_month=float(mret.min()), avg_carry=res["avg_carry"], turnover=res["turnover_per_year"])
        out["_res"] = res
        return out

    rows = []
    for k, freq, mom, mode in itertools.product(*CARRY_GRID.values()):
        x = ev({"k": k, "freq": freq, "mom": mom, "mode": mode})
        rows.append({"k": k, "freq": freq, "mom": mom, "mode": mode, **clean(x)})
    cur = ev(CARRY_BASE)
    res = cur.pop("_res")

    # benchmark: equal-weight long the 7 foreign currencies vs JPY (= short JPY basket)
    mask = CY.signal_days(px.index, "M")
    bw = pd.DataFrame([{c: (0.0 if c == "JPY" else 1 / 7) for c in CY.CCYS}] * int(mask.sum()), index=px.index[mask])
    bres = CY.simulate(px, rates, bw, start, CARRY_COST_BPS, base.swap_markup, cap)
    beq = bres["equity"]
    bench = curve_summary(list(beq.values), list(beq.index), cap, split)
    bench["worst_month"] = float(_periodic(beq, cap, "ME").min())

    yc, yb = _periodic(res["equity"], cap, "YE"), _periodic(beq, cap, "YE")
    yearly = [{"year": int(d.year), "ret": r(v), "bench": r(yb.get(d))} for d, v in yc.items()]

    def weekly(eq: pd.Series) -> list:
        e = pd.Series(eq.values, index=pd.to_datetime(eq.index)).resample("W-FRI").last().dropna()
        return [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v))} for d, v in e.items()]

    last_t = res["targets"].dropna().iloc[-1]
    holdings = {
        "as_of": res["targets"].dropna().index[-1],
        "long": [c for c in CY.CCYS if last_t[c] > 0],
        "short": [c for c in CY.CCYS if last_t[c] < 0],
    }
    def is_cur(x):
        return all(x[k] == v for k, v in CARRY_BASE.items())

    out = {
        "period": {"start": start, "end": dates[-1], "split": split},
        "base": CARRY_BASE,
        "cost_bps": CARRY_COST_BPS,
        "rates_latest": {c: r(rates[c].iloc[-1]) for c in CY.CCYS},
        "rates_source": "synthetic (offline)" if offline else "BIS WS_CBPOL",
        "current": clean(cur),
        "decomp": {"spot": r(res["spot"]), "carry": r(res["carry"]), "costs": r(res["costs"])},
        "bench": clean(bench),
        "equity": weekly(res["equity"]),
        "bench_equity": weekly(beq),
        "yearly": yearly,
        "holdings": holdings,
        "grid": {"axes": CARRY_GRID, "rows": rows},
        "summary": sweep_summary(rows, is_cur),
    }
    c, sm = out["current"], out["summary"]
    print(f"[carry] {start}..{dates[-1]} split {split}; base sharpe {c['sharpe']} (h1 {c['sharpe_h1']}, h2 {c['sharpe_h2']}), dd {c['max_dd']}, worst month {c['worst_month']}, cagr {c['cagr']}")
    print(f"[carry] decomposition spot {out['decomp']['spot']} carry {out['decomp']['carry']} costs {out['decomp']['costs']}; bench sharpe {out['bench']['sharpe']} dd {out['bench']['max_dd']}")
    print(f"[carry] sweep: sharpe>0 {sm['pct_sharpe_pos']}, median {sm['median_sharpe']}, both halves>0 {sm['pct_both_halves_pos']}, rank corr {sm['rank_corr_halves']}, base rank {sm['current_rank']}/{sm['n']}")
    print(f"[carry] holdings {holdings}; rates {out['rates_latest']}")
    print("[carry] yearly " + " ".join(f"{y['year']}:{y['ret']:+.3f}" for y in yearly))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "research" / "research.json"))
    ap.add_argument("--csv")
    ap.add_argument("--usd-rate", type=float)
    ap.add_argument("--now")
    ap.add_argument("--pairs-dir", help="offline: directory with <PAIR>.csv for the portfolio (e.g. EURUSD.csv)")
    ap.add_argument("--skip-portfolio", action="store_true")
    a = ap.parse_args()
    t0 = time.time()

    cfg = json.loads(Path(a.config).read_text())
    base = Params.from_config(cfg)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
    raw, tz = D.load_csv(a.csv) if a.csv else D.fetch_daily(cfg["symbol"], cfg["data_start"])
    df, _ = D.split_complete(raw, tz, now)
    usd = a.usd_rate if a.usd_rate is not None else (0.03 if a.csv else RT.fetch_usd_rate(cfg["data_start"]))
    df = RT.attach_carry(df, usd)

    start = cfg["backtest_start"]
    dates = df.loc[df["date"] >= start, "date"]
    split = dates.iloc[len(dates) // 2]
    print(f"[research] {start}..{dates.iloc[-1]} ({len(dates)} bars), split at {split}")

    cache: dict[tuple, pd.DataFrame] = {}

    def prep(p: Params) -> pd.DataFrame:
        key = (p.sma_period, p.atr_period, p.breakout_lookback)
        if key not in cache:
            cache[key] = prepare(df, p)
        return cache[key]

    # ---- 1/2: variants
    variants = []
    cur = evaluate(prep(base), base, start, split)
    specs = [
        ("current_noswap", "現行ルール（スワップなし）", replace(base, swap=False)),
        ("current", "現行ルール（スワップあり）", None),
        ("long_only", "買いのみ（スワップあり）", replace(base, allow_short=False)),
    ]
    for key, label, p in specs:
        res = cur if p is None else evaluate(prep(p), p, start, split)
        variants.append({"key": key, "label": label, **clean(res)})
    for key, label, ws in (("bh", "USD/JPY 買い持ち 1倍（スワップあり）", True), ("bh_noswap", "USD/JPY 買い持ち 1倍（スワップなし）", False)):
        variants.append({"key": key, "label": label, **clean(buy_and_hold(df, start, base.initial_capital, base, ws, split))})

    # ---- 3: sweep
    rows = []
    combos = list(itertools.product(*GRID.values()))
    for sma, mult, lb, side in combos:
        p = replace(base, sma_period=sma, atr_mult=mult, breakout_lookback=lb, allow_short=(side == "both"))
        res = evaluate(prep(p), p, start, split)
        rows.append({"sma": sma, "atr_mult": mult, "lookback": lb, "side": side, **clean(res)})
    print(f"[research] {len(rows)} combos in {time.time() - t0:.1f}s")

    cur_side = "both" if base.allow_short else "long"

    def is_current(x, side=cur_side):
        return x["sma"] == base.sma_period and x["atr_mult"] == base.atr_mult and x["lookback"] == base.breakout_lookback and x["side"] == side

    summary = {
        **sweep_summary(rows, is_current),
        "by_side": {
            s: {"median_sharpe": r(np.nanmedian([x["sharpe"] for x in rows if x["side"] == s and x["sharpe"] is not None])),
                "pct_sharpe_pos": r(np.mean([(x["sharpe"] or 0) > 0 for x in rows if x["side"] == s]))}
            for s in GRID["side"]
        },
    }

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period": {"start": start, "end": dates.iloc[-1], "split": split, "bars": len(dates)},
        "base": asdict(base),
        "rates": {
            "usd_now": r(df["usd"].iloc[-1]),
            "jpy_now": r(df["jpy"].iloc[-1]),
            "carry_now": r(df["carry"].iloc[-1]),
            "carry_avg": r(df.loc[df["date"] >= start, "carry"].mean()),
        },
        "variants": variants,
        "sides": side_breakdown(cur["_state"]["trades"]),
        "grid": {"axes": {"sma": GRID["sma_period"], "atr_mult": GRID["atr_mult"], "lookback": GRID["breakout_lookback"], "side": GRID["side"]}, "rows": rows},
        "summary": summary,
    }

    # ---- 4: multi-pair portfolio (price only; swap not modelled across currencies)
    if not a.skip_portfolio:
        frames, missing = load_pairs(a, cfg, now, df)
        pcache: dict = {}
        cur_pf = portfolio(frames, base, start, split, pcache)
        prows = []
        for sma, mult, lb in itertools.product(GRID["sma_period"], GRID["atr_mult"], GRID["breakout_lookback"]):
            res = portfolio(frames, base, start, split, pcache, {"sma_period": sma, "atr_mult": mult, "breakout_lookback": lb, "allow_short": True})
            prows.append({"sma": sma, "atr_mult": mult, "lookback": lb, "side": "both", **clean(res)})
        eq = cur_pf["_equity"]
        bh = []
        for name, f in frames.items():
            c = f["df"].loc[f["df"]["date"] >= start, "close"].to_numpy()
            rets = np.diff(c) / c[:-1]
            bh.append(r(sharpe(rets, 260.0)))
        pairs_out = [{**pp, "bh_sharpe": b, "bars": int((frames[pp["name"]]["df"]["date"] >= start).sum())} for pp, b in zip(cur_pf["_pairs"], bh)]
        out["portfolio"] = {
            "pairs": pairs_out,
            "missing": missing,
            "current": clean({k: v for k, v in cur_pf.items()}),
            "avg_pair_corr": r(cur_pf["_daily_corr"]),
            "equity": [{"time": t, "value": round(float(v))} for t, v in eq.items()],
            "grid": {"axes": {"sma": GRID["sma_period"], "atr_mult": GRID["atr_mult"], "lookback": GRID["breakout_lookback"], "side": ["both"]}, "rows": prows},
            "summary": sweep_summary(prows, lambda x: is_current(x, "both")),
        }
        pc = out["portfolio"]["current"]
        ps = out["portfolio"]["summary"]
        print(f"[portfolio] {len(frames)} pairs (missing {missing}); current sharpe {pc['sharpe']} (h1 {pc['sharpe_h1']}, h2 {pc['sharpe_h2']}), dd {pc['max_dd']}, trades {pc['n_trades']}, avg corr {out['portfolio']['avg_pair_corr']}")
        for pp in pairs_out:
            print(f"   {pp['name']}: sharpe {pp['sharpe']}  bh {pp['bh_sharpe']}  trades {pp['n_trades']}  pnl {pp['pnl']}")
        print(f"   sweep: sharpe>0 {ps['pct_sharpe_pos']}, median {ps['median_sharpe']}, both halves>0 {ps['pct_both_halves_pos']}, rank corr {ps['rank_corr_halves']}, current rank {ps['current_rank']}/{ps['n']}")

        # ---- 5: cross-sectional carry
        try:
            out["carry"] = carry_section(frames, base, offline=bool(a.pairs_dir))
        except Exception as e:
            print(f"[carry] FAILED: {e!r}")
            out["carry_error"] = str(e)[:500]

    out["runtime_s"] = round(time.time() - t0, 1)
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)
    print(f"[research] wrote {path} ({path.stat().st_size / 1024:.0f} KB)")
    for v in variants:
        print(f"  {v['label']:<28} sharpe {v['sharpe']}  cagr {v['cagr']}  dd {v['max_dd']}  n {v['n_trades']}")
    print(f"  sweep: sharpe>0 {summary['pct_sharpe_pos']}, median {summary['median_sharpe']}, both halves>0 {summary['pct_both_halves_pos']}, rank corr {summary['rank_corr_halves']}, current rank {summary['current_rank']}/{len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
