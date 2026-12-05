"""Month-end London 4pm fix and equity hedge rebalancing (fx_monthend_v1, PREREGISTRATION.md).

Melvin & Prins (2015, Journal of Financial Markets): investors who hedge the
currency risk of foreign equities reset the hedge once a month, at the WM/R
London 4pm fix on the last business day. When country X's equities have risen
relative to the others, its currency must be sold forward in that hour, so it
weakens between 15:00 and 16:00 London on the month's last day (a 1% relative
equity rise -> about 1.4 bp weaker currency, 2004-2012).

Pairs are all against the US dollar. For a pair whose foreign currency is F:
  D  = month-to-date equity return of F's market - that of the US market (in %),
       from the last close of the previous month to the last close before the
       month's last weekday (the paper's window),
  r  = return of F against the dollar from 15:00 to 16:00 London (bp),
  trade when |D| >= threshold: sell F if D > 0, buy F if D < 0, for that hour.
Hourly BID candles; ask = bid + spread; no stops.
"""
from __future__ import annotations

from dataclasses import dataclass
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

LONDON = ZoneInfo("Europe/London")
US_EQUITY = "^GSPC"


@dataclass(frozen=True)
class Pair:
    symbol: str
    foreign: str
    equity: str  # Yahoo symbol of the foreign market's index
    pip: float
    factor: float  # Dukascopy price factor
    spread_pips: float
    usd_base: bool  # USD/XXX (the foreign currency is the quote currency)


PAIRS = [
    Pair("USDJPY", "JPY", "^N225", 0.01, 1000.0, 0.3, True),
    Pair("EURUSD", "EUR", "^STOXX50E", 0.0001, 100000.0, 0.4, False),
    Pair("GBPUSD", "GBP", "^FTSE", 0.0001, 100000.0, 1.1, False),
    Pair("AUDUSD", "AUD", "^AXJO", 0.0001, 100000.0, 0.5, False),
]


def month_ends(start: str, end: str) -> list[pd.Timestamp]:
    """The last weekday of every month from start to end (dates, inclusive)."""
    days = pd.date_range(start, end, freq="D")
    wk = days[days.day_of_week < 5]
    s = pd.Series(wk, index=wk)
    return list(s.groupby(wk.to_period("M")).max())


def london_hour(day: pd.Timestamp, hour: int) -> pd.Timestamp:
    """UTC start of the hour `hour`:00 London on `day`."""
    return pd.Timestamp(day.year, day.month, day.day, hour, tz=LONDON).tz_convert("UTC")


def next_weekday(day: pd.Timestamp) -> pd.Timestamp:
    d = day + pd.Timedelta(days=1)
    while d.day_of_week >= 5:
        d += pd.Timedelta(days=1)
    return d


def month_to_date(closes: pd.Series, day: pd.Timestamp) -> float | None:
    """Return (%) from the last close before the month began to the last close
    before `day`. closes: indexed by local trading date (Timestamp, no tz)."""
    first = day.replace(day=1)
    before_month = closes[closes.index < first]
    before_day = closes[(closes.index < day) & (closes.index >= first)]
    if before_month.empty or before_day.empty:
        return None
    if (first - before_month.index[-1]).days > 10:  # data gap
        return None
    return float((before_day.iloc[-1] / before_month.iloc[-1] - 1.0) * 100.0)


def fix_hour(h1: pd.DataFrame, day: pd.Timestamp) -> tuple[float, float] | None:
    """(open at 15:00, close at 16:00) London on `day`, from the 15:00 hourly candle."""
    t = london_hour(day, 15)
    if t not in h1.index:
        return None
    row = h1.loc[t]
    return float(row["open"]), float(row["close"])


def after_fix(h1: pd.DataFrame, day: pd.Timestamp) -> tuple[float, float] | None:
    """(16:00 London on `day`, 12:00 London on the next weekday): the reversal leg (reference)."""
    t0, t1 = london_hour(day, 15), london_hour(next_weekday(day), 12)
    if t0 not in h1.index or t1 not in h1.index:
        return None
    return float(h1.loc[t0, "close"]), float(h1.loc[t1, "open"])


def foreign_bp(pair: Pair, p0: float, p1: float) -> float:
    """Return of the foreign currency against the dollar, bp (log)."""
    r = (np.log(p1) - np.log(p0)) * 1e4
    return float(-r if pair.usd_base else r)


def cost_bp(pair: Pair, price: float) -> float:
    return float(pair.spread_pips * pair.pip / price * 1e4)


def table(h1: dict[str, pd.DataFrame], equity: dict[str, pd.Series], start: str, end: str) -> pd.DataFrame:
    """One row per pair and month-end: D, the fix-hour return, the reversal leg."""
    us = equity.get(US_EQUITY)
    rows = []
    for day in month_ends(start, end):
        e_us = month_to_date(us, day) if us is not None else None
        for p in PAIRS:
            e_f = month_to_date(equity[p.equity], day) if p.equity in equity else None
            fx = fix_hour(h1[p.symbol], day) if p.symbol in h1 else None
            rev = after_fix(h1[p.symbol], day) if p.symbol in h1 else None
            rows.append({
                "month": day.strftime("%Y-%m"), "day": day.strftime("%Y-%m-%d"), "pair": p.symbol,
                "eq_foreign": e_f, "eq_us": e_us,
                "D": None if e_f is None or e_us is None else e_f - e_us,
                "r": None if fx is None else foreign_bp(p, *fx),
                "cost": None if fx is None else cost_bp(p, fx[0]),
                "r_after": None if rev is None else foreign_bp(p, *rev),
                "cost_after": None if rev is None else cost_bp(p, rev[0]),
            })
    return pd.DataFrame(rows)


def trades(tab: pd.DataFrame, threshold: float = 1.0) -> pd.DataFrame:
    """Pair-months with |D| >= threshold and a fix-hour price: position on the
    foreign currency (-1 sell, +1 buy) and net return (bp)."""
    t = tab.dropna(subset=["D", "r"])
    t = t[t["D"].abs() >= threshold].copy()
    t["pos"] = -np.sign(t["D"])
    t["net"] = t["pos"] * t["r"] - t["cost"]
    t["gross"] = t["pos"] * t["r"]
    return t


def bootstrap_months(t: pd.DataFrame, col: str = "net", n_boot: int = 2000, seed: int = 0) -> dict:
    """Mean per trade; months resampled with replacement (the trades of one month stay together)."""
    if not len(t):
        return {"mean": None, "se": None, "t": None, "n": 0, "months": 0}
    g = t.groupby("month")[col]
    s, n = g.sum().to_numpy(), g.size().to_numpy().astype(float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(s), size=(n_boot, len(s)))
    m = s[idx].sum(1) / n[idx].sum(1)
    est = float(s.sum() / n.sum())
    se = float(np.std(m, ddof=1))
    return {"mean": est, "se": se, "t": est / se if se > 0 else None, "n": int(n.sum()), "months": len(s)}


def slope(tab: pd.DataFrame, n_boot: int = 2000, seed: int = 0) -> dict:
    """OLS of the fix-hour return (bp) on D (%) over all pair-months, with
    month-resampled bootstrap SE."""
    t = tab.dropna(subset=["D", "r"])
    if len(t) < 3:
        return {"beta": None, "se": None, "t": None, "n": len(t)}

    def fit(x, y):
        x = x - x.mean()
        v = (x * x).sum()
        return float((x * (y - y.mean())).sum() / v) if v > 0 else np.nan

    beta = fit(t["D"].to_numpy(), t["r"].to_numpy())
    months = t["month"].to_numpy()
    uniq = np.unique(months)
    groups = [np.flatnonzero(months == u) for u in uniq]
    rng = np.random.default_rng(seed)
    D, R = t["D"].to_numpy(), t["r"].to_numpy()
    bs = []
    for _ in range(n_boot):
        pick = np.concatenate([groups[k] for k in rng.integers(0, len(groups), len(groups))])
        bs.append(fit(D[pick], R[pick]))
    se = float(np.nanstd(bs, ddof=1))
    return {"beta": beta, "se": se, "t": beta / se if se > 0 else None, "n": len(t), "months": len(uniq)}
