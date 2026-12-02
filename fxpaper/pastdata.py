"""Proxy data for the v2-past test (1975-2006). See PREREGISTRATION.md, v2-past.

Builds total-return price indexes (USD) for 14 proxies from Yahoo indices,
FRED series and Shiller's S&P 500 dividends. Nothing after END is kept.
"""
from __future__ import annotations

import io
import time

import numpy as np
import pandas as pd

END = "2006-12-31"
FX_FLOAT = "1973-03-01"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
SHILLER_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv"
EUR_DEM = 1.95583

ASSETS = {
    "SPX": ("米国株", "株式"), "N225": ("日本株", "株式"), "FTSE": ("英国株", "株式"), "HSI": ("香港株", "株式"), "DAX": ("ドイツ株", "株式"),
    "UST10": ("米国債10年", "債券"), "UST5": ("米国債5年", "債券"),
    "JPY": ("円", "通貨"), "DEM": ("マルク/ユーロ", "通貨"), "GBP": ("ポンド", "通貨"), "CHF": ("スイスフラン", "通貨"),
    "CAD": ("カナダドル", "通貨"), "AUD": ("豪ドル", "通貨"),
    "WTI": ("原油", "商品"),
}
YAHOO = {"SPX": "^GSPC", "N225": "^N225", "FTSE": "^FTSE", "HSI": "^HSI", "DAX": "^GDAXI"}


def _get(url: str, retries: int = 2, params: dict | None = None) -> str:
    import requests

    last = None
    for i in range(retries):
        t0 = time.time()
        try:
            r = requests.get(url, params=params, timeout=(10, 40), headers={"User-Agent": "Mozilla/5.0 (fx-paper-trader research)"})
            r.raise_for_status()
            print(f"[past]     GET {url[:80]} ok {time.time() - t0:.1f}s", flush=True)
            return r.text
        except Exception as e:
            last = e
            print(f"[past]     GET {url[:80]} failed {time.time() - t0:.1f}s {e!r}"[:200], flush=True)
            time.sleep(3)
    raise RuntimeError(f"GET {url} failed: {last!r}")


def fred(series_id: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(_get(FRED_URL.format(series_id))))
    date_col = df.columns[0]
    val_col = series_id if series_id in df.columns else df.columns[-1]
    s = pd.Series(pd.to_numeric(df[val_col], errors="coerce").to_numpy(), index=pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d"))
    return s.dropna()


def yahoo(symbol: str) -> pd.Series:
    import yfinance as yf

    last = None
    for i in range(2):
        try:
            h = yf.Ticker(symbol).history(start="1950-01-01", end="2007-01-10", interval="1d", auto_adjust=False, actions=False)
            h = h.dropna(subset=["Close"])
            if h.empty:
                raise RuntimeError("empty")
            s = pd.Series(h["Close"].astype(float).to_numpy(), index=pd.DatetimeIndex(h.index).strftime("%Y-%m-%d"))
            return s[~s.index.duplicated(keep="last")]
        except Exception as e:
            last = e
            time.sleep(4 * (i + 1))
    raise RuntimeError(f"yahoo {symbol}: {last!r}")


BIS_FX = {"JPY": "JP", "DEM": "DE", "EUR": "XM", "GBP": "GB", "CHF": "CH", "CAD": "CA", "AUD": "AU"}


def bis_fx() -> dict[str, pd.Series]:
    """Fallback FX source: BIS daily bilateral rates (national currency per USD)."""
    from .carry import _parse_bis_csv

    areas = "+".join(BIS_FX.values())
    tries = [
        (f"https://stats.bis.org/api/v1/data/WS_XRU/D.{areas}..A/all", {"startPeriod": "1971-01-01", "endPeriod": "2007-01-31", "format": "csv"}),
        (f"https://stats.bis.org/api/v1/data/WS_XRU_D/D.{areas}..A/all", {"startPeriod": "1971-01-01", "endPeriod": "2007-01-31", "format": "csv"}),
    ]
    err = None
    for url, params in tries:
        try:
            long = _parse_bis_csv(_get(url, params=params))
            long["rate"] = long["rate"] * 100.0  # undo the /100 applied for policy rates
            out = {}
            for ccy, area in BIS_FX.items():
                s = long[long["area"] == area].set_index("date")["rate"].sort_index()
                s = s[~s.index.duplicated(keep="last")]
                if len(s):
                    out[ccy] = s
            if out:
                return out
        except Exception as e:
            err = e
    raise RuntimeError(f"BIS FX failed: {err!r}")


def shiller_yield() -> pd.Series:
    """Monthly dividend yield D/P (decimal), indexed by YYYY-MM."""
    df = pd.read_csv(io.StringIO(_get(SHILLER_URL)))
    df = df.dropna(subset=["SP500", "Dividend"])
    y = (df["Dividend"] / df["SP500"]).to_numpy()
    return pd.Series(y, index=pd.to_datetime(df["Date"]).dt.strftime("%Y-%m").to_numpy())


def synth_bond(yield_pct: pd.Series, maturity: float, days: pd.Series) -> pd.Series:
    """Daily total return of a constant-maturity par bond rolled every day (pre-registered formula)."""
    y = yield_pct / 100.0
    c = y.shift(1)
    n = 2 * maturity
    disc = (1 + y / 2) ** (-n)
    price = (c / y) * (1 - disc) + disc
    price = price.where(y.abs() > 1e-9, 1.0)
    return price - 1 + c * days / 365.0


def build(check_only: bool = False) -> tuple[pd.DataFrame, pd.Series, dict]:
    """Return (total-return price index per asset, rf annual decimal, info per series)."""
    info: dict = {}
    raw: dict[str, pd.Series] = {}

    def attempt(key, fn, *args):
        try:
            s = fn(*args)
            raw[key] = s
            info[key] = {"first": s.index[0], "last": s.index[-1], "n": int(len(s))}
        except Exception as e:
            info[key] = {"error": str(e)[:200]}
            print(f"[past] {key}: FAILED {e!r}"[:300], flush=True)

    for k, sym in YAHOO.items():
        print(f"[past] fetching {k} ({sym})", flush=True)
        attempt(k, yahoo, sym)
    print("[past] fetching SHILLER", flush=True)
    attempt("SHILLER", shiller_yield)
    print("[past] probing FRED (DGS10)", flush=True)
    attempt("DGS10", fred, "DGS10")
    fred_ok = "DGS10" in raw
    if fred_ok:
        for sid in ["DGS5", "DEXJPUS", "DEXGEUS", "DEXUSEU", "DEXUSUK", "DEXSZUS", "DEXCAUS", "DEXUSAL", "DCOILWTICO", "DTB3"]:
            print(f"[past] fetching FRED {sid}", flush=True)
            attempt(sid, fred, sid)
    else:
        print("[past] FRED unavailable -> fallbacks: yields ^TNX/^FVX, T-bill ^IRX, FX from BIS, oil dropped", flush=True)
        info["fallback"] = "FRED unavailable: Yahoo ^TNX/^FVX/^IRX, BIS WS_XRU FX, WTI dropped"
        for sid, sym in (("DGS10", "^TNX"), ("DGS5", "^FVX"), ("DTB3", "^IRX")):
            attempt(sid, yahoo, sym)
            if sid in info:
                info[sid]["source"] = sym
        try:
            fx = bis_fx()
            conv = {"JPY": "DEXJPUS", "CHF": "DEXSZUS", "CAD": "DEXCAUS"}  # per-USD, same as FRED
            for ccy, sid in conv.items():
                if ccy in fx:
                    raw[sid] = fx[ccy]
            if "DEM" in fx:
                # BIS reports Germany in euro-equivalent units for the whole history
                # (DEM per USD / 1.95583); convert back to DEM per USD like FRED DEXGEUS.
                raw["DEXGEUS"] = fx["DEM"] * EUR_DEM
            if "EUR" in fx:
                raw["DEXUSEU"] = 1.0 / fx["EUR"]          # FRED convention: USD per EUR
            if "GBP" in fx:
                raw["DEXUSUK"] = 1.0 / fx["GBP"]          # USD per GBP
            if "AUD" in fx:
                raw["DEXUSAL"] = 1.0 / fx["AUD"]          # USD per AUD
            for sid in ("DEXJPUS", "DEXSZUS", "DEXCAUS", "DEXGEUS", "DEXUSEU", "DEXUSUK", "DEXUSAL"):
                if sid in raw:
                    info[sid] = {"first": raw[sid].index[0], "last": raw[sid].index[-1], "n": int(len(raw[sid])), "source": "BIS"}
        except Exception as e:
            info["BIS_FX"] = {"error": str(e)[:200]}
            print(f"[past] BIS FX failed {e!r}"[:300], flush=True)
    if "DTB3" not in raw:
        try:
            import yfinance as yf

            h = yf.Ticker("^IRX").history(start="1955-01-01", end="2007-01-10", interval="1d", auto_adjust=False, actions=False)
            raw["DTB3"] = pd.Series(h["Close"].to_numpy(), index=pd.DatetimeIndex(h.index).strftime("%Y-%m-%d")).dropna()
            info["DTB3"] = {"first": raw["DTB3"].index[0], "last": raw["DTB3"].index[-1], "n": len(raw["DTB3"]), "fallback": "^IRX"}
        except Exception as e:
            info["DTB3_fallback"] = {"error": str(e)[:200]}

    # weekday calendar, nothing after END
    idx = pd.bdate_range("1960-01-01", END).strftime("%Y-%m-%d")
    days = pd.Series(pd.to_datetime(idx), index=idx).diff().dt.days.fillna(1)

    def on_cal(s: pd.Series) -> pd.Series:
        s = s[(s.index >= idx[0]) & (s.index <= END)]
        out = s.reindex(idx.union(s.index)).sort_index().ffill().reindex(idx)
        first = s.index[0] if len(s) else None
        return out.where(pd.Series(idx, index=idx) >= first) if first else out * np.nan

    px = {}
    # equities
    for k in YAHOO:
        if k in raw:
            px[k] = on_cal(raw[k])
    if "SPX" in px and "SHILLER" in raw:
        p = px["SPX"]
        months = pd.Series(idx, index=idx).str[:7]
        dy = raw["SHILLER"].reindex(months.to_numpy()).to_numpy()
        dy = pd.Series(dy, index=idx).ffill()
        r = p.pct_change(fill_method=None) + dy * days / 365.0
        px["SPX"] = (1 + r.fillna(0)).cumprod().where(p.notna())
    elif "SPX" in px:
        info["SPX"]["note"] = "no dividends (Shiller unavailable)"
    # bonds
    for k, sid, m in (("UST10", "DGS10", 10), ("UST5", "DGS5", 5)):
        if sid in raw:
            y = on_cal(raw[sid])
            r = synth_bond(y, m, days)
            px[k] = (1 + r.fillna(0)).cumprod().where(y.notna())
    # FX: USD value of one unit of foreign currency, floating era only
    def fx(series: pd.Series, invert: bool) -> pd.Series:
        s = on_cal(series)
        s = 1.0 / s if invert else s
        return s.where(pd.Series(idx, index=idx) >= FX_FLOAT)

    for k, sid, inv in (("JPY", "DEXJPUS", True), ("GBP", "DEXUSUK", False), ("CHF", "DEXSZUS", True), ("CAD", "DEXCAUS", True), ("AUD", "DEXUSAL", False)):
        if sid in raw:
            px[k] = fx(raw[sid], inv)
    if "DEXGEUS" in raw:
        dem = 1.0 / raw["DEXGEUS"][raw["DEXGEUS"].index <= "1998-12-31"]
        if "DEXUSEU" in raw:
            eur = raw["DEXUSEU"][raw["DEXUSEU"].index >= "1999-01-01"] / EUR_DEM
            dem = pd.concat([dem, eur])
        px["DEM"] = fx(dem, False)
    if "DCOILWTICO" in raw:
        px["WTI"] = on_cal(raw["DCOILWTICO"][raw["DCOILWTICO"] > 0])

    for sid in ("DGS10", "DGS5", "DTB3"):
        if sid in raw:
            s = raw[sid]
            info[sid]["levels"] = {d: (round(float(s[s.index <= d].iloc[-1]), 3) if (s.index <= d).any() else None) for d in ("1975-01-02", "1981-09-30", "2006-12-29")}
    if "DEXGEUS" in raw and "DEXUSEU" in raw:
        g, e = raw["DEXGEUS"], raw["DEXUSEU"]
        last_dem = g[g.index <= "1998-12-31"]
        first_eur = e[e.index >= "1999-01-01"]
        if len(last_dem) and len(first_eur):
            info["DEM_splice"] = {"usd_per_dem_1998": round(1 / float(last_dem.iloc[-1]), 5), "usd_per_dem_1999_from_eur": round(float(first_eur.iloc[0]) / EUR_DEM, 5),
                                  "dates": [last_dem.index[-1], first_eur.index[0]]}
    px = pd.DataFrame(px)[[k for k in ASSETS if k in px]]
    rf = on_cal(raw["DTB3"]) / 100.0 if "DTB3" in raw else pd.Series(0.0, index=idx)
    for k in px.columns:
        s = px[k].dropna()
        info.setdefault(k, {})
        info[k].update({"cal_first": s.index[0] if len(s) else None, "cal_n": int(len(s))})
    return px, rf.ffill().bfill(), info
