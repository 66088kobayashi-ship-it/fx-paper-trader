"""Cross-sectional FX carry on 8 currencies, account in JPY.

Each currency c is held as a position in c vs JPY (price cJPY). A leg with
weight w (fraction of equity, + long / - short) earns per day
    w * (spot return of cJPY) + w * (i_c - i_JPY) * days/365 - |w| * markup * days/365
so a long-c1 / short-c2 book earns the c1-c2 spot move plus i_c1 - i_c2,
exactly like holding the c1/c2 cross. Rates are central-bank policy rates
(BIS WS_CBPOL), taken as of the signal day: no look-ahead.

Modes
  neutral : long the k highest-yielding, short the k lowest-yielding (8 incl. JPY)
  jpy     : long the k highest-yielding, funded in JPY (classic yen carry trade)
Rebalance on the last trading day of each week/month/quarter; weights apply from
the next day. Optional momentum filter m: a long leg is kept only if its trailing
m-day spot return is positive (relative to the 8-currency average in neutral
mode, vs JPY in jpy mode); short legs need it negative. Filtered legs go to cash.
"""
from __future__ import annotations

import io
import time
import zipfile

import numpy as np
import pandas as pd

CCYS = ["USD", "EUR", "GBP", "AUD", "NZD", "CAD", "CHF", "JPY"]
BIS_AREA = {"USD": "US", "EUR": "XM", "GBP": "GB", "JPY": "JP", "AUD": "AU", "NZD": "NZ", "CAD": "CA", "CHF": "CH"}


BULK_URL = "https://data.bis.org/static/bulk/WS_CBPOL_csv_col.zip"
BULK_MAX_AGE_DAYS = 30  # older than this = too stale to carry forward


# ------------------------------------------------------------------ data
def _wide(long: pd.DataFrame) -> pd.DataFrame:
    """Long frame (area, date, rate) -> daily rates per currency, forward-filled."""
    inv = {v: k for k, v in BIS_AREA.items()}
    long = long.assign(ccy=long["area"].map(inv))
    wide = long.dropna(subset=["ccy"]).pivot_table(index="date", columns="ccy", values="rate", aggfunc="last").sort_index()
    missing = [c for c in CCYS if c not in wide.columns]
    if missing:
        raise RuntimeError(f"BIS response lacks {missing}")
    return wide[CCYS].ffill()


def _parse_bis_bulk(data: bytes, start: str, today: pd.Timestamp) -> pd.DataFrame:
    """BIS bulk zip (one row per series, one column per date) -> same frame as the API."""
    with zipfile.ZipFile(io.BytesIO(data)) as z, z.open(z.namelist()[0]) as f:
        df = pd.read_csv(f, dtype=str, encoding="utf-8-sig")
    code = lambda col: df[col].astype(str).str.split(":").str[0].str.strip()  # noqa: E731
    df = df[(code("FREQ") == "D") & code("REF_AREA").isin(BIS_AREA.values())]
    dates = [c for c in df.columns if len(c) == 10 and c[4] == "-" and c >= start]
    long = df[["REF_AREA", *dates]].melt(id_vars="REF_AREA", var_name="date", value_name="rate")
    long["area"] = long["REF_AREA"].str.split(":").str[0].str.strip()
    long["rate"] = pd.to_numeric(long["rate"], errors="coerce") / 100.0
    long = long.dropna(subset=["rate"])
    last = long.groupby("area")["date"].max()
    stale = last[last < (today - pd.Timedelta(days=BULK_MAX_AGE_DAYS)).strftime("%Y-%m-%d")]
    if len(stale):
        raise RuntimeError(f"BIS bulk file is stale: {stale.to_dict()}")
    return _wide(long)


def _parse_bis_csv(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text))
    cols = {c.upper(): c for c in df.columns}

    def pick(*names):
        for n in names:
            for k, c in cols.items():
                if k == n or k.startswith(n + ":") or k.endswith(":" + n):
                    return c
        raise KeyError(f"none of {names} in {list(df.columns)[:12]}")

    area, period, value = pick("REF_AREA"), pick("TIME_PERIOD"), pick("OBS_VALUE")
    out = df[[area, period, value]].copy()
    out.columns = ["area", "date", "rate"]
    out["area"] = out["area"].astype(str).str.split(":").str[0].str.strip()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out["rate"] = pd.to_numeric(out["rate"], errors="coerce") / 100.0
    return out.dropna()


def fetch_policy_rates(start: str = "2000-01-01", retries: int = 3) -> pd.DataFrame:
    """Daily policy rates (decimal) for CCYS from BIS. Columns = CCYS, index = date str."""
    import requests

    key = "D." + "+".join(BIS_AREA[c] for c in CCYS)
    urls = [
        (f"https://stats.bis.org/api/v1/data/WS_CBPOL/{key}/all", {"startPeriod": start, "format": "csv"}, {}),
        (f"https://stats.bis.org/api/v1/data/WS_CBPOL/{key}/all", {"startPeriod": start}, {"Accept": "application/vnd.sdmx.data+csv;version=1.0.0"}),
        (f"https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/{key}", {"c[TIME_PERIOD]": f"ge:{start}"}, {"Accept": "application/vnd.sdmx.data+csv;version=2.0.0"}),
    ]
    errors = []
    for url, params, headers in urls:
        for i in range(retries):
            try:
                resp = requests.get(url, params=params, headers={"User-Agent": "fx-paper-trader research", **headers}, timeout=60)
                resp.raise_for_status()
                wide = _wide(_parse_bis_csv(resp.text))
                print(f"[carry] BIS policy rates: {wide.index[0]}..{wide.index[-1]} via {url.split('/api/')[1][:40]}")
                return wide
            except Exception as e:
                errors.append(f"{url[:60]}: {e!r}"[:300])
                time.sleep(3 * (i + 1))
    # the API is down: BIS publishes the same dataset as a bulk file
    try:
        resp = requests.get(BULK_URL, headers={"User-Agent": "fx-paper-trader research"}, timeout=120)
        resp.raise_for_status()
        wide = _parse_bis_bulk(resp.content, start, pd.Timestamp.now(tz="UTC").tz_localize(None))
        print(f"[carry] BIS policy rates from the BULK FILE (API failed): {wide.index[0]}..{wide.index[-1]}")
        return wide
    except Exception as e:
        errors.append(f"bulk: {e!r}"[:300])
    raise RuntimeError("BIS fetch failed: " + " | ".join(errors[-3:]))


def currency_prices(frames: dict) -> pd.DataFrame:
    """cJPY close for each currency from the research pair frames (USD/JPY, EUR/USD, ...)."""
    s = {name: f["df"].set_index("date")["close"] for name, f in frames.items()}
    need = ["USD/JPY", "EUR/USD", "GBP/USD", "AUD/USD", "NZD/USD", "USD/CAD", "USD/CHF"]
    missing = [n for n in need if n not in s]
    if missing:
        raise RuntimeError(f"missing pairs for carry: {missing}")
    px = pd.DataFrame({n: s[n] for n in need}).sort_index().ffill().dropna()
    uj = px["USD/JPY"]
    out = pd.DataFrame(
        {
            "USD": uj,
            "EUR": px["EUR/USD"] * uj,
            "GBP": px["GBP/USD"] * uj,
            "AUD": px["AUD/USD"] * uj,
            "NZD": px["NZD/USD"] * uj,
            "CAD": uj / px["USD/CAD"],
            "CHF": uj / px["USD/CHF"],
            "JPY": 1.0,
        },
        index=px.index,
    )
    return out[CCYS]


# ------------------------------------------------------------------ simulation
def signal_days(index: pd.Index, freq: str) -> np.ndarray:
    """Boolean mask: last trading day of each week (W), month (M) or quarter (Q)."""
    d = pd.to_datetime(pd.Series(index))
    if freq == "W":
        key = d.dt.isocalendar().year.astype(str) + "-" + d.dt.isocalendar().week.astype(str)
    elif freq == "M":
        key = d.dt.strftime("%Y-%m")
    elif freq == "Q":
        key = d.dt.year.astype(str) + "Q" + d.dt.quarter.astype(str)
    else:
        raise ValueError(freq)
    return (key != key.shift(-1)).to_numpy()


def target_weights(rates: pd.DataFrame, px: pd.DataFrame, mask: np.ndarray, k: int, mode: str, mom: int) -> pd.DataFrame:
    tie = pd.Series(-np.arange(len(CCYS)) * 1e-9, index=CCYS)  # deterministic tie-break
    trail = px / px.shift(mom) - 1.0 if mom else None
    rows = {}
    for i in np.flatnonzero(mask):
        dt = px.index[i]
        rt = rates.iloc[i]
        if rt.isna().any():
            continue
        score = (rt + tie).sort_values(ascending=False)
        w = pd.Series(0.0, index=CCYS)
        if mode == "neutral":
            longs, shorts = list(score.index[:k]), list(score.index[-k:])
        else:
            longs, shorts = [c for c in score.index if c != "JPY"][:k], []
        rel = None
        if mom:
            tr = trail.iloc[i]
            rel = tr - tr.mean() if mode == "neutral" else tr
        for c in longs:
            if rel is None or rel[c] > 0:
                w[c] = 1.0 / k
        for c in shorts:
            if rel is None or rel[c] < 0:
                w[c] = -1.0 / k
        # the JPY column has zero P&L in a JPY account (price 1, rate diff 0);
        # it is kept so markup and turnover count the yen leg of the cross.
        rows[dt] = w
    return pd.DataFrame(rows).T.reindex(columns=CCYS)


def simulate(px: pd.DataFrame, rates: pd.DataFrame, weights_at_signal: pd.DataFrame, start: str,
             cost_bps: float = 1.0, markup: float = 0.005, capital: float = 1_000_000.0) -> dict:
    """Daily P&L of the weight path. Returns equity Series and decomposition."""
    w = weights_at_signal.reindex(px.index).ffill().shift(1).fillna(0.0)  # apply from the next day
    d = pd.to_datetime(pd.Series(px.index, index=px.index))
    days = d.diff().dt.days.fillna(1).clip(lower=1)
    spot = px.pct_change().fillna(0.0)
    diff = rates.sub(rates["JPY"], axis=0).shift(1).fillna(0.0)  # rate in effect overnight
    carry = diff.mul(days / 365.0, axis=0)
    spot_pnl = (w * spot).sum(axis=1)
    carry_pnl = (w * carry).sum(axis=1)
    markup_pnl = -(w.abs().sum(axis=1)) * markup * days / 365.0
    cost_pnl = -w.diff().abs().sum(axis=1) * cost_bps / 1e4
    ret = spot_pnl + carry_pnl + markup_pnl + cost_pnl
    sel = px.index >= start
    ret = ret[sel]
    equity = capital * (1.0 + ret).cumprod()
    return {
        "equity": equity,
        "ret": ret,
        "spot": float(spot_pnl[sel].sum()),
        "carry": float(carry_pnl[sel].sum()),
        "costs": float((markup_pnl + cost_pnl)[sel].sum()),
        "weights": w[sel],
        "turnover_per_year": float(w.diff().abs().sum(axis=1)[sel].sum() / max(len(ret) / 260.0, 1e-9)),
        "avg_carry": float((w[sel] * diff[sel]).sum(axis=1).mean()),
    }


def run_carry(px, rates, start, k=3, freq="M", mom=0, mode="neutral", cost_bps=1.0, markup=0.005, capital=1_000_000.0) -> dict:
    rates = rates.reindex(px.index).ffill()
    mask = signal_days(px.index, freq)
    tw = target_weights(rates, px, mask, k, mode, mom)
    out = simulate(px, rates, tw, start, cost_bps, markup, capital)
    out["targets"] = tw
    return out
