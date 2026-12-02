#!/usr/bin/env python3
"""Forward paper record of gotobi_short_v1 (PREREGISTRATION.md).

On gotobi days: sell USD/JPY at the open of the first hourly bar at/after 04:00 JST
and buy back at 10:00 JST (close of the 09:00 JST bar). Other Japanese business days
are recorded the same way as a reference only (not part of the strategy).

Append-only: each business day from START is recorded once, after 10:30 JST, and
existing records are never rewritten. A day whose bars are still missing after
MISSING_AFTER_DAYS days is recorded as missing (excluded from the results).

  python paper_gotobi.py
  python paper_gotobi.py --hourly-csv h.csv --now 2026-12-10T03:00:00Z --state /tmp/s.json --public /tmp/p.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from fxpaper import replicate as RP
from fxpaper.validate import DataError

ROOT = Path(__file__).resolve().parent
JST = ZoneInfo("Asia/Tokyo")

# pre-registered (PREREGISTRATION.md, gotobi_short_v1)
NAME = "gotobi_short_v1"
START = "2026-12-04"
PARAMS = {"symbol": "USDJPY=X", "side": "short", "entry_jst": 4, "exit_jst": 10, "spread_pips": 0.3, "pip": 0.01}
REVIEWS = ["2027-12-31", "2028-12-31", "2029-12-31"]
SETTLE = timedelta(minutes=30)          # record a day after 10:30 JST
MISSING_AFTER_DAYS = 3
PLAUSIBLE = (50.0, 400.0)               # USD/JPY level sanity range
MAX_MOVE = 0.05                         # entry -> exit move above this = bad tick
YEN_PER_PIP_10K = 100                   # 0.01 JPY x 10,000 units


def fingerprint() -> str:
    raw = json.dumps({"name": NAME, "start": START, **PARAMS}, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()[:12]


def new_state() -> dict:
    return {"name": NAME, "fingerprint": fingerprint(), "start": START, "params": PARAMS, "last_day": None, "days": []}


def business_days(a: date, b: date) -> list[date]:
    hol = RP.jp_bank_holidays(range(a.year - 1, b.year + 2))
    out, d = [], a
    while d <= b:
        if RP.jp_business_day(d, hol):
            out.append(d)
        d += timedelta(days=1)
    return out


def ready_at(d: date) -> datetime:
    return datetime.combine(d, time(PARAMS["exit_jst"]), JST) + SETTLE


def process(st: dict, hourly: pd.DataFrame, now: datetime) -> list[dict]:
    """Append every business day that can be recorded at `now`. Returns the new rows.
    Days are recorded strictly in order; a day still waiting for data stops the loop."""
    if st.get("fingerprint") != fingerprint():
        raise RuntimeError(f"state fingerprint {st.get('fingerprint')} != rules {fingerprint()}: the registered rules changed")
    start = date.fromisoformat(START)
    today = now.astimezone(JST).date()
    if today < start:
        return []
    gotobi = set(RP.gotobi_dates(start, today + timedelta(days=10)))
    last = date.fromisoformat(st["last_day"]) if st["last_day"] else None
    pip, spread = PARAMS["pip"], PARAMS["spread_pips"]
    added = []
    for d in business_days(start, today):
        if last is not None and d <= last:
            continue
        if now < ready_at(d):
            break
        w = RP.fix_window(hourly, [d], PARAMS["entry_jst"], PARAMS["exit_jst"])
        if w.empty:
            if now < ready_at(d) + timedelta(days=MISSING_AFTER_DAYS):
                break  # wait for the data
            row = {"day": d.isoformat(), "gotobi": d in gotobi, "missing": True}
        else:
            entry, exit_ = float(w["entry"].iloc[0]), float(w["exit"].iloc[0])
            lo, hi = PLAUSIBLE
            if not (lo <= entry <= hi and lo <= exit_ <= hi):
                raise DataError(f"gotobi: {d} prices {entry} -> {exit_} outside {PLAUSIBLE} (unit change?)")
            if abs(exit_ / entry - 1) > MAX_MOVE:
                raise DataError(f"gotobi: {d} move {exit_ / entry - 1:+.1%} in 6 hours (bad tick?)")
            gross = (entry - exit_) / pip  # short
            row = {"day": d.isoformat(), "gotobi": d in gotobi, "entry_time": w["entry_time"].iloc[0],
                   "entry": round(entry, 4), "exit": round(exit_, 4),
                   "gross_pips": round(gross, 2), "pips": round(gross - spread, 2)}
        st["days"].append(row)
        st["last_day"] = d.isoformat()
        last = d
        added.append(row)
    return added


def summarize(rows: list[dict]) -> dict:
    p = np.array([x["pips"] for x in rows], dtype=float)
    out = {"n": int(len(p))}
    if len(p):
        out.update(total_pips=round(float(p.sum()), 2), mean_pips=round(float(p.mean()), 3),
                   win_rate=round(float((p > 0).mean()), 4), yen_per_10k=round(float(p.sum()) * YEN_PER_PIP_10K))
    if len(p) >= 3 and p.std(ddof=1) > 0:
        t = float(p.mean() / p.std(ddof=1) * math.sqrt(len(p)))
        out.update(t=round(t, 3), p_one_sided=round(0.5 * math.erfc(t / math.sqrt(2)), 4))
    return out


def public(st: dict, now: datetime) -> dict:
    rows = [x for x in st["days"] if not x.get("missing")]
    g = [x for x in rows if x["gotobi"]]
    c = [x for x in rows if not x["gotobi"]]
    nxt_from = max(date.fromisoformat(START), (date.fromisoformat(st["last_day"]) + timedelta(days=1)) if st["last_day"] else date.fromisoformat(START))
    upcoming = RP.gotobi_dates(nxt_from, nxt_from + timedelta(days=40))
    cum, run = [], 0.0
    for x in g:
        run += x["pips"]
        cum.append({"time": x["day"], "value": round(run, 2)})
    return {
        "name": NAME, "start": START, "params": PARAMS, "last_day": st["last_day"],
        "updated_at": st.get("updated_at"),
        "gotobi": summarize(g), "other_days": summarize(c),
        "missing": [x["day"] for x in st["days"] if x.get("missing")],
        "trades": g, "cum_pips": cum,
        "next_gotobi": upcoming[0].isoformat() if upcoming else None,
        "reviews": REVIEWS,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=str(ROOT / "state" / "gotobi_paper.json"))
    ap.add_argument("--public", default=str(ROOT / "site" / "research" / "gotobi_paper.json"))
    ap.add_argument("--hourly-csv")
    ap.add_argument("--now")
    a = ap.parse_args()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)

    path = Path(a.state)
    p2 = Path(a.public)
    first_run = not (path.exists() and p2.exists())
    st = json.loads(path.read_text()) if path.exists() else new_state()
    added = []
    if now.astimezone(JST).date() >= date.fromisoformat(START):
        if a.hourly_csv:
            hourly = pd.read_csv(a.hourly_csv, index_col=0)
            hourly.index = pd.to_datetime(hourly.index, utc=True)
        else:
            hourly = RP.fetch_hourly(PARAMS["symbol"])
        hourly = hourly[hourly.index + pd.Timedelta(hours=1) <= pd.Timestamp(now)]  # completed bars only
        added = process(st, hourly, now)
    elif st.get("fingerprint") != fingerprint():
        raise RuntimeError("state fingerprint does not match the registered rules")

    pub = None
    if added or first_run:  # write only when something changed (no empty commits)
        st["updated_at"] = now.isoformat(timespec="seconds") if a.now else datetime.now(timezone.utc).isoformat(timespec="seconds")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
        pub = public(st, now)
        p2.parent.mkdir(parents=True, exist_ok=True)
        p2.write_text(json.dumps(pub, ensure_ascii=False, separators=(",", ":")))
    pub = pub or public(st, now)
    for x in added:
        tag = "gotobi" if x["gotobi"] else "other "
        print(f"[gotobi] {x['day']} {tag} " + ("missing" if x.get("missing") else f"{x['entry']} -> {x['exit']}  {x['pips']:+.2f} pips"))
    g = pub["gotobi"]
    print(f"[gotobi] +{len(added)} day(s); last {st['last_day']}; gotobi n {g['n']} total {g.get('total_pips')} mean {g.get('mean_pips')}; next {pub['next_gotobi']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
