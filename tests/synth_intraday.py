"""Synthetic USD/JPY-like intraday candles for offline tests (no network).

Market hours: Sunday 21:00 UTC .. Friday 21:00 UTC. Volatility follows the
sessions (quiet late New York, busier London / New York). With `signal` > 0 a
learnable shape is planted, symmetric so it adds no overall drift: after three
bars in a row that each move more than half a typical bar in the same
direction, the next `hold` bars drift that way by signal x sigma each.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def bars(start: str, end: str, seed: int = 0, signal: float = 0.0, hold: int = 6, minutes: int = 15,
         base: float = 140.0, sigma: float = 0.04, decimals: int = 3) -> pd.DataFrame:
    idx = pd.date_range(start, end, freq=f"{minutes}min", tz="UTC", inclusive="left")
    wd, hr = idx.day_of_week, idx.hour
    closed = (wd == 5) | ((wd == 6) & (hr < 21)) | ((wd == 4) & (hr >= 21))
    idx = idx[~closed]
    n = len(idx)
    hr = idx.hour.to_numpy()
    season = np.select([hr < 7, hr < 12, hr < 17], [0.8, 1.2, 1.4], 0.6)
    rng = np.random.default_rng(seed)
    eps = rng.standard_t(5, n) / np.sqrt(5 / 3)
    vol = sigma * season
    ret = np.empty(n)
    up, dn, boost, sign = 0, 0, 0, 0
    for i in range(n):
        drift = sign * signal * vol[i] if boost > 0 else 0.0
        boost = max(boost - 1, 0)
        ret[i] = drift + vol[i] * eps[i]
        up = up + 1 if ret[i] > 0.5 * vol[i] else 0
        dn = dn + 1 if ret[i] < -0.5 * vol[i] else 0
        if signal > 0 and (up >= 3 or dn >= 3):
            boost, sign, up, dn = hold, (1 if up >= 3 else -1), 0, 0
    close = base + np.cumsum(ret)
    open_ = np.concatenate([[base], close[:-1]]) + rng.normal(0, 0.05 * sigma, n)
    wick = np.abs(rng.normal(0, 0.35, (2, n))) * vol
    high = np.maximum(open_, close) + wick[0]
    low = np.minimum(open_, close) - wick[1]
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": 1.0}, index=idx)
    return df.round(decimals)
