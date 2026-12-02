"""Causal indicators only: every value at bar t uses data up to and including bar t."""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    """Wilder ATR (RMA of true range)."""
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def prior_high(high: pd.Series, n: int) -> pd.Series:
    """Highest high of the previous n bars (excludes the current bar)."""
    if n <= 0:
        return pd.Series(np.nan, index=high.index)
    return high.rolling(n, min_periods=n).max().shift(1)


def prior_low(low: pd.Series, n: int) -> pd.Series:
    if n <= 0:
        return pd.Series(np.nan, index=low.index)
    return low.rolling(n, min_periods=n).min().shift(1)
