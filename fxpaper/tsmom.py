"""etf_tsmom_v1 — time-series momentum on 20 US ETFs (see PREREGISTRATION.md).

Do not change the defaults below: they are the pre-registered rules.
"""
from __future__ import annotations

import math
import time

import numpy as np
import pandas as pd

def _end() -> str:
    """yfinance treats `end` as exclusive; ask for two days ahead so today's bar is never cut off."""
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")


UNIVERSE = {
    "SPY": "株式", "IWM": "株式", "EFA": "株式", "EEM": "株式", "EWJ": "株式",
    "TLT": "債券", "IEF": "債券", "LQD": "債券", "TIP": "債券", "EMB": "債券",
    "GLD": "商品", "SLV": "商品", "USO": "商品", "DBC": "商品", "DBA": "商品",
    "UUP": "通貨", "FXE": "通貨", "FXY": "通貨", "FXA": "通貨",
    "VNQ": "不動産",
}
CLASSES = ["株式", "債券", "商品", "通貨", "不動産"]

SOURCES: dict[str, str] = {}  # data source actually used per symbol in the last fetch

# pre-registered parameters
LOOKBACK = 252
VOL_COM = 60
COV_WINDOW = 252
TARGET_VOL = 0.10
MIN_HIST = 312
GROSS_CAP = {"A": 2.0, "B": 1.0}
COST_BPS = 5.0
BORROW = 0.005


# ------------------------------------------------------------------ data
def fetch_prices(symbols: list[str], start: str = "2003-01-01", retries: int = 3) -> pd.DataFrame:
    import yfinance as yf

    cols = {}
    for sym in symbols:
        last = None
        for i in range(retries):
            try:
                h = yf.Ticker(sym).history(start=start, end=_end(), interval="1d", auto_adjust=True, actions=False)
                h = h.dropna(subset=["Close"])
                if h.empty:
                    raise RuntimeError("empty")
                cols[sym] = pd.Series(h["Close"].astype(float).to_numpy(), index=pd.DatetimeIndex(h.index).strftime("%Y-%m-%d"))
                break
            except Exception as e:
                last = e
                time.sleep(4 * (i + 1))
        if sym not in cols:
            try:
                from .data import stooq_daily

                raw = stooq_daily(sym.lower() + ".us", start)
                cols[sym] = pd.Series(raw["close"].astype(float).to_numpy(), index=pd.to_datetime(raw["date"]).dt.strftime("%Y-%m-%d"))
                SOURCES[sym] = "stooq"
                print(f"[etf] {sym}: Yahoo failed ({last!r}); using Stooq")
            except Exception as e:
                print(f"[etf] {sym}: fetch failed {last!r}; Stooq {e!r}")
        else:
            SOURCES[sym] = "yahoo"
    if not cols:
        raise RuntimeError("no ETF data")
    px = pd.DataFrame(cols).sort_index()
    return px.where(px > 0)


# ------------------------------------------------------------------ engine
def month_ends(index: pd.Index) -> np.ndarray:
    m = pd.Series(pd.to_datetime(pd.Series(index)).dt.strftime("%Y-%m"))
    return (m != m.shift(-1)).to_numpy()


def daily_rf(rf_annual: pd.Series, index: pd.Index) -> pd.Series:
    """Daily risk-free return for holding from the previous row to this row."""
    rf = rf_annual.reindex(index.union(rf_annual.index)).sort_index().ffill().reindex(index).bfill()
    days = pd.to_datetime(pd.Series(index, index=index)).diff().dt.days.fillna(1).clip(lower=1)
    return rf.shift(1).bfill() * days / 365.0


def signals(px: pd.DataFrame, rf_d: pd.Series, lookback: int) -> pd.DataFrame:
    tr = px / px.shift(lookback) - 1.0
    rf_cum = np.exp(np.log1p(rf_d).rolling(lookback).sum()) - 1.0
    return np.sign(tr.sub(rf_cum, axis=0))


def weights_path(px: pd.DataFrame, rf_d: pd.Series, mode: str, lookback: int = LOOKBACK,
                 target: float = TARGET_VOL, exclude: tuple = ()) -> pd.DataFrame:
    rets = px.pct_change(fill_method=None)
    sig = signals(px, rf_d, lookback)
    vol = np.sqrt(252.0 * (rets ** 2).ewm(com=VOL_COM, min_periods=VOL_COM).mean())
    hist = px.notna().cumsum()
    mask = month_ends(px.index)
    cap = GROSS_CAP[mode]
    out = {}
    pos = {d: i for i, d in enumerate(px.index)}
    for d in px.index[mask]:
        i = pos[d]
        if i < COV_WINDOW:
            continue
        elig = [c for c in px.columns if c not in exclude and hist.at[d, c] >= max(MIN_HIST, lookback + VOL_COM)
                and pd.notna(vol.at[d, c]) and vol.at[d, c] > 0 and pd.notna(sig.at[d, c])]
        w = pd.Series(0.0, index=px.columns)
        if elig:
            n = len(elig)
            raw = pd.Series({c: sig.at[d, c] / vol.at[d, c] / n for c in elig})
            if mode == "B":
                raw = raw[raw > 0]
            if len(raw):
                win = rets.iloc[i - COV_WINDOW + 1: i + 1][raw.index]
                cov = win.cov().to_numpy() * 252.0
                pv = float(np.sqrt(max(raw.to_numpy() @ cov @ raw.to_numpy(), 0.0)))
                if pv > 0:
                    wt = raw * (target / pv)
                    gross = wt.abs().sum() if mode == "A" else wt.sum()
                    if gross > cap:
                        wt *= cap / gross
                    w[wt.index] = wt
        out[d] = w
    return pd.DataFrame(out).T


def simulate(px: pd.DataFrame, rf_d: pd.Series, targets: pd.DataFrame, start: str, end: str,
             cost_bps: float = COST_BPS, borrow: float = BORROW) -> dict:
    rets = px.pct_change(fill_method=None)
    w = targets.reindex(px.index).ffill().shift(1).fillna(0.0)
    days = pd.to_datetime(pd.Series(px.index, index=px.index)).diff().dt.days.fillna(1).clip(lower=1)
    excess = rets.sub(rf_d, axis=0)
    leg = (w * excess).fillna(0.0)
    cost = w.diff().abs().sum(axis=1).fillna(0.0) * cost_bps / 1e4
    short_fee = w.clip(upper=0).abs().sum(axis=1) * borrow * days / 365.0
    ret = rf_d + leg.sum(axis=1) - cost - short_fee
    sel = (px.index >= start) & (px.index <= end)
    return {"ret": ret[sel], "rf": rf_d[sel], "leg": leg[sel], "w": w[sel], "cost": float(cost[sel].sum())}


def stats(ret: pd.Series, rf: pd.Series, spy_ret: pd.Series | None = None) -> dict:
    if len(ret) < 20:
        return {"sharpe": None, "cagr": None, "max_dd": None, "vol": None, "corr_spy": None, "worst_month": None, "days": len(ret)}
    ex = ret - rf
    sd = ex.std(ddof=1)
    eq = (1 + ret).cumprod()
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq.to_numpy()]))
    dd = (np.concatenate([[1.0], eq.to_numpy()]) / peak - 1).min()
    years = max((pd.Timestamp(ret.index[-1]) - pd.Timestamp(ret.index[0])).days, 1) / 365.25
    e = pd.Series(eq.to_numpy(), index=pd.to_datetime(ret.index)).resample("ME").last()
    mret = e / e.shift(1).fillna(1.0) - 1
    out = {
        "sharpe": float(ex.mean() / sd * math.sqrt(252)) if sd > 0 else None,
        "cagr": float(eq.iloc[-1] ** (1 / years) - 1) if years > 0.5 else float(eq.iloc[-1] - 1),
        "total": float(eq.iloc[-1] - 1),
        "max_dd": float(dd),
        "vol": float(ret.std(ddof=1) * math.sqrt(252)),
        "worst_month": float(mret.min()),
        "days": len(ret),
        "start": ret.index[0],
        "end": ret.index[-1],
    }
    if spy_ret is not None:
        a = pd.concat([ret, spy_ret], axis=1).dropna()
        out["corr_spy"] = float(a.iloc[:, 0].corr(a.iloc[:, 1])) if len(a) > 20 else None
    return out


def fixed_weights(px: pd.DataFrame, spec: dict | str) -> pd.DataFrame:
    """Month-end target weights for benchmarks. spec: {sym: w} or 'ew' (equal weight of listed ETFs)."""
    mask = month_ends(px.index)
    hist = px.notna().cumsum()
    rows = {}
    for d in px.index[mask]:
        w = pd.Series(0.0, index=px.columns)
        if spec == "ew":
            elig = [c for c in px.columns if hist.at[d, c] >= MIN_HIST]
            if elig:
                w[elig] = 1.0 / len(elig)
        else:
            for k, v in spec.items():
                if k in w.index and hist.at[d, k] > 0:
                    w[k] = v
        rows[d] = w
    return pd.DataFrame(rows).T
