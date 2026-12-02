#!/usr/bin/env python3
"""Forward paper run of etf_blend_v2 (PREREGISTRATION.md v2).

Append-only: month-end A weights are recorded when decided and never
recomputed; daily NAVs are appended for dates after the last processed one.

  python paper_etf.py                       # real data, run after the US close
  python paper_etf.py --offline --now 2027-02-15T23:00:00Z
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from fxpaper import rates as RT
from fxpaper import tsmom as TS
from fxpaper import validate as V

ROOT = Path(__file__).resolve().parent
START = "2026-12-02"          # pre-registered: NAV = 1 at this US close
FIRST_SIGNAL = "2026-11-30"   # pre-registered: weights in force at the start
A_SHARE = 0.20
SIXTY40 = {"SPY": 0.6, "IEF": 0.4}


def complete_dates(index: pd.Index, now: datetime) -> pd.Index:
    ny = now.astimezone(ZoneInfo("America/New_York"))
    today = ny.strftime("%Y-%m-%d")
    after_close = (ny.hour, ny.minute) >= (16, 30)
    return index[(index < today) | ((index == today) & after_close)]


def new_state() -> dict:
    return {
        "name": "etf_blend_v2",
        "start": START,
        "a_share": A_SHARE,
        "last_date": None,
        "signals": [],      # [{"date", "weights": {sym: w}}] — A sleeve, recorded once
        "applied": {},      # A weights currently applied
        "nav": [],          # [{"time", "blend", "sixty40", "a"}]
        "costs_a": 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=str(ROOT / "state" / "etf_paper.json"))
    ap.add_argument("--public", default=str(ROOT / "site" / "research" / "etf_paper.json"))
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)

    if a.offline:
        from research_etf import synthetic
        px, rf_ann = synthetic(end="2027-06-30")
        px = px[px.index <= now.strftime("%Y-%m-%d")]
    else:
        px = TS.fetch_prices(list(TS.UNIVERSE))
        usd = RT.fetch_usd_rate("2003-01-01")
        rf_ann = pd.Series(usd["usd"].to_numpy(), index=usd["date"].to_numpy())
    px = px.loc[complete_dates(px.index, now), [c for c in TS.UNIVERSE if c in px.columns]]
    rf_d = TS.daily_rf(rf_ann, px.index)
    rets = px.pct_change(fill_method=None)

    path = Path(a.state)
    st = json.loads(path.read_text()) if path.exists() else new_state()

    # guard: abort before appending anything if the new rows look wrong
    missing_syms = [c for c in TS.UNIVERSE if c not in px.columns]
    if len(missing_syms) > 2:
        raise V.DataError(f"ETF: {len(missing_syms)} symbols missing {missing_syms}")
    warns = V.check_panel(px, "ETF", since=st["last_date"] or START, hard_ret=0.40, warn_ret=0.15)
    if not a.offline:
        V.check_rate(float(rf_ann.iloc[-1]), "USD 3M rate (^IRX)")
        if RT.LAST_SOURCE["usd"] != "yahoo":
            warns.append(f"USD 3M rate: {RT.LAST_SOURCE['usd']}")
        alt = {k: v for k, v in TS.SOURCES.items() if v != "yahoo"}
        if alt:
            warns.append(f"ETF: Yahoo unavailable for {sorted(alt)}, used Stooq (dividends may be missing)")
    if missing_syms:
        warns.append(f"ETF: missing {missing_syms}")
    V.write_alerts(warns, "ETF paper (paper_etf.py)")

    # month-end A decisions: record each one once, only when the month is over
    # (a later trading day exists), never re-derive old ones
    tw = TS.weights_path(px, rf_d, "A")
    known = {x["date"] for x in st["signals"]}
    last_row = px.index[-1]
    ny_month = now.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m")
    for d, w in tw.iterrows():
        month_over = d < last_row or d[:7] < ny_month
        if d < FIRST_SIGNAL or d in known or not month_over:
            continue
        st["signals"].append({"date": d, "weights": {k: round(float(v), 6) for k, v in w.items() if abs(v) > 1e-9}})
        print(f"[etf-paper] recorded A signal {d}")
    st["signals"].sort(key=lambda x: x["date"])

    def weights_for(day: str) -> dict:
        prev = [x for x in st["signals"] if x["date"] < day]
        return prev[-1]["weights"] if prev else {}

    days = [d for d in px.index if d >= START and (st["last_date"] is None or d > st["last_date"])]
    for d in days:
        if not st["nav"]:
            if d != START and st["last_date"] is None and d > START:
                print(f"[etf-paper] warning: start date {START} missing in data; starting at {d}")
            st["nav"].append({"time": d, "blend": 1.0, "sixty40": 1.0, "a": 1.0})
            st["last_date"] = d
            st["applied"] = weights_for(d)
            continue
        w = weights_for(d)
        r = rets.loc[d]
        rf = float(rf_d.loc[d])
        turnover = sum(abs(w.get(k, 0.0) - st["applied"].get(k, 0.0)) for k in set(w) | set(st["applied"]))
        cost = turnover * TS.COST_BPS / 1e4
        gap = (pd.Timestamp(d) - pd.Timestamp(st["last_date"])).days
        borrow = sum(-v for v in w.values() if v < 0) * TS.BORROW * gap / 365.0
        r_a = rf + sum(v * (float(r[k]) - rf) for k, v in w.items() if pd.notna(r.get(k))) - cost - borrow
        r_64 = sum(v * float(r[k]) for k, v in SIXTY40.items())
        r_bl = (1 - A_SHARE) * r_64 + A_SHARE * r_a
        prev = st["nav"][-1]
        st["nav"].append({
            "time": d,
            "blend": prev["blend"] * (1 + r_bl),
            "sixty40": prev["sixty40"] * (1 + r_64),
            "a": prev["a"] * (1 + r_a),
        })
        st["applied"] = w
        st["costs_a"] += cost
        st["last_date"] = d

    st["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    os.replace(tmp, path)

    # public summary for the dashboard
    nav = pd.DataFrame(st["nav"]).set_index("time") if st["nav"] else pd.DataFrame()
    summ = {}
    if len(nav) > 1:
        for k in ("blend", "sixty40", "a"):
            v = nav[k].to_numpy()
            peak = np.maximum.accumulate(v)
            summ[k] = {"ret": float(v[-1] - 1), "max_dd": float((v / peak - 1).min())}
    pub = {
        "name": st["name"], "start": st["start"], "a_share": A_SHARE, "last_date": st["last_date"],
        "updated_at": st["updated_at"], "days": max(len(st["nav"]) - 1, 0),
        "nav": [{k: (round(v, 6) if isinstance(v, float) else v) for k, v in x.items()} for x in st["nav"]],
        "summary": summ,
        "current_a": {"signal_date": (st["signals"][-1]["date"] if st["signals"] else None), "weights": weights_for("9999-12-31")},
        "next_review": ["2027-12-31", "2028-12-31"],
    }
    p2 = Path(a.public)
    p2.parent.mkdir(parents=True, exist_ok=True)
    p2.write_text(json.dumps(pub, ensure_ascii=False, separators=(",", ":")))
    print(f"[etf-paper] +{len(days)} day(s); last {st['last_date']}; nav {st['nav'][-1] if st['nav'] else None}; signals {[x['date'] for x in st['signals']]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
