#!/usr/bin/env python3
"""Generate a synthetic USD/JPY-like daily OHLC CSV for offline testing."""
import argparse

import numpy as np
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument("out")
ap.add_argument("--start", default="2003-01-01")
ap.add_argument("--end", default="2026-12-02")
ap.add_argument("--seed", type=int, default=7)
a = ap.parse_args()

rng = np.random.default_rng(a.seed)
dates = pd.bdate_range(a.start, a.end)
n = len(dates)
# regime-switching drift so the trend system has something to do
drift = np.repeat(rng.normal(0, 0.0006, n // 120 + 1), 120)[:n]
noise = rng.standard_t(5, n) * 0.0045
logp = np.empty(n)
logp[0] = np.log(110)
for i in range(1, n):  # weak mean reversion keeps it in a USD/JPY-like range
    logp[i] = logp[i - 1] + drift[i] + noise[i] - 0.003 * (logp[i - 1] - np.log(115))
close = np.exp(logp)
open_ = np.concatenate([[close[0]], close[:-1]]) * np.exp(rng.normal(0, 0.0007, n))
wick = np.abs(rng.normal(0, 0.003, (2, n)))
high = np.maximum(open_, close) * (1 + wick[0])
low = np.minimum(open_, close) * (1 - wick[1])
pd.DataFrame({"Date": dates.strftime("%Y-%m-%d"), "Open": open_, "High": high, "Low": low, "Close": close}).round(3).to_csv(a.out, index=False)
print(f"wrote {n} bars to {a.out}")
