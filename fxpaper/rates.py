"""Interest-rate differential (carry) for USD/JPY swap accrual.

USD leg : 13-week T-bill yield (^IRX on Yahoo, percent) - a daily proxy for
          the USD overnight rate.
JPY leg : BOJ policy rate step table in rates/boj_policy_rate.csv.
          Update the CSV when the BOJ changes its rate (no paper reset needed;
          the table is not part of the strategy fingerprint).
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd

def _end() -> str:
    """yfinance treats `end` as exclusive; ask for two days ahead so today's bar is never cut off."""
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")


BOJ_CSV = Path(__file__).resolve().parent.parent / "rates" / "boj_policy_rate.csv"


def boj_table(path: Path = BOJ_CSV) -> pd.DataFrame:
    t = pd.read_csv(path, comment="#")
    t["rate"] = t["rate_pct"].astype(float) / 100.0
    return t.sort_values("date").reset_index(drop=True)


def boj_rate(dates: pd.Series, table: pd.DataFrame | None = None) -> np.ndarray:
    t = table if table is not None else boj_table()
    idx = np.searchsorted(t["date"].to_numpy(), dates.to_numpy(), side="right") - 1
    rates = t["rate"].to_numpy()[np.clip(idx, 0, None)]
    rates[idx < 0] = t["rate"].iloc[0]
    return rates


CACHE = Path(__file__).resolve().parent.parent / "state" / "usd_rate.csv"
LAST_SOURCE = {"usd": None}


def fetch_usd_rate(start: str, retries: int = 4, write_cache: bool = False) -> pd.DataFrame:
    """^IRX from Yahoo; on failure fall back to the cached series (state/usd_rate.csv)."""
    try:
        df = _fetch_irx(start, retries)
        LAST_SOURCE["usd"] = "yahoo"
        if write_cache:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(CACHE, index=False, float_format="%.6f")
        return df
    except Exception as e:
        if CACHE.exists():
            df = pd.read_csv(CACHE, dtype={"date": str})
            LAST_SOURCE["usd"] = f"cache (last {df['date'].iloc[-1]})"
            print(f"[rates] ^IRX unavailable ({e!r}); using cache up to {df['date'].iloc[-1]}")
            return df
        raise


def _fetch_irx(start: str, retries: int = 4) -> pd.DataFrame:
    import yfinance as yf

    last = None
    for i in range(retries):
        try:
            raw = yf.Ticker("^IRX").history(start=start, end=_end(), interval="1d", auto_adjust=False, actions=False)
            raw = raw.dropna(subset=["Close"])
            if raw.empty:
                raise RuntimeError("empty ^IRX data")
            return pd.DataFrame(
                {"date": pd.DatetimeIndex(raw.index).strftime("%Y-%m-%d"), "usd": raw["Close"].astype(float).to_numpy() / 100.0}
            ).drop_duplicates("date", keep="last")
        except Exception as e:
            last = e
            wait = 5 * 2**i
            print(f"[rates] ^IRX fetch failed ({e!r}); retry in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"failed to fetch ^IRX: {last!r}")


def attach_carry(df: pd.DataFrame, usd: pd.DataFrame | float, table: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add usd, jpy and carry (= usd - jpy) columns, as-of each bar date."""
    out = df.copy()
    if isinstance(usd, (int, float)):
        out["usd"] = float(usd)
    else:
        u = usd.sort_values("date")
        idx = np.searchsorted(u["date"].to_numpy(), out["date"].to_numpy(), side="right") - 1
        vals = u["usd"].to_numpy()[np.clip(idx, 0, None)]
        vals = np.where(idx < 0, u["usd"].iloc[0], vals)
        out["usd"] = vals
    out["jpy"] = boj_rate(out["date"], table)
    out["carry"] = out["usd"] - out["jpy"]
    return out
