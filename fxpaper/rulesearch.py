"""Brute-force search over simple hourly rules (fx_search_v1, PREREGISTRATION.md).

Every rule: at hour `hour` (New York local time) on the trading days `days`, take
a position in the US dollar against the other currency of the pair, chosen by
`signal`, and close it `hold` hours later.

  signal  long / short     always buy / sell the dollar
          mom1/mom4/mom24  the sign of the dollar's move over the previous 1/4/24 hours
          rev1/rev4/rev24  the opposite of that sign
  days    all, Mon, ..., Fri (trading days start at 17:00 New York)
  hold    1, 2, 4, 8 hours

24 x 6 x 8 x 4 = 4,608 rules. All pairs are dollar pairs and every return is
written as the dollar's return (bp), so one rule can be pooled across pairs.
Hourly BID candles: enter at the open of the hour, exit at the close of the last
hour of the hold, the spread paid once. A trade is skipped when a candle it needs
is missing (weekends, gaps).
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product

import numpy as np
import pandas as pd

NY = "America/New_York"
HOURS = tuple(range(24))
DAYS = ("all", "Mon", "Tue", "Wed", "Thu", "Fri")
SIGNALS = ("long", "short", "mom1", "mom4", "mom24", "rev1", "rev4", "rev24")
HOLDS = (1, 2, 4, 8)
LOOKBACKS = (1, 4, 24)


@dataclass(frozen=True)
class Pair:
    symbol: str
    pip: float
    factor: float
    spread_pips: float
    usd_base: bool  # USD/XXX: the dollar's return is the pair's return


SEARCH_PAIRS = [
    Pair("USDJPY", 0.01, 1000.0, 0.3, True),
    Pair("EURUSD", 0.0001, 100000.0, 0.4, False),
    Pair("GBPUSD", 0.0001, 100000.0, 1.1, False),
    Pair("AUDUSD", 0.0001, 100000.0, 0.5, False),
]
HOLDOUT_PAIRS = [
    Pair("USDCHF", 0.0001, 100000.0, 0.6, True),
    Pair("USDCAD", 0.0001, 100000.0, 0.7, True),
    Pair("NZDUSD", 0.0001, 100000.0, 0.8, False),
]


@dataclass(frozen=True)
class Rule:
    hour: int
    days: str
    signal: str
    hold: int

    @property
    def name(self) -> str:
        return f"{self.hour:02d}:00NY {self.days} {self.signal} {self.hold}h"

    def as_dict(self) -> dict:
        return {"hour": self.hour, "days": self.days, "signal": self.signal, "hold": self.hold, "name": self.name}


def rules() -> list[Rule]:
    return [Rule(h, d, s, k) for h, d, s, k in product(HOURS, DAYS, SIGNALS, HOLDS)]


# ---------------------------------------------------------------- per pair


def prepare(h1: pd.DataFrame, pair: Pair) -> dict:
    """Arrays of one pair's hourly candles: epoch hours, New York hour, trading day."""
    idx = h1.index
    hours = (idx.as_unit("s").asi8 // 3600).astype(np.int64)
    ny = idx.tz_convert(NY)
    tday = (ny + pd.Timedelta(hours=7)).normalize().tz_localize(None)  # trading day: 17:00 New York onwards
    assert np.all(np.diff(hours) > 0), "hourly candles must be sorted and unique"
    return {"pair": pair, "h": hours,
            "ny_hour": ny.hour.to_numpy(), "tday": tday.to_numpy().astype("datetime64[D]"),
            "wd": tday.day_of_week.to_numpy(),
            "o": h1["open"].to_numpy(float), "c": h1["close"].to_numpy(float)}


def _lookup(p: dict, hours: np.ndarray) -> np.ndarray:
    """Index of the candle starting at each epoch hour, or -1."""
    h = p["h"]
    i = np.searchsorted(h, hours)
    ok = (i < len(h)) & (h[np.minimum(i, len(h) - 1)] == hours)
    return np.where(ok, i, -1)


def legs(p: dict, hour: int, hold: int, day_lo: str, day_hi: str) -> dict:
    """Trades entered at `hour` New York on trading days in [day_lo, day_hi]:
    trading day, weekday, dollar return (bp), cost (bp), and the dollar's prior
    move sign for every lookback."""
    pair = p["pair"]
    sel = np.flatnonzero((p["ny_hour"] == hour) & (p["tday"] >= np.datetime64(day_lo)) & (p["tday"] <= np.datetime64(day_hi)))
    ex = _lookup(p, p["h"][sel] + hold - 1)
    ok = ex >= 0
    sel, ex = sel[ok], ex[ok]
    sgn = 1.0 if pair.usd_base else -1.0
    o, c = p["o"], p["c"]
    out = {"tday": p["tday"][sel], "wd": p["wd"][sel],
           "r": sgn * (np.log(c[ex]) - np.log(o[sel])) * 1e4,
           "cost": pair.spread_pips * pair.pip / o[sel] * 1e4}
    for L in LOOKBACKS:
        back = _lookup(p, p["h"][sel] - L)
        prior = np.where(back >= 0, sgn * (np.log(o[sel]) - np.log(o[np.maximum(back, 0)])), np.nan)
        out[f"s{L}"] = np.sign(prior)  # nan when the candle L hours back is missing
    return out


def positions(leg: dict, rule: Rule) -> np.ndarray:
    """Dollar position (+1 / -1 / 0 = no trade) for every row of legs()."""
    n = len(leg["r"])
    pos = np.zeros(n)
    if rule.signal == "long":
        pos[:] = 1.0
    elif rule.signal == "short":
        pos[:] = -1.0
    else:
        s = leg[f"s{int(rule.signal[3:])}"]
        pos = np.nan_to_num(s if rule.signal.startswith("mom") else -s, nan=0.0)
    if rule.days != "all":
        pos = np.where(leg["wd"] == DAYS.index(rule.days) - 1, pos, 0.0)
    return pos


# ---------------------------------------------------------------- pooled daily P&L


def daily_matrix(prepared: list[dict], rule_list: list[Rule], day_lo: str, day_hi: str) -> dict:
    """Per rule and trading day: the sum of net P&L (bp) and the number of trades,
    pooled over the pairs. Also per pair totals."""
    days = pd.bdate_range(day_lo, day_hi).to_numpy().astype("datetime64[D]")  # trading days Mon-Fri
    D, R = len(days), len(rule_list)
    S = np.zeros((R, D), dtype=np.float64)
    N = np.zeros((R, D), dtype=np.float64)
    per_pair = {p["pair"].symbol: np.zeros((R, 2)) for p in prepared}
    groups: dict[tuple[int, int], list[int]] = {}
    for k, ru in enumerate(rule_list):
        groups.setdefault((ru.hour, ru.hold), []).append(k)
    for (hour, hold), ks in groups.items():
        for p in prepared:
            leg = legs(p, hour, hold, day_lo, day_hi)
            di = np.searchsorted(days, leg["tday"])
            okd = (di < D) & (days[np.minimum(di, D - 1)] == leg["tday"])
            for k in ks:
                pos = positions(leg, rule_list[k])
                m = okd & (pos != 0)
                net = pos[m] * leg["r"][m] - leg["cost"][m]
                S[k] += np.bincount(di[m], weights=net, minlength=D)
                N[k] += np.bincount(di[m], minlength=D)
                per_pair[p["pair"].symbol][k] += (net.sum(), m.sum())
    return {"days": days, "S": S, "N": N, "per_pair": per_pair}


def stats(S: np.ndarray, N: np.ndarray) -> dict[str, np.ndarray]:
    """Mean P&L per trade and its day-clustered standard error, for every row."""
    n = N.sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = S.sum(1) / n
        resid = S - mean[:, None] * N
        D = S.shape[1]
        se = np.sqrt((resid ** 2).sum(1) * D / max(D - 1, 1)) / n
        t = mean / se
    return {"n": n, "mean": mean, "se": se, "t": t}


def reality_check(S: np.ndarray, N: np.ndarray, eligible: np.ndarray, n_boot: int = 500, seed: int = 0) -> dict:
    """Is the best rule better than the best of this many rules with no edge?
    Hansen's (2005) test for superior predictive ability, studentized, trading days
    resampled with replacement. Under the null every rule's mean is 0, except that
    rules clearly below 0 (t < -sqrt(2 log log D), e.g. losing their costs) keep
    their own mean, so they do not inflate the null. p = share of resamples whose
    best t reaches the observed best t."""
    st = stats(S, N)
    e = np.flatnonzero(eligible)
    if not len(e):
        return {"p": None, "t_max": None}
    Se, Ne = S[e].astype(np.float32), N[e].astype(np.float32)
    mean, se, t = st["mean"][e], st["se"][e], st["t"][e]
    t_obs = np.nanmax(t)
    D = S.shape[1]
    keep = t < -np.sqrt(2.0 * np.log(np.log(D)))
    centre = np.where(keep, 0.0, mean)
    rng = np.random.default_rng(seed)
    W = rng.multinomial(D, np.full(D, 1.0 / D), size=n_boot).astype(np.float32).T  # D x n_boot
    with np.errstate(invalid="ignore", divide="ignore"):
        mb = (Se @ W) / (Ne @ W)  # rules x n_boot
        tb = (mb - centre[:, None]) / se[:, None]
    mx = np.nanmax(tb, axis=0)
    t2 = np.mean(np.sum(tb >= 2.0, axis=0))
    t3 = np.mean(np.sum(tb >= 3.0, axis=0))
    return {"p": float(np.mean(mx >= t_obs)), "t_max": float(t_obs), "null_t_max_median": float(np.median(mx)),
            "null_t_max_95": float(np.quantile(mx, 0.95)), "null_count_t2": float(t2), "null_count_t3": float(t3),
            "n_boot": n_boot}


def select(S: np.ndarray, N: np.ndarray, eligible: np.ndarray, k: int = 10, max_corr: float = 0.5) -> list[int]:
    """The best k eligible rules by t, skipping a rule whose daily P&L correlates
    more than max_corr with one already chosen."""
    st = stats(S, N)
    order = [i for i in np.argsort(-np.nan_to_num(st["t"], nan=-np.inf)) if eligible[i]]
    chosen: list[int] = []
    for i in order:
        if all(abs(np.corrcoef(S[i], S[j])[0, 1]) <= max_corr for j in chosen):
            chosen.append(int(i))
        if len(chosen) == k:
            break
    return chosen
