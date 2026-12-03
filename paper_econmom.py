#!/usr/bin/env python3
"""Forward paper record of fx_econmom_fwd_v1 (PREREGISTRATION.md): economic momentum
with the fx_econmom_v1 rules (fxpaper/econmom.py), using only the data published at
each decision.

Decision: at the first run after the last weekday of a month has passed (London
date), the month-end weights are computed from the OECD data available at that
moment. They apply to the daily returns after the London date of the decision
(entry at the first close after it) -- one day later than in the backtest, so no
price is used before it was known. If the OECD data cannot be fetched, the
previous weights stay and the next run tries again.

Daily P&L as in carry.simulate (spot + policy-rate differential vs JPY - markup -
rebalancing cost) is appended once per complete daily bar; rows are never rewritten.

  python paper_econmom.py
  python paper_econmom.py --csv USDJPY.csv --pairs-dir pairs/ --kei-csv kei.csv --now 2026-12-10T02:00:00Z \\
      --state /tmp/s.json --public /tmp/p.json
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from fxpaper import carry as CY
from fxpaper import data as D
from fxpaper import econmom as EM
from fxpaper.validate import DataError

ROOT = Path(__file__).resolve().parent
LONDON = ZoneInfo("Europe/London")

# pre-registered (PREREGISTRATION.md, fx_econmom_fwd_v1)
NAME = "fx_econmom_fwd_v1"
START = "2026-12-03"          # registration day; the first decision is the 2026-11 month-end
FIRST_MONTH = "2026-11"
CAPITAL = 1_000_000.0
COST_BPS = 1.0
MARKUP = 0.005 / 2            # 0.5% a year per pair notional = 0.25% of sum |w|
REVIEWS = ["2027-12-31", "2028-12-31", "2029-12-31"]
MAX_DAILY_MOVE = 0.25         # a currency moving more than this vs JPY in a day = bad data


def rules() -> dict:
    return {"name": NAME, "start": START, "first_month": FIRST_MONTH, "cost_bps": COST_BPS, "markup": MARKUP,
            "areas": EM.AREAS, "components": {k: list(v) for k, v in EM.COMPONENTS.items()}, "cpi18": list(EM.CPI18),
            "candidates": {k: [[s, f] for s, f, _ in v] for k, v in EM.CANDIDATES.items()},
            "indices": EM.INDICES, "horizons": [min(EM.HORIZONS), max(EM.HORIZONS)], "lag": EM.LAG, "stale": EM.STALE,
            "lambda": EM.LAMBDA, "min_vol_days": EM.MIN_VOL_DAYS, "need_from": EM.NEED_FROM}


def fingerprint() -> str:
    return hashlib.sha256(json.dumps(rules(), sort_keys=True).encode()).hexdigest()[:12]


def new_state() -> dict:
    return {"name": NAME, "fingerprint": fingerprint(), "start": START, "signals": [], "days": [], "last_date": None, "pending": None}


def london_date(now: datetime) -> date:
    return now.astimezone(LONDON).date()


def last_weekday(month: str) -> date:
    y, m = int(month[:4]), int(month[5:7])
    d = date(y, m, calendar.monthrange(y, m)[1])
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def final_month(index: pd.Index, today: date) -> tuple[str, str] | None:
    """Latest month whose last daily bar is final: a later month already has a bar,
    or every weekday of the month is before `today` (London). Returns (month, last bar)."""
    if len(index) == 0:
        return None
    idx = list(index)
    m_last = idx[-1][:7]
    if today > last_weekday(m_last):
        return m_last, idx[-1]
    prev = [d for d in idx if d[:7] < m_last]
    return (prev[-1][:7], prev[-1]) if prev else None


def due_month(st: dict, index: pd.Index, now: datetime) -> tuple[str, str] | None:
    """The month-end to decide now, or None."""
    fm = final_month(index, london_date(now))
    if fm is None or fm[0] < FIRST_MONTH:
        return None
    done = st["signals"][-1]["month"] if st["signals"] else None
    return fm if done is None or fm[0] > done else None


# ------------------------------------------------------------------ decision
def weights_at(px: pd.DataFrame, long: pd.DataFrame, signal_day: str) -> tuple[pd.DataFrame, dict, list]:
    """Combined weights at every month-end up to signal_day (current data vintage),
    the selected series and the coverage of the signal month."""
    upto = px.loc[px.index <= signal_day]
    pos = np.flatnonzero(np.asarray(CY.signal_days(upto.index, "M"), dtype=bool))
    if not len(pos) or upto.index[pos[-1]] != signal_day:
        raise RuntimeError(f"{signal_day} is not a month-end in the price index")
    months_sig = [upto.index[p][:7] for p in pos]
    month = signal_day[:7]
    selected = EM.select_series(long, month)
    months = pd.period_range(pd.Period(months_sig[0], "M") - 61, pd.Period(month, "M"), freq="M").strftime("%Y-%m")
    pan = EM.panels(selected, months)
    sw, _ = EM.sub_weights(pan, months_sig)
    w = EM.combine(upto, pos, sw)
    used = []
    for (ccy, comp), hit in sorted(selected.items()):
        s = hit["s"]
        ref = (pd.Period(month, "M") - EM.LAG[hit["freq"]]).strftime("%Y-%m")
        known = s.index[s.index <= ref]
        used.append({"ccy": ccy, "comp": comp, "src": f"{hit['source']}/{hit['area']}/{hit['freq']}",
                     "ref": known[-1] if len(known) else None, "last": s.index[-1]})
    n_ok = {ix: int(EM.index_trend(pan, ix, 12).loc[month].notna().sum()) for ix in EM.INDICES}
    return w, {"series": used, "currencies_with_trend_h12": n_ok}, months_sig


def decide(st: dict, px: pd.DataFrame, long: pd.DataFrame, month: str, signal_day: str, now: datetime) -> dict:
    w_all, info, _ = weights_at(px, long, signal_day)
    if signal_day not in w_all.index:
        raise RuntimeError(f"no weights at {signal_day} (volatility history too short?)")
    w = w_all.loc[signal_day]
    if not np.isfinite(w.to_numpy(dtype=float)).all():
        raise DataError(f"non-finite weights at {signal_day}: {w.to_dict()}")
    sig = {"month": month, "signal_day": signal_day, "decided_at": now.isoformat(timespec="seconds"),
           "effective_after": london_date(now).isoformat(),
           "weights": {c: round(float(w[c]), 6) for c in CY.CCYS}, **info}
    # how much the recorded weights of earlier months move with today's data vintage
    drift = []
    for s in st["signals"]:
        if s["signal_day"] in w_all.index:
            v = w_all.loc[s["signal_day"]]
            drift.append({"month": s["month"], "half_l1": round(0.5 * float(sum(abs(v[c] - s["weights"][c]) for c in CY.CCYS)), 4)})
    sig["drift_of_earlier"] = drift
    st["signals"].append(sig)
    st["pending"] = None
    return sig


# ------------------------------------------------------------------ daily P&L
def accrue(st: dict, px: pd.DataFrame, rates: pd.DataFrame) -> list[dict]:
    """Append the P&L of every complete daily bar after the last recorded one, once
    a signal is in effect (signal effective_after < bar date)."""
    sigs = st["signals"]
    if not sigs:
        return []
    dates = list(px.index)
    last = st["last_date"]
    nav = st["days"][-1]["nav"] if st["days"] else 1.0
    prev_month = st["days"][-1]["sig"] if st["days"] else None
    by_month = {s["month"]: s for s in sigs}
    added = []
    for k in range(1, len(dates)):
        d = dates[k]
        if last is not None and d <= last:
            continue
        act = [s for s in sigs if s["effective_after"] < d]
        if not act:
            continue
        p = last if last is not None and last in px.index else dates[k - 1]  # return from the last recorded close
        s = act[-1]
        w = np.array([s["weights"][c] for c in CY.CCYS])
        w_prev = np.array([by_month[prev_month]["weights"][c] for c in CY.CCYS]) if prev_month else np.zeros(len(CY.CCYS))
        r_px = px.loc[d, CY.CCYS].to_numpy(dtype=float) / px.loc[p, CY.CCYS].to_numpy(dtype=float) - 1.0
        if not np.isfinite(r_px).all() or np.abs(r_px).max() > MAX_DAILY_MOVE:
            raise DataError(f"econmom paper: {d} currency moves {dict(zip(CY.CCYS, np.round(r_px, 4)))}")
        rt = rates.loc[p, CY.CCYS].to_numpy(dtype=float)
        if not np.isfinite(rt).all():
            raise DataError(f"econmom paper: policy rates missing on {p}")
        days = max((date.fromisoformat(d) - date.fromisoformat(p)).days, 1)
        spot = float(w @ r_px)
        carry = float(w @ (rt - rt[CY.CCYS.index("JPY")])) * days / 365.0
        fee = -float(np.abs(w).sum()) * MARKUP * days / 365.0
        cost = -float(np.abs(w - w_prev).sum()) * COST_BPS / 1e4
        ret = spot + carry + fee + cost
        nav *= 1.0 + ret
        row = {"date": d, "sig": s["month"], "ret": round(ret, 8), "spot": round(spot, 8), "carry": round(carry, 8),
               "fee": round(fee, 8), "cost": round(cost, 8), "nav": round(nav, 8)}
        st["days"].append(row)
        st["last_date"] = d
        last, prev_month = d, s["month"]
        added.append(row)
    return added


# ------------------------------------------------------------------ public summary
def stats(rows: list[dict]) -> dict:
    if len(rows) < 20:
        return {"n": len(rows)}
    r = np.array([x["ret"] for x in rows], dtype=float)
    d0, d1 = date.fromisoformat(rows[0]["date"]), date.fromisoformat(rows[-1]["date"])
    ppy = len(r) / max((d1 - d0).days / 365.25, 1e-9)
    nav = np.array([x["nav"] for x in rows])
    peak = np.maximum.accumulate(np.concatenate([[1.0], nav]))
    sd = r.std(ddof=1)
    return {"n": len(r), "sharpe": round(float(r.mean() / sd * math.sqrt(ppy)), 4) if sd > 0 else None,
            "ann_return": round(float(nav[-1] ** (ppy / len(r)) - 1), 5), "ann_vol": round(float(sd * math.sqrt(ppy)), 5),
            "max_dd": round(float((np.concatenate([[1.0], nav]) / peak - 1).min()), 5)}


def next_decision(now: datetime) -> str:
    """First weekday after the last weekday of the current London month."""
    d = last_weekday(london_date(now).strftime("%Y-%m")) + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def public(st: dict, now: datetime) -> dict:
    rows = st["days"]
    last_sig = st["signals"][-1] if st["signals"] else None
    nav = rows[-1]["nav"] if rows else 1.0
    tot = {k: round(float(sum(x[k] for x in rows)), 6) for k in ("spot", "carry", "fee", "cost")}
    return {
        "name": NAME, "start": START, "capital": CAPITAL, "updated_at": st.get("updated_at"),
        "last_date": st["last_date"], "nav": nav, "pnl_yen": round((nav - 1.0) * CAPITAL), "sum": tot,
        "stats": stats(rows),
        "equity": [{"time": x["date"], "value": round(x["nav"], 6)} for x in rows],
        "signals": [{k: s[k] for k in ("month", "signal_day", "decided_at", "effective_after", "weights")}
                    | {"gross": round(0.5 * sum(abs(v) for v in s["weights"].values()), 4)} for s in st["signals"]],
        "current": last_sig and {"month": last_sig["month"], "weights": last_sig["weights"], "effective_after": last_sig["effective_after"],
                                 "series": last_sig.get("series"), "drift_of_earlier": last_sig.get("drift_of_earlier")},
        "pending": st.get("pending"),
        "next_decision": next_decision(now),
        "reviews": REVIEWS,
    }


# ------------------------------------------------------------------ main
def load_market(a, now: datetime) -> tuple[pd.DataFrame, pd.DataFrame]:
    from research import load_pairs, synthetic_rates

    cfg = json.loads(Path(a.config).read_text())
    raw, tz = D.load_csv(a.csv) if a.csv else D.fetch_daily(cfg["symbol"], cfg["data_start"])
    usdjpy, _ = D.split_complete(raw, tz, now)
    frames, missing = load_pairs(a, cfg, now, usdjpy)
    if missing:
        raise DataError(f"econmom paper: pairs missing {missing}")
    px = CY.currency_prices(frames)
    rates = synthetic_rates(px.index) if a.pairs_dir else CY.fetch_policy_rates("2003-01-01")
    rates = rates.reindex(px.index.union(rates.index)).sort_index().ffill().reindex(px.index)
    return px, rates


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--state", default=str(ROOT / "state" / "econmom_paper.json"))
    ap.add_argument("--public", default=str(ROOT / "site" / "research" / "econmom_paper.json"))
    ap.add_argument("--csv")
    ap.add_argument("--pairs-dir")
    ap.add_argument("--kei-csv")
    ap.add_argument("--now")
    a = ap.parse_args()
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)

    path, p2 = Path(a.state), Path(a.public)
    first_run = not (path.exists() and p2.exists())
    st = json.loads(path.read_text()) if path.exists() else new_state()
    if st.get("fingerprint") != fingerprint():
        raise RuntimeError(f"state fingerprint {st.get('fingerprint')} != rules {fingerprint()}: the registered rules changed")

    added, sig, err = [], None, None
    if london_date(now) >= date.fromisoformat(START):
        px, rates = load_market(a, now)
        added = accrue(st, px, rates)
        due = due_month(st, px.index, now)
        if due:
            try:
                if a.kei_csv:
                    long = pd.read_csv(a.kei_csv, dtype={"period": str})
                elif a.pairs_dir:
                    from research_econmom import synthetic_kei
                    long = synthetic_kei()
                else:
                    long = EM.fetch_all("1995-01")
                sig = decide(st, px, long, due[0], due[1], now)
            except Exception as e:  # keep the previous weights; the next run tries again
                err = e
                st["pending"] = {"month": due[0], "since": st["pending"]["since"] if st.get("pending") else now.isoformat(timespec="seconds"),
                                 "error": repr(e)[:200]}

    if added or sig or err or first_run:
        st["updated_at"] = now.isoformat(timespec="seconds") if a.now else datetime.now(timezone.utc).isoformat(timespec="seconds")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
        p2.parent.mkdir(parents=True, exist_ok=True)
        p2.write_text(json.dumps(public(st, now), ensure_ascii=False, separators=(",", ":")))

    for x in added:
        print(f"[econmom-paper] {x['date']} ({x['sig']}) ret {x['ret'] * 1e4:+.2f}bp nav {x['nav']:.6f}")
    if sig:
        legs = sorted(sig["weights"].items(), key=lambda kv: -abs(kv[1]))
        print(f"[econmom-paper] decided {sig['month']} (signal {sig['signal_day']}), effective after {sig['effective_after']}: "
              + ", ".join(f"{c} {v:+.3f}" for c, v in legs) + f"; trends {sig['currencies_with_trend_h12']}; drift {sig['drift_of_earlier']}")
    print(f"[econmom-paper] +{len(added)} day(s); last {st['last_date']}; signals {[s['month'] for s in st['signals']]}; next decision {next_decision(now)}")
    if err:
        print(f"[econmom-paper] decision for {st['pending']['month']} failed, previous weights kept: {err!r}")
        raise err
    return 0


if __name__ == "__main__":
    sys.exit(main())
