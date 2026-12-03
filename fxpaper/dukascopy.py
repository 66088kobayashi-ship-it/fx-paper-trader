"""Dukascopy hourly candles (public datafeed, used for descriptive research only).

One file per month and side:
  https://datafeed.dukascopy.com/datafeed/USDJPY/2010/00/BID_candles_hour_1.bi5
(the month folder is zero-based: 00 = January). The file is LZMA ("alone"
format); each record is 24 bytes big-endian: int32 seconds from the start of
the month (UTC), int32 open, close, low, high (price x decimal factor; 1000 for
JPY pairs) and float32 volume. Hours with zero volume are padding for closed
markets (weekends) and are dropped.
"""
from __future__ import annotations

import lzma
import time

import numpy as np
import pandas as pd

URL_ROOT = "https://datafeed.dukascopy.com/datafeed"
UA = "fx-paper-trader research (github.com/66088kobayashi-ship-it/fx-paper-trader)"
RECORD = np.dtype([("t", ">i4"), ("o", ">i4"), ("c", ">i4"), ("l", ">i4"), ("h", ">i4"), ("v", ">f4")])
COLUMNS = ["open", "high", "low", "close", "volume"]


def month_url(symbol: str, year: int, month: int, side: str = "BID") -> str:
    """month: 1..12."""
    return f"{URL_ROOT}/{symbol.upper()}/{year:04d}/{month - 1:02d}/{side.upper()}_candles_hour_1.bi5"


def decode_hours(raw: bytes, year: int, month: int, factor: float = 1000.0) -> pd.DataFrame:
    """bi5 bytes of one month -> DataFrame (index = bar start, UTC) of traded hours."""
    if not raw:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz="UTC"))
    data = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(raw)
    n = len(data) // RECORD.itemsize
    rec = np.frombuffer(data[: n * RECORD.itemsize], dtype=RECORD)
    start = pd.Timestamp(year=year, month=month, day=1, tz="UTC")
    idx = start + pd.to_timedelta(rec["t"].astype(np.int64), unit="s")
    out = pd.DataFrame({"open": rec["o"] / factor, "high": rec["h"] / factor, "low": rec["l"] / factor,
                        "close": rec["c"] / factor, "volume": rec["v"].astype(float)}, index=pd.DatetimeIndex(idx))
    out = out[(out["volume"] > 0) & (out[["open", "high", "low", "close"]] > 0).all(axis=1)]
    return out[~out.index.duplicated(keep="last")].sort_index()


def encode_hours(df: pd.DataFrame, year: int, month: int, factor: float = 1000.0) -> bytes:
    """Inverse of decode_hours (for tests and offline fixtures)."""
    start = pd.Timestamp(year=year, month=month, day=1, tz="UTC")
    rec = np.zeros(len(df), dtype=RECORD)
    rec["t"] = ((df.index - start).total_seconds()).astype(np.int64)
    for k, c in (("o", "open"), ("c", "close"), ("l", "low"), ("h", "high")):
        rec[k] = np.round(df[c].to_numpy() * factor).astype(np.int64)
    rec["v"] = df["volume"].to_numpy() if "volume" in df else 1.0
    return lzma.compress(rec.tobytes(), format=lzma.FORMAT_ALONE)


def fetch_month(session, symbol: str, year: int, month: int, side: str = "BID", retries: int = 4) -> bytes:
    """Raw bytes of one month (b"" when the server has no file)."""
    url = month_url(symbol, year, month, side)
    last = None
    for i in range(retries):
        try:
            resp = session.get(url, headers={"User-Agent": UA}, timeout=60)
            if resp.status_code == 404:
                return b""
            if resp.status_code in (403, 429, 503):  # throttled: back off and try again, slowly
                last = RuntimeError(f"HTTP {resp.status_code}")
                time.sleep(60 * (i + 1))
                continue
            resp.raise_for_status()
            return resp.content
        except Exception as e:  # network errors: retry with backoff
            last = e
            time.sleep(5 * 2**i)
    raise RuntimeError(f"{url}: {last!r}")


def fetch_hours(symbol: str, start: tuple[int, int], end: tuple[int, int], side: str = "BID",
                pause: float = 2.0, log=print) -> pd.DataFrame:
    """Hourly candles for every month from start=(year, month) to end, inclusive."""
    import requests

    frames = []
    y, m = start
    with requests.Session() as s:
        while (y, m) <= end:
            raw = fetch_month(s, symbol, y, m, side)
            df = decode_hours(raw, y, m)
            frames.append(df)
            if m == 1 or (y, m) == end or not frames[:-1]:
                log(f"[dukascopy] {symbol} {y}-{m:02d}: {len(df)} hours ({len(raw)} bytes)")
            time.sleep(pause)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out = pd.concat(frames)
    return out[~out.index.duplicated(keep="last")].sort_index()
