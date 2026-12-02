"""Data guards run before any state is written.

Hard problems raise DataError: the run fails, nothing is recorded, and the
failure alert fires. Soft problems are returned as warnings and written to
alerts.md so the workflow can open an issue while the run continues.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ALERTS = Path("alerts.md")


class DataError(RuntimeError):
    pass


def check_ohlc(df: pd.DataFrame, name: str, *, price_range: tuple[float, float], hard_ret: float, warn_ret: float,
               recent: int = 5) -> list[str]:
    """df: date, open, high, low, close (completed bars). Checks the most recent bars."""
    warns: list[str] = []
    if df is None or len(df) < 2:
        raise DataError(f"{name}: no data")
    tail = df.tail(recent + 1)
    cols = ["open", "high", "low", "close"]
    if tail[cols].isna().any().any():
        raise DataError(f"{name}: missing values in recent bars {list(tail.loc[tail[cols].isna().any(axis=1), 'date'])}")
    if (tail[cols] <= 0).any().any():
        raise DataError(f"{name}: non-positive prices in recent bars")
    lo, hi = price_range
    last = float(tail["close"].iloc[-1])
    if not (lo <= last <= hi):
        raise DataError(f"{name}: last close {last} outside plausible range {price_range} (unit change?)")
    if not tail["date"].is_monotonic_increasing or tail["date"].duplicated().any():
        raise DataError(f"{name}: dates not strictly increasing")
    ret = tail["close"].pct_change().iloc[1:]
    for d, x in zip(tail["date"].iloc[1:], ret):
        if abs(x) > hard_ret:
            raise DataError(f"{name}: {d} close-to-close move {x:+.1%} exceeds {hard_ret:.0%} (bad tick?)")
        if abs(x) > warn_ret:
            warns.append(f"{name}: {d} large move {x:+.1%}")
    return warns


def check_panel(px: pd.DataFrame, name: str, *, since: str | None, hard_ret: float, warn_ret: float) -> list[str]:
    """Wide close-price panel (date index). Checks rows after `since` (the new rows about to be used)."""
    warns: list[str] = []
    if px is None or px.empty:
        raise DataError(f"{name}: no data")
    rets = px.pct_change(fill_method=None)
    new = rets[rets.index > since] if since else rets.tail(5)
    for d, row in new.iterrows():
        for col, x in row.items():
            if pd.isna(x):
                continue
            if abs(x) > hard_ret:
                raise DataError(f"{name}: {col} {d} move {x:+.1%} exceeds {hard_ret:.0%} (bad tick?)")
            if abs(x) > warn_ret:
                warns.append(f"{name}: {col} {d} large move {x:+.1%}")
    last = px.iloc[-1]
    missing = [c for c in px.columns if pd.isna(last[c])]
    if len(missing) > len(px.columns) // 2:
        raise DataError(f"{name}: latest row missing for most series {missing}")
    if missing:
        warns.append(f"{name}: latest row missing for {missing}")
    return warns


def check_rate(value: float, name: str, lo: float = -0.02, hi: float = 0.25) -> None:
    if value is None or not np.isfinite(value) or not (lo <= value <= hi):
        raise DataError(f"{name}: rate {value} outside [{lo}, {hi}] (unit change?)")


def staleness(last_date: str | None, today: date, max_days: int, name: str) -> list[str]:
    if not last_date:
        return []
    age = (today - date.fromisoformat(last_date)).days
    return [f"{name}: latest data is {age} days old ({last_date})"] if age > max_days else []


def write_alerts(warns: list[str], source: str) -> None:
    if not warns:
        return
    with ALERTS.open("a") as f:
        f.write(f"### {source}\n")
        for w in warns:
            f.write(f"- {w}\n")
    for w in warns:
        print(f"[warn] {w}")
