"""fx_replicate_v1 — published FX return predictors, rules unchanged, tested only
after each paper's sample (PREREGISTRATION.md).

  H1 dollar carry  Lustig, Roussanov & Verdelhan (2014): long the 7 other currencies
                   vs USD when their average policy rate exceeds the US rate, else
                   short them. Monthly.
  H2 FOMC          Mueller, Tahbaz-Salehi & Vedolin (2017): short USD vs the 7 other
                   currencies from the close before a scheduled FOMC announcement
                   to the close of the announcement day.
  H3 value         Asness, Moskowitz & Pedersen (2013): 5-year real exchange rate
                   reversal (BIS broad REER), rank weights, monthly.
  H4 gotobi        Akiyama, Sugimoto, Sakemoto & Suzuki (2021): buy USD/JPY at
                   04:00 JST (6 hours before the Tokyo fix) on gotobi days and
                   sell at 10:00 JST.

H1-H3 produce currency weights in the format of fxpaper.carry (weight per
currency vs JPY in a JPY account, applied from the day after the signal) and are
simulated with carry.simulate. H4 works on hourly USD/JPY bars.
"""
from __future__ import annotations

import io
import math
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import carry as CY

FOREIGN = [c for c in CY.CCYS if c != "USD"]  # 7 currencies incl. JPY
FOMC_CSV = Path(__file__).resolve().parent.parent / "rates" / "fomc_dates.csv"


def _zero() -> pd.Series:
    return pd.Series(0.0, index=CY.CCYS)


def _dollar_short(sign: float) -> pd.Series:
    """sign=+1: long the 7-currency basket (1/7 each), short USD 1. sign=-1: the reverse."""
    w = _zero()
    w[FOREIGN] = sign / len(FOREIGN)
    w["USD"] = -sign
    return w


# ------------------------------------------------------------------ H1 dollar carry
def dollar_carry_weights(rates: pd.DataFrame, mask: np.ndarray) -> pd.DataFrame:
    """At each signal day: average foreign policy rate - US rate > 0 -> long foreign."""
    rows = {}
    for i in np.flatnonzero(mask):
        rt = rates.iloc[i]
        if rt[CY.CCYS].isna().any():
            continue
        afd = float(rt[FOREIGN].mean() - rt["USD"])
        rows[rates.index[i]] = _dollar_short(1.0 if afd > 0 else -1.0)
    return pd.DataFrame(rows).T.reindex(columns=CY.CCYS)


# ------------------------------------------------------------------ H2 FOMC
def fomc_dates(path: Path = FOMC_CSV) -> list[str]:
    t = pd.read_csv(path, comment="#")
    return sorted(t.loc[t["status"] == "scheduled", "date"].astype(str))


def fomc_weights(index: pd.Index, dates: list[str]) -> pd.DataFrame:
    """Signal on the trading day before each announcement (position held over the
    announcement day only); flat again from the day after."""
    idx = pd.Index(index)
    rows = {}
    for d in dates:
        k = idx.searchsorted(d)
        if k >= len(idx) or idx[k] != d or k == 0:
            continue
        rows[idx[k - 1]] = _dollar_short(1.0)
        rows[idx[k]] = _zero()
    if not rows:
        return pd.DataFrame(columns=CY.CCYS, dtype=float)
    return pd.DataFrame(rows).T.sort_index().reindex(columns=CY.CCYS)


# ------------------------------------------------------------------ H3 value
def _parse_bis_values(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text))
    cols = {c.upper(): c for c in df.columns}

    def pick(n):
        for k, c in cols.items():
            if k == n or k.startswith(n + ":") or k.endswith(":" + n):
                return c
        raise KeyError(f"{n} not in {list(df.columns)[:12]}")

    out = df[[pick("REF_AREA"), pick("TIME_PERIOD"), pick("OBS_VALUE")]].copy()
    out.columns = ["area", "period", "value"]
    out["area"] = out["area"].astype(str).str.split(":").str[0].str.strip()
    out["period"] = pd.to_datetime(out["period"].astype(str).str[:7]).dt.strftime("%Y-%m")
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    return out.dropna()


def fetch_reer(start: str = "1994-01", retries: int = 3) -> pd.DataFrame:
    """BIS real effective exchange rates, broad basket, monthly. Index 'YYYY-MM', columns CCYS."""
    import requests

    key = "M.R.B." + "+".join(CY.BIS_AREA[c] for c in CY.CCYS)
    urls = [
        (f"https://stats.bis.org/api/v1/data/WS_EER/{key}/all", {"startPeriod": start, "format": "csv"}, {}),
        (f"https://stats.bis.org/api/v1/data/WS_EER/{key}/all", {"startPeriod": start}, {"Accept": "application/vnd.sdmx.data+csv;version=1.0.0"}),
        (f"https://stats.bis.org/api/v2/data/dataflow/BIS/WS_EER/1.0/{key}", {"c[TIME_PERIOD]": f"ge:{start}"}, {"Accept": "application/vnd.sdmx.data+csv;version=2.0.0"}),
    ]
    inv = {v: k for k, v in CY.BIS_AREA.items()}
    errors = []
    for url, params, headers in urls:
        for i in range(retries):
            try:
                resp = requests.get(url, params=params, headers={"User-Agent": "fx-paper-trader research", **headers}, timeout=60)
                resp.raise_for_status()
                long = _parse_bis_values(resp.text)
                long["ccy"] = long["area"].map(inv)
                wide = long.dropna(subset=["ccy"]).pivot_table(index="period", columns="ccy", values="value", aggfunc="last").sort_index()
                missing = [c for c in CY.CCYS if c not in wide.columns]
                if missing:
                    raise RuntimeError(f"BIS REER lacks {missing}")
                print(f"[replicate] BIS REER: {wide.index[0]}..{wide.index[-1]} via {url.split('/api/')[1][:40]}")
                return monthly(wide[CY.CCYS])
            except Exception as e:
                errors.append(f"{url[:60]}: {e!r}"[:300])
                time.sleep(3 * (i + 1))
    raise RuntimeError("BIS REER fetch failed: " + " | ".join(errors[-3:]))


def monthly(reer: pd.DataFrame) -> pd.DataFrame:
    """Reindex to every month between the first and last (gaps become NaN), so that
    positional offsets below are calendar months."""
    if reer.empty:
        return reer
    rng = pd.period_range(reer.index[0], reer.index[-1], freq="M").strftime("%Y-%m")
    return reer.reindex(rng)


def value_scores(reer: pd.DataFrame, month: str) -> pd.Series | None:
    """AMP value at the end of `month` (YYYY-MM): log(mean REER 54..66 months before
    the latest observation) - log(latest), where the latest observation is the
    previous month (publication lag). Higher = cheaper."""
    prev = (pd.Period(month, "M") - 1).strftime("%Y-%m")
    if prev not in reer.index:
        return None
    k = reer.index.get_loc(prev)
    if k < 66:
        return None
    now = reer.iloc[k]
    past = reer.iloc[k - 66 : k - 53].mean()  # 13 months: 66..54 months before
    v = np.log(past) - np.log(now)
    return None if v.isna().any() else v


def rank_weights(score: pd.Series) -> pd.Series:
    """Rank minus average rank, scaled to $1 long and $1 short (AMP 2013)."""
    rk = score.rank(method="average")
    w = rk - rk.mean()
    pos = w[w > 0].sum()
    return w / pos if pos > 0 else w * 0.0


def value_weights(reer: pd.DataFrame, index: pd.Index, mask: np.ndarray) -> pd.DataFrame:
    reer = monthly(reer)
    rows = {}
    for i in np.flatnonzero(mask):
        d = index[i]
        v = value_scores(reer, str(d)[:7])
        if v is not None:
            rows[d] = rank_weights(v).reindex(CY.CCYS)
    return pd.DataFrame(rows).T.reindex(columns=CY.CCYS)


# ------------------------------------------------------------------ H4 gotobi
def jp_bank_holidays(years) -> set:
    import holidays

    out = set(holidays.Japan(years=list(years)).keys())
    for y in years:
        out |= {date(y, 12, 31), date(y, 1, 2), date(y, 1, 3)}
    return out


def jp_business_day(d: date, hol: set) -> bool:
    return d.weekday() < 5 and d not in hol


def gotobi_dates(start: date, end: date) -> list[date]:
    """5, 10, 15, 20, 25, 30 of each month (February: its last day for the 30th),
    moved to the previous Japanese bank business day when needed."""
    hol = jp_bank_holidays(range(start.year - 1, end.year + 2))
    out = set()
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
        for day in (5, 10, 15, 20, 25, 30):
            d = date(y, m, min(day, last))
            while not jp_business_day(d, hol):
                d -= timedelta(days=1)
            if start <= d <= end:
                out.add(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return sorted(out)


def fetch_hourly(symbol: str = "USDJPY=X", retries: int = 4) -> pd.DataFrame:
    """yfinance 1h bars (Yahoo keeps about the last 730 days). Index = bar start in UTC."""
    import yfinance as yf

    last = None
    for i in range(retries):
        try:
            h = yf.Ticker(symbol).history(period="729d", interval="1h", auto_adjust=False, actions=False)
            if h is None or h.empty:
                raise RuntimeError("empty hourly data")
            out = pd.DataFrame({"open": h["Open"].astype(float).to_numpy(), "close": h["Close"].astype(float).to_numpy()},
                               index=pd.DatetimeIndex(h.index).tz_convert("UTC"))
            out = out[(out > 0).all(axis=1)].dropna()
            return out[~out.index.duplicated(keep="last")].sort_index()
        except Exception as e:
            last = e
            print(f"[replicate] hourly fetch failed ({e!r}); retry")
            time.sleep(5 * 2**i)
    raise RuntimeError(f"failed to fetch hourly {symbol}: {last!r}")


def fix_window(hourly: pd.DataFrame, days: list[date], entry_jst: int = 4, exit_jst: int = 10) -> pd.DataFrame:
    """Buy at the open of the first hourly bar at/after entry_jst (JST) and sell at the
    close of the bar ending at exit_jst on each JST date in `days`.

    hourly: index = bar start (tz-aware UTC), columns open/close. A day is skipped
    when the exit bar is missing or no bar starts between entry and exit."""
    h = hourly.sort_index()
    starts = h.index
    rows = []
    for d in days:
        jst0 = pd.Timestamp(d.isoformat(), tz="Asia/Tokyo")
        t_in = (jst0 + pd.Timedelta(hours=entry_jst)).tz_convert("UTC")
        t_out_bar = (jst0 + pd.Timedelta(hours=exit_jst - 1)).tz_convert("UTC")
        k = starts.searchsorted(t_in)
        if k >= len(starts) or starts[k] > t_out_bar or t_out_bar not in starts:
            continue
        entry = float(h["open"].iloc[k])
        exit_ = float(h.at[t_out_bar, "close"])
        rows.append({"day": d.isoformat(), "entry_time": starts[k].isoformat(), "entry": entry, "exit": exit_})
    return pd.DataFrame(rows, columns=["day", "entry_time", "entry", "exit"])


# ------------------------------------------------------------------ statistics
def t_stat(x) -> tuple[float | None, float | None]:
    """One-sample t and one-sided p (mean > 0, normal approximation)."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) < 3:
        return None, None
    sd = x.std(ddof=1)
    if sd == 0:
        return None, None
    t = float(x.mean() / sd * math.sqrt(len(x)))
    return t, 0.5 * math.erfc(t / math.sqrt(2))


def holm(p: dict) -> dict:
    """Holm-adjusted p-values (None stays None and counts as a test)."""
    keys = sorted(p, key=lambda k: (p[k] is None, p[k] if p[k] is not None else 1.0))
    m = len(keys)
    out, run = {}, 0.0
    for j, k in enumerate(keys):
        if p[k] is None:
            out[k] = None
            continue
        run = max(run, min(1.0, (m - j) * p[k]))
        out[k] = run
    return out


def sharpe(rets, ppy: float) -> float | None:
    x = np.asarray(rets, dtype=float)
    if len(x) < 20:
        return None
    sd = x.std(ddof=1)
    return float(x.mean() / sd * math.sqrt(ppy)) if sd > 0 else None
