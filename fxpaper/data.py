"""Market data: yfinance fetch, cleaning, and completed-bar split."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

def _end() -> str:
    """yfinance treats `end` as exclusive; ask for two days ahead so today's bar is never cut off."""
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")


# Yahoo FX daily bars are stamped in exchange time (Europe/London for "=X").
DEFAULT_TZ = "Europe/London"
MAX_RANGE = 0.10  # bars with (high/low - 1) above this are treated as bad ticks
STOOQ = {"USDJPY=X": "usdjpy", "JPY=X": "usdjpy", "EURJPY=X": "eurjpy", "EURUSD=X": "eurusd", "GBPUSD=X": "gbpusd",
         "AUDUSD=X": "audusd", "NZDUSD=X": "nzdusd", "CAD=X": "usdcad", "USDCAD=X": "usdcad", "CHF=X": "usdchf", "USDCHF=X": "usdchf"}
LAST_SOURCE: dict[str, str] = {}


def _normalize(raw: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    if raw is None or raw.empty:
        raise RuntimeError("empty price data")
    idx = raw.index
    tz = str(idx.tz) if getattr(idx, "tz", None) is not None else DEFAULT_TZ
    df = pd.DataFrame(
        {
            "date": pd.DatetimeIndex(idx).strftime("%Y-%m-%d"),
            "open": raw["Open"].astype(float).to_numpy(),
            "high": raw["High"].astype(float).to_numpy(),
            "low": raw["Low"].astype(float).to_numpy(),
            "close": raw["Close"].astype(float).to_numpy(),
        }
    )
    return clean(df), tz


def clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.replace([np.inf, -np.inf], np.nan).dropna(subset=["open", "high", "low", "close"])
    df = df[(df[["open", "high", "low", "close"]] > 0).all(axis=1)]
    df = df.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
    oc_hi = df[["open", "close"]].max(axis=1)
    oc_lo = df[["open", "close"]].min(axis=1)
    # repair inconsistent OHLC
    df["high"] = np.maximum(df["high"], oc_hi)
    df["low"] = np.minimum(df["low"], oc_lo)
    # clamp bad-tick wicks
    bad = (df["high"] / df["low"] - 1.0) > MAX_RANGE
    if bad.any():
        print(f"[data] clamped {int(bad.sum())} bad-tick bar(s): {list(df.loc[bad, 'date'])[:5]}")
        df.loc[bad, "high"] = oc_hi[bad]
        df.loc[bad, "low"] = oc_lo[bad]
    return df


def stooq_daily(code: str, start: str) -> pd.DataFrame:
    """Fallback source: Stooq daily CSV (Date,Open,High,Low,Close[,Volume])."""
    import io

    import requests

    r = requests.get("https://stooq.com/q/d/l/", params={"s": code, "i": "d"}, timeout=(10, 30),
                     headers={"User-Agent": "Mozilla/5.0 (fx-paper-trader)"})
    r.raise_for_status()
    raw = pd.read_csv(io.StringIO(r.text))
    if "Close" not in raw.columns or raw.empty:
        raise RuntimeError(f"stooq {code}: unexpected response {r.text[:80]!r}")
    raw = raw[raw["Date"] >= start]
    return raw.rename(columns=str.lower)


def fetch_daily(symbol: str, start: str, retries: int = 4) -> tuple[pd.DataFrame, str]:
    import yfinance as yf

    last = None
    for i in range(retries):
        try:
            raw = yf.Ticker(symbol).history(start=start, end=_end(), interval="1d", auto_adjust=False, actions=False)
            out = _normalize(raw)
            LAST_SOURCE[symbol] = "yahoo"
            return out
        except Exception as e:  # network / rate limit
            last = e
            wait = 5 * 2**i
            print(f"[data] fetch failed ({e!r}); retry in {wait}s")
            time.sleep(wait)
    if symbol in STOOQ:
        try:
            raw = stooq_daily(STOOQ[symbol], start)
            df = clean(pd.DataFrame({"date": pd.to_datetime(raw["date"]).dt.strftime("%Y-%m-%d"), "open": raw["open"],
                                     "high": raw["high"], "low": raw["low"], "close": raw["close"]}))
            LAST_SOURCE[symbol] = "stooq"
            print(f"[data] Yahoo failed for {symbol}; using Stooq ({len(df)} bars)")
            return df, DEFAULT_TZ
        except Exception as e:
            print(f"[data] Stooq fallback failed: {e!r}")
    raise RuntimeError(f"failed to fetch {symbol}: {last!r}")


def fetch_quote(symbol: str) -> dict | None:
    """Latest intraday price (15m bars). Display only; never used for signals."""
    try:
        import yfinance as yf

        h = yf.Ticker(symbol).history(period="5d", interval="15m", auto_adjust=False, actions=False)
        h = h.dropna(subset=["Close"])
        if h.empty:
            return None
        ts = h.index[-1]
        return {"price": float(h["Close"].iloc[-1]), "time": ts.tz_convert("UTC").isoformat()}
    except Exception as e:
        print(f"[data] quote failed: {e!r}")
        return None


def load_csv(path: str) -> tuple[pd.DataFrame, str]:
    raw = pd.read_csv(path)
    raw.columns = [c.strip().lower() for c in raw.columns]
    df = pd.DataFrame(
        {
            "date": pd.to_datetime(raw["date"]).dt.strftime("%Y-%m-%d"),
            "open": raw["open"],
            "high": raw["high"],
            "low": raw["low"],
            "close": raw["close"],
        }
    )
    return clean(df), DEFAULT_TZ


def split_complete(df: pd.DataFrame, tz: str, now: datetime | None = None) -> tuple[pd.DataFrame, dict | None]:
    """A daily bar dated D (exchange tz) is complete once the exchange date is > D."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")
    complete = df[df["date"] < today].reset_index(drop=True)
    forming = df[df["date"] >= today]
    return complete, (forming.iloc[0].to_dict() if len(forming) else None)


def exchange_today(tz: str, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")
