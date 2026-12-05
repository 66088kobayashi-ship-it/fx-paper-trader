"""fx_shape_v1 — intraday entry / stop / target chosen from the shape of the chart.

At the close of every eligible 15-minute bar the model sees the last `window`
candles, rescaled so the current close is 0 and one ATR is 1, plus the time of
day, and predicts the R of each action in the grid
(long/short x stop 1 or 2 ATR x target 1, 2 or 3 ATR, closed by the time
barrier at the latest). It takes the action with the highest prediction if that
prediction is above `threshold`, otherwise it waits. One position at a time.
Labels and timing are in `barrier.py`. Pre-registered in PREREGISTRATION.md.

  prepare(bars, spec)          clock, ATR, features, decision bars, labels of every action
  walk_forward(d, spec, ...)   yearly refit; test year Y trains only on decisions whose
                               time barrier ended before Y-01-01 (labels known, no overlap)
  choose(pred, threshold)      the policy
  simulate(d, rows, choice)    one position at a time; a new decision only after the exit
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from . import barrier as B
from .indicators import atr as atr_ind


@dataclass(frozen=True)
class Spec:
    name: str = "fx_shape_v1"
    symbol: str = "USDJPY"
    bar_minutes: int = 15
    window: int = 32  # candles the model sees (8 hours)
    atr_period: int = 14
    min_atr_pips: float = 2.0  # floor for the ATR used in stops and scaling
    pip: float = 0.01
    spread_pips: float = 0.3
    slip_pips: float = 0.2  # stops only
    sl: tuple = (1.0, 2.0)
    tp: tuple = (1.0, 2.0, 3.0)
    max_hold: int = 24  # bars (6 hours)
    min_bars_left: int = 4  # no entry with less than 1 hour to the flat time
    no_entry_minutes: int = 60  # no entry in the first hour of the trading day
    flat: str = "16:45"  # New York
    vol_lookback: int = 1920  # 20 days of 15-minute bars
    threshold: float = 0.10  # minimum predicted R to trade (the best of 12 noisy predictions is biased up)
    n_trees: int = 200
    learning_rate: float = 0.03
    num_leaves: int = 7
    min_data_in_leaf: int = 2000
    train_stride: int = 2  # every 2nd decision bar (neighbours share most of their label path)
    r_clip: tuple = (-2.0, 4.0)  # training target only
    threads: int = 4

    @property
    def actions(self) -> list[B.Action]:
        return B.grid(self.sl, self.tp)

    def as_dict(self) -> dict:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in asdict(self).items()}


CONTEXT = ["mod", "jst_min", "dow", "vol_regime", "day_move", "mom_1d"]


def feature_names(spec: Spec) -> list[str]:
    shape = [f"{p}{k}" for k in range(spec.window) for p in ("c", "h", "l") if not (p == "c" and k == 0)]
    return shape + CONTEXT


# ---------------------------------------------------------------- features


def features(bars: pd.DataFrame, clk: pd.DataFrame, atr_raw: np.ndarray, atr_eff: np.ndarray,
             spec: Spec) -> tuple[np.ndarray, np.ndarray]:
    """Causal features at every bar (float32, n x features) and a ready mask.

    Shape: for the last `window` candles k = 0 (current) .. window-1,
    (close_k - close_now) / ATR, (high_k - close_now) / ATR, (low_k - close_now) / ATR.
    Context: minute of the trading day (New York clock), JST minute of day,
    weekday, ATR / its mean over `vol_lookback` bars, move since the day's
    first open / ATR, move over the last 96 bars / ATR.
    """
    c, h, lo, o = (bars[k].to_numpy(dtype=float) for k in ("close", "high", "low", "open"))
    n, W = len(c), spec.window
    names = feature_names(spec)
    X = np.full((n, len(names)), np.nan, dtype=np.float32)

    def lag(a, k):
        out = np.full(n, np.nan)
        out[k:] = a[: n - k] if k else a
        return out

    col = 0
    with np.errstate(invalid="ignore", divide="ignore"):
        for k in range(W):
            for p, a in (("c", c), ("h", h), ("l", lo)):
                if p == "c" and k == 0:
                    continue
                X[:, col] = (lag(a, k) - c) / atr_eff
                col += 1
        mean_atr = pd.Series(atr_raw).rolling(spec.vol_lookback, min_periods=spec.vol_lookback).mean().to_numpy()
        day_open = pd.Series(o).groupby(clk["day"].to_numpy()).transform("first").to_numpy()
        ctx = {
            "mod": clk["mod"].to_numpy(dtype=float),
            "jst_min": clk["jst_min"].to_numpy(dtype=float),
            "dow": clk["dow"].to_numpy(dtype=float),
            "vol_regime": atr_raw / mean_atr,
            "day_move": (c - day_open) / atr_eff,
            "mom_1d": (c - lag(c, 96)) / atr_eff,
        }
    for name in CONTEXT:
        X[:, col] = ctx[name]
        col += 1
    assert col == len(names)
    ready = np.isfinite(X).all(axis=1) & np.isfinite(atr_raw)
    return X, ready


def prepare(bars: pd.DataFrame, spec: Spec) -> dict:
    """Everything the walk-forward needs, for one series of bars (BID, UTC bar starts)."""
    bars = bars.sort_index()
    clk = B.clock(bars.index, spec.bar_minutes, spec.flat)
    atr_raw = atr_ind(bars, spec.atr_period).to_numpy()
    atr_eff = np.maximum(np.nan_to_num(atr_raw, nan=0.0), spec.min_atr_pips * spec.pip)
    X, ready = features(bars, clk, atr_raw, atr_eff, spec)
    idx, t = B.decision_points(clk, ready, spec.max_hold, spec.min_bars_left, spec.no_entry_minutes)
    lab = B.label(bars, idx, t, atr_eff[idx], spec.actions, spec.spread_pips * spec.pip, spec.slip_pips * spec.pip)
    end = bars.index + pd.Timedelta(minutes=spec.bar_minutes)
    dec = pd.DataFrame({"i": idx, "t": t, "time": end[idx], "t_end": end[t], "day": clk["day"].to_numpy()[idx],
                        "jst_hour": clk["jst_min"].to_numpy()[idx] // 60, "atr_pips": atr_eff[idx] / spec.pip})
    return {"dec": dec, "X": X[idx], "lab": lab, "bar_end": end, "n_bars": len(bars)}


# ---------------------------------------------------------------- model


def lgb_params(spec: Spec) -> dict:
    return dict(objective="regression", learning_rate=spec.learning_rate, num_leaves=spec.num_leaves,
                min_data_in_leaf=spec.min_data_in_leaf, bagging_fraction=0.8, bagging_freq=1, feature_fraction=0.8,
                lambda_l2=1.0, max_bin=63, seed=0, num_threads=spec.threads, deterministic=True,
                force_row_wise=True, verbose=-1)


def fit_predict(X_train: np.ndarray, R_train: np.ndarray, X_test: np.ndarray, spec: Spec) -> tuple[np.ndarray, np.ndarray]:
    """One regressor per action on the same binned features. Returns predictions
    (n_test x actions) and the mean normalised gain per feature."""
    import lightgbm as lgb

    A = R_train.shape[1]
    y = np.clip(R_train, *spec.r_clip)
    ds = lgb.Dataset(X_train, label=y[:, 0], params={"max_bin": 63, "verbose": -1}, free_raw_data=False)
    ds.construct()
    pred = np.empty((len(X_test), A))
    gain = np.zeros(X_train.shape[1])
    for a in range(A):
        ds.set_label(y[:, a])
        m = lgb.train(lgb_params(spec), ds, num_boost_round=spec.n_trees)
        pred[:, a] = m.predict(X_test)
        g = m.feature_importance("gain")
        gain += g / g.sum() if g.sum() > 0 else 0.0
    return pred, gain / A


def walk_forward(d: dict, spec: Spec, first_year: int, last_year: int, log=print) -> tuple[np.ndarray, list[dict], np.ndarray]:
    """Out-of-sample predictions (rows of d['dec'] dated first_year..last_year; NaN elsewhere).

    Test year Y (by the UTC date of the decision) is predicted by models trained on
    decisions whose time barrier ended before Y-01-01 00:00 UTC, every
    `train_stride`-th one. Nothing after the cut is seen: features end at the
    decision bar and every label ends at its time barrier.
    """
    dec = d["dec"]
    X, R = d["X"], d["lab"]["r"]
    pred = np.full(R.shape, np.nan)
    gain = np.zeros(X.shape[1])
    folds = []
    years = dec["time"].dt.year.to_numpy()
    stride = np.arange(len(dec)) % spec.train_stride == 0
    for y in range(first_year, last_year + 1):
        test = years == y
        if not test.any():
            continue
        cut = pd.Timestamp(year=y, month=1, day=1, tz="UTC")
        train = (dec["t_end"] <= cut).to_numpy() & stride
        if train.sum() < 10 * spec.min_data_in_leaf:
            raise ValueError(f"{y}: only {int(train.sum())} training decisions")
        p, g = fit_predict(X[train], R[train], X[test], spec)
        pred[test] = p
        gain += g
        best = p.max(axis=1)
        folds.append({"year": y, "n_train": int(train.sum()), "n_test": int(test.sum()),
                      "train_last": str(dec.loc[train, "t_end"].max()), "share_above": float((best > spec.threshold).mean())})
        log(f"[shape] fold {y}: train {int(train.sum())} test {int(test.sum())} above threshold {folds[-1]['share_above']:.3f}")
    return pred, folds, gain / max(len(folds), 1)


# ---------------------------------------------------------------- policy and simulation


def choose(pred: np.ndarray, threshold: float) -> np.ndarray:
    """Action index with the highest predicted R, or -1 when it is not above threshold."""
    best = np.nanargmax(np.where(np.isnan(pred), -np.inf, pred), axis=1)
    top = pred[np.arange(len(pred)), best]
    return np.where(top > threshold, best, -1)


def simulate(d: dict, rows: np.ndarray, choice: np.ndarray) -> dict:
    """Walk the decision rows in time order with one position at a time.

    rows: indices into d['dec'] (sorted by time); choice: action or -1 per row.
    A decision is only asked when flat; after an exit on bar j the next decision
    can be at the close of bar j.
    """
    i_bar = d["dec"]["i"].to_numpy()[rows]
    ex, rr = d["lab"]["exit"][rows], d["lab"]["r"][rows]
    busy = -1
    asked, taken = 0, []
    for k in range(len(rows)):
        if i_bar[k] < busy:
            continue
        asked += 1
        a = choice[k]
        if a < 0:
            continue
        taken.append((k, a))
        busy = ex[k, a]
    kk = np.array([k for k, _ in taken], dtype=int)
    aa = np.array([a for _, a in taken], dtype=int)
    return {"asked": asked, "rows": rows[kk], "action": aa, "r": rr[kk, aa] if len(kk) else np.zeros(0)}


def random_choice(rng: np.random.Generator, n: int, rate: float, action_p: np.ndarray) -> np.ndarray:
    """Null policy: trade with probability `rate` when asked, action drawn from action_p."""
    take = rng.random(n) < rate
    act = rng.choice(len(action_p), size=n, p=action_p)
    return np.where(take, act, -1)


def daily(sim: dict, d: dict, days: np.ndarray) -> pd.Series:
    """R per trading day (0 on days without a trade) over `days`."""
    s = pd.Series(sim["r"], index=d["dec"]["day"].to_numpy()[sim["rows"]]).groupby(level=0).sum()
    return s.reindex(days, fill_value=0.0)


def summary(sim: dict, d: dict, days: np.ndarray) -> dict:
    r = sim["r"]
    dd = daily(sim, d, days)
    half = len(days) // 2  # days: sorted ISO dates
    tday = d["dec"]["day"].to_numpy()[sim["rows"]].astype(str)
    m1 = tday < days[half] if len(days) else np.zeros(len(tday), dtype=bool)
    m2 = ~m1

    def sharpe(x: pd.Series):
        sd = x.std(ddof=1)
        return float(x.mean() / sd * np.sqrt(252)) if len(x) > 1 and sd > 0 else None

    def avg(x):
        return float(x.mean()) if len(x) else None

    cum = dd.cumsum()
    n = len(r)
    sd = r.std(ddof=1) if n > 1 else np.nan
    return {
        "n_trades": int(n),
        "asked": int(sim["asked"]),
        "avg_r": avg(r),
        "t": float(r.mean() / (sd / np.sqrt(n))) if n > 1 and sd > 0 else None,
        "win_rate": float((r > 0).mean()) if n else None,
        "total_r": float(r.sum()),
        "sharpe": sharpe(dd),
        "sharpe_h1": sharpe(dd.iloc[:half]),
        "sharpe_h2": sharpe(dd.iloc[half:]),
        "avg_r_h1": avg(r[m1]),
        "avg_r_h2": avg(r[m2]),
        "n_h1": int(m1.sum()),
        "n_h2": int(m2.sum()),
        "max_dd_r": float((cum.cummax() - cum).max()) if len(cum) else 0.0,
        "split": days[half] if len(days) else None,
    }
