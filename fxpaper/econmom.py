"""fx_econmom_v1 — economic momentum (Dahlquist & Hasseltoft 2020), rules fixed in
PREREGISTRATION.md and tested only after the paper's sample (2017-04 onward).

Signal at each month-end t, per currency, from the OECD Key Short-Term Economic
Indicators (KEI, latest vintage):
  activity  = industrial production, retail trade volume, 1 / unemployment rate
  inflation = consumer prices (the paper also uses PPI; the OECD no longer
              publishes it, so CPI only). Where the KEI CPI has stopped, the OECD
              CPI database (COICOP 2018 version, national CPI, all items).
Per currency and component one series is used: the first candidate (KEI monthly,
KEI quarterly, then for CPI the CPI database monthly, quarterly; areas in order)
that starts by NEED_FROM and is still published; if none is still published, the
first that starts by NEED_FROM (used while it was published).
V_t is the latest value published by t: a monthly series uses reference month
t-2, a quarterly series the latest quarter that ended by t-3. A series whose
latest value is more than STALE months older than that is not used.
trend(index, h) = mean over the index's components of log(V_t / V_{t-h}),
h = 1..60. Each (index, h) is a sub-portfolio: long the n//2 currencies with the
highest trend and short the n//2 lowest (n = currencies with a trend, 8 when
complete), equal weights, $1 long and $1 short. The 120 sub-portfolios are
combined with weights proportional to 1 / ex-ante volatility (EWMA, lambda 0.94,
of each sub-portfolio's daily spot returns).

Weights use the fxpaper.carry format (weight per currency vs JPY, applied from
the day after the signal) and are simulated with carry.simulate.
"""
from __future__ import annotations

import io
import time
import warnings

import numpy as np
import pandas as pd

from . import carry as CY

KEI_FLOW = "OECD.SDD.STES,DSD_KEI@DF_KEI,4.0"
CPI18_FLOW = "OECD.SDD.TPS,DSD_PRICES_COICOP2018@DF_PRICES_C2018_ALL,1.0"
DATA_URL = "https://sdmx.oecd.org/public/rest/data/{flow}/{key}"
UA = "fx-paper-trader research (github.com/66088kobayashi-ship-it/fx-paper-trader)"

# currency -> OECD REF_AREA candidates (first usable wins)
AREAS = {
    "USD": ["USA"], "EUR": ["EA20", "EA19", "EA"], "GBP": ["GBR"], "JPY": ["JPN"],
    "AUD": ["AUS"], "NZD": ["NZL"], "CAD": ["CAN"], "CHF": ["CHE"],
}
# component -> (MEASURE, UNIT_MEASURE, ACTIVITY, ADJUSTMENT, TRANSFORMATION)
COMPONENTS = {
    "ip": ("PRVM", "IX", "BTE", "Y", "_Z"),
    "retail": ("TOVM", "IX", "G47", "Y", "_Z"),
    "unemp": ("UNEMP", "PT_LF", "_T", "Y", "_Z"),
    "cpi": ("CP", "IX", "_Z", "_Z", "_Z"),
}
# OECD CPI database (COICOP 2018): MEASURE, UNIT_MEASURE, EXPENDITURE, ADJUSTMENT, TRANSFORMATION
CPI18 = ("CPI", "IX", "_T", "N", "_Z")
CANDIDATES = {c: [("KEI", "M", spec), ("KEI", "Q", spec)] for c, spec in COMPONENTS.items()}
CANDIDATES["cpi"] += [("CPI18", "M", CPI18), ("CPI18", "Q", CPI18)]
INVERSE = {"unemp"}  # enters as log(1 / u)
INDICES = {"activity": ["ip", "retail", "unemp"], "inflation": ["cpi"]}
HORIZONS = range(1, 61)
LAG = {"M": 2, "Q": 3}  # months between the end of the reference period and use
STALE = 6  # months beyond the normal lag after which a series is not used
LAMBDA = 0.94
MIN_VOL_DAYS = 63  # active days before a sub-portfolio's EWMA volatility is used
NEED_FROM = "2011-12"  # a series must start by here (60-month trends at 2017-04)


# ------------------------------------------------------------------ data
def _pick(cols: dict, name: str) -> str:
    for k, c in cols.items():
        if k == name or k.startswith(name + ":") or k.endswith(":" + name):
            return c
    raise KeyError(f"{name} not in {list(cols.values())[:15]}")


def parse_sdmx_csv(text: str, source: str = "KEI") -> pd.DataFrame:
    """SDMX-CSV from the OECD API -> long frame source, area, freq, measure, unit,
    activity, adj, transf, period, value. The CPI database's EXPENDITURE goes to
    `activity`; only its national methodology (N) is kept."""
    df = pd.read_csv(io.StringIO(text), dtype=str)
    cols = {c.upper(): c for c in df.columns}
    act = "EXPENDITURE" if any(k == "EXPENDITURE" or k.startswith("EXPENDITURE:") for k in cols) else "ACTIVITY"
    names = ["REF_AREA", "FREQ", "MEASURE", "UNIT_MEASURE", act, "ADJUSTMENT", "TRANSFORMATION", "TIME_PERIOD", "OBS_VALUE"]
    out = df[[_pick(cols, n) for n in names]].copy()
    out.columns = ["area", "freq", "measure", "unit", "activity", "adj", "transf", "period", "value"]
    for c in out.columns[:-2]:
        out[c] = out[c].astype(str).str.split(":").str[0].str.strip()
    if any(k == "METHODOLOGY" or k.startswith("METHODOLOGY:") for k in cols):
        meth = df[_pick(cols, "METHODOLOGY")].astype(str).str.split(":").str[0].str.strip()
        out = out[meth.to_numpy() == "N"]
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    out.insert(0, "source", source)
    return out.dropna(subset=["value"]).reset_index(drop=True)


parse_kei_csv = parse_sdmx_csv


def _get(flow: str, key: str, start: str, source: str, errors: list, retries: int = 3) -> pd.DataFrame | None:
    import requests

    for i in range(retries):
        params = {"startPeriod": start, "format": "csvfile"} if i < retries - 1 else {"format": "csvfile"}
        try:
            resp = requests.get(DATA_URL.format(flow=flow, key=key), params=params,
                                headers={"User-Agent": UA, "Accept": "text/csv"}, timeout=180)
            resp.raise_for_status()
            long = parse_sdmx_csv(resp.text, source)
            if long.empty:
                raise RuntimeError("no rows")
            print(f"[econmom] {source} {key[:70]}: {len(long)} rows")
            return long
        except Exception as e:
            errors.append(f"{source} {key[:40]}: {e!r}"[:300])
            time.sleep(15 * (i + 1))
    return None


def fetch_kei(start: str = "1995-01") -> pd.DataFrame:
    """All KEI series needed (monthly and quarterly) in one request, per-measure
    requests as a fallback."""
    areas = "+".join(sorted({a for v in AREAS.values() for a in v}))
    dims = list(zip(*COMPONENTS.values()))
    part = lambda i: "+".join(sorted(set(dims[i])))  # noqa: E731
    errors = []
    one = _get(KEI_FLOW, f"{areas}.M+Q.{part(0)}.{part(1)}.{part(2)}.{part(3)}.{part(4)}", start, "KEI", errors)
    frames = [one] if one is not None else [_get(KEI_FLOW, f"{areas}.M+Q.{m}.{u}.{a}.{j}.{t}", start, "KEI", errors)
                                             for m, u, a, j, t in COMPONENTS.values()]
    frames = [f for f in frames if f is not None]
    if not frames:
        raise RuntimeError("OECD KEI fetch failed: " + " | ".join(errors[-4:]))
    return pd.concat(frames, ignore_index=True).drop_duplicates()


def fetch_cpi18(start: str = "1995-01") -> pd.DataFrame:
    """National CPI, all items, index, from the OECD CPI database (COICOP 2018)."""
    areas = "+".join(sorted({a for v in AREAS.values() for a in v}))
    m, u, e, j, t = CPI18
    errors = []
    out = _get(CPI18_FLOW, f"{areas}.M+Q.N.{m}.{u}.{e}.{j}.{t}", start, "CPI18", errors)
    if out is None:
        raise RuntimeError("OECD CPI fetch failed: " + " | ".join(errors[-3:]))
    return out


def fetch_all(start: str = "1995-01") -> pd.DataFrame:
    return pd.concat([fetch_kei(start), fetch_cpi18(start)], ignore_index=True)


def _ref_month(period: str, freq: str) -> str:
    """'2024-05' -> '2024-05'; '2024-Q2' -> '2024-06' (last month of the quarter)."""
    if freq == "Q":
        y, q = period.split("-Q")
        return f"{y}-{int(q) * 3:02d}"
    return period[:7]


def series_of(long: pd.DataFrame, area: str, freq: str, spec: tuple, source: str = "KEI") -> pd.Series:
    """Values indexed by reference month 'YYYY-MM' (quarterly: the quarter's last month)."""
    m, u, a, j, t = spec
    src = long["source"] if "source" in long else pd.Series("KEI", index=long.index)
    x = long[(src == source) & (long["area"] == area) & (long["freq"] == freq) & (long["measure"] == m) & (long["unit"] == u)
             & (long["activity"] == a) & (long["adj"] == j) & (long["transf"] == t)]
    if x.empty:
        return pd.Series(dtype=float)
    s = pd.Series(x["value"].to_numpy(), index=[_ref_month(p, freq) for p in x["period"]])
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s > 0]


def select_series(long: pd.DataFrame, now_month: str, need_from: str = NEED_FROM) -> dict:
    """(ccy, comp) -> {"source", "area", "freq", "s", "current"}: the first candidate
    (CANDIDATES order, areas in order) that starts by need_from and still has a
    value within LAG + STALE months of now_month; if none does, the first that
    starts by need_from (current=False). Pairs without either are left out."""
    out = {}
    now = pd.Period(now_month, "M")
    for ccy in CY.CCYS:
        for comp in COMPONENTS:
            first = None
            for source, freq, spec in CANDIDATES[comp]:
                hit = None
                for area in AREAS[ccy]:
                    s = series_of(long, area, freq, spec, source)
                    if s.empty or s.index[0] > need_from:
                        continue
                    cur = (now - pd.Period(s.index[-1], "M")).n <= LAG[freq] + STALE
                    cand = {"source": source, "area": area, "freq": freq, "s": s, "current": cur}
                    first = first or cand
                    if cur:
                        hit = cand
                        break
                if hit:
                    out[(ccy, comp)] = hit
                    break
            else:
                if first:
                    out[(ccy, comp)] = first
    return out


def asof(s: pd.Series, freq: str, months: pd.Index) -> pd.Series:
    """Value known at the end of each month in `months` ('YYYY-MM'): the latest
    observation whose reference month is <= month - LAG[freq], or NaN when that
    observation is more than STALE months older than expected."""
    if s.empty:
        return pd.Series(np.nan, index=months)
    lo = min(pd.Period(s.index[0], "M"), pd.Period(months[0], "M") - LAG[freq] - 1)
    hi = max(pd.Period(s.index[-1], "M"), pd.Period(months[-1], "M"))
    rng = pd.period_range(lo, hi, freq="M").strftime("%Y-%m")
    full = s.reindex(rng)
    age = pd.Series(np.where(full.notna(), np.arange(len(rng)), np.nan), index=rng).ffill()
    val = full.ffill()
    pos = pd.Series(np.arange(len(rng)), index=rng)
    want = pos.reindex(months).to_numpy() - LAG[freq]
    ok = (want >= 0) & ~np.isnan(want)
    out = np.full(len(months), np.nan)
    w = want[ok].astype(int)
    v = val.to_numpy()[w]
    a = age.to_numpy()[w]
    fresh = (w - a) <= STALE
    vals = np.where(fresh, v, np.nan)
    out[np.flatnonzero(ok)] = vals
    return pd.Series(out, index=months)


def panels(selected: dict, months: pd.Index) -> dict:
    """comp -> DataFrame (months x CCYS) of log V (log 1/V for INVERSE components)."""
    out = {}
    for comp in COMPONENTS:
        cols = {}
        for ccy in CY.CCYS:
            hit = selected.get((ccy, comp))
            v = asof(hit["s"], hit["freq"], months) if hit else pd.Series(np.nan, index=months)
            lv = np.log(v)
            cols[ccy] = -lv if comp in INVERSE else lv
        out[comp] = pd.DataFrame(cols, index=months)[CY.CCYS]
    return out


def index_trend(pan: dict, index: str, h: int) -> pd.DataFrame:
    """Mean over the index's components of the h-month change of the log panel."""
    parts = [pan[c] - pan[c].shift(h) for c in INDICES[index]]
    st = np.stack([p.to_numpy() for p in parts])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        m = np.nanmean(st, axis=0) if len(parts) > 1 else st[0]
    return pd.DataFrame(m, index=parts[0].index, columns=CY.CCYS)


def sort_weights(score: np.ndarray) -> np.ndarray:
    """Long the n//2 highest, short the n//2 lowest of the finite scores, equal
    weights summing to +1 and -1. Ties: the earlier currency in CCYS ranks higher."""
    w = np.zeros(len(score))
    ok = np.flatnonzero(np.isfinite(score))
    k = len(ok) // 2
    if k < 2:
        return w
    order = sorted(ok, key=lambda i: (-score[i], i))
    w[order[:k]] = 1.0 / k
    w[order[-k:]] = -1.0 / k
    return w


def sub_weights(pan: dict, sig_months: list[str]) -> tuple[np.ndarray, list[tuple[str, int]]]:
    """Array (n_signals, n_sub, 8) of sub-portfolio target weights and the
    (index, h) label of each sub-portfolio."""
    labels = [(ix, h) for ix in INDICES for h in HORIZONS]
    out = np.zeros((len(sig_months), len(labels), len(CY.CCYS)))
    for j, (ix, h) in enumerate(labels):
        tr = index_trend(pan, ix, h).reindex(sig_months).to_numpy()
        for s in range(len(sig_months)):
            out[s, j] = sort_weights(tr[s])
    return out, labels


def ewma_vol(sub_ret: np.ndarray, active: np.ndarray, lam: float = LAMBDA, min_days: int = MIN_VOL_DAYS) -> np.ndarray:
    """(n_days, n_sub) EWMA volatility of daily returns, NaN until a sub-portfolio
    has min_days active days. The recursion starts on its first active day."""
    n, m = sub_ret.shape
    var = np.full(m, np.nan)
    cnt = np.zeros(m, dtype=int)
    out = np.full((n, m), np.nan)
    for d in range(n):
        a = active[d]
        r2 = sub_ret[d] ** 2
        first = a & (cnt == 0)
        var = np.where(first, r2, var)
        upd = a & (cnt > 0)
        var = np.where(upd, lam * var + (1 - lam) * r2, var)
        cnt = cnt + a
        out[d] = np.where(cnt >= min_days, np.sqrt(var), np.nan)
    return out


def combine(px: pd.DataFrame, sig_pos: np.ndarray, sw: np.ndarray, use: np.ndarray | None = None) -> pd.DataFrame:
    """Inverse-volatility combination of the sub-portfolios at each signal.

    px: cJPY prices (index = trading days). sig_pos: positions of the signal days
    in px.index. sw: (n_signals, n_sub, 8) targets. use: boolean mask of the
    sub-portfolios to combine (default all). Returns weights at signal days."""
    m = sw.shape[1]
    use = np.ones(m, dtype=bool) if use is None else np.asarray(use, dtype=bool)
    sw = sw[:, use, :]
    ret = px.pct_change().fillna(0.0).to_numpy()
    n = len(px)
    # weights of signal s apply from the day after sig_pos[s]
    act = np.searchsorted(sig_pos, np.arange(n), side="left") - 1
    held = np.where(act[:, None, None] >= 0, sw[np.clip(act, 0, None)], 0.0)
    sub_ret = np.einsum("djc,dc->dj", held, ret)
    active = np.abs(held).sum(axis=2) > 0
    vol = ewma_vol(sub_ret, active)
    rows = {}
    for s, p in enumerate(sig_pos):
        w_s = sw[s]
        live = (np.abs(w_s).sum(axis=1) > 0) & np.isfinite(vol[p]) & (vol[p] > 0)
        if not live.any():
            continue
        inv = np.where(live, 1.0 / np.where(live, vol[p], 1.0), 0.0)
        a = inv / inv.sum()
        rows[px.index[p]] = pd.Series(a @ w_s, index=CY.CCYS)
    if not rows:
        return pd.DataFrame(columns=CY.CCYS, dtype=float)
    return pd.DataFrame(rows).T.reindex(columns=CY.CCYS)


def signal_positions(index: pd.Index) -> np.ndarray:
    """Positions of the last trading day of each complete month (the final,
    possibly incomplete month of the index is left out)."""
    mask = np.array(CY.signal_days(index, "M"), dtype=bool)
    mask[-1] = False
    return np.flatnonzero(mask)
