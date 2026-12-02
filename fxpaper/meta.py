"""fx_meta_v1 — machine-learning entry filter (meta-labelling) on top of fx_mom_v1.

fx_mom_v1 proposes entries; a classifier decides whether to take each one.
Sizing and exits are untouched. Pre-registered in PREREGISTRATION.md.

  events(prep, p)           every bar where fx_mom_v1's entry condition holds
                            (whether or not a position is open), with causal
                            features and the outcome R of the trade the engine
                            would open there
  walk_forward(ev, ...)     yearly refit; test year Y trains only on events whose
                            trade EXITED before Y-01-01 (label already known)
  run_gated(prep, p, gate)  the unmodified engine; an entry order queued at the
                            close is cancelled when gate(date, dir) is False
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .strategy import Params, bars_from, new_state, process_bar

FEATURES = [
    "trend_dist",  # d * (close - SMA) / ATR
    "sma_slope",  # d * (SMA - SMA 20 bars ago) / ATR
    "breakout",  # d * (close - broken level) / ATR
    "range20",  # (20-bar high - low) / ATR
    "mom20",  # d * (close - close 20 bars ago) / ATR
    "mom120",  # d * (close - close 120 bars ago) / ATR
    "body",  # d * (close - open) / ATR
    "vol_regime",  # ATR / mean ATR of the last 250 bars
    "trend_age",  # log1p(bars the close has been on this side of the SMA)
    "streak",  # log1p(consecutive prior candidate bars in the same direction)
    "short",  # 1 for a short candidate
]

LGB_PARAMS = dict(  # native lightgbm.train (no scikit-learn needed)
    objective="binary",
    learning_rate=0.03,
    num_leaves=7,
    max_depth=3,
    min_data_in_leaf=50,
    bagging_fraction=0.8,
    bagging_freq=1,
    feature_fraction=0.8,
    lambda_l2=1.0,
    seed=0,
    num_threads=1,
    deterministic=True,
    force_row_wise=True,
    verbose=-1,
)
N_TREES = 200
THRESHOLD = 0.5
MIN_TRAIN = 200


# ---------------------------------------------------------------- candidates


def signal_dirs(prep: pd.DataFrame, p: Params) -> np.ndarray:
    """+1/-1 where fx_mom_v1's entry condition holds at the close (step 4 of
    process_bar), 0 elsewhere. Position state is ignored on purpose."""
    if p.breakout_lookback <= 0:
        raise ValueError("fx_meta_v1 needs breakout_lookback > 0")
    c, sma, atr, hh, ll = (prep[k].to_numpy(dtype=float) for k in ("close", "sma", "atr", "hh", "ll"))
    ready = ~(np.isnan(sma) | np.isnan(atr) | np.isnan(hh) | np.isnan(ll))
    d = np.zeros(len(prep), dtype=int)
    with np.errstate(invalid="ignore"):
        d[ready & (c > sma) & (c > hh)] = 1
        if p.allow_short:
            d[ready & (c < sma) & (c < ll)] = -1
    return d


def _run_length(x: np.ndarray) -> np.ndarray:
    """1-based length of the run of equal values ending at each index."""
    s = pd.Series(x)
    return s.groupby((s != s.shift()).cumsum()).cumcount().to_numpy() + 1


def features(prep: pd.DataFrame, dirs: np.ndarray) -> pd.DataFrame:
    """Causal features at every bar (only rows with dirs != 0 are used)."""
    c, o, sma, atr, hh, ll = (prep[k].to_numpy(dtype=float) for k in ("close", "open", "sma", "atr", "hh", "ll"))
    d = dirs.astype(float)
    shift = lambda a, n: pd.Series(a).shift(n).to_numpy()  # noqa: E731
    with np.errstate(invalid="ignore", divide="ignore"):
        f = pd.DataFrame(
            {
                "trend_dist": d * (c - sma) / atr,
                "sma_slope": d * (sma - shift(sma, 20)) / atr,
                "breakout": d * (c - np.where(d > 0, hh, ll)) / atr,
                "range20": (hh - ll) / atr,
                "mom20": d * (c - shift(c, 20)) / atr,
                "mom120": d * (c - shift(c, 120)) / atr,
                "body": d * (c - o) / atr,
                "vol_regime": atr / pd.Series(atr).rolling(250, min_periods=250).mean().to_numpy(),
                "trend_age": np.log1p(_run_length(np.sign(c - sma))),
                "streak": np.log1p(np.where(dirs != 0, _run_length(dirs) - 1, 0)),
                "short": (dirs < 0).astype(float),
            }
        )
    return f.replace([np.inf, -np.inf], np.nan)


def trade_from(bars: list[dict], i: int, direction: int, p: Params) -> dict | None:
    """The trade the engine opens from a signal on bars[i], run to its exit with the
    engine itself. None if no units could be bought or it is still open at the end."""
    b0 = bars[i]
    s = new_state(p)
    s["last_bar"] = b0["date"]
    s["last_close"] = b0["close"]
    s["last_carry"] = b0.get("carry", 0.0)
    s["pending"] = {"type": "entry", "dir": direction, "atr": b0["atr"], "signal_date": b0["date"]}
    for j in range(i + 1, len(bars)):
        process_bar(s, bars[j], p)
        if s["trades"]:
            t = s["trades"][0]
            return {"entry_date": t["entry_date"], "exit_date": t["exit_date"], "r": t["r"], "reason": t["reason"]}
        if s["position"] is None:
            return None  # entry was skipped (zero units)
    return None


def events(prep: pd.DataFrame, p: Params, pair: str = "") -> pd.DataFrame:
    """One row per candidate: date, dir, features, and the outcome (r, exit_date)."""
    prep = prep.reset_index(drop=True)
    dirs = signal_dirs(prep, p)
    feats = features(prep, dirs)
    idx = np.flatnonzero(dirs)
    bars = bars_from(prep)
    pos = {d: k for k, d in enumerate(prep["date"])}
    rows = []
    for i in idx:
        t = trade_from(bars, int(i), int(dirs[i]), p)
        rows.append(
            {
                "pair": pair,
                "date": prep["date"].iat[i],
                "dir": int(dirs[i]),
                "r": t["r"] if t else np.nan,
                "entry_date": t["entry_date"] if t else None,
                "exit_date": t["exit_date"] if t else None,
                "entry_idx": pos[t["entry_date"]] if t else -1,
                "exit_idx": pos[t["exit_date"]] if t else -1,
            }
        )
    ev = pd.DataFrame(rows, columns=["pair", "date", "dir", "r", "entry_date", "exit_date", "entry_idx", "exit_idx"])
    return pd.concat([ev, feats.iloc[idx].reset_index(drop=True)], axis=1)


# ---------------------------------------------------------------- model


def avg_uniqueness(ev: pd.DataFrame) -> np.ndarray:
    """Average over each trade's holding bars of 1/(number of overlapping trades in
    the same pair), counting only the rows of `ev` (Lopez de Prado, AFML ch. 4)."""
    out = np.empty(len(ev))
    for _, g in ev.groupby("pair", sort=False):
        a = g["entry_idx"].to_numpy()
        b = g["exit_idx"].to_numpy()
        n = int(b.max()) + 2
        conc = np.zeros(n)
        np.add.at(conc, a, 1.0)
        np.add.at(conc, b + 1, -1.0)
        conc = np.cumsum(conc)
        inv = np.where(conc > 0, 1.0 / np.maximum(conc, 1.0), 0.0)
        cs = np.concatenate([[0.0], np.cumsum(inv)])
        out[ev.index.get_indexer(g.index)] = (cs[b + 1] - cs[a]) / (b - a + 1)
    return out


def train_weights(train: pd.DataFrame) -> np.ndarray:
    w = train["r"].abs().to_numpy() * avg_uniqueness(train)
    m = w.mean()
    return w / m if m > 0 else np.ones(len(train))


def fit(train: pd.DataFrame):
    import lightgbm as lgb

    y = (train["r"] > 0).astype(int).to_numpy()
    if len(train) < MIN_TRAIN or y.min() == y.max():
        raise ValueError(f"not enough training data ({len(train)} events, classes {sorted(set(y))})")
    ds = lgb.Dataset(train[FEATURES].to_numpy(dtype=float), label=y, weight=train_weights(train), feature_name=FEATURES)
    return lgb.train(LGB_PARAMS, ds, num_boost_round=N_TREES)


def walk_forward(ev: pd.DataFrame, first_year: int, last_year: int) -> tuple[pd.Series, list[dict]]:
    """Out-of-sample probability for every event dated first_year..last_year."""
    ev = ev.reset_index(drop=True)
    prob = pd.Series(np.nan, index=ev.index)
    folds = []
    for y in range(first_year, last_year + 1):
        cut, nxt = f"{y}-01-01", f"{y + 1}-01-01"
        test = (ev["date"] >= cut) & (ev["date"] < nxt)
        if not test.any():
            continue
        train = ev[ev["exit_date"].notna() & (ev["exit_date"] < cut)]
        m = fit(train)
        prob[test] = m.predict(ev.loc[test, FEATURES].to_numpy(dtype=float))
        gain = m.feature_importance("gain")
        folds.append(
            {
                "year": y,
                "n_train": len(train),
                "n_test": int(test.sum()),
                "accept": float((prob[test] >= THRESHOLD).mean()),
                "importance": dict(zip(FEATURES, (gain / gain.sum()).tolist() if gain.sum() > 0 else [0.0] * len(FEATURES))),
            }
        )
    return prob, folds


# ---------------------------------------------------------------- gated engine


def table_gate(keys: pd.DataFrame, accept: np.ndarray):
    """gate(date, dir) from a lookup table. A query for a bar that is not a known
    candidate raises KeyError (the engine and `signal_dirs` disagree = bug)."""
    t = {(d, int(k)): bool(a) for d, k, a in zip(keys["date"], keys["dir"], accept)}
    return lambda date, direction: t[(date, int(direction))]


def accept_all(date, direction) -> bool:
    return True


def run_gated(prep: pd.DataFrame, p: Params, gate, state: dict | None = None) -> dict:
    """fx_mom_v1 with each new entry order passed through `gate` first."""
    s = state if state is not None else new_state(p, start=prep["date"].iloc[0] if len(prep) else None)
    s.setdefault("asked", 0)
    s.setdefault("vetoed", 0)
    for b in bars_from(prep):
        process_bar(s, b, p)
        pend = s["pending"]
        if pend and pend["type"] == "entry":
            s["asked"] += 1
            if not gate(b["date"], pend["dir"]):
                s["pending"] = None
                s["vetoed"] += 1
    return s


# ---------------------------------------------------------------- diagnostics


def auc(y: np.ndarray, score: np.ndarray) -> float | None:
    """ROC AUC via ranks (ties averaged)."""
    y = np.asarray(y, dtype=bool)
    n1, n0 = int(y.sum()), int((~y).sum())
    if n1 == 0 or n0 == 0:
        return None
    rk = pd.Series(score).rank().to_numpy()
    return float((rk[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))
